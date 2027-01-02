/**
 * Zustand state store for Genesis WorkPal personal workbench.
 * Coordinates catalog sync, decoupled favorites vs left-rail dock (max 5),
 * Electron WebContentsView multi-tab lifecycle, and native overlay occlusion avoidance.
 */

import { create } from 'zustand';
import i18n from '../../i18n';
import { parseOaDraftPrefillReview, reviewOaReadback } from './automationAdmission';
import { notifyGenesisAuthStale } from '../auth/genesisAuthEvents';
import { contractDigest, matchesDraftTrial, parseTaskPlan, verificationSummary, type TaskContract, type TaskPlan } from './verification';
import { toast } from '../../components/ui/Toast/toastStore';
import { dispatchLibraryToChat } from '../library/libraryChatBridge';
import { resolveWorkbenchStepChannel } from './stepChannel';
import { extractMentionedOpenTabs } from './mentionUtils';
import { collectAuthOrigins, isSsoUnsupportedReason } from './ssoBadge';
import {
  extractFilenameFromPath,
  isCompatibleTabOrigin,
  isImageFilename,
  isPdfFilename,
  parseWorkbenchFieldClarification,
  parseWorkbenchTurnRecovery,
  shouldAppendRecoveryExtraHint,
} from './workbenchUxHelpers';
import { CollectionStream } from './collectionPresentation';
import type {
  ElectronWorkbenchAutomationInterrupt,
  ElectronWorkbenchCapturedApiSummary,
  ElectronWorkbenchDownloadCompleted,
  ElectronWorkbenchPageSnapshot,
  ElectronWorkbenchSelectionAction,
  ElectronWorkbenchTabState,
} from '../../types/electron';
import type {
  AiDrawerSpaceMode,
  AppUserOverride,
  PersonalAppPayload,
  WorkbenchAgentOption,
  WorkbenchApp,
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchBindingSource,
  WorkbenchExcelArtifact,
  WorkbenchExecMode,
  WorkbenchExecutionSpan,
  WorkbenchExplicitSkillSelection,
  WorkbenchFillPlanItem,
  WorkbenchGenericArtifact,
  WorkbenchHubTab,
  WorkbenchMessagePatchOperation,
  WorkbenchOpenMode,
  WorkbenchOpenTab,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchPreferences,
  WorkbenchRecentDownload,
  WorkbenchScreenshotDeliverable,
  WorkbenchSessionDetailResponse,
  WorkbenchSessionsStorageSummary,
  WorkbenchSessionSummary,
  WorkbenchSkillLiveStatus,
  WorkbenchSkillParamSchema,
  WorkbenchStepAction,
  WorkbenchStepTraceItem,
  WorkbenchTabAuthStatus,
  WorkbenchTurnOutcome,
} from './types';
import {
  isGovernanceManaged,
  notifyGovernanceRefreshNeeded,
} from '../governance/governanceStatus';
import {
  archiveWorkbenchDownloadToLibrary,
  bindWorkbenchExecution,
  beginGovernanceAppOpen,
  cancelWorkbenchRuntimeTurnApi,
  compileAutomationSkillApi,
  createPersonalWorkbenchApp,
  createWorkbenchExpertApi,
  deletePersonalWorkbenchApp,
  deleteWorkbenchSessionApi,
  fetchWorkbenchAgents,
  fetchWorkbenchCatalog,
  fetchWorkbenchSessionDetailApi,
  fetchWorkbenchSessionsApi,
  importWorkbenchBookmarks,
  parseWorkbenchLocalFile,
  parseWorkbenchUploadedFile,
  patchWorkbenchSessionMessagesApi,
  recordWorkbenchAuditLog,
  reportGovernanceAppOpen,
  refreshWorkbenchPlatformCatalog,
  requestWorkbenchSsoBootstrap,
  saveWorkbenchSessionSnapshotApi,
  streamWorkbenchRuntimeTurnApi,
  submitWorkbenchFormInspectApi,
  submitWorkbenchTabOpenApi,
  submitWorkbenchRuntimeApprovalApi,
  updatePersonalWorkbenchApp,
  updateWorkbenchPreferences,
  updateWorkbenchSessionMetaApi,
  WorkbenchApiError,
} from './workbenchApi';

type RuntimeDelivery = Pick<WorkbenchAssistantMessage, 'artifacts' | 'analysisCharts' | 'excelArtifact' | 'screenshots' | 'runtimeRun' | 'collections' | 'flowProposals'>;
type RuntimeStream = {
  cancellationRequested?: boolean;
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
const runtimeSessionByTab = new Map<
  string,
  { agentId: string; sessionId: string; instanceId?: string; bindingSource?: string; bindingId?: string }
>();
const sessionLoadNonceByTab = new Map<string, number>();
const historyListNonceByTab = new Map<string, number>();
const historyListRequests = new Map<string, {
  controller: AbortController;
  promise: ReturnType<typeof fetchWorkbenchSessionsApi>;
}>();
let inFlightCatalogRequest: { generation: number; promise: ReturnType<typeof fetchWorkbenchCatalog> } | null = null;
const explicitNewSessionTabs = new Set<string>();
const historySaveQueue = new Map<string, Promise<unknown>>();
let historyOwnerGeneration = 0;

function sanitizeMessageForPersistence(
  message: WorkbenchAssistantMessage,
): Partial<WorkbenchAssistantMessage> & { id: string; role: 'user' | 'assistant' } {
  const {
    taskPlan: _plan,
    verifiedInput: _input,
    verificationCandidate: _candidate,
    fillPlanGuard: _fillGuard,
    clarification: _clarification,
    ...rest
  } = stripCollectionView(message);
  return rest;
}
const RUNTIME_SESSION_STORAGE_PREFIX = 'workpal.workbench.last-session.';
export const WORKBENCH_HISTORY_LIMIT = 20;
const WORKBENCH_SESSION_DETAIL_CACHE_MAX = 12;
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
    if (recentSessionDetails.size <= WORKBENCH_SESSION_DETAIL_CACHE_MAX) break;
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

function sortWorkbenchSessions(sessions: WorkbenchSessionSummary[]): WorkbenchSessionSummary[] {
  return [...sessions].sort((a, b) => {
    const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
    if (pinDiff !== 0) return pinDiff;
    if (a.pinned && b.pinned) {
      const pinAtDiff = (b.pinned_at || 0) - (a.pinned_at || 0);
      if (pinAtDiff !== 0) return pinAtDiff;
    }
    const updDiff = (b.updated_at || 0) - (a.updated_at || 0);
    if (updDiff !== 0) return updDiff;
    return String(b.wb_session_id || '').localeCompare(String(a.wb_session_id || ''));
  });
}

function fetchAppHistoryList(
  appId: string,
  options?: {
    limit?: number;
    offset?: number;
    q?: string;
    bindingSource?: WorkbenchBindingSource | '';
    hasFiles?: boolean;
  },
): ReturnType<typeof fetchWorkbenchSessionsApi> {
  const isDefaultFirstPage =
    !options ||
    ((options.offset ?? 0) === 0 &&
      !options.q?.trim() &&
      !options.bindingSource &&
      !options.hasFiles &&
      (options.limit ?? WORKBENCH_HISTORY_LIMIT) === WORKBENCH_HISTORY_LIMIT);
  if (isDefaultFirstPage) {
    const existing = historyListRequests.get(appId);
    if (existing) return existing.promise;
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), SESSION_HISTORY_TIMEOUT_MS);
  const promise = fetchWorkbenchSessionsApi(
    appId,
    {
      limit: options?.limit ?? WORKBENCH_HISTORY_LIMIT,
      offset: options?.offset ?? 0,
      q: options?.q,
      bindingSource: options?.bindingSource,
      hasFiles: options?.hasFiles,
      signal: controller.signal,
    },
  ).finally(() => {
    clearTimeout(timeout);
    if (isDefaultFirstPage && historyListRequests.get(appId)?.controller === controller) {
      historyListRequests.delete(appId);
    }
  });
  if (isDefaultFirstPage) {
    historyListRequests.set(appId, { controller, promise });
  }
  return promise;
}

function generateWorkbenchTabId(): string {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
  return 'tab_' + id;
}

const recentSandboxTabs = new Set<string>();

export function sandboxTabSnapshot(
  tabs: WorkbenchOpenTab[],
  active: string | null,
  referenced: readonly string[],
  recent: readonly string[],
) {
  const sandbox = tabs.filter((tab) => tab.authStatus === 'sandbox');
  const valid = sandbox.filter((tab) => /^tab_[a-f0-9]{32}$/.test(tab.tabId));
  const byId = new Map(valid.map((tab) => [tab.tabId, tab]));
  const order = new Set([active, ...referenced, ...recent, ...byId.keys()]);
  const selected: WorkbenchOpenTab[] = [];
  for (const id of order) {
    const tab = id && byId.get(id);
    if (tab) selected.push(tab);
    if (selected.length === 8) break;
  }
  return {
    open_sandbox_tabs: selected.map((tab) => ({
      tab_id: tab.tabId,
      title: (tab.title || tab.url || tab.tabId).slice(0, 120),
      ...(tab.url ? { url: tab.url } : {}),
    })),
    open_sandbox_tabs_complete: selected.length === sandbox.length && selected.every((tab) => Boolean(tab.url)),
  };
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

export function getLiveRunSession(tabId: string, sessionId: string) {
  const session = runtimeSessionByTab.get(tabId);
  return session?.sessionId === sessionId ? session.instanceId : undefined;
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
  notifyGenesisAuthStale();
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
  const activeAgentId =
    state.selectedAgentByTab[tabId] ||
    (app ? resolveEffectiveAgentId(app, state.preferences) : null) ||
    DEFAULT_WORKBENCH_AGENT_ID;
  const agent = state.agents.find((a) => a.agent_id === activeAgentId);
  if (agent?.kind && agent.kind !== 'default' && agent.default_exec_mode === 'read_only') return 'read_only';
  const explicit = state.execModeByTab[tabId];
  if (explicit) return explicit;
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
  liveViewportOwner: 'workbench' | 'studio' | null;
  thumbnailByTabId: Record<string, string>;

  // Phase 2: Right-side AI Assistant, Agent Reuse, Autofill & Download-to-Library
  agents: WorkbenchAgentOption[];
  defaultExpertSkillIds: string[];
  agentsLoaded: boolean;
  aiDrawerOpen: boolean;
  aiDrawerWide: boolean;
  aiDrawerLayoutMode: 'overlay' | 'split';
  aiDrawerSpaceMode: AiDrawerSpaceMode;
  aiDrawerLastNonFocusMode: 'sidecar' | 'split';
  aiDrawerWidth: number;
  aiDrawerSplitPct: number;
  focusHistoryRailCollapsed: boolean;
  aiDrawerAutoHide: boolean;
  aiDrawerPeek: boolean;
  aiDrawerAutoYieldOnRun: boolean;
  aiDrawerYieldedForRun: boolean;
  aiEdgeHandleTopPct: number;
  execModeByTab: Record<string, WorkbenchExecMode>;
  selectedAgentByTab: Record<string, string>;
  selectionGenerationByTab: Record<string, number>;
  activeBindingMetaByTab: Record<
    string,
    {
      binding_source: 'official' | 'shared' | 'personal';
      binding_id: string;
      app_instance_id?: string;
      scene_key?: string;
      assistant_ref?: { package_key: string; revision_no: number; content_digest: string };
    }
  >;
  activeSessionIdByTab: Record<string, string | null>;
  sessionHistoryByApp: Record<string, WorkbenchSessionSummary[]>;
  sessionHistoryTotalByApp: Record<string, number>;
  sessionHistoryHasMoreByApp: Record<string, boolean>;
  sessionHistoryNextOffsetByApp: Record<string, number>;
  sessionHistoryStorageByApp: Record<string, WorkbenchSessionsStorageSummary | undefined>;
  sessionHistoryLoadingByApp: Record<string, boolean>;
  sessionDetailLoadingByTab: Record<string, boolean>;
  sessionDetailErrorByTab: Record<string, string | null>;
  failedSessionDetailIdByTab: Record<string, string | null>;
  deletingSessionIds: Record<string, boolean>;
  previewHistorySessionByTab: Record<
    string,
    { session: WorkbenchSessionSummary; messages: WorkbenchAssistantMessage[] } | null
  >;
  continuedFromSessionIdByTab: Record<string, string | null>;
  pendingForkSessionIdByTab: Record<string, string | null>;
  messagesByTab: Record<string, WorkbenchAssistantMessage[]>;
  attachmentsByTab: Record<string, WorkbenchParsedAttachment[]>;
  pendingAttachmentsByTab: Record<string, WorkbenchPendingAttachment[]>;
  attachmentPreviewUrlById: Record<string, string>;
  undoAvailableByTab: Record<string, boolean>;
  crossTabFillBannerByTab: Record<
    string,
    {
      sourceTabId: string;
      sourceAppName: string;
      targetAppName: string;
      appliedCount: number;
      filledAt: number;
    } | null
  >;
  dismissCrossTabFillBanner: (tabId: string) => void;
  analyzingByTab: Record<string, boolean>;
  desktopQueue: string[];
  waitForDesktop: (tabId: string, wait: boolean) => void;
  automationRunByTab: Record<string, WorkbenchAutomationRunState>;
  recentDownload: WorkbenchRecentDownload | null;
  archivingDownload: boolean;

  // Phase 3: Cross-tab transfer, Skill Recorder, Quick Launcher, Library Bridge
  referencedTabsByTab: Record<string, string[]>;
  skillRunBannerByTab: Record<string, WorkbenchSkillLiveStatus | null>;
  recordingByTab: Record<string, import('./TeachingPanel').TeachingEditor | undefined>;
  quickLauncherOpen: boolean;
  pendingLibraryFile: { path: string; filename: string } | null;

  loadCatalog: (silent?: boolean) => Promise<void>;
  loadAgents: (force?: boolean) => Promise<void>;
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
  setAiDrawerSpaceMode: (mode: AiDrawerSpaceMode) => void;
  exitFocusModeIfActive: (fallbackMode?: 'sidecar' | 'split') => void;
  setAiDrawerWidth: (width: number) => void;
  setAiDrawerSplitPct: (pct: number) => void;
  resetAiDrawerWidth: () => void;
  toggleFocusHistoryRail: () => void;
  toggleAiDrawerAutoHide: () => void;
  setAiDrawerAutoHide: (enabled: boolean) => void;
  setAiDrawerPeek: (peeking: boolean) => void;
  toggleAiDrawerPeek: () => void;
  setAiDrawerAutoYieldOnRun: (enabled: boolean) => void;
  setAiDrawerYieldedForRun: (yielded: boolean) => void;
  setAiEdgeHandleTopPct: (pct: number) => void;
  setTabExecMode: (tabId: string, mode: WorkbenchExecMode, app?: WorkbenchApp | null) => void;
  setTabAgent: (
    tabId: string,
    agentId: string,
    bindingMeta?: {
      binding_source: 'official' | 'shared' | 'personal';
      binding_id: string;
      app_instance_id?: string;
      scene_key?: string;
      assistant_ref?: { package_key: string; revision_no: number; content_digest: string };
    },
  ) => void;
  bindDefaultAgentForApp: (app: WorkbenchApp, agentId: string) => Promise<void>;
  attachUploadedFiles: (tabId: string, files: File[]) => Promise<void>;
  attachLocalFile: (tabId: string, localPath: string, source?: 'library' | 'download') => Promise<void>;
  cancelPendingAttachment: (tabId: string, tempId: string) => void;
  retryPendingAttachment: (tabId: string, tempId: string) => Promise<void>;
  removeAttachment: (tabId: string, attachmentId: string) => void;
  clearTabMessages: (tabId: string) => void;
  loadAppSessionHistory: (
    tabId: string,
    options?: {
      autoLoadLatest?: boolean;
      q?: string;
      bindingSource?: WorkbenchBindingSource | '';
      hasFiles?: boolean;
      append?: boolean;
    },
  ) => Promise<void>;
  patchAppSessionMeta: (
    tabId: string,
    wbSessionId: string,
    payload: { title?: string; pinned?: boolean },
  ) => Promise<boolean>;
  selectAppSession: (tabId: string, wbSessionId: string, options?: { silent?: boolean }) => Promise<void>;
  retryAppSessionLoad: (tabId: string) => Promise<void>;
  clearHistoryPreview: (tabId: string) => void;
  clearSessionDetailError: (tabId: string) => void;
  startNewAppSession: (tabId: string) => void;
  deleteAppSession: (tabId: string, wbSessionId: string) => Promise<void>;
  persistTabSession: (tabId: string, app?: WorkbenchApp | null) => Promise<void>;
  patchTabMessages: (
    tabId: string,
    operations: WorkbenchMessagePatchOperation[],
    app?: WorkbenchApp | null,
  ) => Promise<void>;
  runAiAnalysis: (
    tabId: string,
    app: WorkbenchApp | null,
    userPrompt: string,
    options?: {
      draftTrial?: import('./workbenchApi').DraftTrial;
      taskPlan?: TaskPlan;
      taskContract?: TaskContract;
      explicitSkill?: WorkbenchExplicitSkillSelection | null;
      mentionTabIds?: string[];
      mentionAppIds?: string[];
      resumeOnCurrentPage?: boolean;
      resumeTicketId?: string;
      resumeDatasetId?: string;
      navChoice?: { token: string; option_id: string };
      tabChoice?: { token: string; option_id: string };
      clarificationReply?: { question_id: string; option_id?: string };
      observedRecipeId?: string;
      observedRecipeMeta?: {
        name: string;
        menuPath?: string[];
        metricLabels?: string[];
      };
    },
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
      trigger_policy?: 'auto' | 'manual_only';
      scope_policy?: 'workbench_auto_main_explicit' | 'global_auto';
      source_type?: 'chat_trace';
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
    decision: 'manual_done' | 'approve_once' | 'abort' | 'verify',
    expectedApprovalId?: string,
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
  setTabAlwaysOnTop: (tabId: string, pinned: boolean) => Promise<void>;
  reloadTab: (appId: string) => Promise<void>;
  goBackTab: (appId: string) => Promise<void>;
  goForwardTab: (appId: string) => Promise<void>;
  hideAllEmbeddedViews: () => Promise<void>;
  claimLiveViewport: (owner: 'workbench' | 'studio') => void;
  releaseLiveViewport: (owner: 'workbench' | 'studio') => Promise<void>;
  pushOverlay: (options?: { skipThumbnail?: boolean }) => Promise<void>;
  popOverlay: () => void;

  applyElectronTabState: (tabState: ElectronWorkbenchTabState) => void;
  handleAuthChanged: (authenticated: boolean) => Promise<void>;
}

const WB_DRAWER_PREFS_STORAGE_KEY_LEGACY = 'genesis_workpal_workbench_drawer_prefs_v1';
const WB_DRAWER_PREFS_STORAGE_KEY = 'genesis_workpal_workbench_drawer_prefs_v2';
const DEFAULT_AI_DRAWER_WIDTH = 410;
const MIN_AI_DRAWER_WIDTH = 340;
const MAX_AI_DRAWER_WIDTH = 560;
const DEFAULT_AI_DRAWER_SPLIT_PCT = 50;
const MIN_AI_DRAWER_SPLIT_PCT = 36;
const MAX_AI_DRAWER_SPLIT_PCT = 66;
const DEFAULT_EDGE_HANDLE_TOP_PCT = 48;

interface PersistedDrawerPrefs {
  layoutMode: 'overlay' | 'split';
  width: number;
  splitPct?: number;
  autoHide: boolean;
  autoYieldOnRun: boolean;
  edgeHandleTopPct: number;
}

function clampDrawerWidth(width: number): number {
  if (!Number.isFinite(width)) return DEFAULT_AI_DRAWER_WIDTH;
  return Math.max(MIN_AI_DRAWER_WIDTH, Math.min(MAX_AI_DRAWER_WIDTH, Math.round(width)));
}

function clampDrawerSplitPct(pct: number): number {
  if (!Number.isFinite(pct)) return DEFAULT_AI_DRAWER_SPLIT_PCT;
  return Math.max(MIN_AI_DRAWER_SPLIT_PCT, Math.min(MAX_AI_DRAWER_SPLIT_PCT, Math.round(pct)));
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
        splitPct: clampDrawerSplitPct(Number(parsed.splitPct ?? DEFAULT_AI_DRAWER_SPLIT_PCT)),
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

function stripCollectionView(message: WorkbenchAssistantMessage): WorkbenchAssistantMessage {
  const { collectionView: _view, recovered_dataset_id: _link, ...rest } =
    message as WorkbenchAssistantMessage & { recovered_dataset_id?: unknown };
  if (Array.isArray(rest.collections)) {
    rest.collections = rest.collections.filter((card) => card?.coverage)
      .map(({ dataset_id, name, coverage }) => ({ dataset_id, name, coverage }));
  }
  return rest;
}

export function reconcileLoadedSessionClarification(
  messages: WorkbenchAssistantMessage[],
  pendingClarification: unknown,
  options: { isHistoryPreview: boolean },
): WorkbenchAssistantMessage[] {
  const stripped: WorkbenchAssistantMessage[] = messages.map(({ clarification: _stale, ...rest }) =>
    options.isHistoryPreview || rest.historyVerification ? stripCollectionView(rest) : rest,
  );
  if (options.isHistoryPreview) return stripped;
  const parsed = parseWorkbenchFieldClarification(pendingClarification);
  if (!parsed) return stripped;
  if (parsed.expires_at && Date.parse(parsed.expires_at) <= Date.now()) return stripped;
  for (let i = stripped.length - 1; i >= 0; i -= 1) {
    if (stripped[i].role === 'assistant' && !stripped[i].continuedFromSessionId) {
      stripped[i] = { ...stripped[i], clarification: parsed };
      break;
    }
  }
  return stripped;
}

export function prepareContinuedHistoryMessages(
  sourceSessionId: string,
  sourceTitle: string,
  sourceMessages: WorkbenchAssistantMessage[],
): WorkbenchAssistantMessage[] {
  return sourceMessages.map((msg, idx) => {
    const {
      taskPlan: _plan,
      verifiedInput: _verified,
      verificationCandidate: _candidate,
      recipeCandidate: _recipe,
      recovery: _recovery,
      clarification: _clarification,
      runtimeRun: _run,
      ...rest
    } = stripCollectionView(msg);
    const artifacts = rest.artifacts?.map((art) =>
      art.historyArtifactRef
        ? { ...art, receiptSessionId: art.receiptSessionId || sourceSessionId }
        : art,
    );
    const excelArtifact =
      rest.excelArtifact && rest.excelArtifact.historyArtifactRef
        ? {
            ...rest.excelArtifact,
            receiptSessionId: rest.excelArtifact.receiptSessionId || sourceSessionId,
          }
        : rest.excelArtifact;
    return {
      ...rest,
      id: rest.id || `hist-${idx}-${sourceSessionId}`,
      continuedFromSessionId: rest.continuedFromSessionId || sourceSessionId,
      continuedFromTitle: rest.continuedFromTitle || sourceTitle,
      ...(rest.role === 'assistant'
        ? {
            historyVerification: 'unknown' as const,
            canCompileSkill: false,
          }
        : {}),
      ...(artifacts ? { artifacts } : {}),
      ...(excelArtifact !== undefined ? { excelArtifact } : {}),
    };
  });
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
  const nextFailedDetailId = { ...state.failedSessionDetailIdByTab };
  const nextPreviewHistory = { ...state.previewHistorySessionByTab };
  const nextContinuedFrom = { ...state.continuedFromSessionIdByTab };
  const nextPendingFork = { ...state.pendingForkSessionIdByTab };
  const nextMsgs = { ...state.messagesByTab };
  const nextAtts = { ...state.attachmentsByTab };
  const nextPendingAtts = { ...state.pendingAttachmentsByTab };
  const nextPreviewUrls = cleanupTabPendingAttachments(
    state.pendingAttachmentsByTab[tabId],
    state.attachmentsByTab[tabId],
    state.attachmentPreviewUrlById,
  );
  const nextUndo = { ...state.undoAvailableByTab };
  const nextCrossFill = { ...state.crossTabFillBannerByTab };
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
  delete nextFailedDetailId[tabId];
  delete nextPreviewHistory[tabId];
  delete nextContinuedFrom[tabId];
  delete nextPendingFork[tabId];
  delete nextMsgs[tabId];
  delete nextAtts[tabId];
  delete nextPendingAtts[tabId];
  delete nextUndo[tabId];
  delete nextCrossFill[tabId];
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
    failedSessionDetailIdByTab: nextFailedDetailId,
    previewHistorySessionByTab: nextPreviewHistory,
    continuedFromSessionIdByTab: nextContinuedFrom,
    pendingForkSessionIdByTab: nextPendingFork,
    messagesByTab: nextMsgs,
    attachmentsByTab: nextAtts,
    pendingAttachmentsByTab: nextPendingAtts,
    attachmentPreviewUrlById: nextPreviewUrls,
    undoAvailableByTab: nextUndo,
    crossTabFillBannerByTab: nextCrossFill,
    analyzingByTab: nextBusy,
    desktopQueue: state.desktopQueue.filter(id => id !== tabId),
    automationRunByTab: nextRun,
    referencedTabsByTab: nextRefs,
    skillRunBannerByTab: nextSkillBanner,
    recordingByTab: nextRec,
  };
}

// Only reserve a turn in line. Never queue authorization, captured data or commands.
export function desktopOccupied(state: WorkbenchStoreState, tabId: string) {
  return Object.entries(state.analyzingByTab).some(([id, busy]) => id !== tabId && busy)
    || Object.entries(state.recordingByTab).some(([id, editor]) => id !== tabId && (editor?.live || editor?.busy))
    || Boolean(state.desktopQueue.length && state.desktopQueue[0] !== tabId);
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
  liveViewportOwner: null,
  thumbnailByTabId: {},

  agents: [],
  defaultExpertSkillIds: [],
  agentsLoaded: false,
  aiDrawerOpen: false,
  aiDrawerWide: false,
  aiDrawerLayoutMode: INITIAL_DRAWER_PREFS.layoutMode,
  aiDrawerSpaceMode: INITIAL_DRAWER_PREFS.layoutMode === 'split' ? 'split' : 'sidecar',
  aiDrawerLastNonFocusMode: INITIAL_DRAWER_PREFS.layoutMode === 'split' ? 'split' : 'sidecar',
  aiDrawerWidth: INITIAL_DRAWER_PREFS.width,
  aiDrawerSplitPct: clampDrawerSplitPct(INITIAL_DRAWER_PREFS.splitPct ?? DEFAULT_AI_DRAWER_SPLIT_PCT),
  focusHistoryRailCollapsed: false,
  aiDrawerAutoHide: INITIAL_DRAWER_PREFS.autoHide,
  aiDrawerPeek: false,
  aiDrawerAutoYieldOnRun: INITIAL_DRAWER_PREFS.autoYieldOnRun,
  aiDrawerYieldedForRun: false,
  aiEdgeHandleTopPct: INITIAL_DRAWER_PREFS.edgeHandleTopPct,
  execModeByTab: {},
  selectedAgentByTab: {},
  selectionGenerationByTab: {},
  activeBindingMetaByTab: {},
  activeSessionIdByTab: {},
  sessionHistoryByApp: {},
  sessionHistoryTotalByApp: {},
  sessionHistoryHasMoreByApp: {},
  sessionHistoryNextOffsetByApp: {},
  sessionHistoryStorageByApp: {},
  sessionHistoryLoadingByApp: {},
  sessionDetailLoadingByTab: {},
  sessionDetailErrorByTab: {},
  failedSessionDetailIdByTab: {},
  deletingSessionIds: {},
  previewHistorySessionByTab: {},
  continuedFromSessionIdByTab: {},
  pendingForkSessionIdByTab: {},
  messagesByTab: {},
  attachmentsByTab: {},
  pendingAttachmentsByTab: {},
  attachmentPreviewUrlById: {},
  undoAvailableByTab: {},
  crossTabFillBannerByTab: {},
  dismissCrossTabFillBanner: (tabId) => set((state) => {
    if (!state.crossTabFillBannerByTab[tabId]) return state;
    const next = { ...state.crossTabFillBannerByTab };
    delete next[tabId];
    return { crossTabFillBannerByTab: next };
  }),
  analyzingByTab: {},
  automationRunByTab: {},
  recentDownload: null,
  archivingDownload: false,

  referencedTabsByTab: {},
  skillRunBannerByTab: {},
  recordingByTab: {},
  desktopQueue: [],
  waitForDesktop: (tabId, wait) => set(state => ({
    desktopQueue: wait
      ? [...new Set([...state.desktopQueue, tabId])]
      : state.desktopQueue.filter(id => id !== tabId),
  })),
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
      const generation = historyOwnerGeneration;
      let catalogPromise: ReturnType<typeof fetchWorkbenchCatalog>;
      if (inFlightCatalogRequest && inFlightCatalogRequest.generation === generation) {
        catalogPromise = inFlightCatalogRequest.promise;
      } else {
        const created = fetchWorkbenchCatalog().finally(() => {
          if (inFlightCatalogRequest?.promise === created) {
            inFlightCatalogRequest = null;
          }
        });
        inFlightCatalogRequest = { generation, promise: created };
        catalogPromise = created;
      }
      const data = await catalogPromise;
      if (generation !== historyOwnerGeneration) return;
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
      const generation = historyOwnerGeneration;
      const res = await fetchWorkbenchAgents();
      if (generation !== historyOwnerGeneration) return;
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
    // Non-blocking concurrent governance app.open intent pairing (§6.3): never await audit on the open critical path.
    type GovernanceOpenOutcome = 'host_opened' | 'handed_off' | 'denied' | 'failed' | 'unknown';
    const openAttempt: {
      openRef: string;
      outcome: GovernanceOpenOutcome | null;
      reported: boolean;
    } = { openRef: '', outcome: null, reported: false };
    const flushGovernanceOpen = () => {
      if (openAttempt.reported || !openAttempt.openRef || !openAttempt.outcome) return;
      openAttempt.reported = true;
      void reportGovernanceAppOpen(openAttempt.openRef, openAttempt.outcome);
    };
    const recordGovernanceOpen = (outcome: GovernanceOpenOutcome) => {
      if (openAttempt.outcome !== null) return;
      openAttempt.outcome = outcome;
      flushGovernanceOpen();
    };
    if (app.source === 'org' && isGovernanceManaged()) {
      void beginGovernanceAppOpen(app.app_id)
        .then((ref) => {
          if (ref) {
            openAttempt.openRef = ref;
            flushGovernanceOpen();
          }
        })
        .catch(() => {});
    }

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

      let externalHandedOff = false;
      try {
        if (preOpened && !preOpened.closed) {
          try {
            preOpened.location.replace(externalLaunchUrl);
            externalHandedOff = true;
          } catch {
            externalHandedOff = Boolean(window.open(externalLaunchUrl, '_blank', 'noopener,noreferrer'));
          }
        } else if (wb) {
          await wb.openExternal(externalLaunchUrl);
          externalHandedOff = true;
        } else if (window.jiuwenDesktop?.openAppLink) {
          await window.jiuwenDesktop.openAppLink(externalLaunchUrl);
          externalHandedOff = true;
        } else {
          externalHandedOff = Boolean(window.open(externalLaunchUrl, '_blank', 'noopener,noreferrer'));
        }
      } catch (err) {
        recordGovernanceOpen('failed');
        throw err;
      }
      if (!wb && effectiveMode !== 'external') {
        toast.open({
          content: `已在新标签页打开「${app.name}」（桌面客户端支持内置多标签与 AI 协助）`,
          variant: 'info',
        });
      }
      recordGovernanceOpen(externalHandedOff ? 'handed_off' : 'unknown');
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
        if (tabState.loadError) {
          toast.open({
            content: tabState.loadError,
            variant: 'warning',
          });
        }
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
          // Open-and-ready: load full history index for recent quick-resume cards without locking into read-only preview.
          void get().loadAppSessionHistory(tabId, { autoLoadLatest: false });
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
        recordGovernanceOpen(tabState.loadError ? 'failed' : 'host_opened');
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
          recordGovernanceOpen('failed');
        } else {
          recordGovernanceOpen('unknown');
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
    const originMismatch = tab.appId
      ? Boolean(currentOrigin && currentOrigin !== url.origin)
      : Boolean(tab.pinnedOrigin && !isCompatibleTabOrigin(url.href, tab.pinnedOrigin));
    const targetId = originMismatch ? get().openBlankTab() : tabId;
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
    const editor = get().recordingByTab[tabId];
    if (editor && !editor.saved && (editor.busy || !window.confirm(i18n.t('workbenchTeaching.close')))) return;
    const pendingOpen = pendingWorkbenchTabOpens.get(tabId);
    if (pendingOpen) pendingOpen.cancelRequested = true;
    try {
      await window.jiuwenDesktop?.workbench?.close(tabId);
    } catch {
      // Ignore desktop close error.
    }
    set((state) => {
      const closingTab = state.openTabs.find((t) => t.tabId === tabId);
      const nextTabs = state.openTabs.filter((t) => t.tabId !== tabId);
      const preferredOwner =
        closingTab?.ownerDrawerTabId && nextTabs.some((t) => t.tabId === closingTab.ownerDrawerTabId)
          ? closingTab.ownerDrawerTabId
          : null;
      const nextActive =
        state.activeTabId === tabId
          ? (preferredOwner ?? (nextTabs.length > 0 ? nextTabs[nextTabs.length - 1].tabId : null))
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
    const current = get().aiDrawerSpaceMode;
    get().setAiDrawerSpaceMode(current === 'focus' ? get().aiDrawerLastNonFocusMode : 'focus');
  },

  setAiDrawerSpaceMode: (mode) => {
    set((state) => {
      const nextLastNonFocus =
        mode === 'focus'
          ? state.aiDrawerSpaceMode === 'focus'
            ? state.aiDrawerLastNonFocusMode
            : state.aiDrawerSpaceMode
          : mode;
      const nextLayoutMode: 'overlay' | 'split' = mode === 'split' ? 'split' : 'overlay';
      const nextAutoHide = mode === 'sidecar' ? state.aiDrawerAutoHide : false;
      if (mode !== 'focus') {
        writePersistedDrawerPrefs({
          layoutMode: nextLayoutMode,
          width: state.aiDrawerWidth,
          splitPct: state.aiDrawerSplitPct,
          autoHide: nextAutoHide,
          autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
          edgeHandleTopPct: state.aiEdgeHandleTopPct,
        });
      }
      return {
        aiDrawerSpaceMode: mode,
        aiDrawerLastNonFocusMode: nextLastNonFocus,
        aiDrawerLayoutMode: nextLayoutMode,
        aiDrawerWide: mode === 'focus',
        aiDrawerAutoHide: nextAutoHide,
        aiDrawerPeek: false,
        aiDrawerYieldedForRun: false,
      };
    });
  },

  exitFocusModeIfActive: (fallbackMode) => {
    const state = get();
    if (state.aiDrawerSpaceMode !== 'focus') return;
    get().setAiDrawerSpaceMode(fallbackMode ?? state.aiDrawerLastNonFocusMode ?? 'sidecar');
  },

  setAiDrawerLayoutMode: (mode) => {
    get().setAiDrawerSpaceMode(mode === 'split' ? 'split' : 'sidecar');
  },

  toggleAiDrawerLayoutMode: () => {
    const current = get().aiDrawerSpaceMode;
    get().setAiDrawerSpaceMode(current === 'split' ? 'sidecar' : 'split');
  },

  setAiDrawerWidth: (width) => {
    const nextWidth = clampDrawerWidth(width);
    set((state) => {
      if (state.aiDrawerWidth === nextWidth && !state.aiDrawerWide) return state;
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: nextWidth,
        splitPct: state.aiDrawerSplitPct,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return { aiDrawerWidth: nextWidth, aiDrawerWide: false };
    });
  },

  setAiDrawerSplitPct: (pct) => {
    const nextPct = clampDrawerSplitPct(pct);
    set((state) => {
      if (state.aiDrawerSplitPct === nextPct) return state;
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: state.aiDrawerWidth,
        splitPct: nextPct,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return { aiDrawerSplitPct: nextPct };
    });
  },

  resetAiDrawerWidth: () => {
    const mode = get().aiDrawerSpaceMode;
    if (mode === 'split') {
      get().setAiDrawerSplitPct(DEFAULT_AI_DRAWER_SPLIT_PCT);
    } else {
      get().setAiDrawerWidth(DEFAULT_AI_DRAWER_WIDTH);
    }
  },

  toggleFocusHistoryRail: () => {
    set((state) => ({ focusHistoryRailCollapsed: !state.focusHistoryRailCollapsed }));
  },

  setAiDrawerAutoHide: (enabled) => {
    set((state) => {
      const nextMode = enabled ? 'overlay' : state.aiDrawerLayoutMode;
      const nextSpaceMode = enabled ? 'sidecar' : state.aiDrawerSpaceMode;
      writePersistedDrawerPrefs({
        layoutMode: nextMode,
        width: state.aiDrawerWidth,
        splitPct: state.aiDrawerSplitPct,
        autoHide: enabled,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: state.aiEdgeHandleTopPct,
      });
      return {
        aiDrawerAutoHide: enabled,
        aiDrawerLayoutMode: nextMode,
        aiDrawerSpaceMode: nextSpaceMode,
        ...(enabled ? { aiDrawerLastNonFocusMode: 'sidecar' as const, aiDrawerWide: false } : {}),
      };
    });
  },

  toggleAiDrawerAutoHide: () => {
    get().setAiDrawerAutoHide(!get().aiDrawerAutoHide);
  },

  setAiDrawerPeek: (peeking) => {
    set((state) => {
      if (!state.aiDrawerOpen || state.aiDrawerSpaceMode !== 'sidecar') {
        return state.aiDrawerPeek ? { aiDrawerPeek: false } : state;
      }
      return { aiDrawerPeek: peeking };
    });
  },

  toggleAiDrawerPeek: () => {
    const state = get();
    if (!state.aiDrawerOpen || state.aiDrawerSpaceMode !== 'sidecar') return;
    set({ aiDrawerPeek: !state.aiDrawerPeek });
  },

  setAiDrawerAutoYieldOnRun: (enabled) => {
    set((state) => {
      writePersistedDrawerPrefs({
        layoutMode: state.aiDrawerLayoutMode,
        width: state.aiDrawerWidth,
        splitPct: state.aiDrawerSplitPct,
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
        splitPct: state.aiDrawerSplitPct,
        autoHide: state.aiDrawerAutoHide,
        autoYieldOnRun: state.aiDrawerAutoYieldOnRun,
        edgeHandleTopPct: nextPct,
      });
      return { aiEdgeHandleTopPct: nextPct };
    });
  },

  setTabExecMode: (tabId, mode, app) => {
    if (get().analyzingByTab[tabId]) return;
    if (resolveEffectiveExecMode(tabId, app ?? null, get()) === mode) return;
    if (runtimeSessionByTab.get(tabId)?.instanceId) get().startNewAppSession(tabId);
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

  setTabAgent: (tabId, agentId, bindingMeta) => {
    if (get().analyzingByTab[tabId]) return;
    const live = runtimeSessionByTab.get(tabId);
    const nextSource = bindingMeta?.binding_source || 'personal';
    const nextBindingId = bindingMeta?.binding_id || agentId;
    const bindingChanged =
      Boolean(live?.instanceId) &&
      (live?.agentId !== agentId ||
        (live?.bindingSource && live.bindingSource !== nextSource) ||
        (live?.bindingId && live.bindingId !== nextBindingId));
    if (bindingChanged) get().startNewAppSession(tabId);
    const matchedAgent = get().agents.find((a) => a.agent_id === agentId);
    set((state) => ({
      selectedAgentByTab: { ...state.selectedAgentByTab, [tabId]: agentId },
      selectionGenerationByTab: {
        ...state.selectionGenerationByTab,
        [tabId]: (state.selectionGenerationByTab[tabId] || 0) + 1,
      },
      activeBindingMetaByTab: {
        ...state.activeBindingMetaByTab,
        [tabId]: bindingMeta ?? { binding_source: 'personal', binding_id: agentId },
      },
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
    const isPreviewingHistory = Boolean(get().previewHistorySessionByTab[tabId]);
    let wbSessionId: string | null = isPreviewingHistory
      ? (get().pendingForkSessionIdByTab[tabId] || null)
      : (
          get().activeSessionIdByTab[tabId] ||
          runtimeSessionByTab.get(tabId)?.sessionId ||
          null
        );
    if (!wbSessionId) {
      wbSessionId = generateWorkbenchSessionId();
      if (isPreviewingHistory) {
        set((state) => ({
          pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: wbSessionId },
        }));
      } else {
        set((state) => ({
          activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: wbSessionId },
        }));
      }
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
          sessionInstanceId: isPreviewingHistory ? undefined : runtimeSessionByTab.get(tabId)?.instanceId,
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

    const isPreviewingHistory = Boolean(get().previewHistorySessionByTab[tabId]);
    const wbSessionId = isPreviewingHistory
      ? (get().pendingForkSessionIdByTab[tabId] || generateWorkbenchSessionId())
      : (get().activeSessionIdByTab[tabId] || runtimeSessionByTab.get(tabId)?.sessionId || generateWorkbenchSessionId());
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
        ...(isPreviewingHistory
          ? { pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: wbSessionId } }
          : { activeSessionIdByTab: { ...state.activeSessionIdByTab, [tabId]: wbSessionId } }),
        pendingAttachmentsByTab: {
          ...state.pendingAttachmentsByTab,
          [tabId]: [...(state.pendingAttachmentsByTab[tabId] || []), pending],
        },
      };
    });

    try {
      const res = await parseWorkbenchLocalFile(cleanPath, source, {
        wbSessionId,
        sessionInstanceId: isPreviewingHistory ? undefined : runtimeSessionByTab.get(tabId)?.instanceId,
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
    const isAppend = Boolean(options.append);
    const offset = isAppend ? (get().sessionHistoryNextOffsetByApp[tabId] || 0) : 0;
    set((state) => ({
      sessionHistoryLoadingByApp: { ...state.sessionHistoryLoadingByApp, [tabId]: true },
    }));
    try {
      const res = await fetchAppHistoryList(appId, {
        limit: WORKBENCH_HISTORY_LIMIT,
        offset,
        q: options.q,
        bindingSource: options.bindingSource,
        hasFiles: options.hasFiles,
      });
      if (ownerGeneration !== historyOwnerGeneration || historyListNonceByTab.get(tabId) !== listNonce) return;
      const incoming = Array.isArray(res.sessions) ? res.sessions : [];
      const existing = isAppend ? (get().sessionHistoryByApp[tabId] || []) : [];
      const mergedMap = new Map<string, WorkbenchSessionSummary>();
      for (const item of existing) mergedMap.set(item.wb_session_id, item);
      for (const item of incoming) mergedMap.set(item.wb_session_id, item);
      const sessions = isAppend ? Array.from(mergedMap.values()) : incoming;
      if (!isAppend && !options.q && !options.bindingSource && !options.hasFiles) {
        for (const [id, { detail }] of recentSessionDetails) {
          if (
            detail.session.app_id === appId &&
            !sessions.some((session) => session.wb_session_id === id && session.updated_at === detail.session.updated_at)
          ) {
            recentSessionDetails.delete(id);
          }
        }
      }
      const total = typeof res.total === 'number' ? res.total : sessions.length;
      const nextOffset = typeof res.next_offset === 'number' ? res.next_offset : sessions.length;
      const hasMore = typeof res.has_more === 'boolean' ? res.has_more : nextOffset < total;
      set((state) => ({
        sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: sessions },
        sessionHistoryTotalByApp: { ...state.sessionHistoryTotalByApp, [tabId]: total },
        sessionHistoryHasMoreByApp: { ...state.sessionHistoryHasMoreByApp, [tabId]: hasMore },
        sessionHistoryNextOffsetByApp: { ...state.sessionHistoryNextOffsetByApp, [tabId]: nextOffset },
        sessionHistoryStorageByApp: {
          ...state.sessionHistoryStorageByApp,
          [tabId]: res.storage_summary ?? state.sessionHistoryStorageByApp[tabId],
        },
        sessionHistoryLoadingByApp: { ...state.sessionHistoryLoadingByApp, [tabId]: false },
      }));
      const latest = sessions[0];
      const currentState = get();
      const shouldAutoLoad =
        options.autoLoadLatest === true &&
        !isAppend &&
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

  patchAppSessionMeta: async (tabId, wbSessionId, payload) => {
    if (!tabId || !wbSessionId) return false;
    try {
      const res = await updateWorkbenchSessionMetaApi(wbSessionId, payload);
      const updated = res.session;
      recentSessionDetails.delete(wbSessionId);
      set((state) => {
        const list = state.sessionHistoryByApp[tabId] || [];
        const nextList = sortWorkbenchSessions(
          list.map((item) => (item.wb_session_id === wbSessionId ? { ...item, ...updated } : item)),
        );
        const currentPreview = state.previewHistorySessionByTab[tabId];
        return {
          sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: nextList },
          ...(currentPreview && currentPreview.session.wb_session_id === wbSessionId
            ? {
                previewHistorySessionByTab: {
                  ...state.previewHistorySessionByTab,
                  [tabId]: {
                    ...currentPreview,
                    session: { ...currentPreview.session, ...updated },
                  },
                },
              }
            : {}),
        };
      });
      return true;
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : i18n.t('workbenchHistory.updateFailed'),
        variant: 'error',
      });
      return false;
    }
  },

  clearHistoryPreview: (tabId) => {
    if (!tabId) return;
    bumpSessionNonce(tabId);
    set((state) => {
      const forkSessionId = state.pendingForkSessionIdByTab[tabId];
      const existingAtts = state.attachmentsByTab[tabId] || [];
      const retainedAtts = forkSessionId
        ? existingAtts.filter((att) => !att.download_url?.includes(forkSessionId))
        : existingAtts;
      const removedAtts = forkSessionId
        ? existingAtts.filter((att) => Boolean(att.download_url?.includes(forkSessionId)))
        : [];
      const removedPending = forkSessionId ? (state.pendingAttachmentsByTab[tabId] || []) : [];
      const nextPreviewUrls =
        removedAtts.length > 0 || removedPending.length > 0
          ? cleanupTabPendingAttachments(removedPending, removedAtts, state.attachmentPreviewUrlById)
          : state.attachmentPreviewUrlById;
      return {
        sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
        previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
        pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: null },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
        failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
        ...(forkSessionId
          ? {
              attachmentsByTab: { ...state.attachmentsByTab, [tabId]: retainedAtts },
              pendingAttachmentsByTab: { ...state.pendingAttachmentsByTab, [tabId]: [] },
              attachmentPreviewUrlById: nextPreviewUrls,
            }
          : {}),
      };
    });
  },

  clearSessionDetailError: (tabId) => {
    if (!tabId) return;
    set((state) => ({
      sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
      failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
    }));
  },

  retryAppSessionLoad: async (tabId) => {
    if (!tabId) return;
    const failedSessionId = get().failedSessionDetailIdByTab[tabId];
    if (!failedSessionId) {
      get().clearSessionDetailError(tabId);
      return;
    }
    await get().selectAppSession(tabId, failedSessionId);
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
        failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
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
        failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
      }));
    }

    try {
      const detail = controller
        ? await fetchSessionDetailWithRetry(wbSessionId, controller.signal)
        : cachedDetail;
      controller?.signal.throwIfAborted();
      if (!detail || !isCurrentLoad() || !get().openTabs.some((t) => t.tabId === tabId)) return;
      if (controller) rememberSessionDetail(detail);
      set((state) => {
        const prevPreviewId = state.previewHistorySessionByTab[tabId]?.session.wb_session_id;
        const forkSessionId =
          prevPreviewId && prevPreviewId !== detail.session.wb_session_id
            ? state.pendingForkSessionIdByTab[tabId]
            : null;
        const existingAtts = state.attachmentsByTab[tabId] || [];
        const retainedAtts = forkSessionId
          ? existingAtts.filter((att) => !att.download_url?.includes(forkSessionId))
          : existingAtts;
        const removedAtts = forkSessionId
          ? existingAtts.filter((att) => Boolean(att.download_url?.includes(forkSessionId)))
          : [];
        const removedPending = forkSessionId ? (state.pendingAttachmentsByTab[tabId] || []) : [];
        const nextPreviewUrls =
          removedAtts.length > 0 || removedPending.length > 0
            ? cleanupTabPendingAttachments(removedPending, removedAtts, state.attachmentPreviewUrlById)
            : state.attachmentPreviewUrlById;
        return {
          sessionDetailLoadingByTab: { ...state.sessionDetailLoadingByTab, [tabId]: false },
          sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
          failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
          previewHistorySessionByTab: {
            ...state.previewHistorySessionByTab,
            [tabId]: {
              session: detail.session,
              messages: reconcileLoadedSessionClarification(
                detail.messages || [],
                detail.pending_clarification,
                { isHistoryPreview: true },
              ),
            },
          },
          ...(state.activeSessionIdByTab[tabId] === detail.session.wb_session_id
            ? {
                messagesByTab: {
                  ...state.messagesByTab,
                  [tabId]: reconcileLoadedSessionClarification(
                    state.messagesByTab[tabId] || detail.messages || [],
                    detail.pending_clarification,
                    { isHistoryPreview: false },
                  ),
                },
              }
            : {}),
          ...(forkSessionId
            ? {
                pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: null },
                attachmentsByTab: { ...state.attachmentsByTab, [tabId]: retainedAtts },
                pendingAttachmentsByTab: { ...state.pendingAttachmentsByTab, [tabId]: [] },
                attachmentPreviewUrlById: nextPreviewUrls,
              }
            : {}),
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
        failedSessionDetailIdByTab: {
          ...state.failedSessionDetailIdByTab,
          [tabId]: options.silent ? null : wbSessionId,
        },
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
        continuedFromSessionIdByTab: { ...state.continuedFromSessionIdByTab, [tabId]: null },
        pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: null },
        sessionDetailErrorByTab: { ...state.sessionDetailErrorByTab, [tabId]: null },
        failedSessionDetailIdByTab: { ...state.failedSessionDetailIdByTab, [tabId]: null },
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
      const prevTotal = get().sessionHistoryTotalByApp[tabId] ?? remaining.length + 1;
      const nextTotal = Math.max(remaining.length, prevTotal - 1);
      set((state) => {
        const nextDeleting = { ...state.deletingSessionIds };
        delete nextDeleting[wbSessionId];
        let clearedFailedError = false;
        const nextDetailError = { ...state.sessionDetailErrorByTab };
        const nextFailedDetailId = { ...state.failedSessionDetailIdByTab };
        for (const [errTabId, failedId] of Object.entries(nextFailedDetailId)) {
          if (failedId === wbSessionId) {
            nextDetailError[errTabId] = null;
            nextFailedDetailId[errTabId] = null;
            clearedFailedError = true;
          }
        }
        const forkSessionId = wasPreviewing ? state.pendingForkSessionIdByTab[tabId] : null;
        const existingAtts = state.attachmentsByTab[tabId] || [];
        const retainedAtts = forkSessionId
          ? existingAtts.filter((att) => !att.download_url?.includes(forkSessionId))
          : existingAtts;
        const removedAtts = forkSessionId
          ? existingAtts.filter((att) => Boolean(att.download_url?.includes(forkSessionId)))
          : [];
        const removedPending = forkSessionId ? (state.pendingAttachmentsByTab[tabId] || []) : [];
        const nextPreviewUrls =
          removedAtts.length > 0 || removedPending.length > 0
            ? cleanupTabPendingAttachments(removedPending, removedAtts, state.attachmentPreviewUrlById)
            : state.attachmentPreviewUrlById;
        return {
          deletingSessionIds: nextDeleting,
          ...(clearedFailedError
            ? {
                sessionDetailErrorByTab: nextDetailError,
                failedSessionDetailIdByTab: nextFailedDetailId,
              }
            : {}),
          sessionHistoryByApp: { ...state.sessionHistoryByApp, [tabId]: remaining },
          sessionHistoryTotalByApp: { ...state.sessionHistoryTotalByApp, [tabId]: nextTotal },
          sessionHistoryNextOffsetByApp: {
            ...state.sessionHistoryNextOffsetByApp,
            [tabId]: remaining.length,
          },
          sessionHistoryHasMoreByApp: {
            ...state.sessionHistoryHasMoreByApp,
            [tabId]: remaining.length < nextTotal,
          },
          ...(wasPreviewing
            ? {
                previewHistorySessionByTab: { ...state.previewHistorySessionByTab, [tabId]: null },
                pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: null },
                ...(forkSessionId
                  ? {
                      attachmentsByTab: { ...state.attachmentsByTab, [tabId]: retainedAtts },
                      pendingAttachmentsByTab: { ...state.pendingAttachmentsByTab, [tabId]: [] },
                      attachmentPreviewUrlById: nextPreviewUrls,
                    }
                  : {}),
              }
            : {}),
        };
      });
      toast.open({ content: '已删除该条聊天记录及对应会话文件', variant: 'success' });
      if (isCurrent) {
        get().startNewAppSession(tabId);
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
    const sessionInstanceId = runtimeSessionByTab.get(tabId)?.instanceId;
    const save = Promise.resolve(previousSave).catch(() => undefined).then(() => {
      if (ownerGeneration !== historyOwnerGeneration) throw new Error('Workbench history owner changed');
      return saveWorkbenchSessionSnapshotApi(currentSessionId, {
        app_id: historyAppId(get().openTabs, tabId),
        app_name: app?.name || tab?.title || tabId,
        agent_id: agentId,
        agent_name: agentName,
        referenced_apps: referencedApps,
        messages: messages.map((message) => sanitizeMessageForPersistence(message) as WorkbenchAssistantMessage),
        session_instance_id: sessionInstanceId,
      });
    });
    historySaveQueue.set(currentSessionId, save);
    try {
      const saved = await save;
      if (ownerGeneration === historyOwnerGeneration) recentSessionDetails.delete(currentSessionId);
      set((prev) => {
        if (ownerGeneration !== historyOwnerGeneration || !prev.openTabs.some((openTab) => openTab.tabId === tabId)) return prev;
        const prevList = prev.sessionHistoryByApp[tabId] || [];
        const isExisting = prevList.some((s) => s.wb_session_id === saved.session.wb_session_id);
        const nextHistory = sortWorkbenchSessions([
          saved.session,
          ...prevList.filter((s) => s.wb_session_id !== saved.session.wb_session_id),
        ]);
        const prevTotal = prev.sessionHistoryTotalByApp[tabId] ?? prevList.length;
        const nextTotal = isExisting ? Math.max(prevTotal, nextHistory.length) : prevTotal + 1;
        const sameSession =
          prev.activeSessionIdByTab[tabId] === currentSessionId && prev.messagesByTab[tabId] === messages;
        return {
          sessionHistoryByApp: { ...prev.sessionHistoryByApp, [tabId]: nextHistory },
          sessionHistoryTotalByApp: { ...prev.sessionHistoryTotalByApp, [tabId]: nextTotal },
          ...(prev.activeSessionIdByTab[tabId] === currentSessionId
            ? { continuedFromSessionIdByTab: { ...prev.continuedFromSessionIdByTab, [tabId]: null } }
            : {}),
          ...(sameSession
            ? {
                messagesByTab: {
                  ...prev.messagesByTab,
                  [tabId]: saved.messages.map((message) => {
                    const original = messages.find((item) => item.id === message.id);
                    return {
                      ...stripCollectionView(message),
                      collectionView: original?.collectionView,
                      taskPlan: original?.taskPlan,
                      verifiedInput: original?.verifiedInput,
                      verificationCandidate: original?.verificationCandidate,
                      fillPlanGuard: original?.fillPlanGuard,
                      clarification: original?.clarification,
                      recipeCandidate: message.recipeCandidate ?? original?.recipeCandidate,
                    };
                  }),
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

  patchTabMessages: async (tabId, operations, app = null) => {
    if (!operations.length) return;
    const state = get();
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
    const sessionInstanceId = runtimeSessionByTab.get(tabId)?.instanceId;
    let shouldFallbackSnapshot = false;

    const patchPromise = Promise.resolve(previousSave).catch(() => undefined).then(() => {
      if (ownerGeneration !== historyOwnerGeneration) throw new Error('Workbench history owner changed');
      return patchWorkbenchSessionMessagesApi(currentSessionId, {
        app_id: historyAppId(get().openTabs, tabId),
        app_name: app?.name || tab?.title || tabId,
        agent_id: agentId,
        agent_name: agentName,
        referenced_apps: referencedApps,
        operations,
        session_instance_id: sessionInstanceId,
      });
    });
    historySaveQueue.set(currentSessionId, patchPromise);
    try {
      const patched = await patchPromise;
      if (ownerGeneration === historyOwnerGeneration) recentSessionDetails.delete(currentSessionId);
      const isLatestQueuedSave = historySaveQueue.get(currentSessionId) === patchPromise;
      const updatedById = new Map(patched.updated_messages.map((item) => [item.id, item]));
      set((prev) => {
        if (ownerGeneration !== historyOwnerGeneration || !prev.openTabs.some((openTab) => openTab.tabId === tabId)) {
          return prev;
        }
        const prevList = prev.sessionHistoryByApp[tabId] || [];
        const isExisting = prevList.some((s) => s.wb_session_id === patched.session.wb_session_id);
        const nextHistory = sortWorkbenchSessions([
          patched.session,
          ...prevList.filter((s) => s.wb_session_id !== patched.session.wb_session_id),
        ]);
        const prevTotal = prev.sessionHistoryTotalByApp[tabId] ?? prevList.length;
        const nextTotal = isExisting ? Math.max(prevTotal, nextHistory.length) : prevTotal + 1;
        const currentMessages = prev.messagesByTab[tabId] || [];
        const canMergeMessages =
          isLatestQueuedSave &&
          prev.activeSessionIdByTab[tabId] === currentSessionId &&
          updatedById.size > 0 &&
          currentMessages.length > 0;
        return {
          sessionHistoryByApp: { ...prev.sessionHistoryByApp, [tabId]: nextHistory },
          sessionHistoryTotalByApp: { ...prev.sessionHistoryTotalByApp, [tabId]: nextTotal },
          ...(canMergeMessages
            ? {
                messagesByTab: {
                  ...prev.messagesByTab,
                  [tabId]: currentMessages.map((original) => {
                    const updated = updatedById.get(original.id);
                    if (!updated) return original;
                    return {
                      ...updated,
                      taskPlan: original.taskPlan,
                      verifiedInput: original.verifiedInput,
                      verificationCandidate: original.verificationCandidate,
                      fillPlanGuard: original.fillPlanGuard,
                      clarification: original.clarification,
                      recipeCandidate: updated.recipeCandidate ?? original.recipeCandidate,
                    };
                  }),
                },
              }
            : {}),
        };
      });
    } catch (err) {
      if (err instanceof WorkbenchApiError && err.status === 404 && err.code === 'WORKBENCH_MESSAGE_NOT_FOUND') {
        shouldFallbackSnapshot = true;
      }
      // Keep in-memory messages intact even if history persistence fails transiently.
    } finally {
      if (historySaveQueue.get(currentSessionId) === patchPromise) historySaveQueue.delete(currentSessionId);
    }
    if (shouldFallbackSnapshot && ownerGeneration === historyOwnerGeneration) {
      await get().persistTabSession(tabId, app);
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
      const manifest = res.skill.manifest;
      if (!slug || manifest.slug !== slug || manifest.app_id !== historyAppId(get().openTabs, tabId) ||
        manifest.source_type !== 'chat_trace' || manifest.enabled_for_chat !== false) throw Error();
      set((state) => ({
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
      toast.open({ content: i18n.t('workbenchSkills.trace'), variant: 'success' });
      if (sourceMessageId) {
        void get().patchTabMessages(
          tabId,
          [{ op: 'patch', msg_id: sourceMessageId, fields: { compiledSkillSlug: slug } }],
          app,
        );
      } else {
        void get().persistTabSession(tabId, app);
      }
      return slug;
    } catch {
      toast.open({
        content: i18n.t('workbenchSkills.traceFailed'),
        variant: 'error',
      });
      return null;
    }
  },

  runAiAnalysis: async (tabId, app, userPrompt, options) => {
    const explicitSkill = options?.explicitSkill ?? null;
    if (desktopOccupied(get(), tabId)) {
      toast.open({ content: i18n.t('workbenchStorage.busy'), variant: 'warning' });
      return;
    }
    const trimmed = userPrompt.trim();
    if (!trimmed && !explicitSkill) return;
    const state = get();
    if (
      state.analyzingByTab[tabId] ||
      state.sessionDetailLoadingByTab[tabId] ||
      state.sessionDetailErrorByTab[tabId]
    ) {
      return;
    }

    const previewSource = state.previewHistorySessionByTab[tabId] ?? null;
    if (previewSource && (options?.draftTrial || options?.taskContract || options?.taskPlan)) {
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
      ...(options?.taskContract || options?.resumeDatasetId ? [] : get().referencedTabsByTab[tabId] ?? []),
      ...(options?.resumeDatasetId ? [] : mentionedOpenTabs.map((item) => item.tabId)),
    ])).slice(0, 4);
    if ([tabId, ...refIds].some((id) => state.recordingByTab[id]?.live || state.recordingByTab[id]?.busy)) {
      toast.open({ content: i18n.t('workbenchTeaching.stopFirst'), variant: 'warning' });
      return;
    }

    const agentId =
      get().selectedAgentByTab[tabId] ||
      (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
      DEFAULT_WORKBENCH_AGENT_ID;

    let prevMessages: WorkbenchAssistantMessage[];
    let wbSessionId: string;
    let continueFromSessionId: string | undefined;
    let previousSession = runtimeSessionByTab.get(tabId);

    if (previewSource && options?.observedRecipeId) {
      // Launching a standalone observed recipe while viewing history starts a clean live session.
      prevMessages = [];
      wbSessionId = generateWorkbenchSessionId();
      continueFromSessionId = undefined;
      runtimeSessionByTab.delete(tabId);
      saveRuntimeSession(tabId, agentId, null);
      previousSession = undefined;
    } else if (previewSource) {
      // Plan A fork: create a brand-new isolated live session while preserving the
      // historical messages above a read-only divider and seeding context server-side.
      prevMessages = prepareContinuedHistoryMessages(
        previewSource.session.wb_session_id,
        previewSource.session.title,
        previewSource.messages,
      );
      wbSessionId = state.pendingForkSessionIdByTab[tabId] || generateWorkbenchSessionId();
      continueFromSessionId = previewSource.session.wb_session_id;
      runtimeSessionByTab.delete(tabId);
      saveRuntimeSession(tabId, agentId, null);
      previousSession = undefined;
    } else {
      prevMessages = get().messagesByTab[tabId] || [];
      wbSessionId =
        get().activeSessionIdByTab[tabId] ||
        (previousSession?.agentId === agentId ? previousSession.sessionId : null) ||
        (!isNewSession ? loadRuntimeSession(tabId, agentId) : null) ||
        generateWorkbenchSessionId();
      continueFromSessionId = state.continuedFromSessionIdByTab[tabId] || undefined;
    }

    const userMsg: WorkbenchAssistantMessage = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'user',
      content: effectivePrompt,
      createdAt: Date.now(),
      mode,
      explicitSkill: explicitSkill ? { slug: explicitSkill.slug, name: explicitSkill.name } : null,
      ...(options?.observedRecipeId && options.observedRecipeMeta
        ? {
            observedRecipeRun: {
              recipeId: options.observedRecipeId,
              name: options.observedRecipeMeta.name,
              menuPath: options.observedRecipeMeta.menuPath,
              metricLabels: options.observedRecipeMeta.metricLabels,
            },
          }
        : {}),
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
      continuedFromSessionIdByTab: {
        ...state.continuedFromSessionIdByTab,
        [tabId]: continueFromSessionId ?? null,
      },
      pendingForkSessionIdByTab: { ...state.pendingForkSessionIdByTab, [tabId]: null },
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

    runtimeSessionByTab.set(tabId, {
      agentId, sessionId: wbSessionId,
      instanceId: previousSession?.sessionId === wbSessionId ? previousSession.instanceId : undefined,
    });
    const controller = new AbortController();
    const streamEntry: RuntimeStream = { controller, wbSessionId };
    activeRuntimeStreams.set(tabId, streamEntry);
    set((state) => ({
      analyzingByTab: { ...state.analyzingByTab, [tabId]: true },
      desktopQueue: state.desktopQueue.filter(id => id !== tabId),
    }));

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

    const referencedTabs: Array<{ app_id: string; tab_id?: string; title: string; snapshot?: ElectronWorkbenchPageSnapshot; apis?: ElectronWorkbenchCapturedApiSummary[] }> = [];
    for (const refId of refIds) {
      if (controller.signal.aborted) return;
      const refTab = get().openTabs.find((t) => t.tabId === refId);
      if (!refTab?.appId || refTab.authStatus === 'sandbox') continue;
      const reference: (typeof referencedTabs)[number] = { app_id: refTab.appId, title: refTab.title };
      if (refTab.tabId.startsWith('tab_')) reference.tab_id = refTab.tabId;
      try {
        const snap = await wb?.inspectPage?.(refId, { disableAutoVisual: true, sameOriginOnly: true });
        if (snap) {
          reference.snapshot = snap;
          reference.apis = (await wb?.listApis?.(refId))?.apis?.slice(0, 12);
        }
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
    // Never publish model deltas, private reasoning, or intermediate claims as task progress.
    let pendingReply = '';
    let usedVisualFallback = false;
    let receiptCheck: Promise<boolean> | undefined;
    const checkedFiles = new Map<string, string>();
    let artifactCount = 0;
    let streamStarted = false;
    let streamDone = false;
    let streamError = '';
    let streamErrorCode = '';
    let streamDetailKey = '';
    let incompleteNotice = '';
    let preflightBlocked = false;
    let turnRecovery: WorkbenchAssistantMessage['recovery'];
    let turnClarification: WorkbenchAssistantMessage['clarification'];
    let verifiedInput: WorkbenchAssistantMessage['verifiedInput'];
    let dataRunId: string | undefined;
    let taskPlan: TaskPlan | undefined;
    let pendingReview = false;
    let verdict: ReturnType<typeof verificationSummary> | undefined;
    let browserUnavailable = false;
    let canCompileSkill: boolean | undefined;
    let recipeCandidate: import('./types').WorkbenchObservedRecipeCandidate | undefined;
    let pendingActivateTabId: string | null = null;
    let pendingActivateLabel = '';
    const openedTabsInTurn: Array<{ tabId: string; title: string; url?: string; sandbox: boolean }> = [];
    let resolvedAgentName = get().agents.find((a) => a.agent_id === agentId)?.name || '通用 AI 助手 · WorkPal';
    const streamTrace: WorkbenchStepTraceItem[] = [];
    let oaReview: ReturnType<typeof parseOaDraftPrefillReview> = null;
    let streamFillPlan: WorkbenchFillPlanItem[] = [];
    let streamFillPlanTargetTabId: string | null = null;
    let streamFillPlanTargetAppId: string | null = null;
    let streamFillPlanTargetAppName: string | null = null;
    let streamFillPlanTargetUrlPath: string | null = null;
    let streamFillPlanTargetGuard: string | null = null;
    let streamFillPlanSourceDatasetId: string | null = null;
    let streamFillPlanSourceAppName: string | null = null;
    let streamRisks: Array<{ severity: 'high' | 'medium' | 'low'; title: string; detail: string; field_id?: string | null }> = [];
    let streamRequiresHumanSubmit = false;
    let streamExcel: WorkbenchExcelArtifact | null = null;
    const streamArtifacts = new Map<string, WorkbenchGenericArtifact>();
    const streamShots: WorkbenchScreenshotDeliverable[] = [];
    const streamCharts = new Map<string, NonNullable<WorkbenchAssistantMessage['pageTrend']>>();
    let runtimeRun: WorkbenchAssistantMessage['runtimeRun'];
    const collectionStream = new CollectionStream();
    const collections = collectionStream.cards;
    let ownsTerminal = false;
    const flowProposals: NonNullable<WorkbenchAssistantMessage['flowProposals']> = [];
    streamEntry.getDelivery = () => ({
      excelArtifact: streamExcel,
      artifacts: streamArtifacts.size > 0 ? [...streamArtifacts.values()] : undefined,
      screenshots: streamShots.length > 0 ? streamShots : undefined,
      analysisCharts: [...streamCharts].map(([datasetId, chart]) => ({ datasetId, chart })),
      runtimeRun,
      collections: collections.length ? [...collections] : undefined,
      flowProposals: flowProposals.length ? [...flowProposals] : undefined,
    });

    const turnSelectionGen = get().selectionGenerationByTab[tabId] || 0;
    const ownsStream = () => activeRuntimeStreams.get(tabId) === streamEntry && !controller.signal.aborted &&
      (get().selectionGenerationByTab[tabId] || 0) === turnSelectionGen;

    try {
      const currentTab = get().openTabs.find((tab) => tab.tabId === tabId);
      const activeMeta = get().activeBindingMetaByTab[tabId];
      const context = {
        wb_session_id: wbSessionId,
        context_tab_id: currentTab?.tabId || tabId,
        app_id: historyAppId(get().openTabs, tabId),
        agent_id: agentId,
        mode,
        ...(activeMeta
          ? {
              binding_source: activeMeta.binding_source,
              binding_id: activeMeta.binding_id,
              ...(activeMeta.app_instance_id ? { app_instance_id: activeMeta.app_instance_id } : {}),
              ...(activeMeta.scene_key ? { scene_key: activeMeta.scene_key } : {}),
              ...(activeMeta.assistant_ref ? { assistant_ref: activeMeta.assistant_ref } : {}),
            }
          : {}),
      };
      const digest = options?.taskContract ? await contractDigest(options.taskContract) : undefined;
      const binding = await bindWorkbenchExecution(context, controller.signal);
      if (!ownsStream()) return;
      runtimeSessionByTab.set(tabId, {
        agentId,
        sessionId: wbSessionId,
        instanceId: binding.session_instance_id,
        bindingSource: activeMeta?.binding_source || 'personal',
        bindingId: activeMeta?.binding_id || agentId,
      });
      const openTabsPayload = get()
        .openTabs
        .filter((t): t is typeof t & { appId: string } => t.authStatus !== 'sandbox' && Boolean(t.tabId) && typeof t.appId === 'string' && Boolean(t.appId))
        .slice(0, 16)
        .map((t) => ({
          tab_id: t.tabId,
          app_id: t.appId,
          title: (t.title || t.appId).slice(0, 120),
          ...(t.url ? { url: t.url } : {}),
        }));
      const { activeTabId: currentActiveTabId, openTabs } = get();
      const sandboxSnapshot = sandboxTabSnapshot(openTabs, currentActiveTabId, refIds, [...recentSandboxTabs].reverse());
      const activeTabIdPayload =
        typeof currentActiveTabId === 'string' && /^tab_[a-f0-9]{32}$/.test(currentActiveTabId)
          ? currentActiveTabId
          : undefined;
      await streamWorkbenchRuntimeTurnApi(
        {
          ...context,
          session_instance_id: binding.session_instance_id,
          turn_request_id: userMsg.id,
          ...(continueFromSessionId ? { continue_from_session_id: continueFromSessionId } : {}),
          draft_trial: options?.draftTrial,
          task_contract: options?.taskContract,
          plan_token: options?.taskPlan?.token,
          intent_digest: options?.taskPlan?.intent_digest,
          app_name: app?.name || get().openTabs.find((t) => t.tabId === tabId)?.title || tabId,
          user_prompt: effectivePrompt,
          ...(options?.resumeOnCurrentPage ? { resume_on_current_page: true } : {}),
          ...(options?.resumeTicketId ? { resume_ticket_id: options.resumeTicketId } : {}),
          ...(options?.resumeDatasetId ? { resume_dataset_id: options.resumeDatasetId } : {}),
          ...(options?.navChoice ? { nav_choice: options.navChoice } : {}),
          ...(options?.tabChoice ? { tab_choice: options.tabChoice } : {}),
          ...(options?.clarificationReply ? { clarification_reply: options.clarificationReply } : {}),
          ...(options?.observedRecipeId ? { observed_recipe_id: options.observedRecipeId } : {}),
          ...(explicitSkill?.slug ? { explicit_skill_slug: explicitSkill.slug, method_revision: explicitSkill.revision } : {}),
          page_snapshot: pageSnapshot,
          captured_apis: capturedApis,
          referenced_tabs: referencedTabs,
          mentioned_apps: mentionedApps,
          ...(openTabsPayload.length > 0 ? { open_tabs: openTabsPayload } : {}),
          ...sandboxSnapshot,
          ...(activeTabIdPayload ? { active_tab_id: activeTabIdPayload } : {}),
          attachments,
        },
        (frame) => {
          if (!ownsStream() || streamDone || streamError) return;
          if (frame.event === 'turn.started') {
            if (streamEntry.turnId || (frame.data.wb_session_id !== undefined && frame.data.wb_session_id !== wbSessionId)) {
              streamError = i18n.t('workbenchVerification.unmet');
              return;
            }
            streamStarted = true;
            browserUnavailable = frame.data.browser_unavailable === true;
            saveRuntimeSession(tabId, agentId, wbSessionId);
            if (typeof frame.data.turn_id === 'string') streamEntry.turnId = frame.data.turn_id;
            if (typeof frame.data.agent_name === 'string' && frame.data.agent_name) {
              resolvedAgentName = frame.data.agent_name;
            }
          } else if (frame.event === 'turn.stage') {
            streamStarted = true;
            const stageId = String(frame.data.stage_id || `stage_${streamTimeline.length + 1}`);
            const rawStatus = String(frame.data.status || 'running');
            const stageStatus: WorkbenchExecutionSpan['status'] =
              rawStatus === 'done'
                ? 'done'
                : rawStatus === 'error'
                  ? 'error'
                  : rawStatus === 'blocked'
                    ? 'skipped'
                    : 'running';
            const label = frame.data.label === 'workbenchPlan.resumingCollection'
              ? i18n.t('workbenchPlan.resumingCollection')
              : String(frame.data.label || stageId);
            const detail = typeof frame.data.detail === 'string' ? frame.data.detail : undefined;
            const durationMs = typeof frame.data.duration_ms === 'number' ? frame.data.duration_ms : undefined;
            const existing = [...streamTimeline].reverse().find(
              (s) => s.kind === 'stage' && s.stageId === stageId,
            );
            if (existing && existing.status === 'running' && stageStatus === 'running') {
              if (label) existing.label = label;
              if (detail) existing.resultPreview = detail;
            } else if (existing && stageStatus !== 'running') {
              existing.status = stageStatus;
              existing.label = label || existing.label;
              if (detail) existing.resultPreview = detail;
              if (durationMs !== undefined) existing.durationMs = durationMs;
              else if (existing.startedAt) existing.durationMs = Math.max(0, Date.now() - existing.startedAt);
            } else {
              for (const prev of streamTimeline) {
                if (prev.kind === 'stage' && prev.status === 'running') {
                  prev.status = 'done';
                  if (prev.startedAt) prev.durationMs = Math.max(0, Date.now() - prev.startedAt);
                }
              }
              streamTimeline.push({
                id: `stage_${stageId}_${streamTimeline.length + 1}`,
                kind: 'stage',
                stageId,
                status: stageStatus,
                label,
                resultPreview: detail,
                startedAt: Date.now(),
                durationMs,
              });
            }
            const snapshotTimeline = streamTimeline.map((s) => ({ ...s }));
            const nextPhase =
              stageId === 'planning' || stageId === 'binding'
                ? 'planning'
                : stageId === 'preparing' || stageId === 'discovering'
                  ? 'inspecting'
                  : 'acting';
            set((state) => {
              const cur = state.automationRunByTab[tabId];
              if (!cur || cur.status === 'stopping') return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    currentLabel: label,
                    phase: nextPhase,
                    phaseDetail: detail,
                    hasPageActivity: cur.hasPageActivity || stageId === 'navigating' || stageId === 'collecting',
                    timeline: snapshotTimeline,
                  },
                },
              };
            });
          } else if (frame.event === 'ui.data_progress') {
            const rows = Number(frame.data.rows);
            const limit = Number(frame.data.row_limit);
            if (Number.isSafeInteger(rows) && Number.isSafeInteger(limit) && rows > 0 && rows <= limit) {
              const progressLabel = i18n.t('workbenchCollection.inProgress', { rows, limit });
              const activeCollect = [...streamTimeline]
                .reverse()
                .find((s) => s.kind === 'stage' && s.stageId === 'collecting' && s.status === 'running');
              if (activeCollect) {
                activeCollect.resultPreview = progressLabel;
              }
              const snapshotTimeline = activeCollect ? streamTimeline.map((s) => ({ ...s })) : undefined;
              set((state) => {
                const current = state.automationRunByTab[tabId];
                if (!current || current.status !== 'running') return state;
                return {
                  automationRunByTab: {
                    ...state.automationRunByTab,
                    [tabId]: {
                      ...current,
                      currentLabel: progressLabel,
                      ...(snapshotTimeline ? { timeline: snapshotTimeline } : {}),
                    },
                  },
                };
              });
            }
          } else if (frame.event === 'ui.vision') {
            usedVisualFallback = true;
          } else if (frame.event === 'ui.task_plan') {
            taskPlan = parseTaskPlan(frame.data, effectivePrompt);
            if (!matchesDraftTrial(taskPlan, options?.draftTrial)) {
              taskPlan = undefined;
              streamError = i18n.t('workbenchPlan.draftInvalid');
            }
          } else if (frame.event === 'ui.collection') {
            if (streamEntry.turnId &&
                (frame.data.turn_request_id === undefined || frame.data.turn_request_id === userMsg.id) &&
                (frame.data.turn_id === undefined || frame.data.turn_id === streamEntry.turnId) &&
                (frame.data.wb_session_id === undefined || frame.data.wb_session_id === wbSessionId) &&
                (frame.data.request_id === undefined || frame.data.request_id === userMsg.id)) {
              collectionStream.accept(frame.data);
            }
          } else if (frame.event === 'ui.flow_proposal') {
            const p = frame.data as unknown as NonNullable<WorkbenchAssistantMessage['flowProposals']>[number];
            if (p && typeof p.proposal_id === 'string' && typeof p.flow_name === 'string') {
              const existingIdx = flowProposals.findIndex((item) => item.proposal_id === p.proposal_id);
              if (existingIdx >= 0) {
                flowProposals.splice(existingIdx, 1, p);
              } else {
                flowProposals.push(p);
                if (flowProposals.length > 6) flowProposals.shift();
              }
            }
          } else if (frame.event === 'ui.run') {
            const runId = frame.data.run_id;
            const taskId = frame.data.task_id;
            if (frame.data.kind === 'data' && typeof runId === 'string' && /^run_req_[a-f0-9]{32}$/.test(runId)) {
              dataRunId = runId;
            }
            if (typeof runId === 'string' && typeof taskId === 'string') {
              runtimeRun = { runId, taskId, sessionId: wbSessionId };
            }
          } else if (frame.event === 'tool.start') {
            streamStarted = true;
            hasStructuredToolSpans = true;
            const spanId = String(frame.data.span_id || `tool_${streamTimeline.length + 1}`);
            const toolName = String(frame.data.tool_name || '').trim();
            const toolKindRaw = String(frame.data.kind || 'tool').trim();
            const toolKind: 'browser' | 'mcp' | 'tool' =
              toolKindRaw === 'browser' || toolKindRaw === 'mcp' ? toolKindRaw : 'tool';
            const label = String(frame.data.label || toolName || '执行工具');
            const argsPreview = typeof frame.data.args_preview === 'string' ? frame.data.args_preview : undefined;
            const args = typeof frame.data.args === 'string' ? frame.data.args : undefined;
            const pageActivity = frame.data.page_activity === true;
            const parentSpanId =
              typeof frame.data.parent_span_id === 'string' && frame.data.parent_span_id.trim()
                ? frame.data.parent_span_id.trim()
                : undefined;
            streamTimeline.push({
              id: spanId,
              kind: 'tool',
              status: 'running',
              ...(parentSpanId ? { parentSpanId } : {}),
              toolName,
              toolKind,
              label,
              channel: resolveWorkbenchStepChannel(toolName),
              argsPreview,
              args,
              startedAt: Date.now(),
            });
            const snapshotTimeline = streamTimeline.map((s) => ({ ...s }));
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
            const snapshot = streamTimeline.map((span) => ({ ...span }));
            set((state) => {
              const run = state.automationRunByTab[tabId];
              if (!run || run.status === 'stopping') return state;
              return { automationRunByTab: { ...state.automationRunByTab, [tabId]: { ...run, timeline: snapshot } } };
            });
          } else if (frame.event === 'ui.delegate_start') {
            streamStarted = true;
            hasStructuredToolSpans = true;
            const delegateId = String(frame.data.delegate_id || `wbdlg_${streamTimeline.length + 1}`);
            const targetAppId = String(frame.data.app_id || '').trim();
            const targetAppName = String(frame.data.app_name || targetAppId || '').trim();
            const targetTabId = String(frame.data.tab_id || '').trim();
            const tierRaw = String(frame.data.tier || 'L2');
            const tier: 'L0' | 'L1' | 'L2' = tierRaw === 'L0' || tierRaw === 'L1' ? tierRaw : 'L2';
            const assistantName = String(frame.data.assistant_name || '专用助理').trim();
            const srcRaw = String(frame.data.assistant_source || 'general');
            const assistantSource: 'official' | 'shared' | 'personal' | 'general' =
              srcRaw === 'official' || srcRaw === 'shared' || srcRaw === 'personal' ? srcRaw : 'general';
            const selRaw = String(frame.data.selection || 'optional');
            const selection: 'forced' | 'default' | 'optional' =
              selRaw === 'forced' || selRaw === 'default' ? selRaw : 'optional';
            const zoneRaw = String(frame.data.model_egress_zone || 'unknown');
            const modelEgressZone: 'local' | 'intranet' | 'external' | 'unknown' =
              zoneRaw === 'local' || zoneRaw === 'intranet' || zoneRaw === 'external' ? zoneRaw : 'unknown';
            const goalPreview = typeof frame.data.goal_preview === 'string' ? frame.data.goal_preview : undefined;
            const delegateLabel = targetAppName ? `${targetAppName} · ${assistantName}` : assistantName;
            streamTimeline.push({
              id: delegateId,
              kind: 'delegate',
              status: 'running',
              label: delegateLabel,
              resultPreview: goalPreview,
              startedAt: Date.now(),
              delegateMeta: {
                delegateId,
                targetAppId,
                targetAppName,
                targetTabId,
                tier,
                assistantName,
                assistantSource,
                selection,
                modelEgressZone,
              },
            });
            const snapshot = streamTimeline.map((span) => ({ ...span }));
            set((state) => {
              const cur = state.automationRunByTab[tabId];
              if (!cur || cur.status === 'stopping') return state;
              return {
                automationRunByTab: {
                  ...state.automationRunByTab,
                  [tabId]: {
                    ...cur,
                    currentLabel: delegateLabel,
                    phase: 'acting',
                    hasPageActivity: true,
                    timeline: snapshot,
                  },
                },
              };
            });
          } else if (frame.event === 'ui.delegate_end') {
            streamStarted = true;
            const delegateId = String(frame.data.delegate_id || '');
            const statusRaw = String(frame.data.status || 'done');
            const status: WorkbenchExecutionSpan['status'] = statusRaw === 'error' ? 'error' : 'done';
            const durationMs = typeof frame.data.duration_ms === 'number' ? frame.data.duration_ms : undefined;
            const target =
              streamTimeline.find((s) => s.id === delegateId && s.kind === 'delegate') ||
              [...streamTimeline].reverse().find((s) => s.kind === 'delegate' && s.status === 'running');
            if (target) {
              target.status = status;
              if (durationMs !== undefined) target.durationMs = durationMs;
              else if (target.startedAt) target.durationMs = Math.max(0, Date.now() - target.startedAt);
              if (target.delegateMeta) {
                target.delegateMeta = {
                  ...target.delegateMeta,
                  datasetCount: typeof frame.data.dataset_count === 'number' ? frame.data.dataset_count : target.delegateMeta.datasetCount,
                  rowCount: typeof frame.data.row_count === 'number' ? frame.data.row_count : target.delegateMeta.rowCount,
                  stepsUsed: typeof frame.data.steps_used === 'number' ? frame.data.steps_used : target.delegateMeta.stepsUsed,
                  errorCode: typeof frame.data.error_code === 'string' ? frame.data.error_code : null,
                };
              }
            }
            const snapshot = streamTimeline.map((span) => ({ ...span }));
            set((state) => {
              const run = state.automationRunByTab[tabId];
              if (!run || run.status === 'stopping') return state;
              return { automationRunByTab: { ...state.automationRunByTab, [tabId]: { ...run, timeline: snapshot } } };
            });
          } else if (frame.event === 'text.final') {
            streamStarted = true;
            pendingReply = typeof frame.data.text === 'string' ? frame.data.text : '';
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
            oaReview = parseOaDraftPrefillReview(frame.data.oa_draft_review);
            streamStarted = true;
            if (Array.isArray(frame.data.fill_plan)) {
              streamFillPlan = frame.data.fill_plan as WorkbenchFillPlanItem[];
            }
            if (Array.isArray(frame.data.risk_findings)) {
              streamRisks = frame.data.risk_findings as typeof streamRisks;
            }
            streamRequiresHumanSubmit = Boolean(frame.data.requires_human_submit);
            streamFillPlanTargetTabId =
              typeof frame.data.target_tab_id === 'string' && frame.data.target_tab_id.trim()
                ? frame.data.target_tab_id.trim()
                : null;
            streamFillPlanTargetAppId =
              typeof frame.data.target_app_id === 'string' && frame.data.target_app_id.trim()
                ? frame.data.target_app_id.trim()
                : null;
            streamFillPlanTargetAppName =
              typeof frame.data.target_app_name === 'string' && frame.data.target_app_name.trim()
                ? frame.data.target_app_name.trim()
                : null;
            streamFillPlanTargetUrlPath =
              typeof frame.data.target_url_path === 'string' && frame.data.target_url_path.trim()
                ? frame.data.target_url_path.trim()
                : null;
            streamFillPlanTargetGuard =
              typeof frame.data.target_fill_guard === 'string' && frame.data.target_fill_guard.trim()
                ? frame.data.target_fill_guard.trim()
                : null;
            streamFillPlanSourceDatasetId =
              typeof frame.data.source_dataset_id === 'string' && frame.data.source_dataset_id.trim()
                ? frame.data.source_dataset_id.trim()
                : null;
            streamFillPlanSourceAppName =
              typeof frame.data.source_app_name === 'string' && frame.data.source_app_name.trim()
                ? frame.data.source_app_name.trim()
                : null;
          } else if (frame.event === 'browser.inspect_form.requested') {
            const inspectId = frame.data.inspect_id;
            const turnId = frame.data.turn_id;
            const targetTabId = frame.data.tab_id;
            if (
              typeof inspectId !== 'string' ||
              typeof turnId !== 'string' ||
              typeof targetTabId !== 'string' ||
              turnId !== streamEntry.turnId ||
              frame.data.wb_session_id !== wbSessionId
            ) {
              return;
            }
            const expectedOrigins = Array.isArray(frame.data.expected_origins)
              ? frame.data.expected_origins
                  .filter((o): o is string => typeof o === 'string' && Boolean(o.trim()))
                  .map((o) => o.toLowerCase())
              : [];
            const timeoutMs =
              typeof frame.data.timeout_ms === 'number' && frame.data.timeout_ms > 0
                ? Math.min(frame.data.timeout_ms, 15_000)
                : 15_000;
            const inspectController = new AbortController();
            const inspectSignal = inspectController.signal;
            const abortInspect = () => inspectController.abort();
            if (controller.signal.aborted) abortInspect();
            else controller.signal.addEventListener('abort', abortInspect, { once: true });
            const timeoutHandle = setTimeout(abortInspect, timeoutMs);
            void (async () => {
              try {
                const deskWb = window.jiuwenDesktop?.workbench;
                if (!deskWb?.inspectPage) {
                  if (!inspectSignal.aborted) {
                    await submitWorkbenchFormInspectApi(
                      {
                        wb_session_id: wbSessionId,
                        turn_id: turnId,
                        inspect_id: inspectId,
                        tab_id: targetTabId,
                        error: 'DESKTOP_REQUIRED',
                      },
                      inspectSignal,
                    );
                  }
                  return;
                }
                const liveTab = get().openTabs.find(
                  (t) => t.tabId === targetTabId && t.authStatus !== 'sandbox',
                );
                if (!liveTab) {
                  if (!inspectSignal.aborted) {
                    await submitWorkbenchFormInspectApi(
                      {
                        wb_session_id: wbSessionId,
                        turn_id: turnId,
                        inspect_id: inspectId,
                        tab_id: targetTabId,
                        error: 'TAB_NOT_FOUND',
                      },
                      inspectSignal,
                    );
                  }
                  return;
                }
                let snap: ElectronWorkbenchPageSnapshot | null = null;
                let inspectErr:
                  | 'FORM_INSPECT_FAILED'
                  | 'TAB_BUSY'
                  | 'TAB_NOT_FOUND'
                  | 'ORIGIN_MISMATCH'
                  | undefined;
                try {
                  snap = await deskWb.inspectPage(targetTabId, {
                    disableAutoVisual: true,
                    sameOriginOnly: true,
                  });
                } catch (err) {
                  const msg = err instanceof Error ? err.message : String(err || '');
                  if (msg.includes('TAB_RECORDING') || msg.includes('TAB_BUSY')) {
                    inspectErr = 'TAB_BUSY';
                  } else if (msg.includes('尚未激活') || msg.includes('休眠')) {
                    inspectErr = 'TAB_NOT_FOUND';
                  } else {
                    inspectErr = 'FORM_INSPECT_FAILED';
                  }
                }
                if (snap && !inspectErr && expectedOrigins.length > 0) {
                  try {
                    const actualOrigin = new URL(snap.url || '').origin.toLowerCase();
                    if (!expectedOrigins.includes(actualOrigin)) {
                      inspectErr = 'ORIGIN_MISMATCH';
                    }
                  } catch {
                    inspectErr = 'ORIGIN_MISMATCH';
                  }
                }
                if (!inspectSignal.aborted) {
                  if (inspectErr || !snap) {
                    await submitWorkbenchFormInspectApi(
                      {
                        wb_session_id: wbSessionId,
                        turn_id: turnId,
                        inspect_id: inspectId,
                        tab_id: targetTabId,
                        error: inspectErr || 'FORM_INSPECT_FAILED',
                      },
                      inspectSignal,
                    );
                  } else {
                    const sanitizedForms = (snap.forms || []).slice(0, 100).map((f) => ({
                      fieldId: String(f.fieldId || '').slice(0, 64),
                      tag: String(f.tag || 'input').slice(0, 32),
                      inputType: String(f.inputType || 'text').slice(0, 32),
                      name: String(f.name || '').slice(0, 80),
                      label: String(f.label || '').slice(0, 80),
                      placeholder: String(f.placeholder || '').slice(0, 120),
                      required: Boolean(f.required),
                      disabled: Boolean(f.disabled),
                      currentValue: String(f.currentValue || '').slice(0, 300),
                      options: Array.isArray(f.options)
                        ? f.options.slice(0, 40).map((opt) => ({
                            value: String(opt?.value || '').slice(0, 100),
                            text: String(opt?.text || '').slice(0, 100),
                          }))
                        : [],
                    }));
                    await submitWorkbenchFormInspectApi(
                      {
                        wb_session_id: wbSessionId,
                        turn_id: turnId,
                        inspect_id: inspectId,
                        tab_id: targetTabId,
                        url: String(snap.url || '').slice(0, 2048),
                        title: String(snap.title || '').slice(0, 200),
                        fill_guard: snap.fillGuard || null,
                        forms: sanitizedForms,
                      },
                      inspectSignal,
                    );
                  }
                }
              } finally {
                clearTimeout(timeoutHandle);
                controller.signal.removeEventListener('abort', abortInspect);
              }
            })().catch(() => {});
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
            artifactCount += 1;
            if (frame.data.checked_output === true && typeof frame.data.checked_artifact_ref === 'string' &&
                typeof frame.data.delivery_sha256 === 'string') {
              checkedFiles.set(frame.data.checked_artifact_ref, frame.data.delivery_sha256);
            }
            streamStarted = true;
            const excel = frame.data.excel_artifact as WorkbenchExcelArtifact | undefined;
            const path = typeof frame.data.file_path === 'string' ? frame.data.file_path : excel?.file_path;
            const receipt = typeof frame.data.checked_artifact_ref === 'string'
              ? { receiptSessionId: wbSessionId, historyArtifactRef: frame.data.checked_artifact_ref }
              : {};
            if (excel && path && !streamExcel) {
              streamExcel = { ...excel, ...receipt };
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
                ...receipt,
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
              let reusedSandbox = false;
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
                      const requestedReuseId = typeof frame.data.reuse_tab_id === 'string'
                        ? frame.data.reuse_tab_id.trim()
                        : '';
                      const allowReuse = frame.data.new_tab !== true;
                      const currentTabs = get().openTabs;
                      const existingSandbox = allowReuse
                        ? (
                            (requestedReuseId
                              ? currentTabs.find(
                                  (item) =>
                                    item.tabId === requestedReuseId
                                    && item.authStatus === 'sandbox'
                                    && Boolean(item.pinnedOrigin)
                                    && isCompatibleTabOrigin(parsedTargetUrl.href, item.pinnedOrigin || ''),
                                )
                              : undefined)
                            || [...currentTabs].reverse().find(
                              (item) =>
                                item.authStatus === 'sandbox'
                                && (!item.ownerDrawerTabId || item.ownerDrawerTabId === tabId)
                                && Boolean(item.pinnedOrigin)
                                && isCompatibleTabOrigin(parsedTargetUrl.href, item.pinnedOrigin || ''),
                            )
                          )
                        : undefined;
                      if (existingSandbox) {
                        const reuseId = existingSandbox.tabId;
                        set((state) => ({
                          openTabs: state.openTabs.map((item) =>
                            item.tabId === reuseId ? { ...item, ownerDrawerTabId: tabId } : item,
                          ),
                        }));
                        if (await get().navigateTab(reuseId, parsedTargetUrl.href, false, signal)) {
                          openedId = reuseId;
                          displayLabel = parsedTargetUrl.hostname;
                          reusedSandbox = true;
                        }
                      }
                      const reusedTabVanished = Boolean(
                        existingSandbox && !get().openTabs.some((item) => item.tabId === existingSandbox.tabId),
                      );
                      if (!openedId && !signal.aborted && (!existingSandbox || reusedTabVanished)) {
                        const newTabId = get().openBlankTab(true);
                        set((state) => ({
                          openTabs: state.openTabs.map((item) =>
                            item.tabId === newTabId ? { ...item, ownerDrawerTabId: tabId } : item,
                          ),
                        }));
                        if (await get().navigateTab(newTabId, parsedTargetUrl.href, true, signal)) {
                          openedId = newTabId;
                          displayLabel = parsedTargetUrl.hostname;
                        }
                      }
                    }
                  }
                } catch {
                  // Report a bounded action failure to the active Workbench turn.
                }
                if (openedId && !signal.aborted) {
                  const resolvedOpenedId = openedId;
                  const openedTabObj = get().openTabs.find((item) => item.tabId === resolvedOpenedId);
                  const tabTitle = openedTabObj?.title || displayLabel;
                  const isSandboxTab = openedTabObj?.authStatus === 'sandbox' || target?.kind === 'url';
                  if (!openedTabsInTurn.some((item) => item.tabId === resolvedOpenedId)) {
                    openedTabsInTurn.push({
                      tabId: resolvedOpenedId,
                      title: tabTitle || displayLabel || resolvedOpenedId,
                      ...(target?.kind === 'url' && typeof target.url === 'string' ? { url: target.url } : {}),
                      sandbox: isSandboxTab,
                    });
                  }
                  set((state) => {
                    const cur = state.automationRunByTab[tabId];
                    if (!cur) return state;
                    return {
                      automationRunByTab: {
                        ...state.automationRunByTab,
                        [tabId]: { ...cur, activeTargetTabId: resolvedOpenedId },
                      },
                    };
                  });
                  if (frame.data.activate === true) {
                    const currentActiveId = get().activeTabId;
                    const currentActiveObj = get().openTabs.find((item) => item.tabId === currentActiveId);
                    const watchingThisConversation =
                      currentActiveId === tabId || currentActiveObj?.ownerDrawerTabId === tabId;
                    if (watchingThisConversation && get().openTabs.some((item) => item.tabId === resolvedOpenedId)) {
                      if (currentActiveId !== resolvedOpenedId) {
                        get().setActiveTabId(resolvedOpenedId);
                        if (tabTitle) {
                          toast.open({
                            content: i18n.t('workbenchTabs.switchedToOpenedTab', { title: tabTitle }),
                            variant: 'info',
                          });
                        }
                      }
                    } else {
                      pendingActivateTabId = resolvedOpenedId;
                      pendingActivateLabel = tabTitle;
                    }
                  } else if (tabTitle && !reusedSandbox) {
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
          } else if (frame.event === 'handoff.checking' || frame.event === 'handoff.verified') {
            set((state) => {
              const run = state.automationRunByTab[tabId];
              const pending = run?.pendingApproval;
              if (!pending?.handoff || run.status === 'stopping' || streamEntry.cancellationRequested ||
                  pending.runtimeSessionId !== frame.data.wb_session_id || pending.runtimeTurnId !== frame.data.turn_id ||
                  pending.runtimeApprovalId !== frame.data.approval_id) return state;
              const verified = frame.event === 'handoff.verified';
              return { automationRunByTab: { ...state.automationRunByTab, [tabId]: {
                ...run,
                status: verified ? 'running' : 'waiting_approval',
                phase: verified ? 'inspecting' : 'waiting_approval',
                currentLabel: i18n.t(verified ? 'workbenchHandoff.verified' : 'workbenchHandoff.checking'),
                pendingApproval: verified ? null : {
                  ...pending, handoff: { ...pending.handoff, checking: true, uncertain: false },
                },
              } } };
            });
          } else if (frame.event === 'approval.required') {
            streamStarted = true;
            if (streamEntry.cancellationRequested) return;
            const approvalId = String(frame.data.approval_id || '');
            const label = String(frame.data.label || '高危操作');
            const reason = String(frame.data.reason || '命中高危提交护栏，请人工确认');
            const actionType = (String(frame.data.action_type || 'click') as WorkbenchStepAction['type']);
            const targetTabForApproval =
              typeof frame.data.tab_id === 'string' && frame.data.tab_id.trim()
                ? frame.data.tab_id.trim()
                : tabId;
            const targetTabObj = get().openTabs.find((item) => item.tabId === targetTabForApproval);
            const approvalPageUrl =
              typeof frame.data.page_url === 'string' && frame.data.page_url.trim()
                ? frame.data.page_url.trim()
                : (targetTabObj?.url || pageSnapshot?.url || '');
            const isHandoff = frame.data.kind === 'auth_handoff';
            const reasonCode = frame.data.reason_code;
            const availability = frame.data.availability;
            const expiresAt = frame.data.expires_at_ms;
            if (!approvalId || frame.data.wb_session_id !== wbSessionId || frame.data.turn_id !== streamEntry.turnId ||
                (isHandoff ? actionType !== 'human_handoff' || !targetTabObj || !Number.isSafeInteger(expiresAt) ||
                  !['sign_in', 'verification', 'still_blocked', 'not_ready'].includes(String(reasonCode)) ||
                  (availability !== 'visible' && availability !== 'switchable')
                : actionType === 'human_handoff' || (frame.data.kind !== 'external_open' &&
                  frame.data.kind !== 'skill_checkpoint'))) {
              get().abortTabAutomation(tabId);
              return;
            }
            if (isHandoff) {
              if (get().automationRunByTab[tabId]?.pendingApproval?.runtimeApprovalId === approvalId) return;
              get().exitFocusModeIfActive();
              get().setAiDrawerOpen(true);
            }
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
                    activeTargetTabId: targetTabForApproval,
                    currentLabel:
                      isHandoff
                        ? i18n.t('workbenchHandoff.title')
                        : `等待人工确认：${label}`,
                    pendingApproval: {
                      tabId,
                      targetTabId: targetTabForApproval,
                      action: { type: actionType, label, high_risk: actionType !== 'human_handoff', reason },
                      targetText: isHandoff ? i18n.t('workbenchHandoff.title') : label,
                      pageUrl: isHandoff ? '' : approvalPageUrl,
                      ...(isHandoff ? { handoff: {
                        reason: reasonCode as 'sign_in' | 'verification' | 'still_blocked' | 'not_ready',
                        availability: availability as 'visible' | 'switchable',
                        expiresAt: Number(expiresAt), checking: false,
                      } } : {}),
                      reason: isHandoff ? '' : reason,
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
            if (options?.draftTrial) {
              streamError = i18n.t('workbenchPlan.draftInvalid');
              return;
            }
            const sameTurn = frame.data.discard_summary !== true && !!streamEntry.turnId &&
              frame.data.turn_id === streamEntry.turnId && frame.data.wb_session_id === wbSessionId &&
              frame.data.artifact_count === artifactCount && !streamTimeline.some((span) => span.kind !== 'stage' && span.status === 'running');
            const receipt = frame.data.verification;
            const bound = sameTurn && receipt && typeof receipt === 'object' && 'request_id' in receipt &&
              receipt.request_id === userMsg.id;
            if (bound) {
              const plan = options?.taskPlan ?? taskPlan;
              receiptCheck = Promise.all([contractDigest(receipt), plan?.pin && contractDigest(plan.pin)]).then(
                ([value, pin]) => value === frame.data.receipt_digest &&
                  (!plan || ('intent_digest' in receipt && receipt.intent_digest === plan.intent_digest)) &&
                  (pin ? 'flow_pin_digest' in receipt && receipt.flow_pin_digest === pin : !('flow_pin_digest' in receipt)),
                () => false,
              );
            }
            verdict = verificationSummary(bound ? receipt : null, pendingReply, options?.taskContract, {
              turnId: streamEntry.turnId, digest, files: checkedFiles, charts: [...streamCharts.keys()],
              hasActivity: !!(streamTimeline.some((span) => span.kind !== 'stage') || collections.length || flowProposals.length || runtimeRun || streamFillPlan.length),
              artifactCount,
            });
            if (verdict.outcome === 'completed' && options?.taskPlan && options.taskContract && dataRunId &&
                (!options.taskPlan.draft_id || options.taskPlan.pin?.entry_id)) {
              verifiedInput = { ...context, session_instance_id: binding.session_instance_id, run_id: dataRunId,
                intent: options.taskPlan.intent, original: options.taskPlan.original, contract: options.taskContract,
                entryKey: options.taskPlan.pin?.entry_id ? options.taskPlan.pin.entry_digest : undefined };
            }
            streamedText = verdict.outcome === 'incomplete' ? '' : verdict.text;
            if (verdict.outcome === 'incomplete') incompleteNotice = verdict.text;
            if (typeof frame.data.can_compile_skill === 'boolean') canCompileSkill = frame.data.can_compile_skill;
            if (frame.data.recipe_candidate && typeof frame.data.recipe_candidate === 'object') {
              recipeCandidate = frame.data.recipe_candidate as import('./types').WorkbenchObservedRecipeCandidate;
            }
          } else if (frame.event === 'turn.incomplete') {
            streamDone = true;
            streamedText = '';
            if (typeof frame.data.turn_id === 'string' && frame.data.turn_id && !streamEntry.turnId) {
              streamEntry.turnId = frame.data.turn_id;
            }
            if (typeof frame.data.code === 'string' && frame.data.code && !streamErrorCode) {
              streamErrorCode = frame.data.code;
            }
            if (typeof frame.data.detail_key === 'string' && frame.data.detail_key) {
              streamDetailKey = frame.data.detail_key;
            }
            if (frame.data.phase === 'preflight') {
              preflightBlocked = true;
            }
            if (frame.data.recovery && typeof frame.data.recovery === 'object') {
              const parsedRec = parseWorkbenchTurnRecovery(frame.data.recovery);
              if (parsedRec) {
                turnRecovery = parsedRec;
              }
            }
            if (frame.data.clarification && typeof frame.data.clarification === 'object') {
              const parsedClar = parseWorkbenchFieldClarification(frame.data.clarification);
              if (parsedClar) {
                turnClarification = parsedClar;
              }
            }
            pendingReview = Boolean(taskPlan?.draft_id && taskPlan.read_contract &&
              frame.data.detail_key === 'workbenchPlan.reviewDraft') || taskPlan?.intent.sources[0]?.kind === 'mcp' && frame.data.detail_key ===
              (taskPlan.read_contract ? 'workbenchPlan.reviewSnapshot' : 'workbenchPlan.review');
            if (options?.draftTrial && !pendingReview && ['workbenchPlan.reviewDraft', 'workbenchPlan.reviewSnapshot',
              'workbenchPlan.review'].includes(String(frame.data.detail_key))) {
              streamError = i18n.t('workbenchPlan.draftInvalid');
              return;
            }
            const extraHint = typeof frame.data.question === 'string' && frame.data.question.trim()
              ? frame.data.question.trim()
              : '';
            const showExtraHint = Boolean(extraHint && shouldAppendRecoveryExtraHint(frame.data.detail_key));
            const hasMissingVerification = Boolean(
              frame.data.verification
              && typeof frame.data.verification === 'object'
              && Array.isArray((frame.data.verification as { missing?: unknown }).missing)
              && ((frame.data.verification as { missing: unknown[] }).missing.length > 0),
            );
            incompleteNotice = hasMissingVerification
              ? verificationSummary(frame.data.verification, '').text
              : typeof frame.data.detail_key === 'string'
                ? i18n.t(frame.data.detail_key) + (showExtraHint ? '\n' + extraHint : '')
                : frame.data.verification
                  ? verificationSummary(frame.data.verification, '').text
                  : String(frame.data.message || i18n.t('workbenchVerification.unmet'));
          } else if (frame.event === 'turn.error') {
            if (frame.data.discard_summary === true) streamedText = '';
            if (typeof frame.data.turn_id === 'string' && frame.data.turn_id && !streamEntry.turnId) {
              streamEntry.turnId = frame.data.turn_id;
            }
            streamErrorCode = String(frame.data.code || '');
            if (typeof frame.data.detail_key === 'string' && frame.data.detail_key) {
              streamDetailKey = frame.data.detail_key;
            }
            streamError = typeof frame.data.detail_key === 'string'
              ? i18n.t(frame.data.detail_key)
              : String(frame.data.message || '应用中心协同执行失败');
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
      const planToCheck = options?.taskPlan ?? taskPlan;
      if (planToCheck && await contractDigest([planToCheck.original, planToCheck.intent]).catch(() => '') !== planToCheck.intent_digest) {
        taskPlan = undefined;
        pendingReview = false;
        receiptCheck = Promise.resolve(false);
      }
      if (receiptCheck && (!(await receiptCheck) || streamEntry.cancellationRequested)) {
        verdict = undefined;
        streamedText = '';
        incompleteNotice = i18n.t('workbenchVerification.unmet');
      }
      ownsTerminal = ownsStream();
      if (activeRuntimeStreams.get(tabId) === streamEntry) activeRuntimeStreams.delete(tabId);
    }
    if (!ownsTerminal) return;
    const sessionUnavailable = !streamStarted && [
      'WORKBENCH_SESSION_UNAVAILABLE', 'WORKBENCH_SESSION_NOT_FOUND', 'WORKBENCH_SESSION_TARGET_CHANGED',
      'WORKBENCH_SESSION_INSTANCE_CHANGED', 'WORKBENCH_PERMISSION_CHANGED', 'WORKBENCH_LEGACY_SESSION',
    ].includes(streamErrorCode);
    if (sessionUnavailable) {
      runtimeSessionByTab.delete(tabId);
      saveRuntimeSession(tabId, agentId, null);
    }
    const failure = streamError || (!streamDone ? '应用中心协同执行中断' : '');
    const terminalNotice = failure || incompleteNotice;
    const turnOutcome: WorkbenchTurnOutcome = streamErrorCode === 'TURN_CANCELLED' ? 'cancelled'
      : failure ? 'failed'
      : incompleteNotice ? (preflightBlocked && !pendingReview ? 'blocked' : 'incomplete')
      : verdict?.outcome ?? 'incomplete';
    const resultText = [
      browserUnavailable ? i18n.t('workbenchTrace.browserUnavailable') : '',
      failure ? '' : streamedText.trim(),
      terminalNotice,
    ].filter(Boolean).join('\n\n');
    const hasNonStageSpans = streamTimeline.some((span) => span.kind !== 'stage');
    const finalizedTimeline: WorkbenchExecutionSpan[] = streamTimeline.filter(
      (span) => (span.kind !== 'note' || turnOutcome === 'reply')
        && !(span.kind === 'stage' && turnOutcome === 'reply' && !hasNonStageSpans),
    ).map((span) => {
      if (span.status !== 'running') return { ...span };
      const now = Date.now();
      return {
        ...span,
        status: turnOutcome === 'failed' ? 'error' : turnOutcome === 'completed' ? 'done' : 'skipped',
        durationMs: span.durationMs ?? (span.startedAt ? Math.max(0, now - span.startedAt) : undefined),
      };
    });
    const assistantMsg: WorkbenchAssistantMessage = {
      id: streamEntry.turnId
        ? `a-${streamEntry.turnId}`
        : `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'assistant',
      runtimeTurnId: streamEntry.turnId || undefined,
      runtimeRequestId: userMsg.id,
      content: resultText || i18n.t('workbenchVerification.unmet'),
      usedVisualFallback,
      verifiedInput: turnOutcome === 'completed' && !terminalNotice ? verifiedInput : undefined,
      recipeCandidate: turnOutcome === 'observed' && !terminalNotice ? recipeCandidate : undefined,
      taskPlan: !failure && (pendingReview || (!terminalNotice && verdict?.candidate)) ? taskPlan : undefined,
      verificationCandidate: terminalNotice ? undefined : verdict?.candidate,
      error: Boolean(failure),
      errorCode: streamErrorCode || undefined,
      errorDetailKey: streamDetailKey || undefined,
      turnOutcome,
      ...(turnRecovery ? { recovery: turnRecovery } : {}),
      ...(turnClarification ? { clarification: turnClarification } : {}),
      createdAt: Date.now(),
      mode,
      agentName: resolvedAgentName,
      riskFindings: streamRisks,
      fillPlan: streamFillPlan,
      ...(oaReview ? { oaReview } : {}),
      fillPlanGuard:
        streamFillPlanTargetTabId && streamFillPlanTargetTabId !== tabId
          ? streamFillPlanTargetGuard
          : (streamFillPlanTargetGuard ?? pageSnapshot?.fillGuard),
      ...(streamFillPlanTargetTabId ? { fillPlanTargetTabId: streamFillPlanTargetTabId } : {}),
      ...(streamFillPlanTargetAppId ? { fillPlanTargetAppId: streamFillPlanTargetAppId } : {}),
      ...(streamFillPlanTargetAppName ? { fillPlanTargetAppName: streamFillPlanTargetAppName } : {}),
      ...(streamFillPlanTargetUrlPath ? { fillPlanTargetUrlPath: streamFillPlanTargetUrlPath } : {}),
      ...(streamFillPlanSourceDatasetId ? { fillPlanSourceDatasetId: streamFillPlanSourceDatasetId } : {}),
      ...(streamFillPlanSourceAppName ? { fillPlanSourceAppName: streamFillPlanSourceAppName } : {}),
      fillAppliedCount: null,
      requiresHumanSubmit: streamRequiresHumanSubmit,
      stepTrace: streamErrorCode === 'TURN_CANCELLED'
        ? streamTrace.map((step) => step.status === 'running' || step.status === 'waiting_approval'
          ? { ...step, status: 'skipped', result: i18n.t('workbenchTrace.canceled') }
          : step)
        : streamTrace,
      timeline: finalizedTimeline.length > 0 ? finalizedTimeline : undefined,
      ...(openedTabsInTurn.length > 0 ? { openedTabs: openedTabsInTurn } : {}),
      canCompileSkill: terminalNotice ? false : canCompileSkill,
      ...streamEntry.getDelivery(),
      collectionView: !terminalNotice && receiptCheck && verdict?.collections && collections.length
        ? collectionStream.finish(verdict.collections) : undefined,
    };
    const { aiDrawerOpen, aiDrawerPeek, aiDrawerYieldedForRun, activeTabId } = get();
    const activeTabObj = get().openTabs.find((item) => item.tabId === activeTabId);
    const viewingLinkedChild = activeTabObj?.ownerDrawerTabId === tabId;
    const resultHidden = !aiDrawerOpen || aiDrawerPeek || aiDrawerYieldedForRun || (activeTabId !== tabId && !viewingLinkedChild);
    if (streamErrorCode && streamErrorCode.startsWith('GOVERNANCE_')) {
      notifyGovernanceRefreshNeeded();
    }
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
    if (!sessionUnavailable) {
      if (get().continuedFromSessionIdByTab[tabId]) {
        // First turn of a Plan A forked session persists the read-only continued divider once.
        void get().persistTabSession(tabId, app);
      } else {
        const cleanAssistant = sanitizeMessageForPersistence(assistantMsg);
        const turnOps: WorkbenchMessagePatchOperation[] = [];
        if (streamEntry.turnId) {
          const userPatchFields: Record<string, unknown> = {};
          if (userMsg.explicitSkill) userPatchFields.explicitSkill = userMsg.explicitSkill;
          if (userMsg.observedRecipeRun) userPatchFields.observedRecipeRun = userMsg.observedRecipeRun;
          if (Object.keys(userPatchFields).length > 0) {
            turnOps.push({ op: 'patch', msg_id: userMsg.id, fields: userPatchFields });
          }
          const { id: _aid, role: _arole, ...assistantFields } = cleanAssistant;
          turnOps.push({ op: 'patch', msg_id: assistantMsg.id, fields: assistantFields });
        } else {
          turnOps.push(
            { op: 'msg', message: sanitizeMessageForPersistence(userMsg) },
            { op: 'msg', message: cleanAssistant },
          );
        }
        void get().patchTabMessages(tabId, turnOps, app);
      }
    }
    if (resultHidden) {
      toast.open({
        content: i18n.t(pendingReview ? 'workbenchPlan.pending' : `workbenchTrace.completion.${turnOutcome}`),
        variant: turnOutcome === 'failed' ? 'error' : turnOutcome === 'incomplete' ? 'warning'
          : turnOutcome === 'completed' ? 'success' : 'info',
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
      && !terminalNotice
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
      stream.cancellationRequested = true;
      set((state) => ({
        automationRunByTab: {
          ...state.automationRunByTab,
          [tabId]: { ...run, status: 'stopping', currentLabel: '正在中止应用中心执行…' },
        },
      }));
      void cancelWorkbenchRuntimeTurnApi(stream.wbSessionId, stream.turnId).then((result) => {
        if (!result.cancelled) throw new Error(i18n.t('workbenchHandoff.uncertain'));
      }).catch((err) => {
        if (activeRuntimeStreams.get(tabId) !== stream) return;
        if (run.pendingApproval?.handoff) {
          const card = run.pendingApproval;
          set((state) => ({ automationRunByTab: { ...state.automationRunByTab, [tabId]: {
            ...run, pendingApproval: { ...card, handoff: { ...card.handoff!, stoppingUnconfirmed: true } },
          } } }));
          return;
        }
        stream.cancellationRequested = false;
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
    const abortedTurnId = stream.turnId;
    stopRuntimeStream(tabId);
    const cancelMsg: WorkbenchAssistantMessage = {
      id: abortedTurnId
        ? `a-${abortedTurnId}`
        : `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'assistant',
      ...(abortedTurnId ? { runtimeTurnId: abortedTurnId } : {}),
      content: run.trace.length > 0 ? '已中止当前协同执行。' : '已停止本次回复。',
      createdAt: Date.now(),
      canCompileSkill: false,
      turnOutcome: 'cancelled',
      stepTrace: run.trace,
      ...delivery,
    };
    set((state) => {
      const nextRuns = { ...state.automationRunByTab };
      delete nextRuns[tabId];
      return {
        analyzingByTab: { ...state.analyzingByTab, [tabId]: false },
        automationRunByTab: nextRuns,
        messagesByTab: {
          ...state.messagesByTab,
          [tabId]: [...(state.messagesByTab[tabId] || []), cancelMsg],
        },
      };
    });
    void get().patchTabMessages(tabId, [{ op: 'msg', message: sanitizeMessageForPersistence(cancelMsg) }]);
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

  resolveTabApproval: async (tabId, decision, expectedApprovalId) => {
    const pending = get().automationRunByTab[tabId]?.pendingApproval;
    if (!pending?.runtimeApprovalId || !pending.runtimeSessionId || !pending.runtimeTurnId) return;
    const current = get().automationRunByTab[tabId];
    if (pending.submitting || (expectedApprovalId && pending.runtimeApprovalId !== expectedApprovalId)) return;
    if (current.status !== 'waiting_approval' || Boolean(pending.handoff) !== (decision === 'verify')) return;
    if (pending.action?.type === 'open_external_tab' && decision === 'manual_done') return;
    const submitting = { ...pending, submitting: true };
    if (pending.handoff) {
      if (pending.handoff.checking || pending.handoff.stoppingUnconfirmed) return;
      set((state) => ({ automationRunByTab: { ...state.automationRunByTab, [tabId]: {
        ...current, pendingApproval: { ...pending, handoff: { ...pending.handoff!, checking: true } },
      } } }));
    } else {
      set((state) => ({ automationRunByTab: { ...state.automationRunByTab, [tabId]: {
        ...current, pendingApproval: submitting,
      } } }));
    }
    try {
      await submitWorkbenchRuntimeApprovalApi({
        wb_session_id: pending.runtimeSessionId,
        approval_id: pending.runtimeApprovalId,
        turn_id: pending.runtimeTurnId,
        decision,
      });
    } catch (err) {
      if (pending.handoff) {
        set((state) => {
          const run = state.automationRunByTab[tabId];
          const card = run?.pendingApproval;
          if (!card?.handoff || card.runtimeApprovalId !== pending.runtimeApprovalId ||
              card.runtimeTurnId !== pending.runtimeTurnId || run.status === 'stopping') return state;
          return { automationRunByTab: { ...state.automationRunByTab, [tabId]: {
            ...run, pendingApproval: { ...card, handoff: { ...card.handoff, uncertain: true } },
          } } };
        });
        return;
      }
      const run = get().automationRunByTab[tabId];
      if (run?.pendingApproval !== submitting || run.status !== 'waiting_approval') return;
      set((state) => ({ automationRunByTab: { ...state.automationRunByTab, [tabId]: {
        ...run, pendingApproval: pending,
      } } }));
      toast.open({
        content: err instanceof Error ? err.message : i18n.t('workbenchReview.approval.failed'),
        variant: 'error',
      });
      return;
    }
    set((state) => {
      const run = state.automationRunByTab[tabId];
      if (pending.handoff || run?.pendingApproval !== submitting || run.status === 'stopping') return state;
      return {
        automationRunByTab: {
          ...state.automationRunByTab,
          [tabId]: {
            ...run,
            status: 'running',
            phase: 'acting',
            currentLabel: i18n.t(decision === 'abort' ? 'workbenchReview.approval.rejected' : 'workbenchReview.approval.submitted'),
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
    const targetTabId = message.fillPlanTargetTabId || tabId;
    const isCrossTab = targetTabId !== tabId;
    if (isCrossTab && get().analyzingByTab[targetTabId]) return;
    const stateSnapshot = get();
    const targetTab = stateSnapshot.openTabs.find(
      (entry) => entry.tabId === targetTabId && entry.authStatus !== 'sandbox',
    );
    const targetApp = targetTab?.appId
      ? [...stateSnapshot.orgApps, ...stateSnapshot.personalApps].find((a) => a.app_id === targetTab.appId) || null
      : isCrossTab && message.fillPlanTargetAppId
        ? [...stateSnapshot.orgApps, ...stateSnapshot.personalApps].find((a) => a.app_id === message.fillPlanTargetAppId) || null
        : app;
    const targetLabel =
      message.fillPlanTargetAppName || targetApp?.name || targetTab?.title || targetTabId;
    if (isCrossTab) {
      if (!targetTab) {
        toast.open({
          content: i18n.t('workbenchPlan.crossTabFillTargetClosed', { app: targetLabel }),
          variant: 'warning',
        });
        return;
      }
      const targetMode = resolveEffectiveExecMode(targetTabId, targetApp, stateSnapshot);
      if (targetMode !== 'guided_auto') {
        toast.open({
          content: i18n.t('workbenchPlan.crossTabFillReadOnly', { app: targetLabel }),
          variant: 'warning',
        });
        return;
      }
      get().setActiveTabId(targetTabId);
      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve()));
      }
    }
    const sourceLabel =
      app?.name || stateSnapshot.openTabs.find((t) => t.tabId === tabId)?.title || tabId;
    try {
      const result = await wb.applyFillPlan(
        targetTabId,
        plan.map((item) => ({
          fieldId: item.field_id,
          value: item.value,
          sourceReason: item.source_reason,
        })),
        mode,
        message.fillPlanGuard,
      );
      const nextOaReview = message.oaReview ? reviewOaReadback(message.oaReview, plan, result) : undefined;
      set((state) => ({
        undoAvailableByTab: { ...state.undoAvailableByTab, [targetTabId]: result.undoAvailable },
        ...(isCrossTab && result.appliedCount > 0
          ? {
              crossTabFillBannerByTab: {
                ...state.crossTabFillBannerByTab,
                [targetTabId]: {
                  sourceTabId: tabId,
                  sourceAppName: sourceLabel,
                  targetAppName: targetLabel,
                  appliedCount: result.appliedCount,
                  filledAt: Date.now(),
                },
              },
            }
          : {}),
        messagesByTab: {
          ...state.messagesByTab,
          [tabId]: (state.messagesByTab[tabId] || []).map((msg) =>
            msg.id === messageId ? {
              ...msg,
              fillAppliedCount: result.appliedCount,
              ...(nextOaReview ? { oaReview: nextOaReview } : {}),
            } : msg,
          ),
        },
      }));
      void get().patchTabMessages(
        tabId,
        [
          {
            op: 'patch',
            msg_id: messageId,
            fields: {
              fillAppliedCount: result.appliedCount,
              ...(nextOaReview ? { oaReview: nextOaReview } : {}),
            },
          },
        ],
        app,
      );
      const agentId =
        get().selectedAgentByTab[tabId] ||
        (app ? resolveEffectiveAgentId(app, get().preferences) : null) ||
        DEFAULT_WORKBENCH_AGENT_ID;
      void recordWorkbenchAuditLog({
        action: 'apply_fill_plan',
        app_id: historyAppId(get().openTabs, targetTabId),
        agent_id: agentId,
        mode,
        page_url: targetTab?.url || '',
        detail: {
          applied_count: result.appliedCount,
          skipped_count: result.skipped.length,
          submit_guard_highlighted: result.submitGuardHighlighted,
          ...(isCrossTab ? { cross_tab: true, source_tab_id: tabId, target_tab_id: targetTabId } : {}),
        },
      }).catch(() => {});
      if (message.oaReview) {
        const complete = result.appliedCount === plan.length && !result.skipped.length;
        toast.open({
          content: i18n.t(complete ? 'workbenchPrefill.readbackComplete' : 'workbenchPrefill.readbackIncomplete'),
          variant: complete ? 'success' : 'warning',
        });
        return;
      }
      toast.open({
        content:
          result.appliedCount > 0
            ? `已自动填入 ${result.appliedCount} 个字段（蓝色高亮标出，高危提交按钮已拦截）`
            : '未能匹配到可填写的页面字段',
        variant: result.appliedCount > 0 ? 'success' : 'warning',
      });
    } catch (error) {
      const errMsg = error instanceof Error ? error.message : '自动填表执行失败';
      const isStale = errMsg.includes('FILL_PLAN_STALE');
      if (isStale) {
        void recordWorkbenchAuditLog({
          action: 'apply_fill_plan',
          app_id: historyAppId(get().openTabs, targetTabId),
          agent_id: get().selectedAgentByTab[tabId] || DEFAULT_WORKBENCH_AGENT_ID,
          mode,
          page_url: targetTab?.url || '',
          detail: { stale: true, cross_tab: isCrossTab, target_tab_id: targetTabId },
        }).catch(() => {});
      }
      toast.open({
        content: isStale && isCrossTab
          ? i18n.t('workbenchPlan.crossTabFillStale', { app: targetLabel })
          : errMsg,
        variant: isStale ? 'warning' : 'error',
      });
    }
  },

  undoTabLastFill: async (tabId, app) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.undoLastFill) return;
    try {
      const res = await wb.undoLastFill(tabId);
      set((state) => {
        const nextBanner = { ...state.crossTabFillBannerByTab };
        delete nextBanner[tabId];
        return {
          undoAvailableByTab: { ...state.undoAvailableByTab, [tabId]: res.undoAvailable },
          crossTabFillBannerByTab: nextBanner,
        };
      });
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
      openTabs: state.openTabs.map((t) => (t.tabId === tabId ? { ...t, embedded: true, alwaysOnTop: false } : t)),
      activeTabId: tabId,
    }));
  },

  setTabAlwaysOnTop: async (tabId, pinned) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb?.setAlwaysOnTop) return;
    const applied = await wb.setAlwaysOnTop(tabId, pinned);
    set((state) => ({
      openTabs: state.openTabs.map((t) => (t.tabId === tabId ? { ...t, alwaysOnTop: Boolean(applied) } : t)),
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
    set({ liveViewportOwner: null });
    try {
      await window.jiuwenDesktop?.workbench?.hideAll();
    } catch {
      // Ignore if desktop host is absent.
    }
  },

  claimLiveViewport: (owner) => {
    if (get().liveViewportOwner !== owner) {
      set({ liveViewportOwner: owner });
    }
  },

  releaseLiveViewport: async (owner) => {
    const current = get().liveViewportOwner;
    if (current !== null && current !== owner) {
      return;
    }
    if (current === owner) {
      set({ liveViewportOwner: null });
    }
    try {
      await window.jiuwenDesktop?.workbench?.hideAll();
    } catch {
      // Ignore if desktop host is absent.
    }
  },

  pushOverlay: async (options) => {
    const { overlayCount, activeTabId } = get();
    if (options?.skipThumbnail) {
      set((state) => ({ overlayCount: state.overlayCount + 1 }));
      if (overlayCount === 0 && isElectronWorkbenchAvailable()) {
        await window.jiuwenDesktop?.workbench?.hideAll().catch(() => {});
      }
      return;
    }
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
      if (!prevTab) return state;
      const nextTitle = tabState.title || prevTab.title;
      const nextUrl = sanitizeDisplayTabUrl(tabState.url, prevTab.url);
      const nextPinnedOrigin = tabState.pinnedOrigin !== undefined ? tabState.pinnedOrigin : prevTab.pinnedOrigin;
      const urlChanged = Boolean(nextUrl && prevTab.url && prevTab.url !== nextUrl);
      if (
        !urlChanged &&
        prevTab.title === nextTitle &&
        prevTab.url === nextUrl &&
        prevTab.loading === tabState.loading &&
        prevTab.embedded === tabState.embedded &&
        Boolean(prevTab.alwaysOnTop) === Boolean(tabState.alwaysOnTop) &&
        prevTab.hibernated === tabState.hibernated &&
        prevTab.canGoBack === tabState.canGoBack &&
        prevTab.canGoForward === tabState.canGoForward &&
        prevTab.pinnedOrigin === nextPinnedOrigin
      ) {
        return state;
      }
      return {
        openTabs: state.openTabs.map((t) =>
          t.tabId === tabState.tabId
            ? {
                ...t,
                title: nextTitle,
                url: nextUrl,
                loading: tabState.loading,
                embedded: tabState.embedded,
                alwaysOnTop: Boolean(tabState.alwaysOnTop),
                hibernated: tabState.hibernated,
                canGoBack: tabState.canGoBack,
                canGoForward: tabState.canGoForward,
                pinnedOrigin: nextPinnedOrigin,
              }
            : t,
        ),
        ...(urlChanged
          ? {
              undoAvailableByTab: { ...state.undoAvailableByTab, [tabState.tabId]: false },
              crossTabFillBannerByTab: { ...state.crossTabFillBannerByTab, [tabState.tabId]: null },
            }
          : {}),
      };
    });
  },

  handleAuthChanged: async (authenticated) => {
    ssoEndpointDisabledForOrgKey = null;
    legacyBootstrapDoneForOrgKey = null;
    for (const tabKey of activeSessionDetailLoads.keys()) abortSessionDetailLoad(tabKey);
    sessionLoadNonceByTab.clear();
    historyListNonceByTab.clear();
    for (const request of historyListRequests.values()) request.controller.abort();
    historyListRequests.clear();
    inFlightCatalogRequest = null;
    const recordingSessions = Object.entries(get().recordingByTab);
    set({ recordingByTab: {}, desktopQueue: [] });
    for (const [tabId, editor] of recordingSessions) {
      if (editor?.live) {
        void window.jiuwenDesktop?.workbench?.stopRecording?.(tabId, editor.live.recordingId).catch(() => {});
      }
    }
    historyOwnerGeneration += 1;
    historySaveQueue.clear();
    recentSessionDetails.clear();
    explicitNewSessionTabs.clear();
    set({
      sessionHistoryByApp: {},
      sessionHistoryTotalByApp: {},
      sessionHistoryHasMoreByApp: {},
      sessionHistoryNextOffsetByApp: {},
      sessionHistoryStorageByApp: {},
      sessionHistoryLoadingByApp: {},
      sessionDetailLoadingByTab: {},
      sessionDetailErrorByTab: {},
      failedSessionDetailIdByTab: {},
      deletingSessionIds: {},
      previewHistorySessionByTab: {},
      continuedFromSessionIdByTab: {},
      pendingForkSessionIdByTab: {},
      activeSessionIdByTab: {},
      ssoUnsupportedAppIds: {},
    });
    if (!authenticated) {
      for (const tabKey of activeRuntimeStreams.keys()) stopRuntimeStream(tabKey);
      runtimeSessionByTab.clear();
      for (const { tabId } of get().openTabs) set(state => purgeTabAiState(state, tabId));
      try {
        const storage = window.localStorage;
        for (let i = storage.length - 1; i >= 0; i--) {
          const key = storage.key(i);
          if (key?.startsWith(RUNTIME_SESSION_STORAGE_PREFIX)) storage.removeItem(key);
        }
      } catch {
        // Session handles are reauthorized by the server even if storage is unavailable.
      }
      set({
        openTabs: [], activeTabId: null, thumbnailByTabId: {}, activeBindingMetaByTab: {},
        agents: [], agentsLoaded: false, defaultExpertSkillIds: [], selectedAgentByTab: {},
        messagesByTab: {}, attachmentsByTab: {}, pendingAttachmentsByTab: {}, attachmentPreviewUrlById: {},
        recentDownload: null, pendingLibraryFile: null, automationRunByTab: {}, analyzingByTab: {},
        skillRunBannerByTab: {}, referencedTabsByTab: {}, undoAvailableByTab: {}, crossTabFillBannerByTab: {}, aiDrawerOpen: false,
        orgApps: [], personalApps: [], orgId: null, orgName: null, authenticated: false,
      });
      try {
        await window.jiuwenDesktop?.workbench?.clearSessionData();
      } catch {
        // Electron keeps the partition blocked until a successful reset.
        toast.open({ content: i18n.t('workbenchStorage.resetFailed'), variant: 'error' });
        return;
      }
    }
    await get().loadCatalog(true);
  },
}));


// An abandoned reservation must not block other tabs indefinitely.
let reservation: string | undefined;
let expiry: ReturnType<typeof setTimeout> | undefined;
useWorkbenchStore.subscribe((state, previous) => {
  if (state.openTabs !== previous.openTabs || state.activeTabId !== previous.activeTabId) {
    const live = new Set(state.openTabs.filter((tab) => tab.authStatus === 'sandbox').map((tab) => tab.tabId));
    for (const id of recentSandboxTabs) if (!live.has(id)) recentSandboxTabs.delete(id);
    if (state.activeTabId && live.has(state.activeTabId)) {
      recentSandboxTabs.delete(state.activeTabId);
      recentSandboxTabs.add(state.activeTabId);
    }
  }
  const first = state.desktopQueue[0];
  const next = first && !desktopOccupied(state, first) && !state.analyzingByTab[first] ? first : undefined;
  if (next === reservation) return;
  reservation = next;
  if (expiry) clearTimeout(expiry);
  if (next) expiry = setTimeout(() => useWorkbenchStore.getState().waitForDesktop(next, false), 60_000);
});
