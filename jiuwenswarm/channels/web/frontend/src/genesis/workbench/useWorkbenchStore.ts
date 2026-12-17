/**
 * Zustand state store for Genesis WorkPal personal workbench.
 * Coordinates catalog sync, decoupled favorites vs left-rail dock (max 5),
 * Electron WebContentsView multi-tab lifecycle, and native overlay occlusion avoidance.
 */

import { create } from 'zustand';
import i18n from '../../i18n';
import { toast } from '../../components/ui/Toast/toastStore';
import { dispatchLibraryToChat } from '../library/libraryChatBridge';
import { resolveWorkbenchStepChannel } from './stepChannel';
import { extractMentionedOpenTabs } from './mentionUtils';
import { collectAuthOrigins, isSsoUnsupportedReason } from './ssoBadge';
import {
  extractFilenameFromPath,
  isImageFilename,
  isPdfFilename,
} from './workbenchUxHelpers';
import type {
  ElectronWorkbenchAutomationInterrupt,
  ElectronWorkbenchCapturedApiSummary,
  ElectronWorkbenchDownloadCompleted,
  ElectronWorkbenchPageSnapshot,
  ElectronWorkbenchRecordedStep,
  ElectronWorkbenchSelectionAction,
  ElectronWorkbenchTabState,
} from '../../types/electron';
import type {
  AppUserOverride,
  PersonalAppPayload,
  WorkbenchAgentOption,
  WorkbenchApp,
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchCompiledSkill,
  WorkbenchExcelArtifact,
  WorkbenchExecMode,
  WorkbenchExecutionSpan,
  WorkbenchExplicitSkillSelection,
  WorkbenchFillPlanItem,
  WorkbenchGenericArtifact,
  WorkbenchHubTab,
  WorkbenchOpenMode,
  WorkbenchOpenTab,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchPreferences,
  WorkbenchRecentDownload,
  WorkbenchRecordedSkill,
  WorkbenchScreenshotDeliverable,
  WorkbenchSessionDetailResponse,
  WorkbenchSessionSummary,
  WorkbenchSkillLiveStatus,
  WorkbenchSkillParamSchema,
  WorkbenchStepAction,
  WorkbenchStepTraceItem,
  WorkbenchTabAuthStatus,
} from './types';
import {
  archiveWorkbenchDownloadToLibrary,
  cancelWorkbenchRuntimeTurnApi,
  compileAutomationSkillApi,
  createPersonalWorkbenchApp,
  createWorkbenchExpertApi,
  deleteCompiledSkillApi,
  deletePersonalWorkbenchApp,
  deleteWorkbenchSessionApi,
  fetchCompiledAutomationSkillsApi,
  fetchWorkbenchAgents,
  fetchWorkbenchCatalog,
  fetchWorkbenchSessionDetailApi,
  fetchWorkbenchSessionsApi,
  fetchWorkbenchSkills,
  importWorkbenchBookmarks,
  parseWorkbenchLocalFile,
  parseWorkbenchUploadedFile,
  recordWorkbenchAuditLog,
  refreshWorkbenchPlatformCatalog,
  requestWorkbenchSsoBootstrap,
  saveWorkbenchSessionSnapshotApi,
  streamWorkbenchRuntimeTurnApi,
  submitWorkbenchTabOpenApi,
  submitWorkbenchRuntimeApprovalApi,
  updateCompiledSkillApi,
  updatePersonalWorkbenchApp,
  updateWorkbenchPreferences,
  WorkbenchApiError,
} from './workbenchApi';

type RuntimeDelivery = Pick<WorkbenchAssistantMessage, 'artifacts' | 'analysisCharts' | 'excelArtifact' | 'screenshots'>;
type RuntimeStream = {
  controller: AbortController;
  wbSessionId: string;
  turnId?: string;
  getDelivery?: () => RuntimeDelivery;
};

const activeRuntimeStreams = new Map<string, RuntimeStream>();
const activeAttachmentUploads = new Map<string, AbortController>();
const activeSessionDetailLoads = new Map<string, { sessionId: string; controller: AbortController }>();
const recentSessionDetails = new Map<string, { detail: WorkbenchSessionDetailResponse; expiresAt: number }>();
const pendingUploadFileByTempId = new Map<string, File>();
const runtimeSessionByTab = new Map<string, { agentId: string; sessionId: string }>();
const sessionLoadNonceByTab = new Map<string, number>();
const historyListNonceByTab = new Map<string, number>();
const historyListRequests = new Map<string, {
  controller: AbortController;
  promise: ReturnType<typeof fetchWorkbenchSessionsApi>;
}>();
const explicitNewSessionTabs = new Set<string>();
const historySaveQueue = new Map<string, ReturnType<typeof saveWorkbenchSessionSnapshotApi>>();
let historyOwnerGeneration = 0;
const RUNTIME_SESSION_STORAGE_PREFIX = 'workpal.workbench.last-session.';
export const WORKBENCH_HISTORY_LIMIT = 5;
const MAX_ATTACHMENTS_PER_TAB = 5;
const SESSION_HISTORY_TIMEOUT_MS = 15_000;
const SESSION_DETAIL_RETRY_AFTER_MS = 3_000;
const SESSION_DETAIL_CACHE_TTL_MS = 30_000;

interface PendingWorkbenchTabOpen {
  promise: Promise<string | undefined>;
  pinned: boolean;
  cancelRequested: boolean;
}

const pendingWorkbenchTabOpens = new Map<string, PendingWorkbenchTabOpen>();

function waitForPendingTabOpen(
  promise: Promise<string | undefined>,
  signal?: AbortSignal,
): Promise<string | undefined> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.resolve(undefined);
  return new Promise((resolve) => {
    const onAbort = () => resolve(undefined);
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then((value) => {
      signal.removeEventListener('abort', onAbort);
      resolve(value);
    });
  });
}

function revokeObjectUrlSafe(url?: string | null) {
  if (!url || !url.startsWith('blob:')) return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    // Ignore revoke errors in non-browser environments.
  }
}

function createTempAttachmentId(): string {
  return `att-up-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function cleanupTabPendingAttachments(
  pendingList: WorkbenchPendingAttachment[] | undefined,
  readyList: WorkbenchParsedAttachment[] | undefined,
  previewUrlMap: Record<string, string>,
): Record<string, string> {
  const nextPreviews = { ...previewUrlMap };
  for (const item of pendingList || []) {
    const ctrl = activeAttachmentUploads.get(item.tempId);
    if (ctrl) {
      ctrl.abort();
      activeAttachmentUploads.delete(item.tempId);
    }
    pendingUploadFileByTempId.delete(item.tempId);
    revokeObjectUrlSafe(item.previewUrl);
  }
  for (const att of readyList || []) {
    if (nextPreviews[att.attachment_id]) {
      revokeObjectUrlSafe(nextPreviews[att.attachment_id]);
      delete nextPreviews[att.attachment_id];
    }
  }
  return nextPreviews;
}

function abortSessionDetailLoad(tabId: string): void {
  const load = activeSessionDetailLoads.get(tabId);
  if (load) {
    load.controller.abort();
    activeSessionDetailLoads.delete(tabId);
  }
}

function rememberSessionDetail(detail: WorkbenchSessionDetailResponse): void {
  const sessionId = detail.session.wb_session_id;
  recentSessionDetails.delete(sessionId);
  recentSessionDetails.set(sessionId, { detail, expiresAt: Date.now() + SESSION_DETAIL_CACHE_TTL_MS });
  for (const id of recentSessionDetails.keys()) {
    if (recentSessionDetails.size <= WORKBENCH_HISTORY_LIMIT) break;
    recentSessionDetails.delete(id);
  }
}

async function fetchSessionDetailWithRetry(sessionId: string, signal: AbortSignal): Promise<WorkbenchSessionDetailResponse> {
  const firstAttempt = new AbortController();
  const cancelFirstAttempt = () => firstAttempt.abort();
  signal.addEventListener('abort', cancelFirstAttempt, { once: true });
  let retryDue = false;
  const retryTimer = setTimeout(() => {
    retryDue = true;
    firstAttempt.abort();
  }, SESSION_DETAIL_RETRY_AFTER_MS);
  try {
    signal.throwIfAborted();
    const detail = await fetchWorkbenchSessionDetailApi(sessionId, { signal: firstAttempt.signal });
    firstAttempt.signal.throwIfAborted();
    return detail;
  } catch (error) {
    if (!retryDue || signal.aborted) throw error;
  } finally {
    clearTimeout(retryTimer);
    signal.removeEventListener('abort', cancelFirstAttempt);
  }
  return fetchWorkbenchSessionDetailApi(sessionId, { signal });
}

function bumpSessionNonce(tabId: string): number {
  abortSessionDetailLoad(tabId);
  const next = (sessionLoadNonceByTab.get(tabId) || 0) + 1;
  sessionLoadNonceByTab.set(tabId, next);
  return next;
}

function bumpHistoryListNonce(tabId: string): number {
  const next = (historyListNonceByTab.get(tabId) || 0) + 1;
  historyListNonceByTab.set(tabId, next);
  return next;
}

function fetchAppHistoryList(appId: string): ReturnType<typeof fetchWorkbenchSessionsApi> {
  const existing = historyListRequests.get(appId);
  if (existing) return existing.promise;

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), SESSION_HISTORY_TIMEOUT_MS);
  const promise = fetchWorkbenchSessionsApi(appId, WORKBENCH_HISTORY_LIMIT, controller.signal).finally(() => {
    clearTimeout(timeout);
    if (historyListRequests.get(appId)?.controller === controller) historyListRequests.delete(appId);
  });
  historyListRequests.set(appId, { controller, promise });
  return promise;
}

function generateWorkbenchTabId(): string {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
  return 'tab_' + id;
}

function historyAppId(openTabs: WorkbenchOpenTab[], tabId: string): string {
  const tab = openTabs.find((item) => item.tabId === tabId);
  return tab ? tab.appId ?? 'default' : tabId;
}

function generateWorkbenchSessionId(): string {
  const rawUuid =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 14)}`;
  return `wb_${rawUuid}`;
}

function loadRuntimeSession(tabId: string, agentId: string): string | null {
  if (tabId.startsWith('tab_')) return null;
  try {
    const stored = window.localStorage.getItem(`${RUNTIME_SESSION_STORAGE_PREFIX}${tabId}`);
    const session = stored ? JSON.parse(stored) : null;
    return session?.agentId === agentId && /^wb_[0-9a-f-]{36}$/.test(session.sessionId) ? session.sessionId : null;
  } catch {
    return null;
  }
}

function saveRuntimeSession(tabId: string, agentId: string, sessionId: string | null) {
  if (tabId.startsWith('tab_')) return;
  try {
    const key = `${RUNTIME_SESSION_STORAGE_PREFIX}${tabId}`;
    if (sessionId) window.localStorage.setItem(key, JSON.stringify({ agentId, sessionId }));
    else window.localStorage.removeItem(key);
  } catch {
    // The current tab can still keep its live session when browser storage is unavailable.
  }
}

function stopRuntimeStream(tabId: string) {
  const stream = activeRuntimeStreams.get(tabId);
  if (!stream) return;
  activeRuntimeStreams.delete(tabId);
  stream.controller.abort();
  if (stream.turnId) {
    void cancelWorkbenchRuntimeTurnApi(stream.wbSessionId, stream.turnId).catch(() => {});
  }
}

const DEFAULT_WORKBENCH_AGENT_ID = 'default-general';
export const DEFAULT_WORKBENCH_EXEC_MODE: WorkbenchExecMode = 'guided_auto';
const MAX_UPLOAD_ATTACHMENT_BYTES = 8 * 1024 * 1024;
const skillAbortHandlers = new Map<string, () => void>();

export function registerSkillAbortHandler(tabId: string, handler: (() => void) | null): void {
  if (handler) {
    skillAbortHandlers.set(tabId, handler);
  } else {
    skillAbortHandlers.delete(tabId);
  }
}

const EMPTY_PREFERENCES: WorkbenchPreferences = {
  favorite_ids: [],
  dock_ids: [],
  org_overrides: {},
  updated_at: '',
};

type NavigateToWorkbenchFn = () => void;
let navigateToWorkbenchHandler: NavigateToWorkbenchFn | null = null;
let electronListenerBound = false;
let ssoEndpointDisabledForOrgKey: string | null = null;
let legacyBootstrapDoneForOrgKey: string | null = null;

function notifyAuthStatusStale() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('genesis-auth-status-stale'));
  }
}

function sanitizeDisplayTabUrl(candidateUrl: string | undefined, fallbackUrl: string): string {
  const raw = (candidateUrl || '').trim();
  if (!raw) return fallbackUrl;
  try {
    const parsed = new URL(raw);
    // Never keep one-time SSO handoff/bootstrap ticket URLs in UI state or audit logs.
    if (
      parsed.pathname.includes('/sso/handoff') ||
      parsed.pathname.includes('/sso/bootstrap') ||
      parsed.searchParams.has('ticket')
    ) {
      return fallbackUrl;
    }
  } catch {
    return fallbackUrl;
  }
  return raw;
}

export function registerWorkbenchNavigationHandler(handler: NavigateToWorkbenchFn): () => void {
  navigateToWorkbenchHandler = handler;
  return () => {
    if (navigateToWorkbenchHandler === handler) {
      navigateToWorkbenchHandler = null;
    }
  };
}

export function isElectronWorkbenchAvailable(): boolean {
  return typeof window !== 'undefined' && Boolean(window.jiuwenDesktop?.workbench);
}

export function resolveEffectiveOpenMode(
  app: WorkbenchApp,
  prefs: WorkbenchPreferences,
): WorkbenchOpenMode {
  const override = prefs.org_overrides[app.app_id];
  if (app.source === 'org' && !app.allow_user_open_mode_override) {
    return app.open_mode;
  }
  return override?.open_mode ?? app.open_mode;
}

export function resolveEffectiveIcon(app: WorkbenchApp, prefs: WorkbenchPreferences) {
  const override = prefs.org_overrides[app.app_id];
  return override?.custom_icon ?? app.icon;
}

export function resolveEffectiveAgentId(app: WorkbenchApp, prefs: WorkbenchPreferences): string | null {
  const override = prefs.org_overrides[app.app_id];
  return override?.default_agent_id ?? app.default_agent_id;
}

export function resolveEffectiveExecMode(
  tabId: string,
  app: WorkbenchApp | null,
  state: Pick<
    WorkbenchStoreState,
    'execModeByTab' | 'selectedAgentByTab' | 'preferences' | 'agents'
  >,
): WorkbenchExecMode {
  const explicit = state.execModeByTab[tabId];
  if (explicit) return explicit;
  const activeAgentId =
    state.selectedAgentByTab[tabId] ||
    (app ? resolveEffectiveAgentId(app, state.preferences) : null) ||
    DEFAULT_WORKBENCH_AGENT_ID;
  const agent = state.agents.find((a) => a.agent_id === activeAgentId);
  if (agent?.default_exec_mode) return agent.default_exec_mode;
  return DEFAULT_WORKBENCH_EXEC_MODE;
}

interface WorkbenchStoreState {
  initialized: boolean;
  loading: boolean;
  refreshing: boolean;
  authenticated: boolean;
  orgId: string | null;
  orgName: string | null;
  syncSource: string;
  syncedAt: string | null;
  syncError: { code: string; message: string } | null;
  maxDockItems: number;
  orgApps: WorkbenchApp[];
  personalApps: WorkbenchApp[];
  preferences: WorkbenchPreferences;

  activeHubTab: WorkbenchHubTab;
  openTabs: WorkbenchOpenTab[];
  activeTabId: string | null;
  ssoUnsupportedAppIds: Record<string, true>;
  overlayCount: number;
  thumbnailByTabId: Record<string, string>;

  // Phase 2: Right-side AI Assistant, Agent Reuse, Autofill & Download-to-Library
  agents: WorkbenchAgentOption[];
  defaultExpertSkillIds: string[];
  agentsLoaded: boolean;
  aiDrawerOpen: boolean;
  aiDrawerWide: boolean;
  aiDrawerLayoutMode: 'overlay' | 'split';
  aiDrawerWidth: number;
  aiDrawerAutoHide: boolean;
  aiDrawerPeek: boolean;
  aiDrawerAutoYieldOnRun: boolean;
  aiDrawerYieldedForRun: boolean;
  aiEdgeHandleTopPct: number;
  execModeByTab: Record<string, WorkbenchExecMode>;
  selectedAgentByTab: Record<string, string>;
  activeSessionIdByTab: Record<string, string | null>;
  sessionHistoryByApp: Record<string, WorkbenchSessionSummary[]>;
  sessionHistoryLoadingByApp: Record<string, boolean>;
  sessionDetailLoadingByTab: Record<string, boolean>;
  sessionDetailErrorByTab: Record<string, string | null>;
  deletingSessionIds: Record<string, boolean>;
  previewHistorySessionByTab: Record<
    string,
    { session: WorkbenchSessionSummary; messages: WorkbenchAssistantMessage[] } | null
  >;
  messagesByTab: Record<string, WorkbenchAssistantMessage[]>;
  attachmentsByTab: Record<string, WorkbenchParsedAttachment[]>;
  pendingAttachmentsByTab: Record<string, WorkbenchPendingAttachment[]>;
  attachmentPreviewUrlById: Record<string, string>;
  undoAvailableByTab: Record<string, boolean>;
  analyzingByTab: Record<string, boolean>;
  automationRunByTab: Record<string, WorkbenchAutomationRunState>;
  recentDownload: WorkbenchRecentDownload | null;
  archivingDownload: boolean;

  // Phase 3: Cross-tab transfer, Skill Recorder, Quick Launcher, Library Bridge
  referencedTabsByTab: Record<string, string[]>;
  skillRunBannerByTab: Record<string, WorkbenchSkillLiveStatus | null>;
  recordingByTab: Record<string, boolean>;
  recordedSkills: WorkbenchRecordedSkill[];
  compiledSkills: WorkbenchCompiledSkill[];
  quickLauncherOpen: boolean;
  pendingLibraryFile: { path: string; filename: string } | null;

  loadCatalog: (silent?: boolean) => Promise<void>;
  loadAgents: (force?: boolean) => Promise<void>;
  loadRecordedSkills: () => Promise<void>;
  renameCompiledSkill: (slug: string, name: string) => Promise<boolean>;
  toggleCompiledSkillForChat: (slug: string, enabled: boolean) => Promise<boolean>;
  deleteCompiledSkill: (slug: string) => Promise<boolean>;
  createDedicatedExpertForApp: (
    payload: {
      name: string;
      description?: string;
      system_prompt: string;
      skills: string[];
      bound_app_ids: string[];
      allowed_origins: string[];
      default_exec_mode: WorkbenchExecMode;
      template_library_path?: string;
    },
    bindApp: WorkbenchApp | null,
  ) => Promise<string | null>;
  setQuickLauncherOpen: (open: boolean) => void;
  toggleQuickLauncher: () => void;
  toggleReferencedTab: (tabId: string, refTabId: string) => void;
  setSkillRunBanner: (tabId: string, status: WorkbenchSkillLiveStatus | null) => void;
  abortTabSkillRun: (tabId: string) => void;
  startTabRecording: (tabId: string) => Promise<boolean>;
  stopTabRecording: (tabId: string) => Promise<{
    steps: ElectronWorkbenchRecordedStep[];
    pageUrl: string;
    pageTitle: string;
  } | null>;
  sendLibraryFileToWorkbench: (localPath: string, filename: string) => Promise<void>;
  escalateTabToFullTask: (tabId: string, app: WorkbenchApp | null, extraSelection?: string) => void;
  handoffArtifactToTaskSpace: (artifact: WorkbenchExcelArtifact, appName?: string) => Promise<void>;
  handoffFileToTaskSpace: (
    file: { file_path: string; filename: string; size_bytes?: number; summary?: string },
    appName?: string,
  ) => Promise<void>;
  handleSelectionAction: (payload: ElectronWorkbenchSelectionAction) => void;
  refreshPlatform: () => Promise<void>;
  setActiveHubTab: (tab: WorkbenchHubTab) => void;
  setActiveTabId: (tabId: string | null) => void;
  ensureElectronListeners: () => void;
  focusWorkbenchTab: (tabId: string) => void;

  toggleAiDrawer: () => void;
  setAiDrawerOpen: (open: boolean) => void;
  toggleAiDrawerWide: () => void;
  setAiDrawerLayoutMode: (mode: 'overlay' | 'split') => void;
  toggleAiDrawerLayoutMode: () => void;
  setAiDrawerWidth: (width: number) => void;
  resetAiDrawerWidth: () => void;
  toggleAiDrawerAutoHide: () => void;
  setAiDrawerAutoHide: (enabled: boolean) => void;
  setAiDrawerPeek: (peeking: boolean) => void;
  toggleAiDrawerPeek: () => void;
  setAiDrawerAutoYieldOnRun: (enabled: boolean) => void;
  setAiDrawerYieldedForRun: (yielded: boolean) => void;
  setAiEdgeHandleTopPct: (pct: number) => void;
  setTabExecMode: (tabId: string, mode: WorkbenchExecMode, app?: WorkbenchApp | null) => void;
  setTabAgent: (tabId: string, agentId: string) => void;
  bindDefaultAgentForApp: (app: WorkbenchApp, agentId: string) => Promise<void>;
  attachUploadedFiles: (tabId: string, files: File[]) => Promise<void>;
  attachLocalFile: (tabId: string, localPath: string, source?: 'library' | 'download') => Promise<void>;
  cancelPendingAttachment: (tabId: string, tempId: string) => void;
  retryPendingAttachment: (tabId: string, tempId: string) => Promise<void>;
  removeAttachment: (tabId: string, attachmentId: string) => void;
  clearTabMessages: (tabId: string) => void;
  loadAppSessionHistory: (tabId: string, options?: { autoLoadLatest?: boolean }) => Promise<void>;
  selectAppSession: (tabId: string, wbSessionId: string, options?: { silent?: boolean }) => Promise<void>;
  clearHistoryPreview: (tabId: string) => void;
  clearSessionDetailError: (tabId: string) => void;
  startNewAppSession: (tabId: string) => void;
  deleteAppSession: (tabId: string, wbSessionId: string) => Promise<void>;
  persistTabSession: (tabId: string, app?: WorkbenchApp | null) => Promise<void>;
  runAiAnalysis: (
    tabId: string,
    app: WorkbenchApp | null,
    userPrompt: string,
    options?: { explicitSkill?: WorkbenchExplicitSkillSelection | null; mentionTabIds?: string[]; mentionAppIds?: string[] },
  ) => Promise<void>;
  saveCompiledSkillFromPreview: (
    tabId: string,
    app: WorkbenchApp | null,
    payload: {
      name: string;
      display_name_zh?: string;
      description?: string;
      description_zh?: string;
      display_name_en?: string;
      description_en?: string;
      agent_description?: string;
      skill_md_body?: string;
      slug_base?: string;
      overwrite_slug?: string;
      trigger_policy?: 'auto' | 'manual_only';
      scope_policy?: 'workbench_auto_main_explicit' | 'global_auto';
      source_type?: 'recording' | 'chat_trace';
      params_schema?: WorkbenchSkillParamSchema[];
      steps: Array<Record<string, unknown>>;
      page_url?: string;
      export_config?: Record<string, unknown>;
    },
    sourceMessageId?: string | null,
  ) => Promise<string | null>;
  abortTabAutomation: (tabId: string) => void;
  resolveTabApproval: (
    tabId: string,
    decision: 'manual_done' | 'approve_once' | 'abort',
  ) => Promise<void>;
  handleAutomationInterrupt: (payload: ElectronWorkbenchAutomationInterrupt) => void;
  applyFillPlanToTab: (
    tabId: string,
    app: WorkbenchApp | null,
    messageId: string,
    plan: WorkbenchFillPlanItem[],
  ) => Promise<void>;
  undoTabLastFill: (tabId: string, app: WorkbenchApp | null) => Promise<void>;
  handleDownloadCompleted: (payload: ElectronWorkbenchDownloadCompleted) => void;
  dismissRecentDownload: () => void;
  archiveRecentDownloadToLibrary: (appName?: string) => Promise<void>;
  attachRecentDownloadToAi: () => Promise<void>;

  createPersonalApp: (payload: PersonalAppPayload) => Promise<WorkbenchApp | null>;
  updatePersonalApp: (appId: string, payload: Partial<PersonalAppPayload>) => Promise<WorkbenchApp | null>;
  deletePersonalApp: (appId: string) => Promise<boolean>;
  updateOrgAppOverride: (appId: string, patch: Partial<AppUserOverride>) => Promise<boolean>;
  toggleFavorite: (appId: string) => Promise<void>;
  toggleDock: (appId: string) => Promise<void>;
  importBookmarks: (html: string, group?: string) => Promise<number>;

  openApp: (
    app: WorkbenchApp,
    options?: {
      forceMode?: WorkbenchOpenMode | 'popout'; sandbox?: boolean; navigateToPage?: boolean; newTab?: boolean;
      background?: boolean; signal?: AbortSignal;
    },
  ) => Promise<string | undefined>;
  openBlankTab: (background?: boolean) => string;
  navigateTab: (tabId: string, address: string, pinOrigin?: boolean, signal?: AbortSignal) => Promise<boolean>;
  closeTab: (tabId: string) => Promise<void>;
  popoutTab: (appId: string) => Promise<void>;
  dockTab: (appId: string) => Promise<void>;
  reloadTab: (appId: string) => Promise<void>;
  goBackTab: (appId: string) => Promise<void>;
  goForwardTab: (appId: string) => Promise<void>;
  hideAllEmbeddedViews: () => Promise<void>;
  pushOverlay: () => Promise<void>;
  popOverlay: () => void;

  applyElectronTabState: (tabState: ElectronWorkbenchTabState) => void;
  handleAuthChanged: (authenticated: boolean, options?: { preservePartitionData?: boolean }) => Promise<void>;
}

const WB_DRAWER_PREFS_STORAGE_KEY_LEGACY = 'genesis_workpal_workbench_drawer_prefs_v1';
const WB_DRAWER_PREFS_STORAGE_KEY = 'genesis_workpal_workbench_drawer_prefs_v2';
const DEFAULT_AI_DRAWER_WIDTH = 390;
const MIN_AI_DRAWER_WIDTH = 340;
const MAX_AI_DRAWER_WIDTH = 560;
const DEFAULT_EDGE_HANDLE_TOP_PCT = 48;

interface PersistedDrawerPrefs {
  layoutMode: 'overlay' | 'split';
  width: number;
  autoHide: boolean;
  autoYieldOnRun: boolean;
  edgeHandleTopPct: number;
}

function clampDrawerWidth(width: number): number {
  if (!Number.isFinite(width)) return DEFAULT_AI_DRAWER_WIDTH;
  return Math.max(MIN_AI_DRAWER_WIDTH, Math.min(MAX_AI_DRAWER_WIDTH, Math.round(width)));
}

function clampEdgeHandleTopPct(pct: number): number {
  if (!Number.isFinite(pct)) return DEFAULT_EDGE_HANDLE_TOP_PCT;
  return Math.max(14, Math.min(86, Math.round(pct)));
}

function readPersistedDrawerPrefs(): PersistedDrawerPrefs {
  const defaults: PersistedDrawerPrefs = {
    layoutMode: 'overlay',
    width: DEFAULT_AI_DRAWER_WIDTH,
    autoHide: false,
    autoYieldOnRun: false,
    edgeHandleTopPct: DEFAULT_EDGE_HANDLE_TOP_PCT,
  };
  if (typeof window === 'undefined') return defaults;
  try {
    const rawV2 = window.localStorage.getItem(WB_DRAWER_PREFS_STORAGE_KEY);
    if (rawV2) {
      const parsed = JSON.parse(rawV2) as Partial<PersistedDrawerPrefs>;
      return {
        layoutMode: parsed.layoutMode === 'split' ? 'split' : 'overlay',
        width: clampDrawerWidth(Number(parsed.width ?? defaults.width)),
        autoHide: Boolean(parsed.autoHide),
        autoYieldOnRun: parsed.autoYieldOnRun === true,
        edgeHandleTopPct: clampEdgeHandleTopPct(Number(parsed.edgeHandleTopPct ?? defaults.edgeHandleTopPct)),
      };
    }
    const rawLegacy = window.localStorage.getItem(WB_DRAWER_PREFS_STORAGE_KEY_LEGACY);
    if (!rawLegacy) return defaults;
    const parsedLegacy = JSON.parse(rawLegacy) as Partial<PersistedDrawerPrefs>;
    const migrated: PersistedDrawerPrefs = {
      layoutMode: parsedLegacy.layoutMode === 'split' ? 'split' : 'overlay',
      width: clampDrawerWidth(Number(parsedLegacy.width ?? defaults.width)),
      autoHide: Boolean(parsedLegacy.autoHide),
      autoYieldOnRun: false,
      edgeHandleTopPct: clampEdgeHandleTopPct(Number(parsedLegacy.edgeHandleTopPct ?? defaults.edgeHandleTopPct)),
    };
    writePersistedDrawerPrefs(migrated);
    return migrated;
  } catch {
    return defaults;
  }
}

function writePersistedDrawerPrefs(prefs: PersistedDrawerPrefs): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(WB_DRAWER_PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore storage unavailability.
  }
}

const INITIAL_DRAWER_PREFS = readPersistedDrawerPrefs();

function bindElectronListener(
  applyState: (tabState: ElectronWorkbenchTabState) => void,
  onDownload: (payload: ElectronWorkbenchDownloadCompleted) => void,
  onSelection: (payload: ElectronWorkbenchSelectionAction) => void,
  onQuickLauncher: () => void,
  onInterrupt: (payload: ElectronWorkbenchAutomationInterrupt) => void,
) {
  if (electronListenerBound || !isElectronWorkbenchAvailable()) return;
  const wb = window.jiuwenDesktop?.workbench;
  if (!wb?.onTabStateChanged) return;
  wb.onTabStateChanged(applyState);
  wb.onDownloadCompleted?.(onDownload);
  wb.onSelectionAction?.(onSelection);
  wb.onQuickLauncherToggle?.(onQuickLauncher);
  wb.onAutomationInterrupt?.(onInterrupt);
  wb.onViewFocused?.(() => {
    const state = useWorkbenchStore.getState();
    if (
      state.aiDrawerOpen &&
      state.aiDrawerLayoutMode === 'overlay' &&
      state.aiDrawerAutoHide &&
      !state.aiDrawerYieldedForRun
    ) {
      useWorkbenchStore.setState({ aiDrawerOpen: false, aiDrawerPeek: false });
    }
  });
  wb.onToggleDrawerShortcut?.(() => {
    const state = useWorkbenchStore.getState();
    if (state.activeTabId) {
      state.toggleAiDrawer();
    }
  });
  electronListenerBound = true;
}

function purgeTabAiState(
  state: WorkbenchStoreState,
  tabId: string,
): Partial<WorkbenchStoreState> {
  const nextExec = { ...state.execModeByTab };
  const nextAgent = { ...state.selectedAgentByTab };
  const nextSessionIds = { ...state.activeSessionIdByTab };
  const nextDetailLoading = { ...state.sessionDetailLoadingByTab };
  const nextDetailError = { ...state.sessionDetailErrorByTab };
  const nextPreviewHistory = { ...state.previewHistorySessionByTab };
  const nextMsgs = { ...state.messagesByTab };
  const nextAtts = { ...state.attachmentsByTab };
  const nextPendingAtts = { ...state.pendingAttachmentsByTab };
  const nextPreviewUrls = cleanupTabPendingAttachments(
    state.pendingAttachmentsByTab[tabId],
    state.attachmentsByTab[tabId],
    state.attachmentPreviewUrlById,
  );
  const nextUndo = { ...state.undoAvailableByTab };
  const nextBusy = { ...state.analyzingByTab };
  const nextRun = { ...state.automationRunByTab };
  const nextRefs = { ...state.referencedTabsByTab };
  const nextSkillBanner = { ...state.skillRunBannerByTab };
  const nextRec = { ...state.recordingByTab };
  stopRuntimeStream(tabId);
  runtimeSessionByTab.delete(tabId);
  bumpSessionNonce(tabId);
  bumpHistoryListNonce(tabId);
  explicitNewSessionTabs.delete(tabId);
  const abortSkill = skillAbortHandlers.get(tabId);
  if (abortSkill) {
    abortSkill();
    skillAbortHandlers.delete(tabId);
  }
  delete nextExec[tabId];
  delete nextAgent[tabId];
  delete nextSessionIds[tabId];
  delete nextDetailLoading[tabId];
  delete nextDetailError[tabId];
  delete nextPreviewHistory[tabId];
  delete nextMsgs[tabId];
  delete nextAtts[tabId];
  delete nextPendingAtts[tabId];
  delete nextUndo[tabId];
  delete nextBusy[tabId];
  delete nextRun[tabId];
  delete nextRefs[tabId];
  delete nextSkillBanner[tabId];
  delete nextRec[tabId];
  for (const [k, list] of Object.entries(nextRefs)) {
    if (list.includes(tabId)) {
      nextRefs[k] = list.filter((id) => id !== tabId);
    }
  }
  return {
    execModeByTab: nextExec,
    selectedAgentByTab: nextAgent,
    activeSessionIdByTab: nextSessionIds,
    sessionDetailLoadingByTab: nextDetailLoading,
    sessionDetailErrorByTab: nextDetailError,
    previewHistorySessionByTab: nextPreviewHistory,
    messagesByTab: nextMsgs,
    attachmentsByTab: nextAtts,
    pendingAttachmentsByTab: nextPendingAtts,
    attachmentPreviewUrlById: nextPreviewUrls,
    undoAvailableByTab: nextUndo,
    analyzingByTab: nextBusy,
    automationRunByTab: nextRun,
    referencedTabsByTab: nextRefs,
    skillRunBannerByTab: nextSkillBanner,
    recordingByTab: nextRec,
  };
}

export const useWorkbenchStore = create<WorkbenchStoreState>((set, get) => ({
  initialized: false,
  loading: false,
  refreshing: false,
  authenticated: false,
  orgId: null,
  orgName: null,
  syncSource: 'offline',
  syncedAt: null,
  syncError: null,
  maxDockItems: 5,
  orgApps: [],
  personalApps: [],
  preferences: EMPTY_PREFERENCES,

  activeHubTab: 'all',
  openTabs: [],
  activeTabId: null,
  ssoUnsupportedAppIds: {},
  overlayCount: 0,
  thumbnailByTabId: {},

  agents: [],
  defaultExpertSkillIds: [],
  agentsLoaded: false,
  aiDrawerOpen: false,
  aiDrawerWide: false,
  aiDrawerLayoutMode: INITIAL_DRAWER_PREFS.layoutMode,
  aiDrawerWidth: INITIAL_DRAWER_PREFS.width,
  aiDrawerAutoHide: INITIAL_DRAWER_PREFS.autoHide,
  aiDrawerPeek: false,
  aiDrawerAutoYieldOnRun: INITIAL_DRAWER_PREFS.autoYieldOnRun,
  aiDrawerYieldedForRun: false,
  aiEdgeHandleTopPct: INITIAL_DRAWER_PREFS.edgeHandleTopPct,
  execModeByTab: {},
  selectedAgentByTab: {},
  activeSessionIdByTab: {},
  sessionHistoryByApp: {},
  sessionHistoryLoadingByApp: {},
  sessionDetailLoadingByTab: {},
  sessionDetailErrorByTab: {},
  deletingSessionIds: {},
  previewHistorySessionByTab: {},
  messagesByTab: {},
  attachmentsByTab: {},
  pendingAttachmentsByTab: {},
  attachmentPreviewUrlById: {},
  undoAvailableByTab: {},
  analyzingByTab: {},
  automationRunByTab: {},
  recentDownload: null,
  archivingDownload: false,

  referencedTabsByTab: {},
  skillRunBannerByTab: {},
  recordingByTab: {},
  recordedSkills: [],
  compiledSkills: [],
  quickLauncherOpen: false,
  pendingLibraryFile: null,

  loadCatalog: async (silent = false) => {
    bindElectronListener(
      get().applyElectronTabState,
      get().handleDownloadCompleted,
      get().handleSelectionAction,
      get().toggleQuickLauncher,
      get().handleAutomationInterrupt,
    );
    if (!silent) {
      set({ loading: true });
    }
    try {
      const data = await fetchWorkbenchCatalog();
      set((state) => {
        const orgChanged = state.orgId !== data.org_id || state.authenticated !== data.authenticated;
        return {
          initialized: true,
          loading: false,
          authenticated: data.authenticated,
          orgId: data.org_id,
          orgName: data.org_name,
          syncSource: data.sync_source,
          syncedAt: data.synced_at,
          syncError: data.sync_error,
          maxDockItems: data.max_dock_items || 5,
          orgApps: data.org_apps || [],
          personalApps: data.personal_apps || [],
          preferences: data.preferences || EMPTY_PREFERENCES,
          ...(orgChanged ? { ssoUnsupportedAppIds: {} } : {}),
        };
      });
      void window.jiuwenDesktop?.workbench
        ?.registerCatalogApps?.([...(data.org_apps || []), ...(data.personal_apps || [])])
        .catch(() => {});
      if (data.sync_error?.code === 'SESSION_EXPIRED' || data.sync_error?.code === 'PLATFORM_HTTP_401') {
        notifyAuthStatusStale();
      }
    } catch (error) {
      set({ loading: false, initialized: true });
      if (!silent) {
        const message = error instanceof Error ? error.message : '加载应用中心目录失败';
        toast.open({ content: message, variant: 'error' });
      }
    }
  },

  loadAgents: async (force = false) => {
    if (get().agentsLoaded && !force) return;
    try {
      const res = await fetchWorkbenchAgents();
      set({
        agents: res.agents || [],
        defaultExpertSkillIds: Array.isArray(res.default_expert_skill_ids) ? res.default_expert_skill_ids : [],
        agentsLoaded: true,
      });
    } catch {
      // Non-fatal: fallback UI still allows using default general assistant.
      set({ agentsLoaded: true });
    }
  },

  loadRecordedSkills: async () => {
    try {
      const [recRes, compRes] = await Promise.allSettled([
        fetchWorkbenchSkills(),
        fetchCompiledAutomationSkillsApi(),
      ]);
      set({
        ...(recRes.status === 'fulfilled' ? { recordedSkills: recRes.value.skills || [] } : {}),
        ...(compRes.status === 'fulfilled' ? { compiledSkills: compRes.value.skills || [] } : {}),
      });
    } catch {
      // Non-fatal in offline states.
    }
  },

  renameCompiledSkill: async (slug, name) => {
    const trimmed = name.trim();
    if (!trimmed) return false;
    try {
      const res = await updateCompiledSkillApi(slug, { name: trimmed });
      set((state) => ({
        compiledSkills: state.compiledSkills.map((sk) => (sk.slug === slug ? res.skill.manifest : sk)),
      }));
      toast.open({ content: `已重命名为「${trimmed}」`, variant: 'success' });
      return true;
    } catch (error) {
      toast.open({ content: error instanceof Error ? error.message : '重命名技能失败', variant: 'error' });
      return false;
    }
  },

  toggleCompiledSkillForChat: async (slug, enabled) => {
    const prevList = get().compiledSkills;
    set((state) => ({
      compiledSkills: state.compiledSkills.map((sk) =>
        sk.slug === slug ? { ...sk, enabled_for_chat: enabled } : sk,
      ),
    }));
    try {
      const res = await updateCompiledSkillApi(slug, { enabled_for_chat: enabled });
      set((state) => ({
        compiledSkills: state.compiledSkills.map((sk) => (sk.slug === slug ? res.skill.manifest : sk)),
      }));
      toast.open({
        content: enabled ? '已开启：当前系统对话助手将自动参考该技能' : '已停用自动挂载（仍可手动运行技能）',
        variant: 'info',
      });
      return true;
    } catch (error) {
      set({ compiledSkills: prevList });
      toast.open({ content: error instanceof Error ? error.message : '更新技能开关失败', variant: 'error' });
      return false;
    }
  },

  deleteCompiledSkill: async (slug) => {
    try {
      await deleteCompiledSkillApi(slug);
      set((state) => ({
        compiledSkills: state.compiledSkills.filter((sk) => sk.slug !== slug),
      }));
      toast.open({ content: '已删除该技能', variant: 'success' });
      return true;
    } catch (error) {
      toast.open({ content: error instanceof Error ? error.message : '删除技能失败', variant: 'error' });
      return false;
    }
  },

  createDedicatedExpertForApp: async (payload, bindApp) => {
    try {
      const res = await createWorkbenchExpertApi(payload);
      await get().loadAgents(true);
      if (bindApp) {
        await get().bindDefaultAgentForApp(bindApp, res.expert.agent_id);
        get().setTabAgent(bindApp.app_id, res.expert.agent_id);
      }
      toast.open({
        content: `已创建专属助手「${res.expert.name}」（同步入能力中心 · 专家）`,
        variant: 'success',
      });
      return res.expert.agent_id;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '创建专属助手失败',
        variant: 'error',
      });
      return null;
    }
  },

  setQuickLauncherOpen: (open) => {
    set({ quickLauncherOpen: open });
    if (open) {
      void get().loadCatalog(true);
      void get().loadRecordedSkills();
    }
  },

  toggleQuickLauncher: () => {
    const next = !get().quickLauncherOpen;
    get().setQuickLauncherOpen(next);
  },

  toggleReferencedTab: (tabId, refTabId) => {
    if (tabId === refTabId) return;
    set((state) => {
      const current = state.referencedTabsByTab[tabId] || [];
      const exists = current.includes(refTabId);
      const next = exists ? current.filter((id) => id !== refTabId) : [...current.slice(-3), refTabId];
      return {
        referencedTabsByTab: { ...state.referencedTabsByTab, [tabId]: next },
      };
    });
  },

  setSkillRunBanner: (tabId, status) => {
    set((state) => ({
      skillRunBannerByTab: {
        ...state.skillRunBannerByTab,
        [tabId]: status,
      },
    }));
  },

  abortTabSkillRun: (tabId) => {
    const handler = skillAbortHandlers.get(tabId);
    if (handler) {
      handler();
    }
    set((state) => ({
      skillRunBannerByTab: {
        ...state.skillRunBannerByTab,
        [tabId]: null,
      },
    }));
  },

  startTabRecording: async (tabId) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.startRecording) {
      toast.open({ content: '操作录制需在桌面客户端内置标签中运行', variant: 'warning' });
      return false;
    }
    try {
      await wb.startRecording(tabId);
      set((state) => ({
        recordingByTab: { ...state.recordingByTab, [tabId]: true },
      }));
      toast.open({ content: '🔴 已开始录制页面操作（密码字段自动跳过），完成后点击停止即可沉淀为 Skill', variant: 'info' });
      return true;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '启动录制失败',
        variant: 'error',
      });
      return false;
    }
  },

  stopTabRecording: async (tabId) => {
    const wb = window.jiuwenDesktop?.workbench;
    set((state) => ({
      recordingByTab: { ...state.recordingByTab, [tabId]: false },
    }));
    if (!wb?.stopRecording) return null;
    try {
      const res = await wb.stopRecording(tabId);
      return { steps: res.steps || [], pageUrl: res.pageUrl || '', pageTitle: res.pageTitle || '' };
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '停止录制失败',
        variant: 'error',
      });
      return null;
    }
  },

  sendLibraryFileToWorkbench: async (localPath, filename) => {
    const { openTabs, activeTabId } = get();
    const targetTabId = activeTabId || openTabs[0]?.tabId || null;
    if (targetTabId) {
      set((state) => ({
        activeTabId: targetTabId,
        aiDrawerOpen: true,
        execModeByTab: { ...state.execModeByTab, [targetTabId]: 'guided_auto' },
      }));
      navigateToWorkbenchHandler?.();
      void get().loadAgents();
      await get().attachLocalFile(targetTabId, localPath, 'library');
      return;
    }
    set({ pendingLibraryFile: { path: localPath, filename } });
    navigateToWorkbenchHandler?.();
    toast.open({
      content: `已暂存资料库文件「${filename}」，请点击要填报的业务系统，将自动载入应用助理`,
      variant: 'info',
    });
  },

  escalateTabToFullTask: (tabId, app, extraSelection) => {
    const tab = get().openTabs.find((t) => t.tabId === tabId);
    const msgs = get().messagesByTab[tabId] || [];
    const atts = get().attachmentsByTab[tabId] || [];
    const lines: string[] = [
      `【来自应用中心升级任务】目标系统：${app?.name || tab?.title || tabId}`,
      tab?.url ? `页面地址：${tab.url}` : '',
    ].filter(Boolean);
    if (extraSelection && extraSelection.trim()) {
      lines.push(`\n用户划选内容：\n> ${extraSelection.trim()}`);
    }
    if (atts.length > 0) {
      lines.push(`\n关联附件：${atts.map((a) => a.filename).join('、')}`);
    }
    const recentSummary = msgs
      .filter((m) => !m.error)
      .slice(-4)
      .map((m) => `${m.role === 'user' ? '用户' : '应用助理'}：${m.content.slice(0, 400)}`)
      .join('\n');
    if (recentSummary) {
      lines.push(`\n前期讨论上下文：\n${recentSummary}`);
    }
    lines.push('\n请基于以上信息，规划并深度执行完整的多智能体分析或交付任务。');
    void get().hideAllEmbeddedViews();
    dispatchLibraryToChat({
      mode: 'new',
      picks: [],
      initialPrompt: lines.join('\n'),
    });
    toast.open({ content: '已一键升级并跳转至完整多智能体任务', variant: 'success' });
  },

  handoffFileToTaskSpace: async (file, appName) => {
    if (!file?.file_path) return;
    const inferMime = (name: string): string => {
      const lower = name.toLowerCase();
      if (lower.endsWith('.xlsx')) return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
      if (lower.endsWith('.xls')) return 'application/vnd.ms-excel';
      if (lower.endsWith('.docx')) return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
      if (lower.endsWith('.pptx')) return 'application/vnd.openxmlformats-officedocument.presentationml.presentation';
      if (lower.endsWith('.pdf')) return 'application/pdf';
      if (lower.endsWith('.csv')) return 'text/csv';
      if (lower.endsWith('.json')) return 'application/json';
      if (lower.endsWith('.png')) return 'image/png';
      if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
      if (lower.endsWith('.webp')) return 'image/webp';
      return 'application/octet-stream';
    };
    const inferKind = (name: string): 'image' | 'document' | 'file' => {
      const lower = name.toLowerCase();
      if (/\.(png|jpe?g|webp|gif|bmp)$/.test(lower)) return 'image';
      if (/\.(xlsx?|docx?|pptx?|pdf|csv|txt|md|json)$/.test(lower)) return 'document';
      return 'file';
    };
    let pick: {
      path: string;
      filename: string;
      size: number;
      mime_type: string;
      kind: 'image' | 'document';
    } = {
      path: file.file_path,
      filename: file.filename,
      size: typeof file.size_bytes === 'number' && file.size_bytes > 0 ? file.size_bytes : 0,
      mime_type: inferMime(file.filename),
      kind: inferKind(file.filename) === 'image' ? 'image' : 'document',
    };
    try {
      const described = await window.jiuwenDesktop?.describeLocalFiles?.([file.file_path]);
      if (Array.isArray(described) && described[0] && typeof described[0].path === 'string' && described[0].path) {
        const entry = described[0] as {
          path: string;
          filename?: unknown;
          size?: unknown;
          mime_type?: unknown;
          kind?: unknown;
        };
        pick = {
          path: entry.path,
          filename: typeof entry.filename === 'string' && entry.filename ? entry.filename : pick.filename,
          size: typeof entry.size === 'number' && entry.size > 0 ? entry.size : pick.size,
          mime_type: typeof entry.mime_type === 'string' && entry.mime_type ? entry.mime_type : pick.mime_type,
          kind: entry.kind === 'image' ? 'image' : 'document',
        };
      }
    } catch {
      // Fall back to known artifact metadata when desktop file probe is unavailable.
    }
    void get().hideAllEmbeddedViews();
    const promptLines = [
      `请基于刚从应用中心${appName ? `「${appName}」` : ''}生成的文件「${pick.filename}」${file.summary ? `（${file.summary}）` : ''}，协助我继续完成汇报 PPT、深度分析或文档润色。`,
      '请先核对文件内容与核心数据，再输出可直接交付的高质量结果。',
    ];
    dispatchLibraryToChat({
      mode: 'new',
      picks: [pick],
      initialPrompt: promptLines.join('\n'),
    });
    toast.open({ content: `已携带「${pick.filename}」跳转至任务空间`, variant: 'success' });
  },

  handoffArtifactToTaskSpace: async (artifact, appName) => {
    if (!artifact?.file_path) return;
    const recordCount = artifact.summary?.total_records ?? 0;
    const cols = (artifact.columns || []).slice(0, 8).join('、');
    const summary = `共 ${recordCount} 条记录${cols ? `，包含字段：${cols}` : ''}`;
    await get().handoffFileToTaskSpace(
      {
        file_path: artifact.file_path,
        filename: artifact.filename,
        size_bytes: artifact.size_bytes,
        summary,
      },
      appName,
    );
  },

  handleSelectionAction: (payload) => {
    if (!payload?.tabId || !payload.selectionText) return;
    const allApps = [...get().orgApps, ...get().personalApps];
    const app = allApps.find((a) => a.app_id === payload.tabId) ?? null;
    if (payload.action === 'escalate_task') {
      get().escalateTabToFullTask(payload.tabId, app, payload.selectionText);
      return;
    }
    set((state) => ({
      activeTabId: payload.tabId,
      aiDrawerOpen: true,
      ...(payload.action === 'fill_with_selection'
        ? { execModeByTab: { ...state.execModeByTab, [payload.tabId]: 'guided_auto' } }
        : {}),
    }));
    navigateToWorkbenchHandler?.();
    void get().loadAgents();
    const prompt =
      payload.action === 'fill_with_selection'
        ? `请基于我在页面中选中的以下内容，结合当前表单字段生成自动填报方案：\n\n「${payload.selectionText}」`
        : `请结合当前页面上下文，解读并审核我选中的以下内容（指出风险或关键要点）：\n\n「${payload.selectionText}」`;
    void get().runAiAnalysis(payload.tabId, app, prompt);
  },

  refreshPlatform: async () => {
    set({ refreshing: true });
    try {
      const data = await refreshWorkbenchPlatformCatalog();
      set({
        refreshing: false,
        authenticated: data.authenticated,
        orgId: data.org_id,
        orgName: data.org_name,
        syncSource: data.sync_source,
        syncedAt: data.synced_at,
        syncError: data.sync_error,
        maxDockItems: data.max_dock_items || 5,
        orgApps: data.org_apps || [],
        personalApps: data.personal_apps || [],
        preferences: data.preferences || EMPTY_PREFERENCES,
        ssoUnsupportedAppIds: {},
      });
      void window.jiuwenDesktop?.workbench
        ?.registerCatalogApps?.([...(data.org_apps || []), ...(data.personal_apps || [])])
        .catch(() => {});
      if (data.sync_error?.code === 'SESSION_EXPIRED' || data.sync_error?.code === 'PLATFORM_HTTP_401') {
        notifyAuthStatusStale();
      }
      toast.open({ content: '应用中心目录已刷新', variant: 'success' });
    } catch (error) {
      set({ refreshing: false });
      toast.open({
        content: error instanceof Error ? error.message : '刷新企业应用中心失败',
        variant: 'error',
      });
    }
  },

  setActiveHubTab: (tab) => set({ activeHubTab: tab }),

  setActiveTabId: (tabId) => {
    if (!tabId) {
      void window.jiuwenDesktop?.workbench?.hideAll().catch(() => {});
    }
    set({ activeTabId: tabId });
  },

  ensureElectronListeners: () => {
    bindElectronListener(
      get().applyElectronTabState,
      get().handleDownloadCompleted,
      get().handleSelectionAction,
      get().toggleQuickLauncher,
      get().handleAutomationInterrupt,
    );
  },

  focusWorkbenchTab: (tabId) => {
    set({ activeTabId: tabId });
    navigateToWorkbenchHandler?.();
  },

  createPersonalApp: async (payload) => {
    try {
      const res = await createPersonalWorkbenchApp(payload);
      set((state) => ({
        personalApps: [...state.personalApps, res.app],
        preferences: res.preferences,
      }));
      toast.open({ content: `已添加「${res.app.name}」`, variant: 'success' });
      return res.app;
    } catch (error) {
      const msg = error instanceof WorkbenchApiError ? error.message : '添加个人应用失败';
      toast.open({ content: msg, variant: 'error' });
      return null;
    }
  },

  updatePersonalApp: async (appId, payload) => {
    try {
      const res = await updatePersonalWorkbenchApp(appId, payload);
      set((state) => ({
        personalApps: state.personalApps.map((item) => (item.app_id === appId ? res.app : item)),
      }));
      toast.open({ content: `已更新「${res.app.name}」`, variant: 'success' });
      return res.app;
    } catch (error) {
      const msg = error instanceof WorkbenchApiError ? error.message : '更新应用失败';
      toast.open({ content: msg, variant: 'error' });
      return null;
    }
  },

  deletePersonalApp: async (appId) => {
    try {
      const res = await deletePersonalWorkbenchApp(appId);
      await Promise.all(get().openTabs.filter((tab) => tab.appId === appId).map((tab) => get().closeTab(tab.tabId)));
      set((state) => ({
        personalApps: state.personalApps.filter((item) => item.app_id !== appId),
        preferences: res.preferences,
      }));
      toast.open({ content: '已移除个人应用', variant: 'success' });
      return true;
    } catch (error) {
      const msg = error instanceof WorkbenchApiError ? error.message : '删除个人应用失败';
      toast.open({ content: msg, variant: 'error' });
      return false;
    }
  },

  updateOrgAppOverride: async (appId, patch) => {
    const currentPrefs = get().preferences;
    const prev = currentPrefs.org_overrides[appId] ?? {
      open_mode: null,
      default_agent_id: null,
      custom_icon: null,
      hidden: false,
    };
    const nextOverrides: Record<string, AppUserOverride> = {
      ...currentPrefs.org_overrides,
      [appId]: { ...prev, ...patch },
    };
    try {
      const res = await updateWorkbenchPreferences({ org_overrides: nextOverrides });
      set({ preferences: res.preferences });
      toast.open({ content: '已保存个人视图配置', variant: 'success' });
      return true;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '保存配置失败',
        variant: 'error',
      });
      return false;
    }
  },

  toggleFavorite: async (appId) => {
    const { preferences } = get();
    const exists = preferences.favorite_ids.includes(appId);
    const nextIds = exists
      ? preferences.favorite_ids.filter((id) => id !== appId)
      : [...preferences.favorite_ids, appId];
    try {
      const res = await updateWorkbenchPreferences({ favorite_ids: nextIds });
      set({ preferences: res.preferences });
      toast.open({
        content: exists ? '已移出「我的常用」' : '已加入「我的常用」',
        variant: 'success',
      });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '更新常用收藏失败',
        variant: 'error',
      });
    }
  },

  toggleDock: async (appId) => {
    const { preferences, maxDockItems } = get();
    const exists = preferences.dock_ids.includes(appId);
    if (!exists && preferences.dock_ids.length >= maxDockItems) {
      toast.open({
        content: `左侧常用最多固定 ${maxDockItems} 个高频应用，其余可收藏至「我的常用」`,
        variant: 'warning',
      });
      return;
    }
    const nextIds = exists
      ? preferences.dock_ids.filter((id) => id !== appId)
      : [...preferences.dock_ids, appId];
    try {
      const res = await updateWorkbenchPreferences({ dock_ids: nextIds });
      set({ preferences: res.preferences });
      toast.open({
        content: exists ? '已从左侧常用取消固定' : `已固定到左侧常用（${nextIds.length}/${maxDockItems}）`,
        variant: 'success',
      });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '更新左侧常用失败',
        variant: 'error',
      });
    }
  },

  importBookmarks: async (html, group) => {
    try {
      const res = await importWorkbenchBookmarks(html, group);
      if (res.apps.length > 0) {
        set((state) => ({
          personalApps: [...state.personalApps, ...res.apps],
        }));
      }
      toast.open({
        content: `成功导入 ${res.imported_count} 个应用（跳过重复/无效 ${res.skipped_count} 项）`,
        variant: 'success',
      });
      return res.imported_count;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '导入书签失败',
        variant: 'error',
      });
      return 0;
    }
  },

  openApp: async (app, options = {}) => {
    if (options.signal?.aborted) return;
    bindElectronListener(
      get().applyElectronTabState,
      get().handleDownloadCompleted,
      get().handleSelectionAction,
      get().toggleQuickLauncher,
      get().handleAutomationInterrupt,
    );
    const { preferences, orgId, authenticated } = get();
    const effectiveMode = options.forceMode ?? resolveEffectiveOpenMode(app, preferences);
    const targetUrl = app.sso_launch_url || app.url;

    const wb = window.jiuwenDesktop?.workbench;
    const orgSessionKey = `${orgId || 'default'}:${authenticated}`;
    const shouldTryOidcSso =
      authenticated &&
      app.source === 'org' &&
      app.auth_mode === 'oidc_sso' &&
      !options.sandbox &&
      ssoEndpointDisabledForOrgKey !== orgSessionKey;

    // External browser path or graceful Web non-Electron degradation (never use iframe for third-party web apps).
    if (effectiveMode === 'external' || !wb) {
      const isDesktopExternal = Boolean(wb || window.jiuwenDesktop?.openAppLink);
      let preOpened: Window | null = null;
      if (!isDesktopExternal && shouldTryOidcSso && typeof window !== 'undefined') {
        try {
          preOpened = window.open('about:blank', '_blank');
          if (preOpened) {
            preOpened.opener = null;
          }
        } catch {
          preOpened = null;
        }
      }

      let externalLaunchUrl = targetUrl;
      if (shouldTryOidcSso) {
        try {
          const sso = await requestWorkbenchSsoBootstrap(app.app_id, {
            fallbackUrl: targetUrl,
            surface: 'external_browser',
          });
          if (sso.reauth_required) {
            if (sso.reason === 'session_expired') {
              notifyAuthStatusStale();
            }
            toast.open({
              content: sso.message || '为保障账号安全，网页端需重新验证身份',
              variant: 'info',
            });
          } else if (sso.supported && sso.launch_url) {
            externalLaunchUrl = sso.launch_url;
            if (get().ssoUnsupportedAppIds[app.app_id]) {
              set((state) => {
                const next = { ...state.ssoUnsupportedAppIds };
                delete next[app.app_id];
                return { ssoUnsupportedAppIds: next };
              });
            }
          } else {
            if (sso.reason === 'endpoint_not_enabled') {
              ssoEndpointDisabledForOrgKey = orgSessionKey;
            }
            if (isSsoUnsupportedReason(sso.reason)) {
              set((state) => ({
                ssoUnsupportedAppIds: { ...state.ssoUnsupportedAppIds, [app.app_id]: true },
              }));
            }
          }
        } catch {
          // Graceful fallback to direct URL.
        }
      }

      if (preOpened && !preOpened.closed) {
        try {
          preOpened.location.replace(externalLaunchUrl);
        } catch {
          window.open(externalLaunchUrl, '_blank', 'noopener,noreferrer');
        }
      } else if (wb) {
        await wb.openExternal(externalLaunchUrl);
      } else if (window.jiuwenDesktop?.openAppLink) {
        await window.jiuwenDesktop.openAppLink(externalLaunchUrl);
      } else {
        window.open(externalLaunchUrl, '_blank', 'noopener,noreferrer');
      }
      if (!wb && effectiveMode !== 'external') {
        toast.open({
          content: `已在新标签页打开「${app.name}」（桌面客户端支持内置多标签与 AI 协助）`,
          variant: 'info',
        });
      }
      return;
    }

    if (options.navigateToPage !== false && navigateToWorkbenchHandler) {
      navigateToWorkbenchHandler();
    }

    // For new OIDC embedded tabs, prefer Auth native web-sso-handoff (single 302 navigation, zero flash tab).
    const existingTab = options.newTab
      ? undefined
      : get().openTabs.find((tab) => tab.appId === app.app_id && (tab.authStatus === 'sandbox') === Boolean(options.sandbox));
    const embedded = effectiveMode !== 'popout';
    const pendingExisting = existingTab ? pendingWorkbenchTabOpens.get(existingTab.tabId) : undefined;
    if (pendingExisting) {
      if (!options.signal) pendingExisting.pinned = true;
      if (embedded && !options.background) {
        set({ activeTabId: existingTab!.tabId });
      }
      return waitForPendingTabOpen(pendingExisting.promise, options.signal);
    }

    const tabId = existingTab?.tabId ?? generateWorkbenchTabId();
    const tabTitle = existingTab?.title ?? (options.newTab ? i18n.t('workbenchTabs.appTabTitle', {
      name: app.name,
      number: get().openTabs.filter((tab) => tab.appId === app.app_id).length + 1,
    }) : app.name);
    const alreadyOpenTab = Boolean(existingTab);
    const placeholderInserted = !alreadyOpenTab;
    const previousActiveTabId = get().activeTabId;
    let embeddedLaunchUrl = targetUrl;
    let tabAuthStatus: WorkbenchTabAuthStatus =
      existingTab?.authStatus ?? (options.sandbox ? 'sandbox' : 'persistent');
    let tabAuthOrigins: string[] = existingTab?.authOrigins ?? [];

    if (placeholderInserted) {
      const optimisticTab: WorkbenchOpenTab = {
        tabId,
        appId: app.app_id,
        title: tabTitle,
        url: targetUrl,
        source: app.source,
        loading: true,
        embedded,
        hibernated: false,
        canGoBack: false,
        canGoForward: false,
        authStatus: tabAuthStatus,
        authOrigins: tabAuthOrigins,
      };
      set((state) => ({
        openTabs: [...state.openTabs, optimisticTab],
        activeTabId: embedded && !options.background ? tabId : state.activeTabId,
      }));
    } else if (embedded && !options.background) {
      set({ activeTabId: tabId });
    }

    const pendingEntry: PendingWorkbenchTabOpen = {
      promise: Promise.resolve(undefined),
      pinned: !options.signal,
      cancelRequested: false,
    };
    const isCancelRequested = () =>
      pendingEntry.cancelRequested || (Boolean(options.signal?.aborted) && !pendingEntry.pinned);
    const removePlaceholder = () => {
      if (!placeholderInserted) return;
      set((state) => {
        if (!state.openTabs.some((tab) => tab.tabId === tabId)) return state;
        const nextTabs = state.openTabs.filter((tab) => tab.tabId !== tabId);
        const previousStillOpen =
          previousActiveTabId !== null && nextTabs.some((tab) => tab.tabId === previousActiveTabId);
        const nextActive =
          state.activeTabId === tabId
            ? (previousStillOpen ? previousActiveTabId : (nextTabs.length > 0 ? nextTabs[nextTabs.length - 1].tabId : null))
            : state.activeTabId;
        const nextThumbs = { ...state.thumbnailByTabId };
        delete nextThumbs[tabId];
        return {
          openTabs: nextTabs,
          activeTabId: nextActive,
          thumbnailByTabId: nextThumbs,
          ...purgeTabAiState(state, tabId),
        };
      });
    };
    const closeNativeQuietly = async () => {
      try {
        await wb.close(tabId);
      } catch {
        // Best-effort cleanup for a tab whose launch failed or was cancelled.
      }
    };

    const runOpen = async (): Promise<string | undefined> => {
      try {
        if (isCancelRequested()) {
          if (placeholderInserted) {
            removePlaceholder();
            await closeNativeQuietly();
          }
          return;
        }
        if (!alreadyOpenTab) {
          if (options.sandbox) {
            tabAuthStatus = 'sandbox';
            tabAuthOrigins = [];
          } else if (shouldTryOidcSso) {
            try {
              const sso = await requestWorkbenchSsoBootstrap(app.app_id, {
                fallbackUrl: targetUrl,
                surface: 'workpal_embedded',
              });
              if (sso.supported && sso.mode === 'handoff_redirect' && sso.launch_url) {
                embeddedLaunchUrl = sso.launch_url;
                tabAuthStatus = 'oidc_sso';
                tabAuthOrigins = collectAuthOrigins(app.url, app.sso_launch_url);
                if (get().ssoUnsupportedAppIds[app.app_id]) {
                  set((state) => {
                    const next = { ...state.ssoUnsupportedAppIds };
                    delete next[app.app_id];
                    return { ssoUnsupportedAppIds: next };
                  });
                }
              } else if (sso.supported && sso.bootstrap_url) {
                if (legacyBootstrapDoneForOrgKey !== orgSessionKey) {
                  await wb.open('__genesis_sso_bootstrap__', sso.bootstrap_url, 'SSO', {
                    embedded: true,
                    source: 'org',
                  });
                  await wb.close('__genesis_sso_bootstrap__');
                  legacyBootstrapDoneForOrgKey = orgSessionKey;
                }
                tabAuthStatus = 'oidc_sso';
                tabAuthOrigins = collectAuthOrigins(app.url, app.sso_launch_url);
                if (get().ssoUnsupportedAppIds[app.app_id]) {
                  set((state) => {
                    const next = { ...state.ssoUnsupportedAppIds };
                    delete next[app.app_id];
                    return { ssoUnsupportedAppIds: next };
                  });
                }
              } else if (sso.reauth_required) {
                if (sso.reason === 'session_expired') {
                  notifyAuthStatusStale();
                }
                toast.open({
                  content: sso.message || '为保障账号安全，网页端需重新验证身份',
                  variant: 'info',
                });
              } else {
                if (sso.reason === 'endpoint_not_enabled') {
                  ssoEndpointDisabledForOrgKey = orgSessionKey;
                }
                if (isSsoUnsupportedReason(sso.reason)) {
                  set((state) => ({
                    ssoUnsupportedAppIds: { ...state.ssoUnsupportedAppIds, [app.app_id]: true },
                  }));
                }
              }
            } catch {
              // Fallback to L3 persistent partition login seamlessly and allow retry next time.
            }
          } else if (
            authenticated &&
            app.source === 'org' &&
            app.auth_mode === 'gateway_ticket' &&
            Boolean(app.sso_launch_url)
          ) {
            tabAuthStatus = 'gateway_ticket';
            tabAuthOrigins = collectAuthOrigins(app.url, app.sso_launch_url);
          }
        }

        if (isCancelRequested()) {
          if (placeholderInserted) {
            removePlaceholder();
            await closeNativeQuietly();
          }
          return;
        }
        const tabState = await wb.open(tabId, embeddedLaunchUrl, tabTitle, {
          appId: app.app_id,
          embedded,
          sandbox: Boolean(options.sandbox),
          source: app.source,
        });
        if (isCancelRequested()) {
          if (placeholderInserted) {
            removePlaceholder();
            await closeNativeQuietly();
          }
          return;
        }
        if (!get().openTabs.some((tab) => tab.tabId === tabId)) {
          await closeNativeQuietly();
          return;
        }
        set((state) => {
          if (!state.openTabs.some((tab) => tab.tabId === tabId)) return state;
          const nextTab: WorkbenchOpenTab = {
            tabId,
            appId: app.app_id,
            title: tabTitle,
            url: sanitizeDisplayTabUrl(tabState.url, targetUrl),
            source: app.source,
            loading: tabState.loading,
            embedded: tabState.embedded,
            hibernated: tabState.hibernated,
            canGoBack: tabState.canGoBack,
            canGoForward: tabState.canGoForward,
            authStatus: tabAuthStatus,
            authOrigins: tabAuthOrigins,
          };
          return {
            openTabs: state.openTabs.map((tab) => (tab.tabId === tabId ? nextTab : tab)),
          };
        });
        // Consume queued Library file dispatch if user picked a file before opening a target workbench app.
        const pending = options.background ? null : get().pendingLibraryFile;
        if (embedded && (pending || options.newTab)) {
          explicitNewSessionTabs.add(tabId);
          bumpSessionNonce(tabId);
          if (get().sessionDetailLoadingByTab[tabId]) {
            set((state) => ({
              sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
            }));
          }
        }
        if (embedded) {
          void get().loadAppSessionHistory(tabId, { autoLoadLatest: !alreadyOpenTab && !pending && !options.newTab });
        }
        if (pending && embedded) {
          set((state) => ({
            pendingLibraryFile: null,
            aiDrawerOpen: true,
            execModeByTab: { ...state.execModeByTab, [tabId]: 'guided_auto' },
          }));
          void get().loadAgents();
          void get().attachLocalFile(tabId, pending.path, 'library');
        }
        return tabId;
      } catch (error) {
        if (placeholderInserted) {
          removePlaceholder();
          await closeNativeQuietly();
        }
        if (!isCancelRequested()) {
          toast.open({
            content: error instanceof Error ? error.message : `打开「${app.name}」失败`,
            variant: 'error',
          });
        }
      }
    };

    const launchPromise = Promise.resolve().then(runOpen);
    pendingEntry.promise = launchPromise;
    pendingWorkbenchTabOpens.set(tabId, pendingEntry);
    void launchPromise.finally(() => {
      if (pendingWorkbenchTabOpens.get(tabId) === pendingEntry) {
        pendingWorkbenchTabOpens.delete(tabId);
      }
    });
    return waitForPendingTabOpen(launchPromise, options.signal);
  },

  openBlankTab: (background = false) => {
    const tabId = generateWorkbenchTabId();
    const tab: WorkbenchOpenTab = {
      tabId,
      appId: null,
      title: i18n.t('workbenchTabs.newTab'),
      url: '',
      source: 'ephemeral',
      loading: false,
      embedded: true,
      hibernated: false,
      canGoBack: false,
      canGoForward: false,
      authStatus: 'sandbox',
    };
    explicitNewSessionTabs.add(tabId);
    set((state) => ({ openTabs: [...state.openTabs, tab], activeTabId: background ? state.activeTabId : tabId }));
    return tabId;
  },

  navigateTab: async (tabId, address, pinOrigin = false, signal) => {
    const wb = window.jiuwenDesktop?.workbench;
    const tab = get().openTabs.find((item) => item.tabId === tabId);
    if (!wb || !tab) return false;
    if (signal?.aborted) {
      if (pinOrigin) await get().closeTab(tabId);
      return false;
    }
    let url: URL;
    try {
      const input = address.trim();
      const hostWithPort = /^(?:localhost|[^/:]+\.[^/:]+):\d+(?:[/?#]|$)/i.test(input);
      const candidate = /^[a-z][a-z0-9+.-]*:/i.test(input) && !hostWithPort
        ? input
        : 'https://' + input;
      url = new URL(candidate);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) {
        throw new Error('unsupported address');
      }
    } catch {
      toast.open({ content: i18n.t('workbenchTabs.invalidAddress'), variant: 'warning' });
      return false;
    }
    let currentOrigin = '';
    if (tab.url) {
      try {
        currentOrigin = new URL(tab.url).origin;
      } catch {
        currentOrigin = '';
      }
    }
    const targetId = (tab.appId || tab.pinnedOrigin) && currentOrigin && currentOrigin !== url.origin
      ? get().openBlankTab()
      : tabId;
    try {
      const target = get().openTabs.find((item) => item.tabId === targetId);
      if (!target) return false;
      const wasBlank = !target.url;
      if (wasBlank) {
        set((state) => ({
          openTabs: state.openTabs.map((item) =>
            item.tabId === targetId
              ? {
                  ...item,
                  title: url.hostname || item.title,
                  loading: true,
                  ...(pinOrigin ? { pinnedOrigin: url.origin } : {}),
                }
              : item,
          ),
        }));
      }
      const state = wasBlank
        ? await wb.open(targetId, url.href, '', { appId: null, embedded: true, sandbox: true, ...(pinOrigin && { pinOrigin }) })
        : await wb.navigate(targetId, url.href);
      if (signal?.aborted) {
        if (pinOrigin) await get().closeTab(targetId);
        return false;
      }
      if (!get().openTabs.some((item) => item.tabId === targetId)) {
        await wb.close(targetId);
        return false;
      }
      get().applyElectronTabState(state);
      return true;
    } catch {
      if (pinOrigin) {
        await get().closeTab(targetId);
      } else {
        set((state) => ({
          openTabs: state.openTabs.map((item) => (item.tabId === targetId ? { ...item, loading: false } : item)),
        }));
      }
      if (!signal?.aborted) toast.open({ content: i18n.t('workbenchTabs.openFailed'), variant: 'error' });
      return false;
    }
  },

  closeTab: async (tabId) => {
    const pendingOpen = pendingWorkbenchTabOpens.get(tabId);
    if (pendingOpen) pendingOpen.cancelRequested = true;
    try {
      await window.jiuwenDesktop?.workbench?.close(tabId);
    } catch {
      // Ignore desktop close error.
    }
    set((state) => {
      const nextTabs = state.openTabs.filter((t) => t.tabId !== tabId);
      const nextActive =
        state.activeTabId === tabId
          ? (nextTabs.length > 0 ? nextTabs[nextTabs.length - 1].tabId : null)
          : state.activeTabId;
      const nextThumbs = { ...state.thumbnailByTabId };
      delete nextThumbs[tabId];
      return {
        openTabs: nextTabs,
        activeTabId: nextActive,
        thumbnailByTabId: nextThumbs,
        ...purgeTabAiState(state, tabId),
      };
    });
  },

  toggleAiDrawer: () => {
    const state = get();
    if (state.aiDrawerYieldedForRun) {
      set({ aiDrawerOpen: true, aiDrawerYieldedForRun: false, aiDrawerPeek: false });
      void get().loadAgents();
      return;
    }
    const next = !state.aiDrawerOpen;
    set({ aiDrawerOpen: next, aiDrawerPeek: false, aiDrawerYieldedForRun: false });
    if (next) {
      void get().loadAgents();
    }
  },

  setAiDrawerOpen: (open) => {
    set({ aiDrawerOpen: open, aiDrawerPeek: false, aiDrawerYieldedForRun: false });
    if (open) {
      void get().loadAgents();
    }
  },

  toggleAiDrawerWide: () => {
    set((state) => ({ aiDrawerWide: !state.aiDrawerWide }));
  },

  setAiDrawerLayoutMode: (mode) => {
    set((state) => {
      const nextAutoHide = mode === 'split' ? false : state.aiDrawerAutoHide;
      const nextPrefs: PersistedDrawerPrefs = {
        layoutMode: mode,
        width: state.aiDrawerWidth,
        autoHide: nextAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      };
      writePersistedDrawerPrefs(nextPrefs);
      return {
        aiDrawerLayoutMode: mode,
        aiDrawerAutoHide: nextAutoHide,
        aiDrawerPeek: false,
        aiDrawerYieldedForRun: false,
      };
    });
  },

  toggleAiDrawerLayoutMode: () => {
    const current = get().aiDrawerLayoutMode;
    get().setAiDrawerLayoutMode(current === 'overlay' ? 'split' : 'overlay');
  },

  setAiDrawerWidth: (width) => {
    const nextWidth = clampDrawerWidth(width);
    set((state) => {
      if (state.aiDrawerWidth === nextWidth && !state.aiDrawerWide) return state;
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: nextWidth,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return { aiDrawerWidth: nextWidth, aiDrawerWide: false };
    });
  },

  resetAiDrawerWidth: () => {
    get().setAiDrawerWidth(DEFAULT_AI_DRAWER_WIDTH);
  },

  setAiDrawerAutoHide: (enabled) => {
    set((state) => {
      const nextMode = enabled ? 'overlay' : state.aiDrawerLayoutMode;
      writePersistedDrawerPrefs({
        layoutMode: nextMode,
        width: state.aiDrawerWidth,
        autoHide: enabled,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return { aiDrawerAutoHide: enabled, aiDrawerLayoutMode: nextMode };
    });
  },

  toggleAiDrawerAutoHide: () => {
    get().setAiDrawerAutoHide(!get().aiDrawerAutoHide);
  },

  setAiDrawerPeek: (peeking) => {
    set((state) => {
      if (!state.aiDrawerOpen || state.aiDrawerLayoutMode !== 'overlay') {
        return state.aiDrawerPeek ? { aiDrawerPeek: false } : state;
      }
      return { aiDrawerPeek: peeking };
    });
  },

  toggleAiDrawerPeek: () => {
    const state = get();
    if (!state.aiDrawerOpen || state.aiDrawerLayoutMode !== 'overlay') return;
    set({ aiDrawerPeek: !state.aiDrawerPeek });
  },

  setAiDrawerAutoYieldOnRun: (enabled) => {
    set((state) => {
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: state.aiDrawerWidth,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: enabled,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return {
        aiDrawerAutoYieldOnRun: enabled,
        ...(enabled ? {} : { aiDrawerYieldedForRun: false }),
      };
    });
  },

  setAiDrawerYieldedForRun: (yielded) => {
    set({ aiDrawerYieldedForRun: yielded });
  },

  setAiEdgeHandleTopPct: (pct) => {
    const nextPct = clampEdgeHandleTopPct(pct);
    set((state) => {
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: state.aiDrawerWidth,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: nextPct,
      });
      return { aiEdgeHandleTopPct: nextPct };
    });
  },

  setTabExecMode: (tabId, mode, app) => {
    if (get().analyzingByTab[tabId]) return;
    set((state) => ({
      execModeByTab: { ...state.execModeByTab, [tabId]: mode },
    }));
    const tab = get().openTabs.find((t) => t.tabId === tabId);
    const agentId =
      get().selectedAgentByTab[tabId] ||
      (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
      DEFAULT_WORKBENCH_AGENT_ID;
    void recordWorkbenchAuditLog({
      action: 'mode_switch',
      app_id: historyAppId(get().openTabs, tabId),
      agent_id: agentId,
      mode,
      page_url: tab?.url || '',
      detail: { next_mode: mode },
    }).catch(() => {});
  },

  setTabAgent: (tabId, agentId) => {
    if (get().analyzingByTab[tabId]) return;
    const matchedAgent = get().agents.find((a) => a.agent_id === agentId);
    set((state) => ({
      selectedAgentByTab: { ...state.selectedAgentByTab, [tabId]: agentId },
      ...(matchedAgent?.default_exec_mode
        ? { execModeByTab: { ...state.execModeByTab, [tabId]: matchedAgent.default_exec_mode } }
        : {}),
    }));
  },

  bindDefaultAgentForApp: async (app, agentId) => {
    const normalized = agentId === DEFAULT_WORKBENCH_AGENT_ID ? null : agentId;
    if (app.source === 'org') {
      await get().updateOrgAppOverride(app.app_id, { default_agent_id: normalized });
    } else {
      await get().updatePersonalApp(app.app_id, { default_agent_id: normalized });
    }
    set((state) => ({
      selectedAgentByTab: {
        ...state.selectedAgentByTab,
        ...Object.fromEntries(state.openTabs.filter((tab) => tab.appId === app.app_id).map((tab) => [tab.tabId, agentId])),
      },
    }));
  },

  attachUploadedFiles: async (tabId, files) => {
    if (!files.length) return;
    bumpSessionNonce(tabId);
    if (get().sessionDetailLoadingByTab[tabId]) {
      set((state) => ({
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
      }));
    }
    let wbSessionId =
      get().activeSessionIdByTab[tabId] ||
      runtimeSessionByTab.get(tabId)?.sessionId ||
      null;
    if (!wbSessionId) {
      wbSessionId = generateWorkbenchSessionId();
      set((state) => ({
        activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: wbSessionId },
      }));
    }

    const existingReady = (get().attachmentsByTab[tabId] || []).length;
    const existingActive = (get().pendingAttachmentsByTab[tabId] || []).filter(
      (p) => p.status !== 'error',
    ).length;
    const remainingSlots = Math.max(0, MAX_ATTACHMENTS_PER_TAB - existingReady - existingActive);
    if (remainingSlots <= 0) {
      toast.open({ content: `最多可同时附加 ${MAX_ATTACHMENTS_PER_TAB} 个文件，请先移除已有附件`, variant: 'warning' });
      return;
    }

    const acceptedFiles: File[] = [];
    for (const file of files) {
      if (file.size > MAX_UPLOAD_ATTACHMENT_BYTES) {
        toast.open({ content: `「${file.name}」超过 8MB 限制，已跳过`, variant: 'warning' });
        continue;
      }
      if (acceptedFiles.length >= remainingSlots) {
        toast.open({
          content: `最多可同时附加 ${MAX_ATTACHMENTS_PER_TAB} 个文件，已自动载入前 ${acceptedFiles.length} 个`,
          variant: 'warning',
        });
        break;
      }
      acceptedFiles.push(file);
    }
    if (acceptedFiles.length === 0) return;

    const stagedItems: Array<{ file: File; pending: WorkbenchPendingAttachment; controller: AbortController }> = [];
    for (const file of acceptedFiles) {
      const tempId = createTempAttachmentId();
      const isImage = isImageFilename(file.name, file.type);
      const isPdf = isPdfFilename(file.name, file.type);
      let previewUrl: string | undefined;
      if (isImage && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        try {
          previewUrl = URL.createObjectURL(file);
        } catch {
          previewUrl = undefined;
        }
      }
      const controller = new AbortController();
      activeAttachmentUploads.set(tempId, controller);
      pendingUploadFileByTempId.set(tempId, file);
      stagedItems.push({
        file,
        controller,
        pending: {
          tempId,
          filename: file.name,
          sizeBytes: file.size,
          mimeType: file.type || undefined,
          source: 'upload',
          status: 'reading',
          previewUrl,
          startedAt: Date.now(),
          isImage,
          isPdf,
        },
      });
    }

    // Show immediate millisecond-0 pending cards in the attachment tray.
    set((state) => {
      if (!state.openTabs.some((t) => t.tabId === tabId)) return state;
      return {
        pendingAttachmentsByTab: {
          ...state.pendingAttachmentsByTab,
          [tabId]: [
            ...(state.pendingAttachmentsByTab[tabId] || []),
            ...stagedItems.map((entry) => entry.pending),
          ],
        },
      };
    });

    const uploadOne = async (entry: (typeof stagedItems)[number]) => {
      const { file, pending, controller } = entry;
      try {
        const dataUrl = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          const onAbort = () => {
            try {
              reader.abort();
            } catch {
              // Ignore reader abort errors.
            }
            reject(new DOMException('Upload cancelled', 'AbortError'));
          };
          if (controller.signal.aborted) {
            onAbort();
            return;
          }
          controller.signal.addEventListener('abort', onAbort, { once: true });
          reader.onload = () => {
            controller.signal.removeEventListener('abort', onAbort);
            resolve(String(reader.result || ''));
          };
          reader.onerror = () => {
            controller.signal.removeEventListener('abort', onAbort);
            reject(new Error('读取本地文件失败'));
          };
          reader.readAsDataURL(file);
        });

        if (controller.signal.aborted) return;

        set((state) => ({
          pendingAttachmentsByTab: {
            ...state.pendingAttachmentsByTab,
            [tabId]: (state.pendingAttachmentsByTab[tabId] || []).map((item) =>
              item.tempId === pending.tempId ? { ...item, status: 'parsing' } : item,
            ),
          },
        }));

        const res = await parseWorkbenchUploadedFile(file.name, dataUrl, {
          wbSessionId: wbSessionId || undefined,
          appId: historyAppId(get().openTabs, tabId),
          signal: controller.signal,
        });

        if (controller.signal.aborted) {
          revokeObjectUrlSafe(pending.previewUrl);
          return;
        }

        activeAttachmentUploads.delete(pending.tempId);
        pendingUploadFileByTempId.delete(pending.tempId);

        set((state) => {
          if (!state.openTabs.some((t) => t.tabId === tabId)) {
            revokeObjectUrlSafe(pending.previewUrl);
            return state;
          }
          const stillPending = (state.pendingAttachmentsByTab[tabId] || []).some(
            (item) => item.tempId === pending.tempId,
          );
          if (!stillPending) {
            revokeObjectUrlSafe(pending.previewUrl);
            return state;
          }
          const nextPending = (state.pendingAttachmentsByTab[tabId] || []).filter(
            (item) => item.tempId !== pending.tempId,
          );
          const nextPreviews = { ...state.attachmentPreviewUrlById };
          if (pending.previewUrl) {
            nextPreviews[res.attachment.attachment_id] = pending.previewUrl;
          }
          return {
            pendingAttachmentsByTab: {
              ...state.pendingAttachmentsByTab,
              [tabId]: nextPending,
            },
            attachmentPreviewUrlById: nextPreviews,
            attachmentsByTab: {
              ...state.attachmentsByTab,
              [tabId]: [
                ...(state.attachmentsByTab[tabId] || []).slice(-(MAX_ATTACHMENTS_PER_TAB - 1)),
                res.attachment,
              ],
            },
          };
        });
      } catch (error) {
        activeAttachmentUploads.delete(pending.tempId);
        if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
          pendingUploadFileByTempId.delete(pending.tempId);
          revokeObjectUrlSafe(pending.previewUrl);
          return;
        }
        const message = error instanceof Error ? error.message : `解析「${file.name}」失败`;
        set((state) => ({
          pendingAttachmentsByTab: {
            ...state.pendingAttachmentsByTab,
            [tabId]: (state.pendingAttachmentsByTab[tabId] || []).map((item) =>
              item.tempId === pending.tempId
                ? { ...item, status: 'error', errorMessage: message }
                : item,
            ),
          },
        }));
      }
    };

    await Promise.allSettled(stagedItems.map(uploadOne));
  },

  attachLocalFile: async (tabId, localPath, source = 'download') => {
    const cleanPath = (localPath || '').trim();
    if (!cleanPath) return;
    bumpSessionNonce(tabId);
    if (get().sessionDetailLoadingByTab[tabId]) {
      set((state) => ({
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
      }));
    }

    const existingReady = (get().attachmentsByTab[tabId] || []).length;
    const existingActive = (get().pendingAttachmentsByTab[tabId] || []).filter(
      (p) => p.status !== 'error',
    ).length;
    if (existingReady + existingActive >= MAX_ATTACHMENTS_PER_TAB) {
      toast.open({ content: `最多可同时附加 ${MAX_ATTACHMENTS_PER_TAB} 个文件，请先移除已有附件`, variant: 'warning' });
      return;
    }

    const wbSessionId = get().activeSessionIdByTab[tabId] || runtimeSessionByTab.get(tabId)?.sessionId
      || generateWorkbenchSessionId();
    const tempId = createTempAttachmentId();
    const filename = extractFilenameFromPath(cleanPath);
    const controller = new AbortController();
    activeAttachmentUploads.set(tempId, controller);
    const pending: WorkbenchPendingAttachment = {
      tempId,
      filename,
      source,
      status: 'parsing',
      startedAt: Date.now(),
      isImage: isImageFilename(filename),
      isPdf: isPdfFilename(filename),
      localPath: cleanPath,
    };

    set((state) => {
      if (!state.openTabs.some((t) => t.tabId === tabId)) return state;
      return {
        activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: wbSessionId },
        pendingAttachmentsByTab: {
          ...state.pendingAttachmentsByTab,
          [tabId]: [...(state.pendingAttachmentsByTab[tabId] || []), pending],
        },
      };
    });

    try {
      const res = await parseWorkbenchLocalFile(cleanPath, source, {
        wbSessionId,
        appId: historyAppId(get().openTabs, tabId),
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      activeAttachmentUploads.delete(tempId);
      set((state) => {
        if (!state.openTabs.some((t) => t.tabId === tabId)) return state;
        const stillPending = (state.pendingAttachmentsByTab[tabId] || []).some(
          (item) => item.tempId === tempId,
        );
        if (!stillPending) return state;
        return {
          pendingAttachmentsByTab: {
            ...state.pendingAttachmentsByTab,
            [tabId]: (state.pendingAttachmentsByTab[tabId] || []).filter((item) => item.tempId !== tempId),
          },
          attachmentsByTab: {
            ...state.attachmentsByTab,
            [tabId]: [
              ...(state.attachmentsByTab[tabId] || []).slice(-(MAX_ATTACHMENTS_PER_TAB - 1)),
              res.attachment,
            ],
          },
        };
      });
    } catch (error) {
      activeAttachmentUploads.delete(tempId);
      if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
        return;
      }
      const message = error instanceof Error ? error.message : '读取文件失败';
      set((state) => ({
        pendingAttachmentsByTab: {
          ...state.pendingAttachmentsByTab,
          [tabId]: (state.pendingAttachmentsByTab[tabId] || []).map((item) =>
            item.tempId === tempId ? { ...item, status: 'error', errorMessage: message } : item,
          ),
        },
      }));
    }
  },

  cancelPendingAttachment: (tabId, tempId) => {
    const ctrl = activeAttachmentUploads.get(tempId);
    if (ctrl) {
      ctrl.abort();
      activeAttachmentUploads.delete(tempId);
    }
    pendingUploadFileByTempId.delete(tempId);
    set((state) => {
      const current = state.pendingAttachmentsByTab[tabId] || [];
      const target = current.find((item) => item.tempId === tempId);
      if (target) revokeObjectUrlSafe(target.previewUrl);
      return {
        pendingAttachmentsByTab: {
          ...state.pendingAttachmentsByTab,
          [tabId]: current.filter((item) => item.tempId !== tempId),
        },
      };
    });
  },

  retryPendingAttachment: async (tabId, tempId) => {
    const pending = (get().pendingAttachmentsByTab[tabId] || []).find((item) => item.tempId === tempId);
    if (!pending) return;
    const savedFile = pendingUploadFileByTempId.get(tempId);
    const localPath = pending.localPath;
    const source = pending.source;
    get().cancelPendingAttachment(tabId, tempId);
    if (savedFile) {
      await get().attachUploadedFiles(tabId, [savedFile]);
    } else if (localPath && (source === 'library' || source === 'download')) {
      await get().attachLocalFile(tabId, localPath, source);
    }
  },

  removeAttachment: (tabId, attachmentId) => {
    set((state) => {
      const nextPreviews = { ...state.attachmentPreviewUrlById };
      if (nextPreviews[attachmentId]) {
        revokeObjectUrlSafe(nextPreviews[attachmentId]);
        delete nextPreviews[attachmentId];
      }
      return {
        attachmentPreviewUrlById: nextPreviews,
        attachmentsByTab: {
          ...state.attachmentsByTab,
          [tabId]: (state.attachmentsByTab[tabId] || []).filter((a) => a.attachment_id !== attachmentId),
        },
      };
    });
  },

  clearTabMessages: (tabId) => {
    get().startNewAppSession(tabId);
  },

  loadAppSessionHistory: async (tabId, options = {}) => {
    if (!tabId) return;
    const appId = historyAppId(get().openTabs, tabId);
    const listNonce = bumpHistoryListNonce(tabId);
    const sessionNonceSnapshot = sessionLoadNonceByTab.get(tabId) || 0;
    const ownerGeneration = historyOwnerGeneration;
    set((state) => ({
      sessionHistoryLoadingByApp: { ...state.sessionHistoryLoadingByApp, [tabId]: true },
    }));
    try {
      const res = await fetchAppHistoryList(appId);
      if (ownerGeneration !== historyOwnerGeneration || historyListNonceByTab.get(tabId) !== listNonce) return;
      const sessions = Array.isArray(res.sessions) ? res.sessions : [];
      for (const [id, { detail }] of recentSessionDetails) {
        if (
          detail.session.app_id === appId &&
          !sessions.some((session) => session.wb_session_id === id && session.updated_at === detail.session.updated_at)
        ) {
          recentSessionDetails.delete(id);
        }
      }
      set((state) => ({
        sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: sessions },
        sessionHistoryLoadingByApp: { ...state.sessionHistoryLoadingByApp, [tabId]: false },
      }));
      const latest = sessions[0];
      const currentState = get();
      const shouldAutoLoad =
        options.autoLoadLatest !== false &&
        latest &&
        !explicitNewSessionTabs.has(tabId) &&
        !currentState.analyzingByTab[tabId] &&
        !currentState.activeSessionIdByTab[tabId] &&
        (currentState.messagesByTab[tabId] || []).length === 0 &&
        (currentState.attachmentsByTab[tabId] || []).length === 0 &&
        (currentState.pendingAttachmentsByTab[tabId] || []).length === 0 &&
        (sessionLoadNonceByTab.get(tabId) || 0) === sessionNonceSnapshot;
      if (shouldAutoLoad) {
        await get().selectAppSession(tabId, latest.wb_session_id, { silent: true });
      }
    } catch {
      if (ownerGeneration === historyOwnerGeneration && historyListNonceByTab.get(tabId) === listNonce) {
        set((state) => ({
          sessionHistoryLoadingByApp: { ...state.sessionHistoryLoadingByApp, [tabId]: false },
        }));
      }
    }
  },

  clearHistoryPreview: (tabId) => {
    if (!tabId) return;
    bumpSessionNonce(tabId);
    set((state) => ({
      sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
      previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
      sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
    }));
  },

  clearSessionDetailError: (tabId) => {
    if (!tabId) return;
    set((state) => ({
      sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
    }));
  },

  selectAppSession: async (tabId, wbSessionId, options = {}) => {
    if (!tabId || !wbSessionId || get().deletingSessionIds[wbSessionId]) return;
    const isRunningNow = Boolean(get().analyzingByTab[tabId]);
    const currentActiveId = get().activeSessionIdByTab[tabId];

    // Clicking the currently running session exits read-only preview back to the live turn.
    if (isRunningNow && currentActiveId === wbSessionId) {
      bumpSessionNonce(tabId);
      set((state) => ({
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
        previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
      }));
      return;
    }

    // Return to the hydrated session immediately if the user changes their mind while loading.
    if (
      !isRunningNow &&
      currentActiveId === wbSessionId &&
      !get().previewHistorySessionByTab[tabId] &&
      (get().messagesByTab[tabId] || []).length > 0
    ) {
      if (get().sessionDetailLoadingByTab[tabId] || get().sessionDetailErrorByTab[tabId]) {
        get().clearHistoryPreview(tabId);
      }
      return;
    }

    if (activeSessionDetailLoads.get(tabId)?.sessionId === wbSessionId) return;

    if (!isRunningNow) {
      const openTabIds = new Set(get().openTabs.map((t) => t.tabId));
      const attachedTab = Object.entries(get().activeSessionIdByTab).find(
        ([openTabId, sessionId]) =>
          openTabId !== tabId && openTabIds.has(openTabId) && sessionId === wbSessionId,
      );
      if (attachedTab) {
        if (!options.silent) get().focusWorkbenchTab(attachedTab[0]);
        return;
      }
    }

    const nonce = bumpSessionNonce(tabId);
    const ownerGeneration = historyOwnerGeneration;
    const isCurrentLoad = () =>
      ownerGeneration === historyOwnerGeneration && sessionLoadNonceByTab.get(tabId) === nonce;
    const summary = get().sessionHistoryByApp[tabId]?.find((session) => session.wb_session_id === wbSessionId);
    const cached = recentSessionDetails.get(wbSessionId);
    const cachedDetail =
      cached &&
      summary &&
      cached.expiresAt > Date.now() &&
      cached.detail.session.app_id === historyAppId(get().openTabs, tabId) &&
      cached.detail.session.updated_at === summary.updated_at
        ? cached.detail
        : null;
    const controller = cachedDetail ? null : new AbortController();
    let timedOut = false;
    let timeoutId: ReturnType<typeof setTimeout> | undefined;
    if (controller) {
      activeSessionDetailLoads.set(tabId, { sessionId: wbSessionId, controller });
      timeoutId = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, SESSION_HISTORY_TIMEOUT_MS);
    }
    if (!isRunningNow) {
      explicitNewSessionTabs.delete(tabId);
    }
    if (controller) {
      set((state) => ({
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: true },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
      }));
    }

    try {
      const detail = controller
        ? await fetchSessionDetailWithRetry(wbSessionId, controller.signal)
        : cachedDetail;
      controller?.signal.throwIfAborted();
      if (!detail || !isCurrentLoad() || !get().openTabs.some((t) => t.tabId === tabId)) return;
      if (controller) rememberSessionDetail(detail);
      const stillRunning = Boolean(get().analyzingByTab[tabId]);
      if (stillRunning) {
        // Show historical session in non-destructive read-only preview while background run continues.
        set((state) => ({
          sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
          sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
          previewHistorySessionByTab: {
            ...state.previewHistorySessionByTab,
            [tabId]: {
              session: detail.session,
              messages: detail.messages || [],
            },
          },
        }));
        return;
      }
      const agentId = detail.session.agent_id || DEFAULT_WORKBENCH_AGENT_ID;
      runtimeSessionByTab.set(tabId, { agentId, sessionId: detail.session.wb_session_id });
      saveRuntimeSession(tabId, agentId, detail.session.wb_session_id);
      set((state) => {
        const nextHistory = [
          detail.session,
          ...(state.sessionHistoryByApp[tabId] || []).filter(
            (s) => s.wb_session_id !== detail.session.wb_session_id,
          ),
        ]
          .sort((a, b) => b.updated_at - a.updated_at)
          .slice(0, WORKBENCH_HISTORY_LIMIT);
        const nextPreviews = cleanupTabPendingAttachments(
          state.pendingAttachmentsByTab[tabId],
          state.attachmentsByTab[tabId],
          state.attachmentPreviewUrlById,
        );
        return {
          sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
          sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
          previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
          activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: detail.session.wb_session_id },
          messagesByTab: { ...state.messagesByTab, [tabId]: detail.messages || [] },
          attachmentsByTab: { ...state.attachmentsByTab, [tabId]: [] },
          pendingAttachmentsByTab: { ...state.pendingAttachmentsByTab, [tabId]: [] },
          attachmentPreviewUrlById: nextPreviews,
          selectedAgentByTab: detail.session.agent_id
            ? { ...state.selectedAgentByTab, [tabId]: detail.session.agent_id }
            : state.selectedAgentByTab,
          sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: nextHistory },
        };
      });
    } catch (error) {
      if (!isCurrentLoad() || (controller?.signal.aborted && !timedOut)) return;
      const errMsg = timedOut
        ? '加载历史聊天记录超时，请重试'
        : (error instanceof Error ? error.message : '加载历史聊天记录失败');
      set((state) => ({
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: options.silent ? null : errMsg },
      }));
      if (!options.silent) {
        toast.open({
          content: errMsg,
          variant: 'error',
        });
      }
    } finally {
      clearTimeout(timeoutId);
      if (activeSessionDetailLoads.get(tabId)?.controller === controller) {
        activeSessionDetailLoads.delete(tabId);
      }
      if (isCurrentLoad() && get().sessionDetailLoadingByTab[tabId]) {
        set((state) => ({
          sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
        }));
      }
    }
  },

  startNewAppSession: (tabId) => {
    if (!tabId) return;
    if (get().analyzingByTab[tabId]) {
      toast.open({ content: '当前任务正在执行，请先停止后再开启新对话', variant: 'warning' });
      return;
    }
    bumpSessionNonce(tabId);
    explicitNewSessionTabs.add(tabId);
    stopRuntimeStream(tabId);
    const agentId = get().selectedAgentByTab[tabId] || DEFAULT_WORKBENCH_AGENT_ID;
    runtimeSessionByTab.delete(tabId);
    saveRuntimeSession(tabId, agentId, null);
    set((state) => {
      const nextPreviews = cleanupTabPendingAttachments(
        state.pendingAttachmentsByTab[tabId],
        state.attachmentsByTab[tabId],
        state.attachmentPreviewUrlById,
      );
      return {
        activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: null },
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
        previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
        messagesByTab: { ...state.messagesByTab, [tabId]: [] },
        attachmentsByTab: { ...state.attachmentsByTab, [tabId]: [] },
        pendingAttachmentsByTab: { ...state.pendingAttachmentsByTab, [tabId]: [] },
        attachmentPreviewUrlById: nextPreviews,
        undoAvailableByTab: { ...state.undoAvailableByTab, [tabId]: false },
      };
    });
  },

  deleteAppSession: async (tabId, wbSessionId) => {
    if (!tabId || !wbSessionId) return;
    if (get().deletingSessionIds[wbSessionId]) return;
    const isCurrent = get().activeSessionIdByTab[tabId] === wbSessionId;
    if (isCurrent && get().analyzingByTab[tabId]) {
      toast.open({ content: '正在执行中的对话无法删除，请先停止任务', variant: 'warning' });
      return;
    }
    set((state) => ({
      deletingSessionIds: { ...state.deletingSessionIds, [wbSessionId]: true },
    }));
    try {
      await historySaveQueue.get(wbSessionId)?.catch(() => undefined);
      await deleteWorkbenchSessionApi(wbSessionId);
      recentSessionDetails.delete(wbSessionId);
      for (const [loadingTabId, load] of activeSessionDetailLoads) {
        if (load.sessionId === wbSessionId) abortSessionDetailLoad(loadingTabId);
      }
      const remaining = (get().sessionHistoryByApp[tabId] || []).filter(
        (item) => item.wb_session_id !== wbSessionId,
      );
      const wasPreviewing = get().previewHistorySessionByTab[tabId]?.session.wb_session_id === wbSessionId;
      set((state) => {
        const nextDeleting = { ...state.deletingSessionIds };
        delete nextDeleting[wbSessionId];
        return {
          deletingSessionIds: nextDeleting,
          sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: remaining },
          ...(wasPreviewing
            ? { previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null } }
            : {}),
        };
      });
      toast.open({ content: '已删除该条聊天记录及对应会话文件', variant: 'success' });
      if (isCurrent) {
        if (remaining.length > 0) {
          void get().selectAppSession(tabId, remaining[0].wb_session_id, { silent: true });
        } else {
          get().startNewAppSession(tabId);
        }
      }
    } catch (error) {
      set((state) => {
        const nextDeleting = { ...state.deletingSessionIds };
        delete nextDeleting[wbSessionId];
        return { deletingSessionIds: nextDeleting };
      });
      toast.open({
        content: error instanceof Error ? error.message : '删除历史聊天记录失败',
        variant: 'error',
      });
    }
  },

  persistTabSession: async (tabId, app = null) => {
    const state = get();
    const messages = state.messagesByTab[tabId] || [];
    if (messages.length === 0) return;
    let wbSessionId =
      state.activeSessionIdByTab[tabId] ||
      runtimeSessionByTab.get(tabId)?.sessionId ||
      null;
    if (!wbSessionId) {
      wbSessionId = generateWorkbenchSessionId();
      set((prev) => ({
        activeSessionIdByTab: { ...prev.activeSessionIdByTab, [tabId]: wbSessionId },
      }));
    }
    const tab = state.openTabs.find((t) => t.tabId === tabId);
    const agentId =
      state.selectedAgentByTab[tabId] ||
      (app ? resolveEffectiveAgentId(app, state.preferences) : null) ||
      DEFAULT_WORKBENCH_AGENT_ID;
    const agentName =
      state.agents.find((a) => a.agent_id === agentId)?.name || '通用 AI 助手 · WorkPal';
    const refIds = state.referencedTabsByTab[tabId] || [];
    const referencedApps = refIds
      .map((id) => {
        const refTab = state.openTabs.find((t) => t.tabId === id);
        return refTab?.appId ? { app_id: refTab.appId, title: refTab.title } : null;
      })
      .filter((item): item is { app_id: string; title: string } => Boolean(item));
    const currentSessionId = wbSessionId;
    const ownerGeneration = historyOwnerGeneration;
    const previousSave = historySaveQueue.get(currentSessionId);
    const save = Promise.resolve(previousSave).catch(() => undefined).then(() => {
      if (ownerGeneration !== historyOwnerGeneration) throw new Error('Workbench history owner changed');
      return saveWorkbenchSessionSnapshotApi(currentSessionId, {
        app_id: historyAppId(get().openTabs, tabId),
        app_name: app?.name || tab?.title || tabId,
        agent_id: agentId,
        agent_name: agentName,
        referenced_apps: referencedApps,
        messages,
      });
    });
    historySaveQueue.set(currentSessionId, save);
    try {
      const saved = await save;
      if (ownerGeneration === historyOwnerGeneration) recentSessionDetails.delete(currentSessionId);
      set((prev) => {
        if (ownerGeneration !== historyOwnerGeneration || !prev.openTabs.some((openTab) => openTab.tabId === tabId)) return prev;
        const nextHistory = [
          saved.session,
          ...(prev.sessionHistoryByApp[tabId] || []).filter(
            (s) => s.wb_session_id !== saved.session.wb_session_id,
          ),
        ]
          .sort((a, b) => b.updated_at - a.updated_at)
          .slice(0, WORKBENCH_HISTORY_LIMIT);
        const sameSession =
          prev.activeSessionIdByTab[tabId] === currentSessionId && prev.messagesByTab[tabId] === messages;
        return {
          sessionHistoryByApp: { ...prev.sessionHistoryByApp, [tabId]: nextHistory },
          ...(sameSession
            ? {
                messagesByTab: {
                  ...prev.messagesByTab,
                  [tabId]: saved.messages,
                },
              }
            : {}),
        };
      });
    } catch {
      // Keep in-memory messages intact even if history persistence fails transiently.
    } finally {
      if (historySaveQueue.get(currentSessionId) === save) historySaveQueue.delete(currentSessionId);
    }
  },

  saveCompiledSkillFromPreview: async (tabId, app, payload, sourceMessageId) => {
    const tab = get().openTabs.find((t) => t.tabId === tabId);
    try {
      const res = await compileAutomationSkillApi({
        name: payload.name.trim(),
        display_name_zh: (payload.display_name_zh || payload.name).trim(),
        description: (payload.description || '').trim(),
        description_zh: (payload.description_zh || payload.description || '').trim(),
        display_name_en: payload.display_name_en?.trim(),
        description_en: payload.description_en?.trim(),
        agent_description: payload.agent_description?.trim(),
        ...(payload.skill_md_body?.trim() ? { skill_md_body: payload.skill_md_body.trim() } : {}),
        slug_base: payload.slug_base?.trim(),
        ...(payload.overwrite_slug ? { overwrite_slug: payload.overwrite_slug } : {}),
        trigger_policy: payload.trigger_policy,
        scope_policy: payload.scope_policy,
        source_type: payload.source_type,
        params_schema: payload.params_schema,
        app_id: historyAppId(get().openTabs, tabId),
        app_name: app?.name || tab?.title || '',
        page_url: payload.page_url || tab?.url || '',
        steps: payload.steps,
        ...(payload.export_config ? { export_config: payload.export_config } : {}),
      });
      const slug = res.skill.slug;
      set((state) => ({
        compiledSkills: [res.skill.manifest, ...state.compiledSkills.filter((s) => s.slug !== slug)],
        ...(sourceMessageId
          ? {
              messagesByTab: {
                ...state.messagesByTab,
                [tabId]: (state.messagesByTab[tabId] || []).map((m) =>
                  m.id === sourceMessageId ? { ...m, compiledSkillSlug: slug } : m,
                ),
              },
            }
          : {}),
      }));
      toast.open({ content: `已保存为标准可复用技能「${res.skill.manifest.name}」`, variant: 'success' });
      void get().persistTabSession(tabId, app);
      return slug;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '保存标准技能失败',
        variant: 'error',
      });
      return null;
    }
  },

  runAiAnalysis: async (tabId, app, userPrompt, options) => {
    const explicitSkill = options?.explicitSkill ?? null;
    const trimmed = userPrompt.trim();
    if (!trimmed && !explicitSkill) return;
    const state = get();
    if (
      state.analyzingByTab[tabId] ||
      state.sessionDetailLoadingByTab[tabId] ||
      state.sessionDetailErrorByTab[tabId] ||
      state.previewHistorySessionByTab[tabId]
    ) {
      return;
    }

    const effectivePrompt =
      trimmed || `请按照显式选定的技能「${explicitSkill?.name || ''}」在当前页面完成相应任务。`;

    const isNewSession = explicitNewSessionTabs.delete(tabId);
    bumpSessionNonce(tabId);
    const mode: WorkbenchExecMode = resolveEffectiveExecMode(tabId, app, get());
    const attachments = get().attachmentsByTab[tabId] || [];
    const mentionedApps = (options?.mentionAppIds ?? []).slice(0, 4).flatMap((appId) => {
      const item = [...get().personalApps, ...get().orgApps].find((candidate) => candidate.app_id === appId);
      return item ? [{ app_id: item.app_id, title: item.name }] : [];
    });
    const mentionedOpenTabs = extractMentionedOpenTabs(effectivePrompt, get().openTabs, tabId);
    const refIds = Array.from(new Set([
      ...(options?.mentionTabIds ?? []),
      ...(get().referencedTabsByTab[tabId] ?? []),
      ...mentionedOpenTabs.map((item) => item.tabId),
    ])).slice(0, 4);
    const prevMessages = get().messagesByTab[tabId] || [];

    const agentId =
      get().selectedAgentByTab[tabId] ||
      (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
      DEFAULT_WORKBENCH_AGENT_ID;
    const previousSession = runtimeSessionByTab.get(tabId);
    const wbSessionId =
      get().activeSessionIdByTab[tabId] ||
      (previousSession?.agentId === agentId ? previousSession.sessionId : null) ||
      (!isNewSession ? loadRuntimeSession(tabId, agentId) : null) ||
      generateWorkbenchSessionId();

    const userMsg: WorkbenchAssistantMessage = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'user',
      content: effectivePrompt,
      createdAt: Date.now(),
      mode,
      explicitSkill: explicitSkill ? { slug: explicitSkill.slug, name: explicitSkill.name } : null,
      attachments: attachments.map((a) => ({
        attachment_id: a.attachment_id,
        filename: a.filename,
        char_count: a.char_count,
        local_path: a.local_path,
        download_url: a.download_url,
        source: a.source,
      })),
    };

    set((state) => ({
      activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: wbSessionId },
      sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
      previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
      sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
      messagesByTab: {
        ...state.messagesByTab,
        [tabId]: [...prevMessages, userMsg],
      },
      attachmentsByTab: { ...state.attachmentsByTab, [tabId]: [] },
      attachmentPreviewUrlById: attachments.length > 0
        ? cleanupTabPendingAttachments(undefined, attachments, state.attachmentPreviewUrlById)
        : state.attachmentPreviewUrlById,
      automationRunByTab: {
        ...state.automationRunByTab,
        [tabId]: {
          status: 'running',
          currentLabel: explicitSkill
            ? `正在运行技能「${explicitSkill.name}」…`
            : '正在思考…',
          activeTargetTabId: tabId,
          trace: [],
          timeline: [],
          pendingApproval: null,
          startedAt: Date.now(),
          phase: explicitSkill ? 'acting' : 'thinking',
          phaseDetail: undefined,
          planOutline: [],
          streamingText: '',
          explicitSkillName: explicitSkill?.name || undefined,
          hasPageActivity: Boolean(explicitSkill),
        },
      },
    }));

    runtimeSessionByTab.set(tabId, { agentId, sessionId: wbSessionId });
    const controller = new AbortController();
    const streamEntry: RuntimeStream = { controller, wbSessionId };
    activeRuntimeStreams.set(tabId, streamEntry);
    set((state) => ({ analyzingByTab: { ...state.analyzingByTab, [tabId]: true } }));

    const wb = window.jiuwenDesktop?.workbench;
    let pageSnapshot: ElectronWorkbenchPageSnapshot | null = null;
    let capturedApis: ElectronWorkbenchCapturedApiSummary[] = [];
    try {
      if (wb?.inspectPage) {
        pageSnapshot = await wb.inspectPage(tabId, { disableAutoVisual: true, sameOriginOnly: true });
      }
      if (wb?.listApis) {
        const apiRes = await wb.listApis(tabId);
        capturedApis = apiRes?.apis || [];
      }
    } catch {
      // Proceed with minimal page context when desktop inspect is unavailable.
    }

    const referencedTabs: Array<{ app_id: string; tab_id?: string; title: string; snapshot?: ElectronWorkbenchPageSnapshot }> = [];
    for (const refId of refIds) {
      if (controller.signal.aborted) return;
      const refTab = get().openTabs.find((t) => t.tabId === refId);
      if (!refTab?.appId) continue;
      const reference: (typeof referencedTabs)[number] = { app_id: refTab.appId, title: refTab.title };
      if (refTab.tabId.startsWith('tab_')) reference.tab_id = refTab.tabId;
      try {
        const snap = await wb?.inspectPage?.(refId, { disableAutoVisual: true, sameOriginOnly: true });
        if (snap) reference.snapshot = snap;
      } catch {
        // Keep the user's selected target. The host verifies whether it can be read.
      }
      referencedTabs.push(reference);
    }

    await historySaveQueue.get(wbSessionId)?.catch(() => undefined);
    if (controller.signal.aborted) return;

    let streamedText = '';
    const streamTimeline: WorkbenchExecutionSpan[] = [];
    let hasStructuredToolSpans = false;
    let noteSpanSeq = 0;
    const closeActiveReasoningSpans = () => {
      const now = Date.now();
      for (const span of streamTimeline) {
        if (span.kind === 'reasoning' && span.status === 'running') {
          span.status = 'done';
          if (span.startedAt) span.durationMs = Math.max(0, now - span.startedAt);
        }
      }
    };
    let streamTextTimer: ReturnType<typeof setTimeout> | null = null;
    const flushStreamedTextToUi = (forceImmediate = false) => {
      const commit = () => {
        streamTextTimer = null;
        if (controller.signal.aborted || streamDone || streamError) return;
        const snapshotText = streamedText;
        const snapshotTimeline = streamTimeline.map((s) => ({ ...s }));
        set((state) => {
          const cur = state.automationRunByTab[tabId];
          if (!cur || cur.status === 'stopping') return state;
          const activeReasoning = snapshotTimeline.some((s) => s.kind === 'reasoning' && s.status === 'running');
          return {
            automationRunByTab: {
              ...state.automationRunByTab,
              [tabId]: {
                ...cur,
                streamingText: snapshotText,
                timeline: snapshotTimeline,
                ...(cur.status === 'running' && cur.phase === 'thinking'
                  ? snapshotText.trim()
                    ? { phase: 'responding', currentLabel: '正在回复…' }
                    : activeReasoning
                      ? { currentLabel: '深度思考中…' }
                      : {}
                  : {}),
              },
            },
          };
        });
      };
      if (forceImmediate) {
        if (streamTextTimer !== null) {
          clearTimeout(streamTextTimer);
          streamTextTimer = null;
        }
        commit();
        return;
      }
      if (streamTextTimer === null) {
        streamTextTimer = setTimeout(commit, 50);
      }
    };
    let streamStarted = false;
    let streamDone = false;
    let streamError = '';
    let streamErrorCode = '';
    let incompleteNotice = '';
    let browserUnavailable = false;
    let canCompileSkill: boolean | undefined;
    let pendingActivateTabId: string | null = null;
    let pendingActivateLabel = '';
    let resolvedAgentName = get().agents.find((a) => a.agent_id === agentId)?.name || '通用 AI 助手 · WorkPal';
    const streamTrace: WorkbenchStepTraceItem[] = [];
    let streamFillPlan: WorkbenchFillPlanItem[] = [];
    let streamRisks: Array<{ severity: 'high' | 'medium' | 'low'; title: string; detail: string; field_id?: string | null }> = [];
    let streamRequiresHumanSubmit = false;
    let streamExcel: WorkbenchExcelArtifact | null = null;
    const streamArtifacts = new Map<string, WorkbenchGenericArtifact>();
    const streamShots: WorkbenchScreenshotDeliverable[] = [];
    const streamCharts = new Map<string, NonNullable<WorkbenchAssistantMessage['pageTrend']>>();
    streamEntry.getDelivery = () => ({
      excelArtifact: streamExcel,
      artifacts: streamArtifacts.size > 0 ? [...streamArtifacts.values()] : undefined,
      screenshots: streamShots.length > 0 ? streamShots : undefined,
      analysisCharts: [...streamCharts].map(([datasetId, chart]) => ({ datasetId, chart })),
    });

    try {
      const currentTab = get().openTabs.find((tab) => tab.tabId === tabId);
      await streamWorkbenchRuntimeTurnApi(
        {
          wb_session_id: wbSessionId,
          ...(currentTab?.tabId.startsWith('tab_') ? { context_tab_id: currentTab.tabId } : {}),
          app_id: historyAppId(get().openTabs, tabId),
          app_name: app?.name || get().openTabs.find((t) => t.tabId === tabId)?.title || tabId,
          agent_id: agentId,
          mode,
          user_prompt: effectivePrompt,
          ...(explicitSkill?.slug ? { explicit_skill_slug: explicitSkill.slug } : {}),
          page_snapshot: pageSnapshot,
          captured_apis: capturedApis,
          referenced_tabs: referencedTabs,
          mentioned_apps: mentionedApps,
          attachments,
        },
        (frame) => {
          if (controller.signal.aborted || streamDone || streamError) return;
          if (frame.event === 'turn.started') {
            streamStarted = true;
            browserUnavailable = frame.data.browser_unavailable === true;
            saveRuntimeSession(tabId, agentId, wbSessionId);
            if (typeof frame.data.turn_id === 'string') streamEntry.turnId = frame.data.turn_id;
            if (typeof frame.data.agent_name === 'string' && frame.data.agent_name) {
              resolvedAgentName = frame.data.agent_name;
            }
          } else if (frame.event === 'reasoning.delta') {
            streamStarted = true;
            const delta = String(frame.data.delta || '');
            const spanId = String(frame.data.span_id || 'reason_1');
            if (delta) {
              let target = streamTimeline.find((s) => s.id === spanId && s.kind === 'reasoning');
              if (!target) {
                closeActiveReasoningSpans();
                target = {
                  id: spanId,
                  kind: 'reasoning',
                  status: 'running',
                  content: '',
                  startedAt: Date.now(),
                };
                streamTimeline.push(target);
              }
              if ((target.content || '').length < 4000) {
                target.content = ((target.content || '') + delta).slice(0, 4000);
              }
              flushStreamedTextToUi(false);
            }
          } else if (frame.event === 'tool.start') {
            streamStarted = true;
            hasStructuredToolSpans = true;
            closeActiveReasoningSpans();
            const pendingNote = streamedText.trim();
            if (pendingNote) {
              noteSpanSeq += 1;
              streamTimeline.push({
                id: `note_${noteSpanSeq}`,
                kind: 'note',
                status: 'done',
                content: pendingNote.slice(0, 1200),
              });
              streamedText = '';
            }
            const spanId = String(frame.data.span_id || `tool_${streamTimeline.length + 1}`);
            const toolName = String(frame.data.tool_name || '').trim();
            const toolKindRaw = String(frame.data.kind || 'tool').trim();
            const toolKind: 'browser' | 'mcp' | 'tool' =
              toolKindRaw === 'browser' || toolKindRaw === 'mcp' ? toolKindRaw : 'tool';
            const label = String(frame.data.label || toolName || '执行工具');
            const argsPreview = typeof frame.data.args_preview === 'string' ? frame.data.args_preview : undefined;
            const args = typeof frame.data.args === 'string' ? frame.data.args : undefined;
            const pageActivity = frame.data.page_activity === true;
            streamTimeline.push({
              id: spanId,
              kind: 'tool',
              status: 'running',
              toolName,
              toolKind,
              label,
              channel: resolveWorkbenchStepChannel(toolName),
              argsPreview,
              args,
              startedAt: Date.now(),
            });
            const snapshotTimeline = streamTimeline.map((s) => ({ ...s }));
            if (streamTextTimer !== null) {
              clearTimeout(streamTextTimer);
              streamTextTimer = null;
            }
            set((state) => {
              const cur = state.automationRunByTab[tabId];
              if (!cur || cur.status === 'stopping') return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    streamingText: '',
                    currentLabel: label,
                    phase: 'acting',
                    hasPageActivity: cur.hasPageActivity || pageActivity,
                    timeline: snapshotTimeline,
                  },
                },
              };
            });
          } else if (frame.event === 'tool.end') {
            streamStarted = true;
            const spanId = String(frame.data.span_id || '');
            const statusRaw = String(frame.data.status || 'done');
            const status: WorkbenchExecutionSpan['status'] = statusRaw === 'error' ? 'error' : 'done';
            const durationMs = typeof frame.data.duration_ms === 'number' ? frame.data.duration_ms : undefined;
            const resultPreview = typeof frame.data.result_preview === 'string' ? frame.data.result_preview : undefined;
            const result = typeof frame.data.result === 'string' ? frame.data.result : undefined;
            const target =
              streamTimeline.find((s) => s.id === spanId && s.kind === 'tool') ||
              [...streamTimeline].reverse().find((s) => s.kind === 'tool' && s.status === 'running');
            if (target) {
              target.status = status;
              if (durationMs !== undefined) target.durationMs = durationMs;
              else if (target.startedAt) target.durationMs = Math.max(0, Date.now() - target.startedAt);
              if (resultPreview) target.resultPreview = resultPreview;
              if (result) target.result = result;
            }
            flushStreamedTextToUi(true);
          } else if (frame.event === 'text.delta') {
            streamStarted = true;
            const delta = String(frame.data.delta || '');
            if (delta) {
              closeActiveReasoningSpans();
              streamedText += delta;
              flushStreamedTextToUi(false);
            }
          } else if (frame.event === 'text.final') {
            streamStarted = true;
            closeActiveReasoningSpans();
            if (typeof frame.data.text === 'string') {
              streamedText = frame.data.text;
              flushStreamedTextToUi(true);
            }
          } else if (frame.event === 'step.trace') {
            streamStarted = true;
            const traceType = String(frame.data.type || '').trim();
            const item: WorkbenchStepTraceItem = {
              step: Number(frame.data.step || streamTrace.length + 1),
              type: traceType,
              label: String(frame.data.label || '执行步骤'),
              channel: resolveWorkbenchStepChannel(traceType),
              status: (frame.data.status as WorkbenchStepTraceItem['status']) || 'done',
              result: typeof frame.data.summary === 'string' ? frame.data.summary : undefined,
              locator: frame.data.locator && typeof frame.data.locator === 'object'
                ? frame.data.locator as WorkbenchStepTraceItem['locator']
                : undefined,
            };
            streamTrace.push(item);
            if (!hasStructuredToolSpans) {
              closeActiveReasoningSpans();
              const pendingNote = streamedText.trim();
              if (pendingNote) {
                noteSpanSeq += 1;
                streamTimeline.push({
                  id: `note_${noteSpanSeq}`,
                  kind: 'note',
                  status: 'done',
                  content: pendingNote.slice(0, 1200),
                });
                streamedText = '';
              }
              streamTimeline.push({
                id: `step_${item.step}_${streamTimeline.length + 1}`,
                kind: 'tool',
                status: item.status === 'error' ? 'error' : item.status === 'skipped' ? 'skipped' : 'done',
                toolName: traceType,
                toolKind: traceType.startsWith('browser_') ? 'browser' : 'tool',
                label: item.label,
                channel: item.channel,
                resultPreview: item.result,
                result: item.result,
              });
            }
            const snapshotTimeline = streamTimeline.map((s) => ({ ...s }));
            set((state) => {
              const cur = state.automationRunByTab[tabId];
              if (!cur) return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    streamingText: streamedText,
                    currentLabel: item.label,
                    phase: 'acting',
                    hasPageActivity: true,
                    trace: [...streamTrace],
                    timeline: snapshotTimeline,
                  },
                },
              };
            });
          } else if (frame.event === 'ui.fill_plan') {
            streamStarted = true;
            if (Array.isArray(frame.data.fill_plan)) {
              streamFillPlan = frame.data.fill_plan as WorkbenchFillPlanItem[];
            }
            if (Array.isArray(frame.data.risk_findings)) {
              streamRisks = frame.data.risk_findings as typeof streamRisks;
            }
            streamRequiresHumanSubmit = Boolean(frame.data.requires_human_submit);
          } else if (frame.event === 'ui.screenshot' && typeof frame.data.image_data_url === 'string') {
            streamStarted = true;
            streamShots.push({
              dataUrl: frame.data.image_data_url,
              title: String(frame.data.caption || '页面截图'),
              url: String(frame.data.page_url || ''),
              capturedAt: Number(frame.data.captured_at || Date.now()),
            });
          } else if ((frame.event === 'ui.trend' || frame.event === 'ui.chart') && typeof frame.data.dataset_id === 'string') {
            const chart = frame.data.chart as WorkbenchAssistantMessage['pageTrend'];
            const hasPoints = Boolean(chart && Array.isArray(chart.points) && chart.points.length > 0);
            const hasCategories = Boolean(chart && Array.isArray(chart.categories) && chart.categories.length > 0);
            if (chart && (hasPoints || hasCategories)) {
              streamStarted = true;
              streamCharts.set(frame.data.dataset_id, chart);
            }
          } else if (frame.event === 'ui.artifact') {
            streamStarted = true;
            const excel = frame.data.excel_artifact as WorkbenchExcelArtifact | undefined;
            const path = typeof frame.data.file_path === 'string' ? frame.data.file_path : excel?.file_path;
            if (excel && path && !streamExcel) {
              streamExcel = excel;
              streamArtifacts.delete(path);
            } else if (path && path !== streamExcel?.file_path) {
              const ref = frame.data.report_ref as { dataset_id?: unknown; format?: unknown } | undefined;
              const reportFormat: 'xlsx' | 'docx' | 'pptx' | null =
                ref?.format === 'xlsx' || ref?.format === 'docx' || ref?.format === 'pptx'
                  ? ref.format
                  : null;
              const reportRef = ref && typeof ref.dataset_id === 'string' && reportFormat
                ? { dataset_id: ref.dataset_id, format: reportFormat, session_id: wbSessionId }
                : undefined;
              streamArtifacts.set(path, {
                kind: (frame.data.kind as WorkbenchGenericArtifact['kind']) || 'file',
                filename: String(frame.data.filename || '交付文件'),
                file_path: path,
                size_bytes: typeof frame.data.size_bytes === 'number' ? frame.data.size_bytes : undefined,
                summary: typeof frame.data.summary === 'string' ? frame.data.summary : undefined,
                can_archive: frame.data.can_archive !== false,
                report_ref: reportRef,
              });
            }
          } else if (frame.event === 'browser.open.requested') {
            const openingId = frame.data.opening_id;
            const turnId = frame.data.turn_id;
            if (typeof openingId !== 'string' || typeof turnId !== 'string' || turnId !== streamEntry.turnId
                || frame.data.wb_session_id !== wbSessionId) return;
            set((state) => {
              const cur = state.automationRunByTab[tabId];
              if (!cur || cur.status === 'stopping') return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    phase: 'acting',
                    hasPageActivity: true,
                    currentLabel: '正在打开目标页面…',
                  },
                },
              };
            });
            const target = frame.data.target as { kind?: unknown; app_id?: unknown; url?: unknown; origin?: unknown } | null;
            const timeoutMs = typeof frame.data.timeout_ms === 'number' && frame.data.timeout_ms > 0
              ? Math.min(frame.data.timeout_ms, 45_000) : 45_000;
            const openController = new AbortController();
            const signal = openController.signal;
            const abortOpen = () => openController.abort();
            if (controller.signal.aborted) abortOpen();
            else controller.signal.addEventListener('abort', abortOpen, { once: true });
            const timeoutHandle = setTimeout(abortOpen, timeoutMs);
            void (async () => {
              let openedId: string | undefined;
              let displayLabel = '';
              let error: 'TAB_OPEN_FAILED' | 'AMBIGUOUS_TAB' | 'DESKTOP_REQUIRED' = 'TAB_OPEN_FAILED';
              try {
                try {
                  if (signal.aborted) return;
                  if (!window.jiuwenDesktop?.workbench) {
                    error = 'DESKTOP_REQUIRED';
                  } else if (target?.kind === 'app' && typeof target.app_id === 'string') {
                    const state = get();
                    const targetApp = [...state.personalApps, ...state.orgApps].find((item) => item.app_id === target.app_id);
                    const matches = state.openTabs.filter((item) => item.appId === target.app_id && item.authStatus !== 'sandbox');
                    if (!frame.data.new_tab && matches.length > 1) error = 'AMBIGUOUS_TAB';
                    else if (targetApp) {
                      openedId = await get().openApp(targetApp, {
                        forceMode: 'embedded', background: true, navigateToPage: false, newTab: frame.data.new_tab === true, signal,
                      });
                      if (openedId) displayLabel = targetApp.name;
                    }
                  } else if (target?.kind === 'url' && typeof target.url === 'string') {
                    const parsedTargetUrl = new URL(target.url);
                    if (
                      ['http:', 'https:'].includes(parsedTargetUrl.protocol)
                      && !parsedTargetUrl.username
                      && !parsedTargetUrl.password
                      && parsedTargetUrl.origin === target.origin
                    ) {
                      const newTabId = get().openBlankTab(true);
                      if (await get().navigateTab(newTabId, parsedTargetUrl.href, true, signal)) {
                        openedId = newTabId;
                        displayLabel = parsedTargetUrl.hostname;
                      }
                    }
                  }
                } catch {
                  // Report a bounded action failure to the active Workbench turn.
                }
                if (openedId && !signal.aborted) {
                  const tabTitle = get().openTabs.find((item) => item.tabId === openedId)?.title || displayLabel;
                  if (frame.data.activate === true) {
                    pendingActivateTabId = openedId;
                    pendingActivateLabel = tabTitle;
                  } else if (tabTitle) {
                    toast.open({ content: i18n.t('workbenchTabs.openedInBackground', { title: tabTitle }), variant: 'info' });
                  }
                }
                if (!signal.aborted) {
                  await submitWorkbenchTabOpenApi({
                    wb_session_id: wbSessionId, turn_id: turnId, opening_id: openingId,
                    ...(openedId ? { tab_id: openedId } : { error }),
                  }, signal);
                }
              } finally {
                clearTimeout(timeoutHandle);
                controller.signal.removeEventListener('abort', abortOpen);
              }
            })().catch(() => {});
          } else if (frame.event === 'approval.required') {
            streamStarted = true;
            const approvalId = String(frame.data.approval_id || '');
            const label = String(frame.data.label || '高危操作');
            const reason = String(frame.data.reason || '命中高危提交护栏，请人工确认');
            const actionType = (String(frame.data.action_type || 'click') as WorkbenchStepAction['type']);
            set((state) => {
              const cur = state.automationRunByTab[tabId];
            if (!cur || cur.status === 'stopping') return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    status: 'waiting_approval',
                    phase: 'waiting_approval',
                    hasPageActivity: true,
                    currentLabel: `等待人工确认：${label}`,
                    pendingApproval: {
                      tabId,
                      targetTabId: tabId,
                      action: { type: actionType, label, high_risk: true, reason },
                      targetText: label,
                      pageUrl: pageSnapshot?.url || '',
                      reason,
                      runtimeApprovalId: approvalId,
                      runtimeTurnId: String(frame.data.turn_id || streamEntry.turnId || ''),
                      runtimeSessionId: String(frame.data.wb_session_id || wbSessionId),
                    },
                  },
                },
              };
            });
          } else if (frame.event === 'turn.done') {
            streamDone = true;
            if (typeof frame.data.can_compile_skill === 'boolean') canCompileSkill = frame.data.can_compile_skill;
          } else if (frame.event === 'turn.incomplete') {
            streamDone = true;
            incompleteNotice = String(frame.data.message || '本轮未全部完成，可在当前会话继续。');
          } else if (frame.event === 'turn.error') {
            streamErrorCode = String(frame.data.code || '');
            streamError = String(frame.data.message || '应用中心协同执行失败');
          }
        },
        controller.signal,
      );
    } catch (err) {
      if (!streamDone && !streamError) {
        streamErrorCode = err instanceof WorkbenchApiError ? err.code : '';
        streamError = err instanceof Error ? err.message : '应用中心协同执行中断';
      }
    } finally {
      if (streamTextTimer !== null) {
        clearTimeout(streamTextTimer);
        streamTextTimer = null;
      }
      if (activeRuntimeStreams.get(tabId)?.controller === controller) activeRuntimeStreams.delete(tabId);
    }
    if (controller.signal.aborted) return;
    const sessionUnavailable = !streamStarted && streamErrorCode === 'WORKBENCH_SESSION_UNAVAILABLE';
    if (sessionUnavailable) {
      runtimeSessionByTab.delete(tabId);
      saveRuntimeSession(tabId, agentId, null);
    }
    const failure = streamError || (!streamDone ? '应用中心协同执行中断' : '');
    const terminalNotice = failure || incompleteNotice;
    const turnOutcome = streamErrorCode === 'TURN_CANCELLED' ? 'cancelled'
      : failure ? 'failed' : incompleteNotice ? 'incomplete' : 'completed';
    const resultText = [
      browserUnavailable ? i18n.t('workbenchTrace.browserUnavailable') : '',
      streamedText.trim(),
      terminalNotice,
    ].filter(Boolean).join('\n\n');
    const finalizedTimeline: WorkbenchExecutionSpan[] = streamTimeline.map((span) => {
      if (span.status !== 'running') return { ...span };
      const now = Date.now();
      return {
        ...span,
        status: turnOutcome === 'failed' ? 'error' : turnOutcome === 'completed' ? 'done' : 'skipped',
        durationMs: span.durationMs ?? (span.startedAt ? Math.max(0, now - span.startedAt) : undefined),
      };
    });
    const assistantMsg: WorkbenchAssistantMessage = {
      id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'assistant',
      content: resultText || '已完成当前应用中心协同任务。',
      error: Boolean(failure),
      errorCode: streamErrorCode || undefined,
      turnOutcome,
      createdAt: Date.now(),
      mode,
      agentName: resolvedAgentName,
      riskFindings: streamRisks,
      fillPlan: streamFillPlan,
      fillPlanGuard: pageSnapshot?.fillGuard,
      fillAppliedCount: null,
      requiresHumanSubmit: streamRequiresHumanSubmit,
      stepTrace: streamErrorCode === 'TURN_CANCELLED'
        ? streamTrace.map((step) => step.status === 'running' || step.status === 'waiting_approval'
          ? { ...step, status: 'skipped', result: i18n.t('workbenchTrace.canceled') }
          : step)
        : streamTrace,
      timeline: finalizedTimeline.length > 0 ? finalizedTimeline : undefined,
      canCompileSkill: terminalNotice ? false : canCompileSkill,
      ...streamEntry.getDelivery(),
    };
    const { aiDrawerOpen, aiDrawerPeek, aiDrawerYieldedForRun, activeTabId } = get();
    const resultHidden = !aiDrawerOpen || aiDrawerPeek || aiDrawerYieldedForRun || activeTabId !== tabId;
    set((state) => {
      const nextRuns = { ...state.automationRunByTab };
      delete nextRuns[tabId];
      return {
        activeSessionIdByTab: sessionUnavailable
          ? { ...state.activeSessionIdByTab, [tabId]: null }
          : state.activeSessionIdByTab,
        analyzingByTab: { ...state.analyzingByTab, [tabId]: false },
        automationRunByTab: nextRuns,
        messagesByTab: {
          ...state.messagesByTab,
          [tabId]: [...(state.messagesByTab[tabId] || []), assistantMsg],
        },
      };
    });
    if (!sessionUnavailable) void get().persistTabSession(tabId, app);
    if (resultHidden) {
      toast.open({
        content: i18n.t(`workbenchTrace.completion.${turnOutcome}`),
        variant: turnOutcome === 'failed' ? 'error' : turnOutcome === 'incomplete' ? 'warning'
          : turnOutcome === 'cancelled' ? 'info' : 'success',
        duration: turnOutcome === 'completed' ? 3 : 5,
        testId: 'workbench-turn-completion-toast',
        dataVariant: turnOutcome,
        actions: [{
          label: i18n.t('workbenchTrace.viewResult'),
          onClick: () => {
            if (!get().openTabs.some((item) => item.tabId === tabId)) return;
            get().focusWorkbenchTab(tabId);
            get().clearHistoryPreview(tabId);
            get().setAiDrawerOpen(true);
          },
        }],
      });
    }
    if (
      pendingActivateTabId
      && streamDone
      && !failure
      && get().activeTabId === tabId
      && get().openTabs.some((item) => item.tabId === pendingActivateTabId)
    ) {
      get().setActiveTabId(pendingActivateTabId);
      if (pendingActivateLabel && !resultHidden) {
        toast.open({
          content: i18n.t('workbenchTabs.switchedToOpenedTab', { title: pendingActivateLabel }),
          variant: 'info',
        });
      }
    }
  },

  abortTabAutomation: (tabId) => {
    const run = get().automationRunByTab[tabId];
    const stream = activeRuntimeStreams.get(tabId);
    if (!run || !stream || run.status === 'stopping') return;

    if (stream.turnId) {
      set((state) => ({
        automationRunByTab: {
          ...state.automationRunByTab,
          [tabId]: { ...run, status: 'stopping', currentLabel: '正在中止应用中心执行…' },
        },
      }));
      void cancelWorkbenchRuntimeTurnApi(stream.wbSessionId, stream.turnId).catch((err) => {
        if (activeRuntimeStreams.get(tabId) !== stream) return;
        set((state) => ({
          automationRunByTab: { ...state.automationRunByTab, [tabId]: run },
        }));
        toast.open({
          content: err instanceof Error ? err.message : '暂未确认中止，请稍后重试',
          variant: 'error',
        });
      });
      return;
    }

    const delivery = stream.getDelivery?.();
    stopRuntimeStream(tabId);
    set((state) => {
      const nextRuns = { ...state.automationRunByTab };
      delete nextRuns[tabId];
      return {
        analyzingByTab: { ...state.analyzingByTab, [tabId]: false },
        automationRunByTab: nextRuns,
        messagesByTab: {
          ...state.messagesByTab,
          [tabId]: [...(state.messagesByTab[tabId] || []), {
            id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
            role: 'assistant',
            content: run.trace.length > 0 ? '已中止当前协同执行。' : '已停止本次回复。',
            createdAt: Date.now(),
            canCompileSkill: false,
            turnOutcome: 'cancelled',
            stepTrace: run.trace,
            ...delivery,
          }],
        },
      };
    });
    void get().persistTabSession(tabId);
  },

  handleAutomationInterrupt: (payload) => {
    if (!payload?.tabId) return;
    if (skillAbortHandlers.has(payload.tabId)) {
      get().abortTabSkillRun(payload.tabId);
      return;
    }
    const owner = Object.entries(get().automationRunByTab).find(
      ([tabId, run]) => tabId === payload.tabId || run.activeTargetTabId === payload.tabId,
    );
    if (owner) get().abortTabAutomation(owner[0]);
  },

  resolveTabApproval: async (tabId, decision) => {
    const pending = get().automationRunByTab[tabId]?.pendingApproval;
    if (!pending?.runtimeApprovalId || !pending.runtimeSessionId || !pending.runtimeTurnId) return;
    try {
      await submitWorkbenchRuntimeApprovalApi({
        wb_session_id: pending.runtimeSessionId,
        approval_id: pending.runtimeApprovalId,
        turn_id: pending.runtimeTurnId,
        decision,
      });
    } catch (err) {
      toast.open({
        content: err instanceof Error ? err.message : '提交高危审批决定失败',
        variant: 'error',
      });
      return;
    }
    set((state) => {
      const run = state.automationRunByTab[tabId];
      if (run?.pendingApproval !== pending || run.status === 'stopping') return state;
      return {
        automationRunByTab: {
          ...state.automationRunByTab,
          [tabId]: {
            ...run,
            status: 'running',
            phase: 'acting',
            currentLabel: decision === 'abort' ? '已拒绝本次操作' : '已提交审批，继续协同执行…',
            pendingApproval: null,
          },
        },
      };
    });
  },

  applyFillPlanToTab: async (tabId, app, messageId, plan) => {
    if (get().analyzingByTab[tabId]) return;
    const mode: WorkbenchExecMode = resolveEffectiveExecMode(tabId, app, get());
    if (mode !== 'guided_auto') {
      toast.open({ content: '当前为「只读建议」模式，请先切换为「自动操作」后再填入表单', variant: 'warning' });
      return;
    }
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.applyFillPlan) {
      toast.open({ content: '自动填表需在启元桌面客户端内置标签中运行', variant: 'warning' });
      return;
    }
    const message = get().messagesByTab[tabId]?.find((entry) => entry.id === messageId);
    if (!message?.fillPlanGuard) {
      toast.open({ content: i18n.t('workbenchWriteSafety.staleForm'), variant: 'warning' });
      return;
    }
    try {
      const result = await wb.applyFillPlan(
        tabId,
        plan.map((item) => ({
          fieldId: item.field_id,
          value: item.value,
          sourceReason: item.source_reason,
        })),
        mode,
        message.fillPlanGuard,
      );
      set((state) => ({
        undoAvailableByTab: { ...state.undoAvailableByTab, [tabId]: result.undoAvailable },
        messagesByTab: {
          ...state.messagesByTab,
          [tabId]: (state.messagesByTab[tabId] || []).map((msg) =>
            msg.id === messageId ? { ...msg, fillAppliedCount: result.appliedCount } : msg,
          ),
        },
      }));
      void get().persistTabSession(tabId, app);
      const tab = get().openTabs.find((t) => t.tabId === tabId);
      const agentId =
        get().selectedAgentByTab[tabId] ||
        (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
        DEFAULT_WORKBENCH_AGENT_ID;
      void recordWorkbenchAuditLog({
        action: 'apply_fill_plan',
        app_id: historyAppId(get().openTabs, tabId),
        agent_id: agentId,
        mode,
        page_url: tab?.url || '',
        detail: {
          applied_count: result.appliedCount,
          skipped_count: result.skipped.length,
          submit_guard_highlighted: result.submitGuardHighlighted,
        },
      }).catch(() => {});
      toast.open({
        content:
          result.appliedCount > 0
            ? `已自动填入 ${result.appliedCount} 个字段（蓝色高亮标出，高危提交按钮已拦截）`
            : '未能匹配到可填写的页面字段',
        variant: result.appliedCount > 0 ? 'success' : 'warning',
      });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '自动填表执行失败',
        variant: 'error',
      });
    }
  },

  undoTabLastFill: async (tabId, app) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.undoLastFill) return;
    try {
      const res = await wb.undoLastFill(tabId);
      set((state) => ({
        undoAvailableByTab: { ...state.undoAvailableByTab, [tabId]: res.undoAvailable },
      }));
      const tab = get().openTabs.find((t) => t.tabId === tabId);
      const agentId =
        get().selectedAgentByTab[tabId] ||
        (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
        DEFAULT_WORKBENCH_AGENT_ID;
      void recordWorkbenchAuditLog({
        action: 'undo_last_fill',
        app_id: historyAppId(get().openTabs, tabId),
        agent_id: agentId,
        mode: get().execModeByTab[tabId] || 'guided_auto',
        page_url: tab?.url || '',
        detail: { restored_count: res.restoredCount },
      }).catch(() => {});
      toast.open({
        content: res.restoredCount > 0 ? `已一键撤销并恢复 ${res.restoredCount} 个表单字段` : '没有可撤销的填表记录',
        variant: res.restoredCount > 0 ? 'success' : 'info',
      });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : '撤销填表失败',
        variant: 'error',
      });
    }
  },

  handleDownloadCompleted: (payload) => {
    if (!payload?.path) return;
    set({
      recentDownload: {
        filename: payload.filename || 'download',
        path: payload.path,
        url: payload.url || '',
        totalBytes: payload.totalBytes || 0,
        completedAt: payload.completedAt || Date.now(),
        archivedLibraryPath: null,
      },
    });
  },

  dismissRecentDownload: () => set({ recentDownload: null }),

  archiveRecentDownloadToLibrary: async (appName) => {
    const current = get().recentDownload;
    if (!current || get().archivingDownload) return;
    set({ archivingDownload: true });
    try {
      const res = await archiveWorkbenchDownloadToLibrary({
        source_path: current.path,
        target_dir: '工作台下载',
        app_name: appName || '',
      });
      set({
        archivingDownload: false,
        recentDownload: { ...current, archivedLibraryPath: res.item.path },
      });
      toast.open({ content: `已归档至资料库：${res.item.path}`, variant: 'success' });
    } catch (error) {
      set({ archivingDownload: false });
      toast.open({
        content: error instanceof Error ? error.message : '存入资料库失败',
        variant: 'error',
      });
    }
  },

  attachRecentDownloadToAi: async () => {
    const { recentDownload, activeTabId } = get();
    if (!recentDownload || !activeTabId) return;
    set({ aiDrawerOpen: true });
    void get().loadAgents();
    await get().attachLocalFile(activeTabId, recentDownload.path, 'download');
  },

  popoutTab: async (tabId) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb) return;
    await wb.popout(tabId);
    set((state) => {
      const nextTabs = state.openTabs.map((t) => (t.tabId === tabId ? { ...t, embedded: false } : t));
      const remainingEmbedded = nextTabs.filter((t) => t.embedded);
      return {
        openTabs: nextTabs,
        activeTabId:
          state.activeTabId === tabId
            ? (remainingEmbedded.length > 0 ? remainingEmbedded[remainingEmbedded.length - 1].tabId : null)
            : state.activeTabId,
      };
    });
  },

  dockTab: async (tabId) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb) return;
    await wb.dock(tabId);
    set((state) => ({
      openTabs: state.openTabs.map((t) => (t.tabId === tabId ? { ...t, embedded: true } : t)),
      activeTabId: tabId,
    }));
  },

  reloadTab: async (tabId) => {
    await window.jiuwenDesktop?.workbench?.reload(tabId);
  },

  goBackTab: async (tabId) => {
    await window.jiuwenDesktop?.workbench?.goBack(tabId);
  },

  goForwardTab: async (tabId) => {
    await window.jiuwenDesktop?.workbench?.goForward(tabId);
  },

  hideAllEmbeddedViews: async () => {
    try {
      await window.jiuwenDesktop?.workbench?.hideAll();
    } catch {
      // Ignore if desktop host is absent.
    }
  },

  pushOverlay: async () => {
    const { overlayCount, activeTabId } = get();
    const nextCount = overlayCount + 1;
    if (overlayCount === 0 && activeTabId && isElectronWorkbenchAvailable()) {
      const wb = window.jiuwenDesktop?.workbench;
      if (wb) {
        const thumb = await Promise.race<string | null>([
          wb.captureThumbnail(activeTabId).catch(() => null),
          new Promise<null>((resolve) => window.setTimeout(() => resolve(null), 350)),
        ]);
        await wb.hideAll().catch(() => {});
        set((state) => ({
          overlayCount: nextCount,
          thumbnailByTabId: thumb
            ? { ...state.thumbnailByTabId, [activeTabId]: thumb }
            : state.thumbnailByTabId,
        }));
        return;
      }
    }
    set({ overlayCount: nextCount });
  },

  popOverlay: () => {
    set((state) => ({
      overlayCount: Math.max(0, state.overlayCount - 1),
    }));
  },

  applyElectronTabState: (tabState) => {
    if (tabState.closed) {
      const pendingOpen = pendingWorkbenchTabOpens.get(tabState.tabId);
      if (pendingOpen) pendingOpen.cancelRequested = true;
    }
    set((state) => {
      const exists = state.openTabs.some((t) => t.tabId === tabState.tabId);
      if (!exists) return state;
      if (tabState.closed) {
        const nextTabs = state.openTabs.filter((t) => t.tabId !== tabState.tabId);
        const nextActive =
          state.activeTabId === tabState.tabId
            ? (nextTabs.length > 0 ? nextTabs[nextTabs.length - 1].tabId : null)
            : state.activeTabId;
        const nextThumbs = { ...state.thumbnailByTabId };
        delete nextThumbs[tabState.tabId];
        return {
          openTabs: nextTabs,
          activeTabId: nextActive,
          thumbnailByTabId: nextThumbs,
          ...purgeTabAiState(state, tabState.tabId),
        };
      }
      const prevTab = state.openTabs.find((t) => t.tabId === tabState.tabId);
      const urlChanged = Boolean(prevTab && tabState.url && prevTab.url && prevTab.url !== tabState.url);
      return {
        openTabs: state.openTabs.map((t) =>
          t.tabId === tabState.tabId
            ? {
                ...t,
                title: tabState.title || t.title,
                url: sanitizeDisplayTabUrl(tabState.url, t.url),
                loading: tabState.loading,
                embedded: tabState.embedded,
                hibernated: tabState.hibernated,
                canGoBack: tabState.canGoBack,
                canGoForward: tabState.canGoForward,
                pinnedOrigin: tabState.pinnedOrigin !== undefined ? tabState.pinnedOrigin : t.pinnedOrigin,
              }
            : t,
        ),
        ...(urlChanged
          ? {
              undoAvailableByTab: { ...state.undoAvailableByTab, [tabState.tabId]: false },
            }
          : {}),
      };
    });
  },

  handleAuthChanged: async (authenticated, options) => {
    ssoEndpointDisabledForOrgKey = null;
    legacyBootstrapDoneForOrgKey = null;
    for (const tabKey of activeSessionDetailLoads.keys()) abortSessionDetailLoad(tabKey);
    sessionLoadNonceByTab.clear();
    historyListNonceByTab.clear();
    for (const request of historyListRequests.values()) request.controller.abort();
    historyListRequests.clear();
    historyOwnerGeneration += 1;
    historySaveQueue.clear();
    recentSessionDetails.clear();
    explicitNewSessionTabs.clear();
    set({
      sessionHistoryByApp: {},
      sessionHistoryLoadingByApp: {},
      sessionDetailLoadingByTab: {},
      sessionDetailErrorByTab: {},
      deletingSessionIds: {},
      previewHistorySessionByTab: {},
      activeSessionIdByTab: {},
      ssoUnsupportedAppIds: {},
    });
    if (!authenticated) {
      for (const tabKey of activeRuntimeStreams.keys()) stopRuntimeStream(tabKey);
      runtimeSessionByTab.clear();
      if (!options?.preservePartitionData) {
        try {
          await window.jiuwenDesktop?.workbench?.clearSessionData();
        } catch {
          // Ignore when not running in Electron.
        }
      }
      set((state) => {
        const remaining = state.openTabs.filter((t) => t.source !== 'org');
        const activeStillValid = remaining.some((t) => t.tabId === state.activeTabId);
        return {
          openTabs: remaining,
          activeTabId: activeStillValid ? state.activeTabId : null,
          automationRunByTab: {},
          analyzingByTab: {},
        };
      });
    }
    await get().loadCatalog(true);
  },
}));
