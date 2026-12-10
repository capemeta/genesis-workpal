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
  loaded_skill_names?: string[];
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
    | 'capture_screenshot';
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
  slug: string;
  name: string;
  description: string;
  kind: 'compiled' | 'recorded' | 'general';
  app_name?: string;
  params_schema?: WorkbenchSkillParamSchema[];
  has_write_steps?: boolean;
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
  report_ref?: WorkbenchReportRef & { session_id: string };
}

export interface WorkbenchRecordedSkill {
  slug: string;
  name: string;
  description: string;
  app_id: string;
  app_name: string;
  step_count: number;
  created_at?: string;
  updated_at?: string;
}

export interface WorkbenchCompiledSkill {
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

export interface WorkbenchCompiledSkillDetail {
  slug: string;
  skill_dir: string;
  manifest: WorkbenchCompiledSkill & {
    integrity?: { steps_sha256?: string; locators_sha256?: string };
    params_schema?: Array<{
      name: string;
      label: string;
      type: string;
      required: boolean;
      default?: string;
    }>;
  };
  steps: Array<Record<string, unknown>>;
  locators: Record<string, Record<string, unknown>>;
  skill_md: string;
  transform_path: string | null;
}

export type WorkbenchStepChannel = 'UI' | 'API' | 'Python';

export type WorkbenchExecutionSpanKind = 'reasoning' | 'note' | 'tool';

export interface WorkbenchExecutionSpan {
  id: string;
  kind: WorkbenchExecutionSpanKind;
  status: 'running' | 'done' | 'error' | 'skipped';
  content?: string;
  toolName?: string;
  toolKind?: 'browser' | 'mcp' | 'tool';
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

export interface WorkbenchSessionSummary {
  wb_session_id: string;
  app_id: string;
  app_name: string;
  agent_id: string;
  agent_name: string;
  title: string;
  message_count: number;
  attachment_count: number;
  artifact_count: number;
  screenshot_count: number;
  referenced_apps: Array<{ app_id: string; title: string }>;
  created_at: number;
  updated_at: number;
}

export interface WorkbenchSessionDetailResponse {
  session: WorkbenchSessionSummary;
  messages: WorkbenchAssistantMessage[];
}

export type WorkbenchTurnOutcome = 'completed' | 'incomplete' | 'failed' | 'cancelled';

export interface WorkbenchAssistantMessage {
  errorCode?: string;
  turnOutcome?: WorkbenchTurnOutcome;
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
  fillAppliedCount?: number | null;
  fillPlanGuard?: string | null;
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
  attachments?: WorkbenchMessageAttachmentRef[];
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
  hibernated: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  pinnedOrigin?: string | null;
  authStatus?: WorkbenchTabAuthStatus;
  authOrigins?: string[];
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
