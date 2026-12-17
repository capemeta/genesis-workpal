/**
 * HTTP client for /api/genesis/workbench/* endpoints.
 */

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
  WorkbenchCatalogResponse,
  WorkbenchCompiledSkill,
  WorkbenchCompiledSkillDetail,
  WorkbenchExcelArtifact,
  WorkbenchExecMode,
  WorkbenchExpertDraft,
  WorkbenchParsedAttachment,
  WorkbenchPreferences,
  WorkbenchRecordedSkill,
  WorkbenchReportRef,
  WorkbenchSessionDetailResponse,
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

async function requestFullUrlJson<T>(url: string, init?: RequestInit): Promise<T> {
  const hasBody = init?.body !== undefined && init?.body !== null;
  const response = await fetch(url, {
    ...init,
    headers: {
      ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {}),
    },
  });
  let body: Record<string, unknown> = {};
  try {
    body = (await response.json()) as Record<string, unknown>;
  } catch {
    body = {};
  }
  if (!response.ok) {
    const errObj = body.error as { code?: string; message?: string } | undefined;
    throw new WorkbenchApiError(
      response.status,
      errObj?.code || `HTTP_${response.status}`,
      errObj?.message || `请求失败（HTTP ${response.status}）`,
    );
  }
  return body as T;
}

async function requestJson<T>(subpath: string, init?: RequestInit): Promise<T> {
  return requestFullUrlJson<T>(buildWorkbenchUrl(subpath), init);
}

async function requestAutomationJson<T>(subpath: string, init?: RequestInit): Promise<T> {
  return requestFullUrlJson<T>(buildAutomationUrl(subpath), init);
}

export async function fetchWorkbenchCatalog(): Promise<WorkbenchCatalogResponse> {
  return requestJson<WorkbenchCatalogResponse>('/catalog', { method: 'GET' });
}

export async function prepareWorkbenchReportHandoff(sessionId: string, reports: WorkbenchReportRef[]) {
  return requestJson<{ picks: LocalFilePick[]; dataset_ids: string[] }>('/runtime/prepare-report-handoff', {
    method: 'POST',
    body: JSON.stringify({ wb_session_id: sessionId, reports }),
  });
}

export async function saveWorkbenchReportSkill(sessionId: string, datasetId: string) {
  return requestJson<{ skill: { name: string; skill_id: string } }>('/runtime/save-reconciliation-skill', {
    method: 'POST',
    body: JSON.stringify({ wb_session_id: sessionId, dataset_id: datasetId }),
  });
}

export async function refreshWorkbenchPlatformCatalog(): Promise<WorkbenchCatalogResponse> {
  return requestJson<WorkbenchCatalogResponse>('/platform/refresh', { method: 'POST', body: '{}' });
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
  options?: { wbSessionId?: string; appId?: string; signal?: AbortSignal },
): Promise<{ attachment: WorkbenchParsedAttachment }> {
  return requestJson<{ attachment: WorkbenchParsedAttachment }>('/assistant/parse-file', {
    method: 'POST',
    signal: options?.signal,
    body: JSON.stringify({
      filename,
      content_base64: contentBase64,
      defer_image_ocr: true,
      ...(options?.wbSessionId ? { wb_session_id: options.wbSessionId } : {}),
      ...(options?.appId ? { app_id: options.appId } : {}),
    }),
  });
}

export async function fetchWorkbenchSessionsApi(
  appId: string,
  limit = 5,
  signal?: AbortSignal,
): Promise<{ app_id: string; max_sessions: number; sessions: WorkbenchSessionSummary[] }> {
  const qs = new URLSearchParams({ app_id: appId, limit: String(limit) });
  return requestJson<{ app_id: string; max_sessions: number; sessions: WorkbenchSessionSummary[] }>(
    `/sessions?${qs.toString()}`,
    { method: 'GET', signal },
  );
}

export async function fetchWorkbenchSessionDetailApi(
  wbSessionId: string,
  options?: { signal?: AbortSignal },
): Promise<WorkbenchSessionDetailResponse> {
  return requestJson<WorkbenchSessionDetailResponse>(`/sessions/${encodeURIComponent(wbSessionId)}`, {
    method: 'GET',
    signal: options?.signal,
  });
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
  },
): Promise<WorkbenchSessionDetailResponse & { pruned_session_ids?: string[] }> {
  return requestJson<WorkbenchSessionDetailResponse & { pruned_session_ids?: string[] }>(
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
  options?: { wbSessionId?: string; appId?: string; signal?: AbortSignal },
): Promise<{ attachment: WorkbenchParsedAttachment }> {
  return requestJson<{ attachment: WorkbenchParsedAttachment }>('/assistant/parse-file', {
    method: 'POST',
    signal: options?.signal,
    body: JSON.stringify({
      local_path: localPath,
      source,
      defer_image_ocr: true,
      ...(options?.wbSessionId ? { wb_session_id: options.wbSessionId } : {}),
      ...(options?.appId ? { app_id: options.appId } : {}),
    }),
  });
}

export async function fetchWorkbenchSkills(): Promise<{ skills: WorkbenchRecordedSkill[] }> {
  return requestJson<{ skills: WorkbenchRecordedSkill[] }>('/skills', { method: 'GET' });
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

export async function fetchCompiledAutomationSkillsApi(): Promise<{ skills: WorkbenchCompiledSkill[] }> {
  return requestAutomationJson<{ skills: WorkbenchCompiledSkill[] }>('/skills', { method: 'GET' });
}

export async function fetchCompiledSkillDetailApi(
  slug: string,
): Promise<{ skill: WorkbenchCompiledSkillDetail }> {
  return requestAutomationJson<{ skill: WorkbenchCompiledSkillDetail }>(`/skills/${encodeURIComponent(slug)}`, {
    method: 'GET',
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

export async function updateCompiledSkillApi(
  slug: string,
  payload: {
    name?: string;
    description?: string;
    enabled_for_chat?: boolean;
    steps?: Array<Record<string, unknown>>;
    locators_patch?: Record<string, Record<string, unknown>>;
  },
): Promise<{
  skill: {
    slug: string;
    manifest: WorkbenchCompiledSkill;
    steps: Array<Record<string, unknown>>;
    locators: Record<string, Record<string, unknown>>;
    backup_available: boolean;
  };
}> {
  return requestAutomationJson(`/skills/${encodeURIComponent(slug)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export async function deleteCompiledSkillApi(
  slug: string,
): Promise<{ slug: string; deleted: boolean }> {
  return requestAutomationJson(`/skills/${encodeURIComponent(slug)}`, {
    method: 'DELETE',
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
  source_type: 'chat_trace' | 'recording';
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
  source_type?: 'recording' | 'chat_trace';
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
  source_type?: 'recording' | 'chat_trace';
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

export interface WorkbenchRuntimeSseFrame {
  event: string;
  data: Record<string, unknown>;
}

/**
 * M3 SSE client: streams an isolated AgentRuntime workbench turn via app_web.py -> agent_server.
 * Throws WorkbenchApiError with status 502/503 or code WORKBENCH_RUNTIME_UNAVAILABLE when offline.
 */
export async function streamWorkbenchRuntimeTurnApi(
  payload: {
    wb_session_id: string;
    context_tab_id?: string;
    app_id: string;
    app_name: string;
    agent_id: string;
    mode: WorkbenchExecMode;
    user_prompt: string;
    explicit_skill_slug?: string;
    page_snapshot?: ElectronWorkbenchPageSnapshot | null;
    captured_apis?: ElectronWorkbenchCapturedApiSummary[];
    referenced_tabs?: Array<{ app_id: string; tab_id?: string; title: string; snapshot?: ElectronWorkbenchPageSnapshot }>;
    mentioned_apps?: Array<{ app_id: string; title: string }>;
    open_tabs?: Array<{ app_id: string; title: string; url: string }>;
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

export async function submitWorkbenchRuntimeApprovalApi(payload: {
  wb_session_id: string;
  approval_id: string;
  turn_id: string;
  decision: 'approve_once' | 'manual_done' | 'abort';
}): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>('/runtime/approval', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function cancelWorkbenchRuntimeTurnApi(wb_session_id: string, turn_id: string): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>('/runtime/cancel', {
    method: 'POST',
    body: JSON.stringify({ wb_session_id, turn_id }),
  });
}
