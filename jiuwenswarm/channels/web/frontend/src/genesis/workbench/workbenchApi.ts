/**
 * HTTP client for /api/genesis/workbench/* endpoints.
 */

import i18n from '../../i18n';
import { getApiBase } from '../../utils/env';
import type { LocalFilePick } from '../../features/workspace/localFilePicker';
import type {
  BookmarkImportResult,
  PersonalAppPayload,
  SsoBootstrapResult,
  UploadedIconResult,
  UrlInspectResult,
  WorkbenchAgentOption,
  WorkbenchApp,
  WorkbenchAssistantMessage,
  WorkbenchBindingSource,
  WorkbenchCatalogResponse,
  WorkbenchCompiledSkill,
  WorkbenchDeliverablesPageResponse,
  WorkbenchExcelArtifact,
  WorkbenchExecMode,
  WorkbenchExpertDraft,
  WorkbenchMessagePatchOperation,
  WorkbenchObservedRecipe,
  WorkbenchObservedRecipeCandidate,
  WorkbenchParsedAttachment,
  WorkbenchPreferences,
  WorkbenchReportRef,
  WorkbenchSessionDetailResponse,
  WorkbenchSessionPatchResponse,
  WorkbenchSessionsPageResponse,
  WorkbenchSessionSummary,
  WorkbenchSkillCreatorHandoffResponse,
  WorkbenchSkillDraft,
  WorkbenchSkillParamSchema,
  WorkbenchSkillRefineResponse,
  WorkbenchSkillRefineStage,
} from './types';
import type {
  ElectronWorkbenchCapturedApiSummary,
  ElectronWorkbenchPageSnapshot,
} from '../../types/electron';

export class WorkbenchApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = 'WorkbenchApiError';
    this.status = status;
    this.code = code;
  }
}

function buildWorkbenchUrl(subpath: string): string {
  return `${getApiBase()}/api/genesis/workbench${subpath}`;
}

function buildAutomationUrl(subpath: string): string {
  return `${getApiBase()}/api/genesis/automation${subpath}`;
}

export function resolveWorkbenchIconUrl(filename: string): string {
  return buildWorkbenchUrl(`/icons/${encodeURIComponent(filename)}`);
}

const PLATFORM_CATALOG_TIMEOUT_MS = 12_000;

async function requestFullUrlJson<T>(
  url: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  const { timeoutMs, signal: externalSignal, ...fetchInit } = init ?? {};
  const hasBody = fetchInit.body !== undefined && fetchInit.body !== null;
  let controller: AbortController | null = null;
  let timeoutId: ReturnType<typeof setTimeout> | undefined;
  let timedOut = false;
  let onExternalAbort: (() => void) | null = null;
  let effectiveSignal: AbortSignal | undefined = externalSignal ?? undefined;

  if (typeof timeoutMs === 'number' && timeoutMs > 0) {
    controller = new AbortController();
    effectiveSignal = controller.signal;
    if (externalSignal) {
      if (externalSignal.aborted) {
        controller.abort();
      } else {
        onExternalAbort = () => controller?.abort();
        externalSignal.addEventListener('abort', onExternalAbort, { once: true });
      }
    }
    timeoutId = setTimeout(() => {
      timedOut = true;
      controller?.abort();
    }, timeoutMs);
  }

  let response: Response;
  let body: Record<string, unknown> = {};
  try {
    response = await fetch(url, {
      ...fetchInit,
      signal: effectiveSignal,
      headers: {
        ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
        ...(fetchInit.headers ?? {}),
      },
    });
    try {
      body = (await response.json()) as Record<string, unknown>;
    } catch (parseError) {
      if (timedOut) throw parseError;
      body = {};
    }
  } catch (error) {
    if (timedOut) {
      const timeoutMsg = i18n.exists('workbenchAssistants.errors.serviceUnavailable')
        ? i18n.t('workbenchAssistants.errors.serviceUnavailable')
        : '请求响应超时，请稍后重试';
      throw new WorkbenchApiError(408, 'REQUEST_TIMEOUT', timeoutMsg);
    }
    throw error;
  } finally {
    if (timeoutId !== undefined) clearTimeout(timeoutId);
    if (externalSignal && onExternalAbort) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
  if (!response.ok) {
    const errObj = body.error as { code?: string; message?: string; detail_key?: string } | undefined;
    const key = errObj?.detail_key;
    const localized = typeof key === 'string' && i18n.exists(key) ? i18n.t(key) : '';
    throw new WorkbenchApiError(
      response.status,
      errObj?.code || `HTTP_${response.status}`,
      localized || errObj?.message || `请求失败（HTTP ${response.status}）`,
    );
  }
  return body as T;
}

async function requestJson<T>(
  subpath: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  return requestFullUrlJson<T>(buildWorkbenchUrl(subpath), init);
}

async function requestAutomationJson<T>(
  subpath: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  return requestFullUrlJson<T>(buildAutomationUrl(subpath), init);
}

async function sleepBounded(ms: number, signal?: AbortSignal): Promise<boolean> {
  if (signal?.aborted) return false;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve(true);
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export async function beginGovernanceAppOpen(appId: string, signal?: AbortSignal): Promise<string> {
  try {
    const resp = await fetch(`/api/genesis/workbench/apps/${encodeURIComponent(appId)}/open-intent`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
      signal,
    });
    if (!resp.ok) return '';
    const data = (await resp.json().catch(() => null)) as { open_ref?: unknown } | null;
    return typeof data?.open_ref === 'string' ? data.open_ref : '';
  } catch {
    return '';
  }
}

export async function reportGovernanceAppOpen(
  openRef: string,
  result: 'host_opened' | 'handed_off' | 'denied' | 'failed' | 'unknown',
  options?: { signal?: AbortSignal; maxRetries?: number },
): Promise<boolean> {
  if (!openRef) return false;
  const maxRetries = Math.min(2, Math.max(0, options?.maxRetries ?? 1));
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    if (options?.signal?.aborted) return false;
    try {
      const resp = await fetch('/api/genesis/governance/app-open', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ open_ref: openRef, result }),
        signal: options?.signal,
      });
      if (resp.ok) {
        const data = (await resp.json().catch(() => null)) as { recorded?: unknown; code?: unknown } | null;
        if (data?.recorded === true) {
          return true;
        }
        const code = typeof data?.code === 'string' ? data.code : '';
        if (code === 'OPEN_REF_INVALID' || code === 'OPEN_REF_EXPIRED' || code === 'OPEN_REF_CONFLICT') {
          return false;
        }
      } else if (resp.status >= 400 && resp.status < 500) {
        return false;
      }
    } catch {
      if (options?.signal?.aborted) return false;
    }
    if (attempt < maxRetries) {
      const waited = await sleepBounded(250, options?.signal);
      if (!waited) return false;
    }
  }
  return false;
}

export async function fetchWorkbenchCatalog(): Promise<WorkbenchCatalogResponse> {
  return requestJson<WorkbenchCatalogResponse>('/catalog', {
    method: 'GET',
    timeoutMs: PLATFORM_CATALOG_TIMEOUT_MS,
  });
}

export async function prepareWorkbenchReportHandoff(sessionId: string, reports: WorkbenchReportRef[]) {
  return requestJson<{ picks: LocalFilePick[]; dataset_ids: string[] }>('/runtime/prepare-report-handoff', {
    method: 'POST',
    body: JSON.stringify({ wb_session_id: sessionId, reports }),
  });
}

export async function refreshWorkbenchPlatformCatalog(): Promise<WorkbenchCatalogResponse> {
  return requestJson<WorkbenchCatalogResponse>('/platform/refresh', {
    method: 'POST',
    body: '{}',
    timeoutMs: PLATFORM_CATALOG_TIMEOUT_MS,
  });
}

export async function createPersonalWorkbenchApp(
  payload: PersonalAppPayload,
): Promise<{ app: WorkbenchApp; preferences: WorkbenchPreferences }> {
  return requestJson<{ app: WorkbenchApp; preferences: WorkbenchPreferences }>('/personal-apps', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function updatePersonalWorkbenchApp(
  appId: string,
  payload: Partial<PersonalAppPayload>,
): Promise<{ app: WorkbenchApp }> {
  return requestJson<{ app: WorkbenchApp }>(`/personal-apps/${encodeURIComponent(appId)}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export async function deletePersonalWorkbenchApp(
  appId: string,
): Promise<{ deleted: boolean; app_id: string; preferences: WorkbenchPreferences }> {
  return requestJson<{ deleted: boolean; app_id: string; preferences: WorkbenchPreferences }>(
    `/personal-apps/${encodeURIComponent(appId)}`,
    { method: 'DELETE' },
  );
}

export async function updateWorkbenchPreferences(
  payload: Partial<Pick<WorkbenchPreferences, 'favorite_ids' | 'dock_ids' | 'org_overrides'>>,
): Promise<{ preferences: WorkbenchPreferences }> {
  return requestJson<{ preferences: WorkbenchPreferences }>('/preferences', {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export async function inspectWorkbenchUrl(url: string): Promise<UrlInspectResult> {
  return requestJson<UrlInspectResult>('/inspect-url', {
    method: 'POST',
    body: JSON.stringify({ url }),
  });
}

export async function uploadWorkbenchIcon(dataBase64: string, mimeType: string): Promise<UploadedIconResult> {
  return requestJson<UploadedIconResult>('/icons/upload', {
    method: 'POST',
    body: JSON.stringify({ data_base64: dataBase64, mime_type: mimeType }),
  });
}

export async function importWorkbenchBookmarks(html: string, group?: string): Promise<BookmarkImportResult> {
  return requestJson<BookmarkImportResult>('/import-bookmarks', {
    method: 'POST',
    body: JSON.stringify({ html, group }),
  });
}

export async function requestWorkbenchSsoBootstrap(
  appId?: string,
  options?: { fallbackUrl?: string; surface?: 'external_browser' | 'workpal_embedded' },
): Promise<SsoBootstrapResult> {
  const payload: Record<string, string> = {};
  if (appId) payload.app_id = appId;
  if (options?.fallbackUrl) payload.fallback_url = options.fallbackUrl;
  if (options?.surface) payload.surface = options.surface;
  return requestJson<SsoBootstrapResult>('/sso/bootstrap', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function fetchWorkbenchAgents(): Promise<{
  agents: WorkbenchAgentOption[];
  default_expert_skill_ids?: string[];
}> {
  return requestJson<{ agents: WorkbenchAgentOption[]; default_expert_skill_ids?: string[] }>('/agents', {
    method: 'GET',
  });
}

export async function parseWorkbenchUploadedFile(
  filename: string,
  contentBase64: string,
  options?: { wbSessionId?: string; appId?: string; sessionInstanceId?: string; signal?: AbortSignal },
): Promise<{ attachment: WorkbenchParsedAttachment }> {
  return requestJson<{ attachment: WorkbenchParsedAttachment }>('/assistant/parse-file', {
    method: 'POST',
    signal: options?.signal,
    body: JSON.stringify({
      filename,
      content_base64: contentBase64,
      defer_image_ocr: true,
      ...(options?.wbSessionId ? { wb_session_id: options.wbSessionId } : {}),
      ...(options?.sessionInstanceId ? { session_instance_id: options.sessionInstanceId } : {}),
      ...(options?.appId ? { app_id: options.appId } : {}),
    }),
  });
}

export interface FetchWorkbenchSessionsOptions {
  limit?: number;
  offset?: number;
  q?: string;
  bindingSource?: WorkbenchBindingSource | '';
  hasFiles?: boolean;
  signal?: AbortSignal;
}

export async function fetchWorkbenchSessionsApi(
  appId: string,
  limitOrOptions: number | FetchWorkbenchSessionsOptions = 20,
  signal?: AbortSignal,
): Promise<WorkbenchSessionsPageResponse> {
  const opts: FetchWorkbenchSessionsOptions =
    typeof limitOrOptions === 'number'
      ? { limit: limitOrOptions, signal }
      : { ...limitOrOptions, signal: limitOrOptions.signal ?? signal };
  const qs = new URLSearchParams({
    app_id: appId,
    limit: String(opts.limit ?? 20),
    offset: String(opts.offset ?? 0),
  });
  if (opts.q && opts.q.trim()) qs.set('q', opts.q.trim());
  if (opts.bindingSource) qs.set('binding_source', opts.bindingSource);
  if (opts.hasFiles) qs.set('has_files', 'true');
  return requestJson<WorkbenchSessionsPageResponse>(
    `/sessions?${qs.toString()}`,
    { method: 'GET', signal: opts.signal },
  );
}

export async function fetchWorkbenchDeliverablesApi(
  appId: string,
  options: {
    limit?: number;
    offset?: number;
    q?: string;
    bindingSource?: WorkbenchBindingSource | '';
    signal?: AbortSignal;
  } = {},
): Promise<WorkbenchDeliverablesPageResponse> {
  const qs = new URLSearchParams({
    app_id: appId,
    limit: String(options.limit ?? 50),
    offset: String(options.offset ?? 0),
  });
  if (options.q && options.q.trim()) qs.set('q', options.q.trim());
  if (options.bindingSource) qs.set('binding_source', options.bindingSource);
  return requestJson<WorkbenchDeliverablesPageResponse>(
    `/sessions/deliverables?${qs.toString()}`,
    { method: 'GET', signal: options.signal },
  );
}

export async function openWorkbenchSessionLocalFileApi(
  wbSessionId: string,
  filePath: string,
): Promise<{ ok: boolean; path?: string }> {
  return requestJson<{ ok: boolean; path?: string }>(
    `/sessions/${encodeURIComponent(wbSessionId)}/open-file`,
    {
      method: 'POST',
      body: JSON.stringify({ file_path: filePath }),
    },
  );
}

export async function updateWorkbenchSessionMetaApi(
  wbSessionId: string,
  payload: { title?: string; pinned?: boolean },
): Promise<{ session: WorkbenchSessionSummary }> {
  return requestJson<{ session: WorkbenchSessionSummary }>(
    `/sessions/${encodeURIComponent(wbSessionId)}`,
    {
      method: 'PATCH',
      body: JSON.stringify(payload),
    },
  );
}

export async function fetchWorkbenchSessionDetailApi(
  wbSessionId: string,
  options?: { signal?: AbortSignal; limit?: number; beforeSeq?: number },
): Promise<WorkbenchSessionDetailResponse> {
  const params = new URLSearchParams();
  if (typeof options?.limit === 'number' && options.limit > 0) {
    params.set('limit', String(Math.floor(options.limit)));
  }
  if (typeof options?.beforeSeq === 'number' && options.beforeSeq > 0) {
    params.set('before_seq', String(Math.floor(options.beforeSeq)));
  }
  const query = params.toString();
  return requestJson<WorkbenchSessionDetailResponse>(
    `/sessions/${encodeURIComponent(wbSessionId)}${query ? `?${query}` : ''}`,
    {
      method: 'GET',
      signal: options?.signal,
    },
  );
}

export async function patchWorkbenchSessionMessagesApi(
  wbSessionId: string,
  payload: {
    app_id: string;
    app_name?: string;
    agent_id?: string;
    agent_name?: string;
    title?: string;
    referenced_apps?: Array<{ app_id: string; title: string }>;
    operations: WorkbenchMessagePatchOperation[];
    session_instance_id?: string;
  },
): Promise<WorkbenchSessionPatchResponse> {
  return requestJson<WorkbenchSessionPatchResponse>(
    `/sessions/${encodeURIComponent(wbSessionId)}/messages/patch`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

export async function saveWorkbenchSessionSnapshotApi(
  wbSessionId: string,
  payload: {
    app_id: string;
    app_name: string;
    agent_id?: string;
    agent_name?: string;
    title?: string;
    referenced_apps?: Array<{ app_id: string; title: string }>;
    messages: WorkbenchAssistantMessage[];
    session_instance_id?: string;
  },
): Promise<WorkbenchSessionDetailResponse> {
  return requestJson<WorkbenchSessionDetailResponse>(
    `/sessions/${encodeURIComponent(wbSessionId)}`,
    {
      method: 'PUT',
      body: JSON.stringify(payload),
    },
  );
}

export async function deleteWorkbenchSessionApi(
  wbSessionId: string,
): Promise<{ deleted: boolean; wb_session_id: string; app_id: string }> {
  return requestJson<{ deleted: boolean; wb_session_id: string; app_id: string }>(
    `/sessions/${encodeURIComponent(wbSessionId)}`,
    { method: 'DELETE' },
  );
}

export async function parseWorkbenchLocalFile(
  localPath: string,
  source: 'library' | 'download' = 'download',
  options?: { wbSessionId?: string; appId?: string; sessionInstanceId?: string; signal?: AbortSignal },
): Promise<{ attachment: WorkbenchParsedAttachment }> {
  return requestJson<{ attachment: WorkbenchParsedAttachment }>('/assistant/parse-file', {
    method: 'POST',
    signal: options?.signal,
    body: JSON.stringify({
      local_path: localPath,
      source,
      defer_image_ocr: true,
      ...(options?.wbSessionId ? { wb_session_id: options.wbSessionId } : {}),
      ...(options?.sessionInstanceId ? { session_instance_id: options.sessionInstanceId } : {}),
      ...(options?.appId ? { app_id: options.appId } : {}),
    }),
  });
}

export async function recordWorkbenchAuditLog(payload: {
  action:
    | 'apply_fill_plan'
    | 'undo_last_fill'
    | 'mode_switch'
    | 'clear_highlights'
    | 'execute_action'
    | 'human_approval';
  app_id: string;
  agent_id: string;
  mode: WorkbenchExecMode;
  page_url: string;
  detail?: Record<string, unknown>;
}): Promise<{ recorded: boolean }> {
  return requestJson<{ recorded: boolean }>('/assistant/audit-log', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function archiveWorkbenchDownloadToLibrary(payload: {
  source_path: string;
  target_dir?: string;
  app_name?: string;
}): Promise<{ item: { key: string; name: string; path: string } }> {
  return requestJson<{ item: { key: string; name: string; path: string } }>('/downloads/archive-to-library', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function exportAutomationExcelApi(payload: {
  records?: Array<Record<string, unknown>>;
  raw_json_path?: string;
  run_id?: string;
  filename?: string;
  title?: string;
  group_by?: string | null;
  sum_fields?: string[];
  source_channel?: 'api' | 'ui';
  source_url?: string;
  pages_fetched?: number;
  app_id?: string;
}): Promise<{ artifact: WorkbenchExcelArtifact }> {
  return requestAutomationJson<{ artifact: WorkbenchExcelArtifact }>('/export-excel', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function applySkillLocatorPatchApi(
  slug: string,
  patch: Record<string, Record<string, unknown>>,
): Promise<{ slug: string; locators: Record<string, Record<string, unknown>>; backup_available: boolean }> {
  return requestAutomationJson(`/skills/${encodeURIComponent(slug)}/apply-patch`, {
    method: 'POST',
    body: JSON.stringify({ patch }),
  });
}

export async function rollbackSkillLocatorsApi(
  slug: string,
): Promise<{
  slug: string;
  restored: boolean;
  locators: Record<string, Record<string, unknown>>;
  steps?: Array<Record<string, unknown>>;
  manifest?: WorkbenchCompiledSkill;
}> {
  return requestAutomationJson(`/skills/${encodeURIComponent(slug)}/rollback`, {
    method: 'POST',
    body: '{}',
  });
}

export async function healAutomationStepApi(payload: {
  skill_slug: string;
  step: Record<string, unknown>;
  page_snapshot: Record<string, unknown> | null;
}): Promise<{ healed_locator: Record<string, string> | null }> {
  return requestAutomationJson('/heal-step', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export interface RefineAutomationSkillPayload {
  source_type: 'chat_trace';
  user_intent?: string;
  app_id?: string;
  app_name?: string;
  page_title?: string;
  page_url?: string;
  assistant_summary?: string;
  artifact_summary?: string;
  custom_instruction?: string;
  previous_draft?: Partial<WorkbenchSkillDraft>;
  steps: Array<Record<string, unknown>>;
  export_config?: Record<string, unknown>;
  use_llm?: boolean;
}

export interface RefineSkillStreamEvent {
  type: 'progress' | 'heartbeat';
  stage: WorkbenchSkillRefineStage;
  elapsed_s: number;
  raw_step_count?: number;
  cleaned_step_count?: number;
  issue_count?: number;
  model_used?: string;
}

export async function refineAutomationSkillApi(
  payload: RefineAutomationSkillPayload,
  options?: { signal?: AbortSignal },
): Promise<WorkbenchSkillRefineResponse> {
  return requestAutomationJson<WorkbenchSkillRefineResponse>('/skills/refine', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal: options?.signal,
  });
}

function normalizeRefineStage(raw: unknown): WorkbenchSkillRefineStage {
  const val = String(raw || '').trim();
  if (val === 'cleaning' || val === 'authoring' || val === 'validating' || val === 'repairing') {
    return val;
  }
  return 'authoring';
}

export async function streamRefineAutomationSkillApi(
  payload: RefineAutomationSkillPayload,
  options?: {
    signal?: AbortSignal;
    onEvent?: (event: RefineSkillStreamEvent) => void;
  },
): Promise<WorkbenchSkillRefineResponse> {
  const response = await fetch(buildAutomationUrl('/skills/refine-stream'), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(payload),
    signal: options?.signal,
  });

  // Seamless fallback if an older backend does not expose /skills/refine-stream.
  if (response.status === 404 || response.status === 405) {
    return refineAutomationSkillApi(payload, { signal: options?.signal });
  }

  if (!response.ok || !response.body) {
    let code = `HTTP_${response.status}`;
    let message = `提纯技能草稿失败（HTTP ${response.status}）`;
    try {
      const errBody = (await response.json()) as { error?: { code?: string; message?: string } };
      if (errBody?.error?.code) code = errBody.error.code;
      if (errBody?.error?.message) message = errBody.error.message;
    } catch {
      // Ignore non-JSON error body
    }
    throw new WorkbenchApiError(response.status, code, message);
  }

  const contentType = (response.headers.get('content-type') || '').toLowerCase();
  if (!contentType.includes('text/event-stream')) {
    return (await response.json()) as WorkbenchSkillRefineResponse;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let finalResult: WorkbenchSkillRefineResponse | null = null;
  let streamError: WorkbenchApiError | null = null;

  const processBlock = (rawBlock: string) => {
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const line of rawBlock.split(/\r?\n/)) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
    } catch {
      return;
    }
    if (eventName === 'progress' || eventName === 'heartbeat') {
      options?.onEvent?.({
        type: eventName,
        stage: normalizeRefineStage(parsed.stage),
        elapsed_s: typeof parsed.elapsed_s === 'number' ? parsed.elapsed_s : 0,
        raw_step_count: typeof parsed.raw_step_count === 'number' ? parsed.raw_step_count : undefined,
        cleaned_step_count: typeof parsed.cleaned_step_count === 'number' ? parsed.cleaned_step_count : undefined,
        issue_count: typeof parsed.issue_count === 'number' ? parsed.issue_count : undefined,
        model_used: typeof parsed.model_used === 'string' && parsed.model_used ? parsed.model_used : undefined,
      });
    } else if (eventName === 'done') {
      finalResult = parsed as unknown as WorkbenchSkillRefineResponse;
    } else if (eventName === 'error') {
      streamError = new WorkbenchApiError(
        500,
        typeof parsed.code === 'string' && parsed.code ? parsed.code : 'REFINE_STREAM_ERROR',
        typeof parsed.message === 'string' && parsed.message ? parsed.message : '提纯技能草稿失败',
      );
    }
  };

  let completed = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        completed = true;
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      let separator = /\r?\n\r?\n/.exec(buffer);
      while (separator) {
        const rawBlock = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        if (rawBlock.trim()) processBlock(rawBlock);
        separator = /\r?\n\r?\n/.exec(buffer);
      }
    }
    if (buffer.trim()) {
      processBlock(buffer);
    }
  } finally {
    if (!completed || options?.signal?.aborted) {
      void reader.cancel().catch(() => {});
    }
    reader.releaseLock();
  }

  if (streamError) throw streamError;
  if (!finalResult) {
    throw new WorkbenchApiError(502, 'REFINE_STREAM_INTERRUPTED', '技能提纯连接意外中断，请重试。');
  }
  return finalResult;
}

export async function prepareSkillCreatorHandoffApi(payload: {
  source_type?: 'chat_trace';
  app_id?: string;
  app_name?: string;
  page_title?: string;
  page_url?: string;
  user_intent?: string;
  assistant_summary?: string;
  artifact_summary?: string;
  custom_instruction?: string;
  name?: string;
  display_name_zh?: string;
  description?: string;
  description_zh?: string;
  display_name_en?: string;
  description_en?: string;
  agent_description?: string;
  skill_md_body?: string;
  trigger_policy?: 'auto' | 'manual_only';
  params_schema?: WorkbenchSkillParamSchema[];
  steps: Array<Record<string, unknown>>;
  export_config?: Record<string, unknown>;
}): Promise<WorkbenchSkillCreatorHandoffResponse> {
  return requestAutomationJson<WorkbenchSkillCreatorHandoffResponse>('/skills/prepare-creator-handoff', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function compileAutomationSkillApi(payload: {
  name: string;
  description?: string;
  slug?: string;
  slug_base?: string;
  overwrite_slug?: string;
  display_name_zh?: string;
  display_name_en?: string;
  description_zh?: string;
  description_en?: string;
  agent_description?: string;
  skill_md_body?: string;
  trigger_policy?: 'auto' | 'manual_only';
  scope_policy?: 'workbench_auto_main_explicit' | 'global_auto';
  source_type?: 'chat_trace';
  params_schema?: WorkbenchSkillParamSchema[];
  app_id?: string;
  app_name?: string;
  page_url?: string;
  steps: Array<Record<string, unknown>>;
  export_config?: Record<string, unknown>;
}): Promise<{ skill: { slug: string; manifest: WorkbenchCompiledSkill } }> {
  return requestAutomationJson<{ skill: { slug: string; manifest: WorkbenchCompiledSkill } }>('/skills/compile', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function draftWorkbenchExpertApi(payload: {
  intent: string;
  app_name?: string;
  app_url?: string;
  skills?: string[];
  use_llm?: boolean;
}): Promise<{ draft: WorkbenchExpertDraft }> {
  return requestAutomationJson<{ draft: WorkbenchExpertDraft }>('/experts/draft', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function createWorkbenchExpertApi(payload: {
  name: string;
  description?: string;
  system_prompt: string;
  skills: string[];
  bound_app_ids: string[];
  allowed_origins: string[];
  default_exec_mode: WorkbenchExecMode;
  template_library_path?: string;
}): Promise<{ expert: { agent_id: string; pkg_id: string; name: string } }> {
  return requestAutomationJson<{ expert: { agent_id: string; pkg_id: string; name: string } }>('/experts', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}


export async function archiveAutomationArtifactToLibraryApi(payload: {
  file_path: string;
  target_dir?: string;
  app_name?: string;
}): Promise<{ item: { key: string; name: string; path: string } }> {
  return requestAutomationJson<{ item: { key: string; name: string; path: string } }>('/archive-artifact', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function buildAutomationArtifactDownloadUrl(filePath: string): string {
  const qs = new URLSearchParams({ file_path: filePath });
  return buildAutomationUrl(`/download-artifact?${qs.toString()}`);
}

export function appendInlinePreviewParam(rawUrl: string): string {
  const clean = (rawUrl || '').trim();
  if (!clean) return '';
  const hashIdx = clean.indexOf('#');
  const hash = hashIdx >= 0 ? clean.slice(hashIdx) : '';
  const withoutHash = hashIdx >= 0 ? clean.slice(0, hashIdx) : clean;
  const queryIdx = withoutHash.indexOf('?');
  const pathPart = queryIdx >= 0 ? withoutHash.slice(0, queryIdx) : withoutHash;
  const params = new URLSearchParams(queryIdx >= 0 ? withoutHash.slice(queryIdx + 1) : '');
  params.set('inline', '1');
  return `${pathPart}?${params.toString()}${hash}`;
}

export interface WorkbenchRuntimeSseFrame {
  event: string;
  data: Record<string, unknown>;
}

export interface WorkbenchExecutionContext {
  wb_session_id: string;
  app_id: string;
  context_tab_id: string;
  agent_id: string;
  mode: WorkbenchExecMode;
  binding_source?: 'official' | 'shared' | 'personal';
  binding_id?: string;
  app_instance_id?: string;
  environment?: string;
  scene_key?: string;
  assistant_ref?: {
    package_key: string;
    revision_no: number;
    content_digest: string;
  };
}

export interface WorkbenchRunSnapshot {
  run_id: string;
  state_version: number;
  status: 'pending' | 'running' | 'paused' | 'completed' | 'failed' | 'aborted' | 'waiting_human' | 'waiting_auth';
  step_index: number;
  reason_key: string | null;
  observed_rows: number | null;
  verification: 'unknown' | 'verified';
  intent_digest?: string | null;
  goal_count?: number;
  actions: Array<'stop' | 'resume'>;
}

type BoundContext = WorkbenchExecutionContext & { session_instance_id: string };

export type VerifiedInput = BoundContext & {
  run_id: string;
  original: string;
  intent: import('./verification').TaskPlan['intent'];
  contract: import('./verification').TaskContract;
  entryKey?: string;
};
export type DraftTrial = { draft_id: string; flow_ref: FlowRef; activation_id?: string;
  entry_id?: string; entry_key?: string; values: Record<string, string | number | boolean> };
export type Teaching = {
  version: 3;
  steps: import('../../types/electron').TeachingStep[];
  gaps: import('../../types/electron').TeachingGap[];
  page_path?: string;
  controls?: Record<string, import('../../types/electron').RecordedControlHint>;
};

export type TeachingNote = {
  draft_id: string;
  status: 'needs_review';
  runnable: false;
  summary: { version: 3; name: string; teaching: Teaching };
};

export type AutomationTargetSpec = {
  label: string;
  cardinality: 'one' | 'many';
  frame_chain?: unknown[];
  within_ref?: string;
  strategies: import('../../types/electron').TargetLocatorStrategy[];
  in_table?: boolean;
  column_header?: string;
};

export type AutomationReviewItem = {
  step_id: string;
  target_ref: string;
  code: string;
  message: string;
};

export type AutomationColumnSpec = {
  by: 'header_match' | 'col_index';
  header?: string;
  index?: number;
  is_key?: boolean;
};

export type AutomationDatasetBinding = {
  dataset_id: string;
  draft_id: string;
  columns_digest: string;
  column_indices: Record<string, number>;
  key_column_index: number;
};

export type AutomationCatalog = {
  dataset_columns?: Record<string, { header: string }>;
  entry_page?: { path_prefix?: string };
  targets: Record<string, AutomationTargetSpec>;
  columns?: Record<string, AutomationColumnSpec>;
  step_labels: Record<string, string>;
  input_meta: Record<string, { label?: string; required?: boolean }>;
  review_items: AutomationReviewItem[];
  recording_blocked?: boolean;
  admission_category?: 'strict_readonly' | 'manual_checkpoint' | 'controlled_export' | 'write_or_interactive' | 'guarded_paging';
  requires_batch?: boolean;
  parameterized_page?: boolean;
  experience?: {
    source: string;
    origin: string;
    path: string;
    fields: Record<string, { tag: string; parent: string }>;
    match_field: string | null;
  } | null;
  check_role?: 'orders' | 'finance' | null;
  read_paging?: 'read_next' | 'read_append';
  effective_inputs?: Array<{ ref: string; label?: string; required?: boolean; referenced?: boolean; status?: string }>;
  source_teaching_id?: string;
  compile_mode?: 'direct' | 'ai';
};

export type AutomationLedgerRow = {
  seq: number;
  page_index?: number;
  row_key_hash?: string;
  display_label?: string;
  outcome?: string;
  filter_result?: string;
  post_assert?: string;
  error_code?: string | null;
  duration_ms?: number;
};

export type AutomationPreflightResult = {
  draft_id: string;
  name: string;
  revision: number;
  definition_digest: string;
  risk_tier: 'readonly' | 'prefill' | 'write_batch';
  max_pages: number;
  max_rows: number;
  expected_origin?: string | null;
  confirmation_token: string;
  expires_in_seconds: number;
  execution_mode?: 'sample_trial' | 'execute';
  approved_keys?: string[];
  total?: number;
  prior_confirmed?: number;
  trial_evidence?: {
    dry_run_count: number;
    sample_trial_count: number;
    last_dry_run?: { run_id: string; recorded_at: string; matched: number } | null;
    last_sample_trial?: { run_id: string; recorded_at: string; succeeded: number } | null;
  } | null;
};

export type AutomationTraversalEntry = {
  scope: 'current_page' | 'sample' | 'all_pages' | string;
  state: 'pending' | 'exhausted' | 'blocked' | 'limited' | string;
  confirmed_pages: number;
  last_page: number | null;
  expected_rows: number | null;
  distinct_keys: number | null;
  reason: string | null;
};

export type AutomationOutcomeSummary = {
  prior_confirmed: number;
  succeeded: number;
  failed: number;
  skipped_condition: number;
  uncertain: number;
  unknown_outcome: number;
  not_started: number | null;
};

export type AutomationHealCandidate = {
  index: number;
  candidate_id?: string;
  tag: string;
  role: string;
  label?: string;
  maskedText: string;
  stableClasses: string[];
  score: number;
};

export type AutomationActiveHeal = {
  step_id?: string;
  target_ref: string;
  target_label: string;
  ticket?: string;
  failure_batch_id?: string;
  expires_at?: string;
  candidates: AutomationHealCandidate[];
};

export type AutomationDatasetColumn = {
  source_index: number;
  col_letter: string;
  raw_header: string;
  normalized_header: string;
  storage_key: string;
  duplicate_header: boolean;
  truncated_header?: boolean;
  empty_header?: boolean;
};

export type AutomationDatasetMeta = {
  dataset_id: string;
  filename: string;
  headers: string[];
  columns?: AutomationDatasetColumn[];
  columns_digest?: string;
  rows_sha256?: string;
  row_count: number;
  truncated: boolean;
  preview_rows?: Record<string, string>[];
};

/** Translate known safety stops. Preserve existing diagnostic codes for other operations. */
export function automationStopReason(reason: string): string {
  const key = `workbenchSkills.fieldStops.${reason}`;
  return /^[A-Z_]+$/.test(reason) && i18n.exists(key) ? i18n.t(key) : reason;
}

export type AutomationReadReceipt = {
  rows: number;
  matched: number;
  check?: { role: 'orders' | 'finance'; month: string; order_run: string | null;
    orders?: { app: string; entity: string; as_of: string; count: number };
  };
} & (
  | { scope: 'current_page' }
  | { scope: 'read_next' | 'read_append'; pages: number; expected_pages: number; expected_rows: number;
      max_pages: number; max_rows: number; verified: boolean }
);

export type AutomationRunResult = {
  learnable?: boolean;
  learning_fields?: Record<string, string>;
  read_page?: AutomationReadReceipt;
  exports?: Record<string, { row_count: number; coverage_status: string; coverage_reason: string }>;
  run_id: string;
  status: string;
  outcome_summary?: AutomationOutcomeSummary | null;
  traversal?: Record<string, AutomationTraversalEntry> | null;
  execution_mode: 'dry_run' | 'sample_trial' | 'execute';
  single_step_id?: string | null;
  stop_reason: string | null;
  human_instruction?: string | null;
  checkpoint_id?: string | null;
  sample_limit?: number | null;
  interrupted_purchase?: boolean;
  active_heal?: AutomationActiveHeal | null;
  has_active_heal?: boolean;
  heal_expired?: boolean;
  failure_batch_id?: string | null;
  revision?: number;
  draft_id?: string;
  definition_digest?: string;
  replayed?: boolean;
  llm_calls: number;
  counters: {
    pages_scanned: number;
    rows_seen: number;
    matched: number;
    succeeded: number;
    prior_confirmed?: number;
    not_started?: number;
    skipped_condition: number;
    skipped_already_done: number;
    failed: number;
    uncertain: number;
    unknown_outcome: number;
    extracted?: number;
    downloaded?: number;
  };
  ledger_preview: AutomationLedgerRow[];
  ledger_total: number;
};

export function saveTeaching(data: Teaching & {
  name: string; app_id: string; mode: WorkbenchExecMode; agent_id: string;
  scope: string; base_id?: string; read_only: boolean;
}) {
  return requestJson<TaskDraft | TeachingNote>('/runtime/task-drafts/teaching', {
    method: 'POST', body: JSON.stringify(data),
  });
}

export function deleteTeachingNote(scope: CatalogScope, draftId: string) {
  const query = new URLSearchParams(scope);
  return requestJson<{ deleted: boolean; draft_id: string }>(
    `/runtime/task-drafts/teaching/${encodeURIComponent(draftId)}?${query}`,
    { method: 'DELETE' },
  );
}

export function compileTeachingNote(
  scope: CatalogScope,
  draftId: string,
  options?: { compile_mode?: 'direct' | 'ai'; name?: string },
) {
  return requestJson<TaskDraft>(
    `/runtime/task-drafts/teaching/${encodeURIComponent(draftId)}/compile`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...scope,
        compile_mode: options?.compile_mode ?? 'direct',
        ...(options?.name ? { name: options.name } : {}),
      }),
    },
  );
}

export function deleteAutomationDraft(scope: CatalogScope, draftId: string) {
  const query = new URLSearchParams(scope);
  return requestJson<{ deleted: boolean; draft_id: string }>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}?${query}`,
    { method: 'DELETE' },
  );
}

export type AutomationPreview = {
  current_step_ids?: string[];
  restored_step_ids?: string[];
  removed_inputs?: Array<{ ref: string; label: string }>;
  still_required_inputs?: Array<{ ref: string; label: string }>;
  warnings?: Array<{ code: string }>;
  blocking_reasons?: Array<{ code: string }>;
  step_labels?: Record<string, string>;
};

export function manageExperience(
  scope: CatalogScope,
  action: 'create' | 'publish' | 'revoke',
  key: string,
  version: string,
  regression?: string,
  matchField?: string,
) {
  return requestJson<TaskDraft>(
    `/runtime/task-drafts/automation/experience/${action}/${encodeURIComponent(key)}`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...scope, expected_edit_version: version,
        ...(regression ? { reviewed: true, regression_run_id: regression } : {}),
        ...(matchField ? { match_field: matchField } : {}),
      }),
    },
  );
}

export function reviseAutomationDraft<T extends boolean = false>(
  scope: CatalogScope,
  draftId: string,
  expectedEditVersion: string,
  action:
    | 'update_target'
    | 'upgrade_batch'
    | 'upgrade_dataset_batch'
    | 'insert_if'
    | 'insert_human_pause'
    | 'insert_extract_fields'
    | 'insert_download'
    | 'convert_pause_to_click'
    | 'insert_picked_click'
    | 'insert_picked_field'
    | 'delete_step'
    | 'update_step'
    | 'set_ai_callable'
    | 'restore_revision',
  payload: Record<string, unknown>,
  options?: { preview_only?: T },
) {
  return requestJson<T extends true ? AutomationPreview : TaskDraft>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}/revise`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...scope,
        expected_edit_version: expectedEditVersion,
        action,
        payload,
        ...(options?.preview_only ? { preview_only: true } : {}),
      }),
    },
  );
}

export function preflightAutomationDraft(
  scope: CatalogScope,
  draftId: string,
  options: {
    tab_id: string;
    expected_origin?: string;
    inputs?: Record<string, unknown>;
    execution_mode?: 'sample_trial' | 'execute';
    sample_limit?: number;
    dataset_id?: string;
    dataset_binding?: AutomationDatasetBinding;
    resume_run_id?: string;
    checkpoint_id?: string;
  },
) {
  return requestJson<AutomationPreflightResult | { admission_category: 'strict_readonly' | 'manual_checkpoint' | 'controlled_export' }>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}/preflight`,
    {
      method: 'POST',
      body: JSON.stringify({ ...scope, ...options }),
    },
  );
}

export function runAutomationDraft(
  scope: CatalogScope,
  draftId: string,
  options: {
    tab_id: string;
    expected_origin?: string;
    execution_mode: 'dry_run' | 'sample_trial' | 'execute';
    sample_limit?: number;
    confirm_write_batch?: boolean;
    confirmation_token?: string;
    request_id?: string;
    checkpoint_id?: string;
    dataset_id?: string;
    dataset_binding?: AutomationDatasetBinding;
    single_step_id?: string;
    preview_run_id?: string;
    confirm_page_turns?: boolean;
    order_run_id?: string;
    inputs?: Record<string, unknown>;
    resume_run_id?: string;
  },
  signal?: AbortSignal,
) {
  return requestJson<AutomationRunResult>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}/run`,
    {
      method: 'POST',
      body: JSON.stringify({ ...scope, ...options }),
      signal,
    },
  );
}

export type AutomationLedgerItem = {
  seq: number;
  step_id?: string | null;
  failed_step_id?: string | null;
  step_path?: string[] | null;
  stage?: string | null;
  error_category?: string | null;
  error_code?: string | null;
  dispatch?: string | null;
  recovery?: string | null;
  page_index?: number | null;
  row_key_hash?: string | null;
  display_label?: string | null;
  phase?: string | null;
  outcome?: string | null;
  post_assert?: string | null;
  source_row_number?: number | null;
  can_resolve?: boolean;
};

export type AutomationLedgerQueryResult = {
  run_id: string;
  view: 'all' | 'issues' | 'pending';
  error_category: string | null;
  counting_unit: 'row' | 'event';
  snapshot_seq: number;
  ledger_leads_state: boolean;
  revision?: number | null;
  draft_id?: string | null;
  definition_digest?: string | null;
  total: number;
  counts: {
    all: number;
    issues: number;
    pending: number;
    by_category: Record<string, number>;
  };
  items: AutomationLedgerItem[];
  next_cursor: string | null;
};

export type AutomationHistoryEntry = {
  draft_id: string;
  revision: number;
  definition_digest: string;
  name?: string | null;
  is_current: boolean;
  action?: string | null;
  parent_draft_id?: string | null;
  restored_from_draft_id?: string | null;
  step_count: number;
  step_ids: string[];
  step_labels: Record<string, string>;
  dataset_ids: string[];
  risk_tier?: string | null;
  inputs: string[];
};

export type AutomationHistoryResult = {
  batch_runs?: Array<Pick<AutomationRunResult, 'run_id' | 'execution_mode' | 'status'> & { updated_at: string }>;
  read_runs?: Array<AutomationReadReceipt & { run_id: string; completed_at: string }>;
  current_draft_id: string;
  total_verified: number;
  chain_complete: boolean;
  items: AutomationHistoryEntry[];
  next_cursor: string | null;
};

export function resolveAutomationUnknownRow(
  scope: CatalogScope,
  runId: string,
  rowKeyHash: string,
  expectedSeq: number,
  resolution: 'mark_succeeded' | 'retry_once',
  evidenceRef: string,
) {
  return requestJson<{
    run_id: string;
    row_key_hash: string;
    resolution: string;
    outcome: string;
    retry_grant_id?: string | null;
    outcome_summary?: AutomationOutcomeSummary | null;
    counters: AutomationRunResult['counters'];
  }>(
    `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/resolve-row`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...scope,
        row_key_hash: rowKeyHash,
        expected_seq: expectedSeq,
        resolution,
        evidence_ref: evidenceRef,
      }),
    },
  );
}

export function getAutomationRunLedger(
  scope: CatalogScope,
  runId: string,
  params?: {
    view?: 'all' | 'issues' | 'pending';
    error_category?: string;
    cursor?: string;
    limit?: number;
  },
) {
  const query = new URLSearchParams(scope);
  if (params?.view) query.set('view', params.view);
  if (params?.error_category) query.set('error_category', params.error_category);
  if (params?.cursor) query.set('cursor', params.cursor);
  if (params?.limit !== undefined) query.set('limit', String(params.limit));
  return requestJson<AutomationLedgerQueryResult>(
    `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/ledger?${query}`,
  );
}

export function getAutomationDraftHistory(
  scope: CatalogScope,
  draftId: string,
  params?: { cursor?: string; limit?: number },
) {
  const query = new URLSearchParams(scope);
  if (params?.cursor) query.set('cursor', params.cursor);
  if (params?.limit !== undefined) query.set('limit', String(params.limit));
  return requestJson<AutomationHistoryResult>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}/history?${query}`,
  );
}

export function getAutomationHistoricalRevision(
  scope: CatalogScope,
  draftId: string,
  targetDraftId: string,
) {
  const query = new URLSearchParams(scope);
  return requestJson<AutomationHistoryEntry & { read_only: true; runnable: false; definition: unknown; catalog: unknown }>(
    `/runtime/task-drafts/automation/${encodeURIComponent(draftId)}/revisions/${encodeURIComponent(targetDraftId)}?${query}`,
  );
}

export function automationLedgerExportUrl(scope: CatalogScope, runId: string) {
  const query = new URLSearchParams(scope);
  return buildWorkbenchUrl(`/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/ledger/export?${query}`);
}

export function automationExtractedExportUrl(scope: CatalogScope, runId: string) {
  const query = new URLSearchParams(scope);
  return buildWorkbenchUrl(`/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/extracted/export?${query}`);
}

export function uploadAutomationDataset(
  scope: CatalogScope,
  payload: { filename: string; content_base64: string; max_rows?: number },
) {
  return requestJson<AutomationDatasetMeta>('/runtime/task-drafts/automation/datasets/upload', {
    method: 'POST',
    body: JSON.stringify({ ...scope, ...payload }),
  });
}

export type OrderSummary = {
  order_run: string;
  finance_run: string;
  order_app: string;
  finance_app: string;
  order_count: number;
  finance_count: number;
  month: string;
  entity: string;
  as_of: string;
  matched: number;
  different: number;
  left_only: number;
  right_only: number;
  order_total: string;
  posted_total: string;
  net: string;
  currency: string;
  result_digest: string;
};

export function checkOrders(scope: CatalogScope, runId: string, signal: AbortSignal) {
  return requestJson<OrderSummary>(
    `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/order-check?${new URLSearchParams(scope)}`,
    { signal },
  );
}

export async function downloadOrderCheck(scope: CatalogScope, runId: string, resultDigest: string, signal: AbortSignal) {
  const query = new URLSearchParams({ ...scope, result_digest: resultDigest });
  const path = `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/order-check?${query}`;
  const reply = await fetch(buildWorkbenchUrl(path), { signal, credentials: 'same-origin', cache: 'no-store' });
  if (!reply.ok) {
    const body = await reply.json().catch(() => undefined);
    throw new WorkbenchApiError(reply.status, body?.error?.code ?? 'ORDER_CHECK_SOURCE_CHANGED', '');
  }
  if (!reply.headers.get('content-type')?.includes('spreadsheetml.sheet')) {
    throw new Error('ORDER_CHECK_SOURCE_CHANGED');
  }
  return reply.blob();
}

export function getAutomationRunDetail(scope: CatalogScope, runId: string) {
  const query = new URLSearchParams(scope);
  return requestJson<AutomationRunResult>(
    `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}?${query}`,
  );
}

export function confirmAutomationHeal(
  scope: CatalogScope,
  runId: string,
  payload: {
    action: 'confirm_heal' | 'reject_heal' | 'reobserve';
    ticket?: string;
    candidate_id?: string;
    failure_batch_id?: string;
    candidate_index?: number;
    save_patch_as_draft?: boolean;
    draft_id?: string;
    expected_edit_version?: string;
  },
) {
  return requestJson<{
    run_id: string;
    action: string;
    target_ref: string;
    status: string;
    stop_reason?: string | null;
    heal_count?: number;
    failure_batch_id?: string | null;
    active_heal?: AutomationActiveHeal | null;
    draft_save?: 'not_requested' | 'saved' | 'conflict' | 'failed';
    draft_save_reason?: string | null;
    saved_draft?: TaskDraft | null;
  }>(
    `/runtime/task-drafts/automation/runs/${encodeURIComponent(runId)}/heal`,
    {
      method: 'POST',
      body: JSON.stringify({ ...scope, ...payload }),
    },
  );
}

type Activation = {
  status: 'testing' | 'ready' | 'active' | 'invalid' | 'unavailable';
  passed: number;
  version?: string;
  activation_id?: string | null;
  variable?: boolean;
};

export type SkillMethod = { slug: string; revision: string; action: 'assistant'; runnable: false };
export type TaskEntry = {
  key: string; name: string; entry_id: string; activation_id: string; draft_id: string; flow_ref: FlowRef;
  prompt: string; fields: TaskDraft['summary']['parameters']; favorite: boolean;
};
export type TaskCatalog = {
  repair: { host: string; revision: string } | null;
  access: { design: boolean; favorite: boolean };
  entries: TaskEntry[];
  unavailable: string[];
  scope: string; drafts: (TaskDraft | TeachingNote)[]; methods: SkillMethod[];
};
export type CatalogScope = { app_id: string; agent_id: string; mode: WorkbenchExecMode };

export function switchTaskRevision(data: CatalogScope & {
  draft_id: string; flow_ref: FlowRef; version: string; edit_version: string; enable: boolean; request_id: string;
}) {
  return requestJson<Activation>('/runtime/task-drafts/activation', { method: 'POST', body: JSON.stringify(data) });
}

export type FlowRef = { namespace: string; task_id: string; revision: number; definition_digest: string };

export type RelativePeriod = 'previous_month' | 'previous_day';

export type TaskDraft = {
  flow_ref: FlowRef;
  purpose?: 'verified' | 'automation';
  definition: { schema_version: 2; purpose: 'verified' | 'automation'; steps: unknown[]; policy?: Record<string, unknown> };
  catalog?: AutomationCatalog;
  edit_version: string;
  pending: TaskDraft['definition'] | null;
  pending_summary: TaskDraft['summary'] | null;
  editable: boolean;
  activation?: Activation;
  draft_id: string;
  status: 'draft';
  runnable: false;
  prompt: string;
  summary: {
    destination: 'local';
    teaching?: Teaching;
    detail_schema?: string;
    name: string;
    risk_tier?: 'readonly' | 'prefill' | 'write_batch';
    ai_callable?: boolean;
    ai_description?: string;
    parameters: { target: string; type: 'integer' | 'string' | 'boolean' | 'date'; mode: 'ask' | 'fixed' | 'relative_date';
      label?: string; period?: RelativePeriod; choices?: (string | number | boolean)[]; value?: string | number | boolean }[];
    time_zone?: string;
    timeout_ms?: number;
    goals: { kind: string; metric?: Record<string, string | number>; comparisons?: Record<string, string>[] }[];
    context: string[];
    exclusions: string[];
    sources: { kind: string; app_id: string; server?: string; tool?: string; grain: string; key_path: string }[];
  };
};

export type TaskSettings = {
  timeout_ms?: number | null; groups?: Record<string, string | null>; append?: 'count' | 'docx' | 'xlsx';
  remove?: string; fixed?: Record<string, string | boolean | number | null>;
};

export function reviseTask(scope: CatalogScope, row: TaskDraft, action: 'configure' | 'freeze' | 'discard', settings?: TaskSettings) {
  return requestJson<TaskDraft>('/runtime/task-drafts/revisions', {
    method: 'POST', body: JSON.stringify({ ...scope, draft_id: row.draft_id, version: row.edit_version, action, settings }),
  });
}

export function requestRepair({ app_id, agent_id, mode, scope, provider_revision }: CatalogScope & {
  scope: string; provider_revision: string;
},
  candidates: import('../../types/electron').WorkbenchPagerCandidate[]) {
  return requestJson<{ advisory: true; index: number }>('/runtime/task-drafts/repair', {
    method: 'POST', body: JSON.stringify({ app_id, agent_id, mode, scope, provider_revision, approved: true,
      candidates: candidates.map(({ relation, symbol }) => ({ relation, symbol })) }),
  });
}

export function favoriteTask(scope: CatalogScope, namespace: string, key: string, enabled: boolean) {
  return requestJson<{ key: string; enabled: boolean }>('/runtime/task-drafts/favorites', {
    method: 'POST', body: JSON.stringify({ ...scope, scope: namespace, key, enabled }),
  });
}

export function saveTaskDraft(data: VerifiedInput & {
  name: string; fixed: string[]; relative_dates?: Record<string, RelativePeriod>; time_zone?: string;
}) {
  return requestJson<TaskDraft>('/runtime/task-drafts', {
    method: 'POST', body: JSON.stringify({ ...data, request_id: data.wb_session_id }),
  });
}

export function fetchTaskDrafts(
  app_id: string,
  agent_id: string,
  mode: WorkbenchExecMode,
  options?: { refresh?: boolean },
) {
  const params: Record<string, string> = { app_id, agent_id, mode };
  if (options?.refresh) {
    params.refresh = 'true';
  }
  const query = new URLSearchParams(params);
  return requestJson<TaskCatalog>(`/runtime/task-drafts?${query}`, { method: 'GET' });
}

export function fetchObservedRecipes(app_id: string) {
  const query = new URLSearchParams({ app_id });
  return requestJson<{ recipes: WorkbenchObservedRecipe[] }>(`/runtime/observed-recipes?${query}`, {
    method: 'GET',
    cache: 'no-store',
  });
}

export function saveObservedRecipe(
  candidate: WorkbenchObservedRecipeCandidate,
  name: string,
) {
  const { suggested_name: _ignored, metric_labels: _labels, ...rest } = candidate;
  return requestJson<WorkbenchObservedRecipe>('/runtime/observed-recipes', {
    method: 'POST',
    body: JSON.stringify({ ...rest, name: name.trim() }),
  });
}

export function deleteObservedRecipe(recipe_id: string, app_id: string) {
  const query = new URLSearchParams({ app_id });
  return requestJson<{ ok: boolean; recipe_id: string }>(
    `/runtime/observed-recipes/${encodeURIComponent(recipe_id)}?${query}`,
    { method: 'DELETE' },
  );
}

export function toggleObservedRecipeCallable(
  recipe_id: string,
  app_id: string,
  ai_callable: boolean,
  ai_description?: string,
) {
  return requestJson<WorkbenchObservedRecipe>(
    `/runtime/observed-recipes/${encodeURIComponent(recipe_id)}/callable`,
    {
      method: 'PATCH',
      body: JSON.stringify({
        app_id,
        ai_callable,
        ...(ai_description !== undefined ? { ai_description } : {}),
      }),
    },
  );
}

export type ProposalStudioTarget = Pick<FlowRef, 'task_id' | 'revision' | 'definition_digest'> & {
  app_id: string;
  tab_id: string;
  agent_id: string;
  draft_id: string;
};

// Legacy hosts return a dry-run receipt without capabilities. The card validates it before display.
export interface CallableFlowProposalPreview {
  proposal_id: string;
  mode: 'single' | 'batch_from_dataset';
  execution_mode: 'dry_run';
  ok: false;
  processed_rows: number;
  succeeded_rows: number;
  total_rows: number;
  mapping_failed_rows: number;
  mapping_failed_indices: number[];
  available_actions?: string[];
  execution_blocker?: string;
  mapping_checked_rows?: number;
  proposed_trial_rows?: number;
  dispatched_rows?: number;
  mapping_valid?: boolean;
  mapping_indices_truncated?: boolean;
  missing_required_refs?: string[];
  studio_target?: ProposalStudioTarget;
}

export function previewCallableFlowProposal(payload: {
  wb_session_id: string;
  proposal_id: string;
  agent_id: string;
  mode: 'guided_auto';
  sample_limit: number;
  tab_id: string;
  expected_origin?: string;
}, signal: AbortSignal) {
  return requestJson<CallableFlowProposalPreview>('/runtime/callable-flows/execute-proposal', {
    method: 'POST',
    signal,
    timeoutMs: 30_000,
    body: JSON.stringify({ ...payload, execution_mode: 'dry_run' }),
  });
}

export function bindWorkbenchExecution(context: WorkbenchExecutionContext, signal?: AbortSignal) {
  return requestJson<{
    session_instance_id: string;
    binding_ref?: {
      source: 'official' | 'shared' | 'personal';
      id: string;
      revision: string;
      app_instance_id?: string;
      scene_key?: string;
      assistant_ref?: { package_key: string; revision_no: number; content_digest: string };
    };
  }>('/runtime/sessions', {
    method: 'POST', body: JSON.stringify({ ...context, request_id: context.wb_session_id }), signal,
  });
}

// ── P6.3 / P6.4 Bounded Extensions & Read-Only Delegation APIs ───────────────

export interface ExtensionPreviewRecord {
  preview_id: string;
  preview_digest: string;
  ext_session_id: string;
  extension_id: string;
  slot: string;
  source_run_ref: {
    source_session_id: string;
    source_run_id: string;
    source_run_digest: string;
    source_state_version: number;
  };
  receiver: {
    kind: 'local_formatter' | 'local_skill' | 'local_subagent';
    id: string;
    revision_digest: string;
    purpose: 'format' | 'review';
    model_egress_zone: string;
    allowed_tools: string[];
  };
  input_contract: string;
  projected_fields: Record<string, unknown>;
  projected_field_names: string[];
  byte_size: number;
  max_bytes: number;
  destination_egress: string[];
  confirmation_mode: 'inline_quick_apply' | 'explicit_consent_card';
  expires_at: string;
}

export interface ExtensionRunRecord {
  ext_run_id: string;
  source: 'extension';
  extension_id: string;
  slot: string;
  input_contract: string;
  status: 'running' | 'completed' | 'blocked' | 'failed' | 'cancelled';
  result_kind: 'deterministic_format' | 'advisory_supplement';
  output: {
    result_kind: 'deterministic_format' | 'advisory_supplement';
    can_upgrade_main_verification: false;
    summary?: string;
    highlights?: string[];
    caveats?: string[];
    formatted_markdown?: string;
    model_egress_zone?: string;
  } | null;
  error: {
    code: string;
    message: string;
    detail_key?: string | null;
  } | null;
  main_report_preserved: boolean;
  main_verification_mutated: boolean;
  parent_completion_allowed: boolean;
  parent_block_reason_key: string | null;
  created_at: string;
  completed_at: string | null;
}

export function createExtensionPreviewApi(payload: {
  source_session_id: string;
  source_run_id: string;
  extension_id: string;
  slot: string;
  input_contract: string;
  receiver_kind: 'local_formatter' | 'local_skill' | 'local_subagent';
  receiver_id: string;
  receiver_revision_digest: string;
  purpose?: 'format' | 'review';
  model_egress_zone?: string;
}): Promise<{ preview: ExtensionPreviewRecord }> {
  return requestJson('/runtime/extensions/preview', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function confirmExtensionRunApi(payload: {
  request_id: string;
  preview_id: string;
  preview_digest: string;
  expected_source_state_version: number;
  required_by_parent_request?: boolean;
}): Promise<{ run: ExtensionRunRecord }> {
  return requestJson('/runtime/extensions/runs', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function fetchExtensionDelegateConfigApi(): Promise<{
  delegate_config: {
    enabled: boolean;
    allow_intranet_when_no_external: boolean;
    default_budget: { max_steps: number; max_output_bytes: number; timeout_ms: number; max_depth: number };
  };
}> {
  return requestJson('/runtime/extensions/delegate-config', { method: 'GET' });
}

function executionQuery(context: BoundContext) {
  return new URLSearchParams({
    wb_session_id: context.wb_session_id, session_instance_id: context.session_instance_id,
  });
}

export function getWorkbenchRun(context: BoundContext, runId: string, signal?: AbortSignal) {
  return requestJson<WorkbenchRunSnapshot>(
    `/runtime/runs/${encodeURIComponent(runId)}?${executionQuery(context)}`, { signal },
  );
}

export function verifiedHistoryArtifactUrl(sessionId: string, turnId: string, artifactRef?: string) {
  if (!artifactRef) return '';
  const query = new URLSearchParams({ wb_session_id: sessionId, turn_id: turnId, artifact_ref: artifactRef });
  return buildWorkbenchUrl(`/runtime/history-artifact?${query}`);
}

export function updateWorkbenchRun(context: BoundContext, run: WorkbenchRunSnapshot, action: 'cancel' | 'resume') {
  return requestJson<WorkbenchRunSnapshot>(`/runtime/runs/${encodeURIComponent(run.run_id)}/${action}`, {
    method: 'POST', body: JSON.stringify({ ...context, expected_state_version: run.state_version }),
  });
}

/**
 * M3 SSE client: streams an isolated AgentRuntime workbench turn via app_web.py -> agent_server.
 * Throws WorkbenchApiError with status 502/503 or code WORKBENCH_RUNTIME_UNAVAILABLE when offline.
 */
export async function streamWorkbenchRuntimeTurnApi(
  payload: {
    wb_session_id: string;
    session_instance_id: string;
    turn_request_id: string;
    continue_from_session_id?: string;
    draft_trial?: DraftTrial;
    plan_token?: string;
    intent_digest?: string;
    task_contract?: import('./verification').TaskContract;
    context_tab_id?: string;
    app_id: string;
    app_name: string;
    agent_id: string;
    mode: WorkbenchExecMode;
    user_prompt: string;
    resume_on_current_page?: boolean;
    resume_ticket_id?: string;
    resume_dataset_id?: string;
    nav_choice?: { token: string; option_id: string };
    tab_choice?: { token: string; option_id: string };
    clarification_reply?: { question_id: string; option_id?: string };
    observed_recipe_id?: string;
    explicit_skill_slug?: string;
    method_revision?: string;
    page_snapshot?: ElectronWorkbenchPageSnapshot | null;
    captured_apis?: ElectronWorkbenchCapturedApiSummary[];
    referenced_tabs?: Array<{ app_id: string; tab_id?: string; title: string; snapshot?: ElectronWorkbenchPageSnapshot; apis?: ElectronWorkbenchCapturedApiSummary[] }>;
    mentioned_apps?: Array<{ app_id: string; title: string }>;
    open_tabs?: Array<{ tab_id: string; app_id: string; title: string; url?: string }>;
    open_sandbox_tabs?: Array<{ tab_id: string; title: string; url?: string }>;
    open_sandbox_tabs_complete?: boolean;
    active_tab_id?: string;
    attachments?: WorkbenchParsedAttachment[];
  },
  onFrame: (frame: WorkbenchRuntimeSseFrame) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(buildWorkbenchUrl('/runtime/turn'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok || !response.body) {
    let code = `HTTP_${response.status}`;
    let message = `应用中心高级运行时请求失败（HTTP ${response.status}）`;
    try {
      const errBody = (await response.json()) as { error?: { code?: string; message?: string }; detail?: string };
      if (errBody?.error?.code) code = errBody.error.code;
      if (errBody?.error?.message) message = errBody.error.message;
      if (errBody?.detail === 'WORKBENCH_LOCAL_ONLY') code = errBody.detail;
    } catch {
      // Ignore non-JSON error body
    }
    throw new WorkbenchApiError(response.status, code, message);
  }
  const contentType = (response.headers.get('content-type') || '').toLowerCase();
  if (!contentType.includes('text/event-stream')) {
    throw new WorkbenchApiError(
      503,
      'WORKBENCH_RUNTIME_UNAVAILABLE',
      '应用中心执行服务返回了无效的事件流，请检查服务后重试',
    );
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let separator = /\r?\n\r?\n/.exec(buffer);
    while (separator) {
      const rawBlock = buffer.slice(0, separator.index);
      buffer = buffer.slice(separator.index + separator[0].length);
      let eventName = 'message';
      const dataLines: string[] = [];
      for (const line of rawBlock.split(/\r?\n/)) {
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (dataLines.length > 0) {
        try {
          const parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
          onFrame({ event: eventName, data: parsed });
        } catch {
          // Ignore malformed SSE payload
        }
      }
      separator = /\r?\n\r?\n/.exec(buffer);
    }
  }
}

export async function submitWorkbenchTabOpenApi(payload: {
  wb_session_id: string;
  turn_id: string;
  opening_id: string;
} & ({ tab_id: string } | { error: 'TAB_OPEN_FAILED' | 'AMBIGUOUS_TAB' | 'DESKTOP_REQUIRED' }),
signal: AbortSignal): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>('/runtime/browser-open', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  });
}

export async function submitWorkbenchFormInspectApi(payload: {
  wb_session_id: string;
  turn_id: string;
  inspect_id: string;
  tab_id: string;
  url?: string;
  title?: string;
  fill_guard?: string | null;
  forms?: Array<{
    fieldId: string;
    tag?: string;
    inputType?: string;
    name?: string;
    label?: string;
    placeholder?: string;
    required?: boolean;
    disabled?: boolean;
    currentValue?: string;
    options?: Array<{ value: string; text: string }>;
  }>;
  error?: 'FORM_INSPECT_FAILED' | 'DESKTOP_REQUIRED' | 'TAB_NOT_FOUND' | 'TAB_BUSY' | 'ORIGIN_MISMATCH';
}, signal: AbortSignal): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>('/runtime/form-inspected', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  });
}

export async function submitWorkbenchRuntimeApprovalApi(payload: {
  wb_session_id: string;
  approval_id: string;
  turn_id: string;
  decision: 'approve_once' | 'manual_done' | 'abort' | 'verify';
}): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>('/runtime/approval', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function cancelWorkbenchRuntimeTurnApi(wb_session_id: string, turn_id: string): Promise<{ ok: boolean; cancelled: boolean }> {
  return requestJson<{ ok: boolean; cancelled: boolean }>('/runtime/cancel', {
    method: 'POST',
    body: JSON.stringify({ wb_session_id, turn_id }),
  });
}


export interface SessionStorageUsage {
  preview: string;
  total_bytes: number;
  limit_bytes: number;
  datasets_bytes: number;
  checkpoints_bytes: number;
  artifacts_bytes: number;
  uploads_bytes: number;
  history_bytes: number;
  reclaimable_bytes: number;
  reclaimable_count: number;
  removed_bytes: number;
  removed_count: number;
}

export function fetchSessionStorage(sessionId: string, preview?: string) {
  return requestJson<SessionStorageUsage>(
    '/sessions/' + encodeURIComponent(sessionId) + '/storage',
    preview ? { method: 'POST', body: JSON.stringify({ action: 'cleanup_expired', preview }) } : { cache: 'no-store' },
  );
}


export type StoragePolicy = { auto_cleanup: boolean; limit_gib: number; retention_days: number | null };
export type StorageOverview = {
  revision: string;
  policy: StoragePolicy;
  sessions: Array<SessionStorageUsage & { id: string; app: string; updated: number }>;
  total_bytes: number;
  reclaimable_bytes: number;
  removed_bytes?: number;
};

export function manageStorage(command?: { action: 'cleanup'; revision: string } |
  ({ action: 'configure'; revision: string } & StoragePolicy)) {
  return requestJson<StorageOverview>('/storage', command
    ? { method: 'POST', body: JSON.stringify(command) }
    : { cache: 'no-store' });
}
