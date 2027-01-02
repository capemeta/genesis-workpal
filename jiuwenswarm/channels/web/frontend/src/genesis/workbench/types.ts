/**
 * Strict TypeScript data contracts for Genesis WorkPal personal workbench.
 * Mirrors jiuwenswarm/genesis_workbench/models.py.
 */

export type WorkbenchIconType = 'text' | 'glyph' | 'image' | 'favicon';
export type WorkbenchOpenMode = 'embedded' | 'external';
export type WorkbenchAuthMode = 'none' | 'oidc_sso' | 'gateway_ticket';
export type WorkbenchTabAuthStatus = 'oidc_sso' | 'gateway_ticket' | 'persistent' | 'sandbox';
export type WorkbenchAppSource = 'org' | 'personal';
export type WorkbenchHubTab = 'all' | 'business' | 'ai';
export type WorkbenchExecMode = 'read_only' | 'guided_auto';
export type WorkbenchDrawerTabMode = 'chat' | 'skills';
export type WorkbenchAgentKind = 'default' | 'expert' | 'group' | 'colleague';

export interface WorkbenchAgentOption {
  agent_id: string;
  name: string;
  kind: WorkbenchAgentKind;
  description: string;
  category: string;
  skills: string[];
  knowledge_bases: string[];
  mcps: string[];
  tool_allowlist?: string[];
  allowed_origins?: string[];
  bound_app_ids?: string[];
  default_exec_mode?: WorkbenchExecMode | null;
  template_library_path?: string;
  suggested_prompts?: string[];
  source?: string;
  editable?: boolean;
  avatar_hue: number | null;
  enabled: boolean;
  has_persona: boolean;
}

export type WorkbenchAttachmentUploadStatus = 'reading' | 'parsing' | 'error';

export interface WorkbenchPendingAttachment {
  tempId: string;
  filename: string;
  sizeBytes?: number;
  mimeType?: string;
  source: 'upload' | 'library' | 'download';
  status: WorkbenchAttachmentUploadStatus;
  previewUrl?: string;
  errorMessage?: string;
  startedAt: number;
  isImage: boolean;
  isPdf: boolean;
  localPath?: string;
}

export interface WorkbenchParsedAttachment {
  attachment_id: string;
  filename: string;
  size_bytes: number;
  mime_type: string;
  truncated: boolean;
  char_count: number;
  text_excerpt: string;
  source: 'upload' | 'library' | 'download';
  local_path?: string;
  download_url?: string;
  file_exists?: boolean;
  ocr_used?: boolean;
  image_ocr_pending?: boolean;
}

export interface WorkbenchRiskFinding {
  severity: 'high' | 'medium' | 'low';
  title: string;
  detail: string;
  field_id?: string | null;
}

export interface WorkbenchFillPlanItem {
  field_id: string;
  label: string;
  value: string;
  source_reason: string;
  provenance?: 'dataset_matched' | 'ai_inferred';
}

export interface WorkbenchStepAction {
  type:
    | 'click'
    | 'navigate'
    | 'fill'
    | 'scroll'
    | 'switch_tab'
    | 'go_back'
    | 'wait'
    | 'list_apis'
    | 'read_api_data'
    | 'fetch_paginated'
    | 'export_excel'
    | 'capture_screenshot'
    | 'open_external_tab'
    | 'human_handoff';
  element_id?: string;
  label?: string;
  container_text?: string;
  url?: string;
  tab_id?: string;
  direction?: 'down' | 'up' | 'top' | 'bottom';
  fill_items?: WorkbenchFillPlanItem[];
  ms?: number | null;
  keyword?: string;
  template_req_id?: string;
  page_param?: string;
  max_pages?: number;
  filename?: string;
  title?: string;
  group_by?: string | null;
  sum_fields?: string[];
  high_risk?: boolean;
  reason?: string;
}

export interface WorkbenchExcelArtifact {
  run_id: string;
  filename: string;
  file_path: string;
  size_bytes?: number;
  raw_json_path: string;
  checksum: string;
  source_channel: 'api' | 'ui';
  pages_fetched: number;
  columns: string[];
  summary: {
    total_records: number;
    group_by: string | null;
    groups: Array<Record<string, unknown>>;
    sums: Record<string, number>;
    avgs: Record<string, number>;
  };
  preview_rows: Array<Record<string, unknown>>;
  file_exists?: boolean;
  historyArtifactRef?: string;
  historyIntegrity?: 'unchanged' | 'changed' | 'unknown';
  receiptSessionId?: string;
}

export interface WorkbenchSkillParamSchema {
  name: string;
  label: string;
  type: string;
  required: boolean;
  default?: string;
  example?: string;
}

export interface WorkbenchSkillDraft {
  slug_base: string;
  display_name_zh: string;
  description_zh: string;
  display_name_en: string;
  description_en: string;
  agent_description: string;
  skill_md_body?: string;
  trigger_policy: 'auto' | 'manual_only';
  scope_policy: 'workbench_auto_main_explicit' | 'global_auto';
  params_schema: WorkbenchSkillParamSchema[];
  steps: Array<Record<string, unknown>>;
  warnings: string[];
}

export type WorkbenchSkillRefineStage = 'cleaning' | 'authoring' | 'validating' | 'repairing';

export interface WorkbenchSkillRefineProgress {
  stage: WorkbenchSkillRefineStage;
  elapsedSeconds: number;
  lastHeartbeatAt: number;
  rawStepCount?: number;
  cleanedStepCount?: number;
  issueCount?: number;
  modelUsed?: string;
}

export interface WorkbenchSkillRefineResponse {
  status?: 'ok' | 'failed';
  draft: WorkbenchSkillDraft | null;
  fallback_draft?: WorkbenchSkillDraft | null;
  refined_by: 'llm' | 'fallback' | 'failed';
  fallback_reason?: string;
  error_code?: string;
  error_message?: string;
  quality_issues?: string[];
  repaired?: boolean;
}

export interface WorkbenchSkillCreatorHandoffResponse {
  handoff_id: string;
  handoff_dir: string;
  blueprint_path: string;
  execution_layer_path: string;
  step_count: number;
  prompt_text: string;
}

export interface WorkbenchExplicitSkillSelection {
  revision: string;
  slug: string;
  name: string;
}

export interface WorkbenchReportRef {
  dataset_id: string;
  format: 'xlsx' | 'docx' | 'pptx';
}

export interface WorkbenchGenericArtifact {
  kind: 'excel' | 'pptx' | 'docx' | 'pdf' | 'file';
  filename: string;
  file_path: string;
  size_bytes?: number;
  summary?: string;
  can_archive?: boolean;
  file_exists?: boolean;
  historyArtifactRef?: string;
  historyIntegrity?: 'unchanged' | 'changed' | 'unknown';
  receiptSessionId?: string;
  report_ref?: WorkbenchReportRef & { session_id: string };
}

export interface WorkbenchCompiledSkill {
  source_type: 'chat_trace';
  slug: string;
  name: string;
  display_name_zh?: string;
  display_name_en?: string;
  description: string;
  description_zh?: string;
  description_en?: string;
  agent_description?: string;
  trigger_policy?: 'auto' | 'manual_only';
  scope_policy?: 'workbench_auto_main_explicit' | 'global_auto';
  params_schema?: WorkbenchSkillParamSchema[];
  app_id: string;
  app_name: string;
  target_url: string;
  allowed_origins: string[];
  has_transform_script: boolean;
  enabled_for_chat?: boolean;
  step_count: number;
  created_at: string;
  updated_at: string;
}

export interface WorkbenchExpertDraft {
  name: string;
  description: string;
  category: string;
  system_prompt: string;
  skills: string[];
  default_exec_mode: WorkbenchExecMode;
  allowed_origins: string[];
}

export type WorkbenchStepChannel = 'UI' | 'API' | 'Python';

export type WorkbenchExecutionSpanKind = 'reasoning' | 'note' | 'tool' | 'stage' | 'delegate';

export interface WorkbenchDelegateSpanMeta {
  delegateId: string;
  targetAppId: string;
  targetAppName: string;
  targetTabId: string;
  tier: 'L0' | 'L1' | 'L2';
  assistantName: string;
  assistantSource: 'official' | 'shared' | 'personal' | 'general';
  selection: 'forced' | 'default' | 'optional';
  modelEgressZone: 'local' | 'intranet' | 'external' | 'unknown';
  datasetCount?: number;
  rowCount?: number;
  stepsUsed?: number;
  errorCode?: string | null;
}

export interface WorkbenchExecutionSpan {
  id: string;
  kind: WorkbenchExecutionSpanKind;
  status: 'running' | 'done' | 'error' | 'skipped';
  parentSpanId?: string;
  delegateMeta?: WorkbenchDelegateSpanMeta;
  content?: string;
  toolName?: string;
  toolKind?: 'browser' | 'mcp' | 'tool';
  stageId?: string;
  label?: string;
  channel?: WorkbenchStepChannel;
  argsPreview?: string;
  args?: string;
  resultPreview?: string;
  result?: string;
  startedAt?: number;
  durationMs?: number;
}

export interface WorkbenchStepTraceItem {
  step: number;
  type: string;
  label: string;
  channel?: WorkbenchStepChannel;
  status: 'running' | 'done' | 'waiting_approval' | 'skipped' | 'error';
  result?: string;
  thought?: string;
  durationMs?: number;
  locator?: {
    role?: string;
    test_id?: string;
    css_hint?: string;
    aria_label?: string;
    text?: string;
    href?: string;
    container_text?: string;
    element_id?: string;
    url?: string;
  };
  apiMeta?: {
    method?: string;
    url_path?: string;
    items_path?: string;
    page_param?: string;
  };
}

export interface WorkbenchPendingApproval {
  submitting?: boolean;
  handoff?: {
    reason: 'sign_in' | 'verification' | 'still_blocked' | 'not_ready';
    availability: 'visible' | 'switchable';
    expiresAt: number;
    checking: boolean;
    uncertain?: boolean;
    stoppingUnconfirmed?: boolean;
  };
  tabId: string;
  targetTabId: string;
  action: WorkbenchStepAction;
  targetText: string;
  pageUrl: string;
  reason: string;
  runtimeApprovalId?: string;
  runtimeTurnId?: string;
  approvalGuard?: string;
  runtimeSessionId?: string;
}

export type WorkbenchAutomationPhase =
  | 'thinking'
  | 'responding'
  | 'inspecting'
  | 'planning'
  | 'acting'
  | 'waiting_approval';

export interface WorkbenchAutomationRunState {
  status: 'idle' | 'running' | 'stopping' | 'waiting_approval';
  currentLabel: string;
  activeTargetTabId: string;
  trace: WorkbenchStepTraceItem[];
  timeline?: WorkbenchExecutionSpan[];
  pendingApproval: WorkbenchPendingApproval | null;
  startedAt?: number;
  phase?: WorkbenchAutomationPhase;
  phaseDetail?: string;
  planOutline?: string[];
  streamingText?: string;
  explicitSkillName?: string;
  hasPageActivity?: boolean;
}

export interface WorkbenchSkillLiveStatus {
  slug: string;
  skillName: string;
  status: 'running' | 'waiting_human' | 'teaching' | 'takeover' | 'error';
  currentStep: number;
  totalSteps: number;
  label: string;
}

export interface WorkbenchScreenshotDeliverable {
  dataUrl: string;
  title: string;
  url: string;
  capturedAt: number;
}

export interface WorkbenchMessageAttachmentRef {
  attachment_id?: string;
  filename: string;
  char_count: number;
  size_bytes?: number;
  local_path?: string;
  download_url?: string;
  source?: 'upload' | 'library' | 'download';
  file_exists?: boolean;
}

export type WorkbenchBindingSource = 'official' | 'shared' | 'personal';

export interface WorkbenchBindingIdentity {
  schema_version?: number;
  binding_source: WorkbenchBindingSource;
  binding_id: string;
  app_instance_id?: string | null;
  environment?: string | null;
  scene_key?: string | null;
  assistant_ref?: {
    package_key: string;
    revision_no: number;
    content_digest: string;
  } | null;
  read_only_history?: boolean;
}

export type AiDrawerSpaceMode = 'sidecar' | 'split' | 'focus';

export interface WorkbenchDeliverablePreview {
  filename: string;
  kind: 'artifact' | 'attachment';
  size_bytes?: number;
  download_url?: string;
  turn_id?: string;
  created_at?: number;
}

export interface WorkbenchSessionDeliverableItem {
  wb_session_id: string;
  session_title: string;
  agent_name: string;
  binding_source: WorkbenchBindingSource;
  pinned?: boolean;
  filename: string;
  kind: 'artifact' | 'attachment';
  size_bytes?: number;
  download_url?: string;
  file_path?: string;
  file_exists?: boolean;
  turn_id?: string;
  updated_at: number;
}

export interface WorkbenchSessionSummary {
  wb_session_id: string;
  app_id: string;
  app_name: string;
  agent_id: string;
  agent_name: string;
  title: string;
  title_custom?: boolean;
  pinned?: boolean;
  pinned_at?: number | null;
  message_count: number;
  attachment_count: number;
  artifact_count: number;
  screenshot_count: number;
  deliverable_previews?: WorkbenchDeliverablePreview[];
  referenced_apps: Array<{ app_id: string; title: string }>;
  created_at: number;
  updated_at: number;
  binding_identity?: WorkbenchBindingIdentity;
}

export interface WorkbenchSessionsStorageSummary {
  app_total_bytes: number;
  retention_days: number | null;
}

export interface WorkbenchSessionsPageResponse {
  app_id: string;
  max_sessions: number;
  sessions: WorkbenchSessionSummary[];
  total: number;
  has_more: boolean;
  next_offset: number;
  storage_summary?: WorkbenchSessionsStorageSummary;
}

export interface WorkbenchDeliverablesPageResponse {
  app_id: string;
  deliverables: WorkbenchSessionDeliverableItem[];
  total: number;
  has_more: boolean;
  next_offset: number;
}

export interface WorkbenchFieldClarificationOption {
  option_id: string;
  label: string;
}

export interface WorkbenchFieldClarification {
  question_id: string;
  kind: string;
  question?: string;
  expires_at?: string;
  options: WorkbenchFieldClarificationOption[];
}

export interface WorkbenchClarificationReply {
  question_id: string;
  option_id?: string;
}

export interface WorkbenchSessionMessagesPagination {
  total_messages: number;
  has_more: boolean;
  oldest_seq: number | null;
  newest_seq: number | null;
  limit: number;
}

export type WorkbenchMessagePatchOperation =
  | {
      op: 'msg';
      message: Partial<WorkbenchAssistantMessage> & { id: string; role: 'user' | 'assistant' };
    }
  | {
      op: 'patch';
      msg_id: string;
      fields: Record<string, unknown>;
    };

export interface WorkbenchSessionPatchResponse {
  session: WorkbenchSessionSummary;
  applied: number;
  updated_messages: WorkbenchAssistantMessage[];
}

export interface WorkbenchSessionDetailResponse {
  session: WorkbenchSessionSummary;
  messages: WorkbenchAssistantMessage[];
  pagination?: WorkbenchSessionMessagesPagination;
  pending_clarification?: WorkbenchFieldClarification | null;
}

export type WorkbenchTurnOutcome =
  | 'reply'
  | 'observed'
  | 'completed'
  | 'blocked'
  | 'incomplete'
  | 'failed'
  | 'cancelled';

export interface WorkbenchObservedRecipeCandidate {
  suggested_name: string;
  app_id: string;
  app_name: string;
  original_prompt: string;
  menu_path: string[];
  nav_fingerprint?: Record<string, unknown> | null;
  target_url_path: string;
  api_url_path: string;
  items_path: string;
  page_param?: string | null;
  full_scope: boolean;
  metrics: Array<Record<string, unknown>>;
  deliverables: Array<'chart' | 'docx' | 'xlsx'>;
  field_labels: Record<string, string>;
  exclusions: string[];
  metric_labels: string[];
  replace_recipe_id?: string;
  expected_digest?: string;
  ai_callable?: boolean;
  ai_description?: string;
}

export interface WorkbenchObservedRecipe {
  version: 1;
  recipe_id: string;
  name: string;
  app_id: string;
  app_name: string;
  original_prompt: string;
  menu_path: string[];
  nav_fingerprint?: Record<string, unknown> | null;
  target_url_path: string;
  api_url_path: string;
  items_path: string;
  page_param?: string | null;
  full_scope: boolean;
  metrics: Array<Record<string, unknown>>;
  deliverables: Array<'chart' | 'docx' | 'xlsx' | 'pptx'>;
  field_labels: Record<string, string>;
  exclusions: string[];
  ai_callable?: boolean;
  ai_description?: string;
  metric_labels: string[];
  reliability_tier: 'observed';
  created_at: string;
  updated_at: string;
  last_run_at?: string | null;
  run_count: number;
}

export interface WorkbenchFlowProposal {
  available_actions?: string[];
  execution_blocker?: string;
  proposal_id: string;
  flow_id: string;
  draft_id: string;
  task_id: string;
  flow_name: string;
  app_id: string;
  app_name: string;
  tab_id: string;
  risk_tier: 'readonly' | 'prefill' | 'write_batch' | string;
  has_batch_loop: boolean;
  mode: 'single' | 'batch_from_dataset';
  input_display: Array<{ ref: string; label: string; value_preview: string }>;
  source_dataset_id?: string | null;
  source_app_name?: string;
  source_row_count: number;
  mapping_display: Array<{ target_ref: string; target_label: string; source_column: string }>;
  sample_preview: Array<Record<string, string>>;
  created_at?: string;
}

export interface WorkbenchNavMenuOption {
  id: string;
  label: string;
  path?: string[];
}

export interface WorkbenchNavChoice {
  token: string;
  option_id: string;
}

export interface WorkbenchTabChoiceOption {
  id: string;
  app_id: string;
  app_name: string;
  title: string;
  url_path: string;
}

export interface WorkbenchTabChoice {
  token: string;
  option_id: string;
}

export interface WorkbenchTurnRecovery {
  action:
    | 'continue_on_current_page'
    | 'resume_collection'
    | 'switch_guided_mode'
    | 'edit_prompt'
    | 'retry'
    | 'choose_menu'
    | 'confirm_menu'
    | 'choose_tab';
  question_key?: string;
  nav_token?: string;
  options?: WorkbenchNavMenuOption[];
  alternatives?: WorkbenchNavMenuOption[];
  target_menu?: string[];
  original_prompt?: string;
  blocked_url?: string;
  target_tab_id?: string;
  target_app_id?: string;
  target_app_name?: string;
  tab_token?: string;
  tab_options?: WorkbenchTabChoiceOption[];
  resume_ticket_id?: string;
  resume_dataset_id?: string;
  captured_pages?: number;
  captured_rows?: number;
  expected_rows?: number;
  quick_options?: string[];
}

export interface WorkbenchOpenedTabRef {
  tabId: string;
  title: string;
  url?: string;
  sandbox: boolean;
}

export interface WorkbenchAssistantMessage {
  /** Ephemeral projection of a checked receipt, never a permission or a recovery command. */
  collectionView?: {
    sources: Array<{ id: string; rows: number }>;
    facts: string[];
    recovered: string[];
  };
  collections?: Array<{
    dataset_id?: string;
    name?: string;
    coverage: {
      status: 'complete' | 'partial' | 'unknown';
      captured_rows?: number;
      captured_pages?: number;
      channel?: string;
      snapshot_verified?: boolean;
      observed_source?: boolean;
      observed_calculation?: boolean;
      conflicting_rows?: number;
      conflicting_page?: number;
      issue?: { page: number; position: number };
      fields?: { status: string; observed_fields: number; removed_fields: number; masked_fields: number; missing_fields: number };
      mode?: 'count' | 'page_total';
      limits?: { pages: number; rows: number };
      expected_pages?: number;
      projected?: string[];
      preview?: { count: number; items: { period: string; label: string | null; value: string }[] };
      unit?: string;
      total?: string;
      metric?: string;
      recovery?: 'manual' | 'file' | 'compare' | 'access' | 'space' | 'retry' | 'split' | 'inspect' | 'wait' | 'export';
      distinct_keys?: number;
      missing_keys?: number;
      duplicate_keys?: number;
      issues?: string[];
      traversal?: 'exhausted' | 'interrupted' | 'unknown';
      previous_rows?: 'matched' | 'changed' | 'unchecked';
      consistency?: 'matched' | 'changed' | 'unchecked';
      passes?: number;
      scope_digest?: string;
      expected_rows?: number;
      reason?: string;
      provenance?: {
        source_kind: 'api' | 'dom' | 'reuse' | 'mcp';
        endpoint?: string;
        dimensions?: Array<{
          label: string;
          field: string;
          role: 'group' | 'value' | 'date';
          alignment: 'exact' | 'partition' | 'semantic' | 'dom' | 'reuse';
          dict_translated?: boolean;
          all_empty?: boolean;
        }>;
      };
    };
  }>;
  errorCode?: string;
  errorDetailKey?: string;
  turnOutcome?: WorkbenchTurnOutcome;
  recovery?: WorkbenchTurnRecovery;
  clarification?: WorkbenchFieldClarification;
  verifiedInput?: import('./workbenchApi').VerifiedInput;
  recipeCandidate?: WorkbenchObservedRecipeCandidate;
  flowProposals?: WorkbenchFlowProposal[];
  taskPlan?: import('./verification').TaskPlan;
  verificationCandidate?: import('./verification').TaskContract;
  runtimeTurnId?: string;
  runtimeRequestId?: string;
  historyVerification?: 'unknown';
  historyExecution?: 'ended' | 'incomplete' | 'blocked' | 'failed' | 'cancelled' | 'disconnected' | 'unknown';
  continuedFromSessionId?: string;
  continuedFromTitle?: string;
  runtimeRun?: {
    runId: string;
    taskId: string;
    sessionId: string;
  };
  canCompileSkill?: boolean;
  id: string;
  role: 'user' | 'assistant';
  content: string;
  createdAt: number;
  mode?: WorkbenchExecMode;
  agentName?: string;
  modelUsed?: string;
  usedVisualFallback?: boolean;
  riskFindings?: WorkbenchRiskFinding[];
  fillPlan?: WorkbenchFillPlanItem[];
  oaReview?: import('./automationAdmission').OaDraftPrefillReviewCardModel;
  fillAppliedCount?: number | null;
  fillPlanGuard?: string | null;
  fillPlanTargetTabId?: string | null;
  fillPlanTargetAppId?: string | null;
  fillPlanTargetAppName?: string | null;
  fillPlanTargetUrlPath?: string | null;
  fillPlanSourceDatasetId?: string | null;
  fillPlanSourceAppName?: string | null;
  requiresHumanSubmit?: boolean;
  stepTrace?: WorkbenchStepTraceItem[];
  timeline?: WorkbenchExecutionSpan[];
  pageTrend?: import('./pageTrend').WorkbenchPageTrend;
  analysisCharts?: Array<{ datasetId: string; chart: import('./pageTrend').WorkbenchPageTrend }>;
  excelArtifact?: WorkbenchExcelArtifact | null;
  artifacts?: WorkbenchGenericArtifact[];
  screenshots?: WorkbenchScreenshotDeliverable[];
  compiledSkillSlug?: string | null;
  explicitSkill?: { slug: string; name: string } | null;
  observedRecipeRun?: {
    recipeId: string;
    name: string;
    menuPath?: string[];
    metricLabels?: string[];
  } | null;
  attachments?: WorkbenchMessageAttachmentRef[];
  openedTabs?: WorkbenchOpenedTabRef[];
  error?: boolean;
}

export interface WorkbenchRecentDownload {
  filename: string;
  path: string;
  url: string;
  totalBytes: number;
  completedAt: number;
  archivedLibraryPath?: string | null;
}

export interface WorkbenchIcon {
  type: WorkbenchIconType;
  value: string;
  color: string;
}

export interface WorkbenchApp {
  app_id: string;
  name: string;
  short_name: string;
  description: string;
  url: string;
  group: string;
  source: WorkbenchAppSource;
  open_mode: WorkbenchOpenMode;
  allow_user_open_mode_override: boolean;
  auth_mode: WorkbenchAuthMode;
  sso_launch_url: string | null;
  icon: WorkbenchIcon;
  default_agent_id: string | null;
  recommended_skill_slugs: string[];
  recommended_kb_ids: string[];
  badge_count: number | null;
  badge_text: string | null;
  default_recommended_favorite: boolean;
  default_recommended_dock: boolean;
  sort_order: number;
  created_at: string;
  updated_at: string;
}

export interface AppUserOverride {
  open_mode: WorkbenchOpenMode | null;
  default_agent_id: string | null;
  custom_icon: WorkbenchIcon | null;
  hidden: boolean;
}

export interface WorkbenchPreferences {
  favorite_ids: string[];
  dock_ids: string[];
  org_overrides: Record<string, AppUserOverride>;
  updated_at: string;
}

export interface WorkbenchCatalogResponse {
  authenticated: boolean;
  org_id: string | null;
  org_name: string | null;
  sync_source: string;
  synced_at: string | null;
  sync_error: { code: string; message: string } | null;
  max_dock_items: number;
  org_apps: WorkbenchApp[];
  personal_apps: WorkbenchApp[];
  preferences: WorkbenchPreferences;
}

export interface UrlInspectResult {
  url: string;
  title: string;
  short_name: string;
  favicon_url: string | null;
  reachable: boolean;
}

export interface UploadedIconResult {
  filename: string;
  mime_type: string;
  size: number;
  url: string;
}

export interface BookmarkImportResult {
  imported_count: number;
  skipped_count: number;
  apps: WorkbenchApp[];
}

export interface SsoBootstrapResult {
  supported: boolean;
  mode?: 'handoff_redirect' | 'bootstrap_only' | 'direct' | string;
  reason?: string | null;
  reauth_required?: boolean;
  launch_url?: string | null;
  bootstrap_url: string | null;
  expires_in?: number | null;
  message?: string;
}

export interface WorkbenchOpenTab {
  tabId: string;
  appId: string | null;
  title: string;
  url: string;
  source: WorkbenchAppSource | 'ephemeral';
  loading: boolean;
  embedded: boolean;
  alwaysOnTop?: boolean;
  hibernated: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  pinnedOrigin?: string | null;
  authStatus?: WorkbenchTabAuthStatus;
  authOrigins?: string[];
  ownerDrawerTabId?: string | null;
}

export interface PersonalAppPayload {
  name: string;
  short_name?: string;
  description?: string;
  url: string;
  group?: string;
  open_mode?: WorkbenchOpenMode;
  icon?: WorkbenchIcon;
  default_agent_id?: string | null;
  add_to_favorites?: boolean;
  pin_to_dock?: boolean;
}

export const WORKBENCH_ICON_COLORS = [
  '#2563EB',
  '#0EA5E9',
  '#10B981',
  '#F59E0B',
  '#7C3AED',
  '#EC4899',
  '#0F766E',
  '#EF4444',
] as const;

export const WORKBENCH_ICON_GLYPHS = [
  '📋',
  '📊',
  '💼',
  '🧾',
  '⚙️',
  '🚀',
  '🛡️',
  '📦',
  '🧠',
  '💬',
  '📁',
  '🔍',
  '💳',
  '🛠️',
  '📈',
  '🌐',
] as const;
