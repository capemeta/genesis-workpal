export interface ElectronBrowserState {
  panelId: string;
  memberId: string;
  label: string;
  busy: boolean;
  /** 状态所属的浏览器会话；渲染层据此过滤非本会话的广播 */
  sessionId: string;
  url: string;
  title: string;
  loading: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
}

export interface ElectronBrowserBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type ElectronDownloadState = 'downloading' | 'paused' | 'completed' | 'cancelled' | 'interrupted';

export interface ElectronDownloadRecord {
  id: string;
  filename: string;
  url: string;
  /** 本地保存路径；完成（completed）后可用于打开文件 */
  path: string;
  receivedBytes: number;
  totalBytes: number;
  state: ElectronDownloadState;
  /** 系统文件类型图标（data URL，与资源管理器一致）；解析失败时缺省走通用 SVG */
  icon?: string;
  /** 开始时间（毫秒时间戳） */
  startTime: number;
  endTime: number;
  /** 仅 completed 态：文件已不在记录的保存路径（被移动/删除），面板显示"已删除" */
  fileMissing?: boolean;
}

export interface ElectronShareImageExportProgress {
  sessionId: string;
  phase: 'loading_snapshot' | 'rendering' | 'saving';
  progress: number | null;
}

/** 下载气泡锚点矩形：主窗口内容区坐标系（CSS px），来自 getBoundingClientRect */
export interface ElectronBubbleAnchorRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface ElectronWorkbenchTabState {
  tabId: string;
  appId?: string | null;
  title: string;
  url: string;
  loading: boolean;
  embedded: boolean;
  visible: boolean;
  alwaysOnTop?: boolean;
  hibernated: boolean;
  sandbox: boolean;
  pinnedOrigin?: string | null;
  source: 'org' | 'personal';
  canGoBack: boolean;
  canGoForward: boolean;
  lastActiveAt: number;
  closed?: boolean;
  loadError?: string;
  loadErrorCode?: string;
}

export interface ElectronWorkbenchOpenOptions {
  appId?: string | null;
  embedded?: boolean;
  sandbox?: boolean;
  source?: 'org' | 'personal';
  forceReload?: boolean;
  navigateIfDifferent?: boolean;
  pinOrigin?: boolean;
}

export interface ElectronWorkbenchCdpTarget {
  tabId: string;
  targetId: string;
  url: string;
  title: string;
}

export interface ElectronWorkbenchFormField {
  fieldId: string;
  tag: string;
  inputType: string;
  name: string;
  label: string;
  placeholder: string;
  required: boolean;
  disabled: boolean;
  currentValue: string;
  options: Array<{ value: string; text: string }>;
}

export interface ElectronWorkbenchSubmitButton {
  buttonId: string;
  text: string;
  highRisk: boolean;
}

export interface ElectronWorkbenchInteractiveElement {
  elementId: string;
  tag: string;
  role: string;
  text: string;
  ariaLabel?: string;
  href?: string;
  highRisk: boolean;
  inNav?: boolean;
  containerText?: string;
}

export interface ElectronWorkbenchPageSnapshot {
  url: string;
  title: string;
  textExcerpt: string;
  forms: ElectronWorkbenchFormField[];
  submitButtons: ElectronWorkbenchSubmitButton[];
  interactiveElements?: ElectronWorkbenchInteractiveElement[];
  passwordFieldCount: number;
  frameCount?: number;
  canvasCount?: number;
  hasRichText?: boolean;
  screenshotDataUrl?: string | null;
  fillGuard?: string | null;
}

export type RecordedControlHint = {
  tag: string;
  role?: string;
  accessibleName?: string;
  labelText?: string;
  idAttr?: string;
  testId?: string;
  stableClasses?: string[];
  dataAttrs?: Record<string, string>;
  textExact?: string;
  tableContext?: { inTable: boolean; columnHeader?: string; rowTag?: string };
  pathDirs?: Array<{ tag: string; classes: string[]; nth: number }>;
};

export type TeachingStep = {
  kind: 'click' | 'input' | 'select' | 'select_popup' | 'check' | 'uncheck' | 'clear' | 'enter' | 'manual';
  frame: number;
  control: number;
  frame_origin?: 'main';
  control_ref?: string;
  controlRef?: string;
  mark?: 'result' | 'pagination';
  target?: string;
};

export type TeachingGap = {
  after: number;
  reason: 'limit' | 'sensitive' | 'frame' | 'order' | 'navigation' | 'closed' | 'popup' |
    'timeout' | 'unsupported' | 'sequence' | 'pause' | 'download';
};

export type TeachingCapture = {
  version: 3;
  recording: boolean;
  recordingId: string;
  paused: boolean;
  stepCount: number;
  limitReached?: boolean;
  gaps: TeachingGap[];
  latest?: TeachingStep & { hintLabel?: string };
  steps?: (TeachingStep & { eventId: string })[];
  controls?: Record<string, RecordedControlHint>;
  pagePath?: string;
};

export type TargetLocatorStrategy =
  | { by: 'id' | 'label' | 'test_id' | 'alt'; value: string }
  | { by: 'role'; role: string; name: string; exact?: boolean }
  | { by: 'text'; tag?: string; value: string; match?: 'exact' | 'contains' }
  | { by: 'class_tokens'; tag?: string; tokens: string[] }
  | { by: 'attr'; name: string; value: string }
  | { by: 'css_safe'; selector: string };

export type WorkbenchSemanticLocator =
  | { by: 'id' | 'label' | 'test_id' | 'alt'; value: string }
  | { by: 'role'; role: string; name: string };

export interface ElectronWorkbenchActionPayload {
  target?: { locator: WorkbenchSemanticLocator; within?: WorkbenchSemanticLocator };
  type: 'click' | 'navigate' | 'fill' | 'scroll' | 'go_back' | 'wait';
  elementId?: string;
  label?: string;
  ariaLabel?: string;
  text?: string;
  testId?: string;
  cssHint?: string;
  href?: string;
  containerText?: string;
  waitTimeoutMs?: number;
  url?: string;
  allowedOrigins?: string[];
  fillItems?: ElectronWorkbenchFillItem[];
  direction?: 'down' | 'up' | 'top' | 'bottom';
  amount?: number;
  ms?: number;
  humanApproved?: boolean;
  requireApprovalGuard?: boolean;
  approvalGuard?: string;
  fillGuard?: string;
}

export interface ElectronWorkbenchActionResult {
  ok: boolean;
  outcomeVerified?: boolean;
  status: 'executed' | 'requires_human_confirmation' | 'not_found' | 'disabled' | 'noop' | 'approval_stale' | 'outcome_unknown';
  actionType: string;
  elementId?: string;
  targetText?: string;
  locator?: {
    role?: string;
    testId?: string;
    cssHint?: string;
    ariaLabel?: string;
    text?: string;
    href?: string;
    containerText?: string;
  } | null;
  highRisk?: boolean;
  approvalGuard?: string;
  appliedCount?: number;
  skipped?: Array<{ fieldId: string; reason: string }>;
  undoAvailable?: boolean;
  submitGuardHighlighted?: number;
  url?: string;
  title?: string;
}

export type WorkbenchPagerCandidate = { relation: 'next' | 'number'; symbol: 'image' | 'none' };

export interface WorkbenchPickOptions {
  timeoutMs?: number;
  documentKey?: string;
  kind?: 'anchor' | 'control' | 'preview' | 'candidates' | 'review' | 'confirm' | 'highlight_verify' | 'similar_pair';
  mode?: 'controls' | 'rows';
  ticket?: string;
  index?: number;
  within?: WorkbenchSemanticLocator | TargetLocatorStrategy;
  strategies?: TargetLocatorStrategy[];
  cardinality?: 'one' | 'many';
  layout?: { region: WorkbenchSemanticLocator; samples: WorkbenchSemanticLocator[];
    fields: { name: 'key'; by: 'data_field' | 'test_id' | 'class' | 'itemprop'; value: string; cardinality: 'one' }[] };
  next?: { locator: WorkbenchSemanticLocator; within: WorkbenchSemanticLocator };
}

export interface ElectronWorkbenchPickTargetResult {
  ticket?: string;
  candidates?: WorkbenchPagerCandidate[];
  documentKey?: string;
  observed?: number;
  ok: boolean;
  picked?: boolean;
  cancelled?: boolean;
  timeout?: boolean;
  label?: string;
  reason?: string;
  locator?: WorkbenchSemanticLocator;
  fieldKind?: 'text' | 'checkbox' | 'native' | 'custom';
  strategies?: TargetLocatorStrategy[];
  matchCount?: number;
  status?: 'unique' | 'multiple' | 'none' | 'ambiguous';
  strategyUsed?: TargetLocatorStrategy | null;
  sampleTexts?: string[];
  inducedStrategies?: TargetLocatorStrategy[];
  rowRelativeStrategies?: TargetLocatorStrategy[];
  rowSelector?: string | null;
  inTable?: boolean;
}

export interface ElectronWorkbenchAutomationInterrupt {
  tabId: string;
  reason: 'escape_key' | string;
  timestamp: number;
}

export interface ElectronWorkbenchCapturedApiSummary {
  reqId: string;
  method: string;
  urlPath: string;
  status: number;
  kind?: 'list' | 'object';
  itemsPath: string;
  itemCount: number;
  totalCount: number | null;
  sampleKeys: string[];
  capturedAt: number;
}

export interface ElectronWorkbenchPaginatedApiResult {
  ok: boolean;
  status:
    | 'completed'
    | 'requires_post_approval'
    | 'SESSION_EXPIRED'
    | 'RATE_LIMITED'
    | 'template_not_found'
    | 'method_not_allowed'
    | 'origin_mismatch'
    | 'HTTP_ERROR';
  method?: string;
  urlPath?: string;
  pageParam?: string;
  httpStatus?: number;
  pagesFetched: number;
  totalCount?: number | null;
  itemCount?: number;
  rawJsonPath?: string;
  runId?: string;
  offloaded?: boolean;
  sampleItems?: Array<Record<string, unknown>>;
  items: Array<Record<string, unknown>>;
}

export interface ElectronWorkbenchLeaseResult {
  ok: boolean;
  reason?: string;
  tabId?: string;
  leaseId?: string;
  mode?: 'exclusive' | 'shared_read';
}

export interface ElectronWorkbenchSelectionAction {
  tabId: string;
  action: 'ask_ai' | 'fill_with_selection' | 'escalate_task';
  selectionText: string;
  pageUrl: string;
}

export interface ElectronWorkbenchFillItem {
  fieldId: string;
  value: string;
  sourceReason?: string;
}

export interface ElectronWorkbenchFillResult {
  appliedCount: number;
  skipped: Array<{ fieldId: string; reason: string }>;
  undoAvailable: boolean;
  submitGuardHighlighted: number;
}

export interface ElectronWorkbenchUndoResult {
  restoredCount: number;
  undoAvailable: boolean;
}

export interface ElectronWorkbenchDownloadCompleted {
  filename: string;
  path: string;
  url: string;
  totalBytes: number;
  completedAt: number;
}

export interface ElectronWorkbenchApi {
  open: (
    tabId: string,
    url: string,
    title?: string,
    options?: ElectronWorkbenchOpenOptions,
  ) => Promise<ElectronWorkbenchTabState>;
  setViewport: (
    tabId: string,
    bounds: ElectronBrowserBounds | null,
    focus?: boolean,
    options?: { layoutBounds?: { width: number; height: number } },
  ) => Promise<boolean>;
  hideAll: () => Promise<boolean>;
  captureThumbnail: (tabId: string) => Promise<string | null>;
  navigate: (tabId: string, url: string) => Promise<ElectronWorkbenchTabState>;
  goBack: (tabId: string) => Promise<boolean>;
  goForward: (tabId: string) => Promise<boolean>;
  reload: (tabId: string) => Promise<boolean>;
  popout: (tabId: string) => Promise<boolean>;
  dock: (tabId: string) => Promise<boolean>;
  setAlwaysOnTop?: (tabId: string, pinned: boolean) => Promise<boolean>;
  openExternal: (url: string) => Promise<boolean>;
  close: (tabId: string) => Promise<boolean>;
  clearSessionData: () => Promise<boolean>;
  listTabs: () => Promise<ElectronWorkbenchTabState[]>;
  registerCatalogApps?: (apps: Array<{ app_id: string; url: string; name?: string }>) => Promise<number>;
  getCdpTarget?: (tabId: string) => Promise<ElectronWorkbenchCdpTarget | null>;
  inspectPage?: (
    tabId: string,
    options?: { includeVisualFallback?: boolean; disableAutoVisual?: boolean; sameOriginOnly?: boolean },
  ) => Promise<ElectronWorkbenchPageSnapshot>;
  applyFillPlan?: (
    tabId: string,
    items: ElectronWorkbenchFillItem[],
    policy: 'read_only' | 'guided_auto',
    guardId?: string,
  ) => Promise<ElectronWorkbenchFillResult>;
  executeAction?: (
    tabId: string,
    action: ElectronWorkbenchActionPayload,
    policy: 'read_only' | 'guided_auto',
  ) => Promise<ElectronWorkbenchActionResult>;
  setAiActive?: (tabId: string, active: boolean) => Promise<boolean>;
  listApis?: (tabId: string, keyword?: string) => Promise<{ apis: ElectronWorkbenchCapturedApiSummary[] }>;
  getApiData?: (tabId: string, reqId: string) => Promise<Record<string, unknown> | null>;
  fetchPaginatedApi?: (
    tabId: string,
    options: {
      templateReqId: string;
      pageParam?: string;
      maxPages?: number;
      delayMs?: number;
      postApproved?: boolean;
    },
  ) => Promise<ElectronWorkbenchPaginatedApiResult>;
  acquireLease?: (
    tabId: string,
    options: { leaseId: string; mode?: 'exclusive' | 'shared_read'; ownerType?: string },
  ) => Promise<ElectronWorkbenchLeaseResult>;
  releaseLease?: (tabId: string, leaseId: string) => Promise<boolean>;
  acquireMultiLease?: (
    requests: Array<{ tabId: string; mode?: 'exclusive' | 'shared_read' }>,
    options: { leaseId: string; ownerType?: string },
  ) => Promise<{ ok: boolean; reason?: string; failedTabId?: string; acquired: ElectronWorkbenchLeaseResult[] }>;
  undoLastFill?: (tabId: string) => Promise<ElectronWorkbenchUndoResult>;
  clearHighlights?: (tabId: string) => Promise<boolean>;
  startRecording?: (tabId: string) => Promise<TeachingCapture>;
  pauseRecording?: (tabId: string, recordingId: string, paused: boolean) => Promise<TeachingCapture>;
  stopRecording?: (tabId: string, recordingId: string) => Promise<TeachingCapture>;
  getRecordingStatus?: (tabId: string) => Promise<TeachingCapture | { recording: false }>;
  pickTargetElement?: (
    tabId: string,
    options?: WorkbenchPickOptions,
  ) => Promise<ElectronWorkbenchPickTargetResult>;
  cancelPickTarget?: (tabId: string) => Promise<boolean>;
  onTabStateChanged: (callback: (state: ElectronWorkbenchTabState) => void) => () => void;
  onDownloadCompleted?: (callback: (payload: ElectronWorkbenchDownloadCompleted) => void) => () => void;
  onSelectionAction?: (callback: (payload: ElectronWorkbenchSelectionAction) => void) => () => void;
  onQuickLauncherToggle?: (callback: () => void) => () => void;
  onAutomationInterrupt?: (callback: (payload: ElectronWorkbenchAutomationInterrupt) => void) => () => void;
  onViewFocused?: (callback: (payload: { tabId: string; timestamp: number }) => void) => () => void;
  onToggleDrawerShortcut?: (callback: (payload: { tabId: string; timestamp: number }) => void) => () => void;
}

export interface WorkpalUpdatesIdentity {
  status: string;
  product: string;
  is_workpal: boolean;
  reason: string;
  edition: string;
  series: string;
  target_key: string;
  app_id: string;
  build_no: number;
  display_version: string;
  native_version: string;
  package_type: string;
  package_arch: string;
  native_arch_tag: string;
  install_scope: string;
  update_method: string;
  source_id: string;
  trust_domain: string;
  fixture: boolean;
}

export interface WorkpalUpdateTarget {
  target_key: string;
  artifact_id: string;
  build_no: number;
  display_version: string;
  native_version: string;
  destination_ref: string;
  metadata_ref?: string;
  release_notes: string;
  required_free_bytes: number | null;
}

export interface WorkpalUpdateState {
  status: string;
  decision: string;
  action: string;
  reason: string;
  current: boolean;
  checked_at: string | null;
  deferred: boolean;
  allow_skip?: boolean;
  auto_download?: boolean;
  deadline?: string | null;
  next_check_seconds?: number | null;
  target: WorkpalUpdateTarget | null;
  manual_portal_available: boolean;
  download_available?: boolean;
  system_update_available?: boolean;
  recovery_guide_ref: string;
}

export interface WorkpalUpdatesState {
  schemaVersion: number;
  product: string;
  surface: string;
  isWorkpal: boolean;
  state: string;
  identity: WorkpalUpdatesIdentity;
  network: { online: boolean | null };
  updateService: { available: boolean; reason: string; portal_available?: boolean };
  update?: WorkpalUpdateState;
  signing?: { mode?: string; require_signature?: boolean; expected_publisher?: string } | null;
  attempt?: {
    attempt_id: string;
    stage: string;
    failure_category: string;
    signature_status?: string;
    warnings?: string[];
    progress?: { downloaded: number; total: number; percent: number; speed_bps: number } | null;
  } | null;
  startupHealth?: {
    attempt_id: string;
    stage: string;
    failure_category: string;
    health_blockers: string[];
    build_no: number;
  } | null;
  recovery: { recommended: boolean; code: string; guideRef: string };
  localState: {
    last_known_build_no: number;
    last_attempt_stage: string;
    last_failure_category: string;
    skipped_build_no?: number;
    snooze_until?: string;
    auto_download_enabled?: boolean;
    install_on_quit_attempt_id?: string;
    last_seen_changelog_build_no?: number;
  } | null;
  capabilities: { check: boolean; download: boolean; install: boolean };
}

export interface WorkpalUpdatesApi {
  getState: () => Promise<WorkpalUpdatesState>;
  check?: () => Promise<WorkpalUpdatesState>;
  openPortal?: () => Promise<{ ok: boolean; reason: string }>;
  openRecovery?: () => Promise<{ ok: boolean; reason: string }>;
  defer?: () => Promise<WorkpalUpdatesState>;
  skipVersion?: (buildNo: number) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  snooze?: (durationMs?: number) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  setPreferences?: (prefs: {
    autoDownload?: boolean;
    installOnQuitAttemptId?: string;
    clearSkipped?: boolean;
  }) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  markChangelogSeen?: (buildNo: number) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  download?: () => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  install?: (attemptId: string) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  cancel?: (attemptId: string) => Promise<{ ok: boolean; reason: string; state?: WorkpalUpdatesState }>;
  setAccountContext?: (subject: string) => Promise<WorkpalUpdatesState>;
  onStateChanged?: (callback: (state: WorkpalUpdatesState) => void) => () => void;
}

export interface JiuwenElectronDesktopApi {
  workbench?: ElectronWorkbenchApi;
  readonly workpalUpdates?: WorkpalUpdatesApi;
  openMarketApp?: (appId: string, url: string, title: string, embedded?: boolean) => Promise<boolean>;
  closeMarketApp?: (appId: string) => Promise<boolean>;
  setMarketAppViewport?: (appId: string, bounds: ElectronBrowserBounds | null, focus?: boolean) => Promise<boolean>;
  reloadMarketApp?: (appId: string) => Promise<boolean>;
  getMarketAppResources?: () => Promise<import('./appMarketResources').MarketResources>;
  readonly isElectron: true;
  readonly presentation?: import('../features/webui/presentation/protocol').PresentationNativeApi;
  /** One identifier per application start, shared by its windows (Gateway S_09). */
  readonly launchId?: string;
  readonly apiBase?: string;
  readonly wsBase?: string;
  minimizeWindow: () => Promise<boolean>;
  focusWindow?: () => Promise<boolean>;
  toggleFullscreenWindow: () => Promise<boolean>;
  closeWindow: () => Promise<boolean>;
  getCloseAction: () => Promise<'ask' | 'hide' | 'quit' | null>;
  setCloseAction: (action: 'ask' | 'hide' | 'quit') => Promise<boolean>;
  getAutoLaunch?: () => Promise<{
    supported: boolean;
    enabled: boolean;
    systemBlocked?: boolean;
    devMode?: boolean;
    platform?: string;
    arch?: string;
  }>;
  setAutoLaunch?: (enabled: boolean) => Promise<{
    ok: boolean;
    enabled: boolean;
    systemBlocked?: boolean;
    devMode?: boolean;
    error?: string;
  }>;
  /** 打开模态授权窗口截取隐式授权（implicit grant）跳转 URL 片段里的 access_token。
   * 授权直链由主进程实时抓取 docPageUrl（厂商文档页）提取——不硬编码，跟随官方密钥
   * 轮换。抓取失败、用户关闭窗口或校验失败时 resolve null，前端保持手动粘贴。
   * 旧版本 Electron 壳可能没有此方法，调用前需判空。 */
  captureOAuthToken?: (options: {
    docPageUrl: string;
    successUrlPrefix: string;
    title?: string;
  }) => Promise<{ accessToken: string } | null>;
  exportShareImage: (sessionId: string, locale: string) => Promise<boolean>;
  onShareImageExportProgress: (callback: (progress: ElectronShareImageExportProgress) => void) => () => void;
  downloadFile: (url: string, filename: string) => Promise<boolean | { ok: boolean; cancelled?: boolean }>;
  openAppLink: (url: string) => Promise<boolean>;
  saveDataUrl: (dataUrl: string, filename: string) => Promise<{ ok: boolean; cancelled?: boolean }>;
  beginBlobSave: (
    filename: string,
    mimeType: string,
    totalSize: number,
  ) => Promise<{ ok: boolean; cancelled?: boolean; transfer_id?: string }>;
  appendBlobSave: (transferId: string, encodedChunk: string) => Promise<boolean>;
  finishBlobSave: (transferId: string) => Promise<{ ok: boolean; cancelled?: boolean }>;
  abortBlobSave: (transferId: string) => Promise<boolean>;
  selectProjectDirectory: () => Promise<string | null>;
  selectLocalFiles: (
    allowMultiple?: boolean,
    initialDir?: string | null,
  ) => Promise<Array<Record<string, unknown>>>;
  selectLocalFilePath: (
    initialPath?: string | null,
    title?: string | null,
  ) => Promise<string | null>;
  describeLocalFiles: (
    paths: string[],
  ) => Promise<Array<Record<string, unknown>>>;
  detectLocalApp?: (appId: string) => Promise<{ app_id: string; installed: boolean; name: string }>;
  openLocalApp?: (appId: string) => Promise<{ ok: boolean; error?: string }>;
  openLocalFile?: (filePath: string) => Promise<{ ok: boolean; path?: string; error?: string }>;
  showItemInFolder?: (filePath: string) => Promise<{ ok: boolean; path?: string; error?: string }>;
  /** Optional for compatibility with older Electron shells; accepts native dropped Files. */
  describeDroppedFiles?: (files: File[]) => Promise<Array<Record<string, unknown>>>;
  getClipboardFiles: () => Promise<Array<Record<string, unknown>>>;
  pasteClipboard: () => Promise<void>;
  writeClipboardText?: (text: string) => Promise<boolean>;
  clearHuaweiSignIn?: () => Promise<number>;
  onLayoutInvalidated: (callback: () => void) => () => void;
  browser: {
    navigate: (url: string, sessionId: string) => Promise<ElectronBrowserState>;
    goBack: (sessionId: string) => Promise<ElectronBrowserState>;
    goForward: (sessionId: string) => Promise<ElectronBrowserState>;
    reload: (sessionId: string) => Promise<ElectronBrowserState>;
    stop: (sessionId: string) => Promise<ElectronBrowserState>;
    setBounds: (bounds: ElectronBrowserBounds, sessionId: string) => Promise<ElectronBrowserBounds>;
    /** focus=false：恢复显示时不抢主窗口焦点（模态弹窗关闭后的恢复路径） */
    setVisible: (visible: boolean, sessionId: string, focus?: boolean) => Promise<boolean>;
    listDownloads: () => Promise<ElectronDownloadRecord[]>;
    downloadAction: (downloadId: string, action: 'pause' | 'resume' | 'cancel') => Promise<boolean>;
    openDownload: (downloadId: string) => Promise<boolean>;
    /** 在系统文件管理器中显示已完成的下载文件 */
    showDownloadInFolder: (downloadId: string) => Promise<boolean>;
    /** 从下载记录列表中移除一条记录（仅限无活跃 DownloadItem 的记录） */
    removeDownload: (downloadId: string) => Promise<boolean>;
    openDownloadsFolder: () => Promise<boolean>;
    onDownloadsChanged: (callback: (downloads: ElectronDownloadRecord[]) => void) => () => void;
    /** Chrome 式下载气泡：锚定在下载按钮下方（CSS px，相对窗口内容区），悬浮于浏览器内容之上 */
    showDownloadBubble: (anchorRect: ElectronBubbleAnchorRect | null) => Promise<boolean>;
    hideDownloadBubble: () => Promise<boolean>;
    onDownloadBubbleChanged: (callback: (visible: boolean) => void) => () => void;
    /** Optional for older shells; hides pages without closing their MCP bindings. */
    setHeadless?: (headless: boolean) => Promise<boolean>;
    getState: (sessionId: string) => Promise<ElectronBrowserState>;
    listPanels: (sessionId: string) => Promise<ElectronBrowserState[]>;
    onPanelsChanged: (callback: (panels: ElectronBrowserState[]) => void) => () => void;
    onStateChanged: (callback: (state: ElectronBrowserState) => void) => () => void;
  };
}
