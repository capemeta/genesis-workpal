/**
 * Strict TypeScript data contracts for P6 App Assistant Local Assembly Workbench.
 * Mirrors jiuwenswarm/resources/workbench_assistants/*.json and assistants/router.py.
 */

export type AssistantScope = 'page_bound' | 'general';
export type AssistantOrigin = 'mine' | 'dev';
export type ModelEgressZone = 'local' | 'intranet' | 'external' | 'unknown';
export type AssistantTestTarget = 'local_fixture' | 'page_readonly' | 'enterprise_staging';
export type AssistantWorkbenchTab = 'assemble' | 'test' | 'versions' | 'distribute';

export interface LocalizedText {
  zh: string;
  en?: string;
}

export interface LogicalTarget {
  app_key: string;
  scene_keys: string[];
}

export interface LocalTargetBinding {
  app_key: string;
  app_instance_id: string;
  app_origin: 'enterprise' | 'local_own';
}

export interface LocalSlotBinding {
  slot: string;
  kind: 'knowledge_base' | 'mcp' | 'file_template';
  resource_id: string;
  display_name?: string;
}

export interface FlowRef {
  namespace: string;
  task_id: string;
  revision: number;
  definition_digest: string;
}

export interface ExpertCore {
  kind: 'builtin' | 'local_expert' | 'org_expert';
  expert_id: string;
  revision_digest: string;
  model_policy: {
    max_egress_zone: 'local' | 'intranet' | 'external';
    preferred_profile?: string;
  };
}

export type CapabilityItem =
  | { key: string; kind: 'embedded_skill'; skill_id: string; revision_digest: string }
  | { key: string; kind: 'embedded_flow'; flow_ref: FlowRef; uses: string[] }
  | { key: string; kind: 'org_skill'; ref: { catalog_key: string; pin: { checksum_sha256: string } } }
  | { key: string; kind: 'builtin_tool'; id: string }
  | {
      key: string;
      kind: 'mcp_tool';
      slot: string;
      tool: string;
      read_only_hint?: boolean;
      contract_digest?: string;
    };

export type TaskEntryTarget =
  | {
      flow: string;
      mapping_revision?: number;
      fixed_inputs?: Record<string, string | number | boolean | { start: string; end_exclusive: string }>;
      input_map?: Record<string, string>;
    }
  | { skill: string }
  | { prompt: string };

export interface TaskEntry {
  task_key: string;
  title: LocalizedText;
  description?: LocalizedText;
  entry: TaskEntryTarget;
  confirm: 'none' | 'required';
  outputs?: Array<{ kind: 'report' | 'table' | 'file'; title: string }>;
}

export interface SlotDeclaration {
  slot: string;
  kind: 'knowledge_base' | 'mcp' | 'file_template';
  title: LocalizedText;
  description?: LocalizedText;
  required: boolean;
}

export interface DerivedDeclaration {
  ceiling: 0 | 1 | 2;
  egress: string[];
  model_zone: ModelEgressZone;
  requires_capabilities: string[];
  vocab_version: string;
}

export interface AssemblyBody {
  schema_version: 1;
  package_key: string;
  name: LocalizedText;
  description: LocalizedText;
  scope: AssistantScope;
  targets?: LogicalTarget[];
  expert: ExpertCore;
  capabilities: CapabilityItem[];
  tasks: TaskEntry[];
  slots: SlotDeclaration[];
  hosts?: Array<'workpal_local'>;
  os?: Array<'windows' | 'macos' | 'linux'>;
  provenance?: {
    forked_from?: {
      source: 'official' | 'shared' | 'mine';
      package_key: string;
      content_digest: string;
    };
  };
}

export interface WorkspaceRecord {
  schema_version: 1;
  package_key: string;
  origin: AssistantOrigin;
  edit_version: number;
  base_revision_no: number | null;
  draft_body: AssemblyBody;
  local_target_bindings: LocalTargetBinding[];
  local_slot_bindings: LocalSlotBinding[];
  latest_revision_no: number;
  active_revision_no: number | null;
  updated_at: string;
}

export interface DependencyLockItem {
  kind: 'expert' | 'skill' | 'flow' | 'org_skill' | 'mcp_contract' | 'vocabulary';
  key: string;
  digest: string;
}

export interface FrozenRevision {
  revision_no: number;
  package_key: string;
  body: AssemblyBody;
  dependency_lock: DependencyLockItem[];
  content_digest: string;
  execution_semantic_digest: string;
  derived: DerivedDeclaration;
  note?: string;
  created_at: string;
  frozen_for_submission?: boolean;
}

export interface AssistantTestCase {
  case_id: string;
  title: string;
  category: 'positive' | 'negative' | 'boundary' | 'security_permission' | 'security_egress';
  origin: 'auto_baseline' | 'user_authored';
  task_key: string;
  inputs: Record<string, unknown>;
  fixture_key?: string;
  expectations: {
    verdict: 'pass' | 'blocked' | 'incomplete';
    required_checks?: string[];
    expected_reason_keys?: string[];
    forbidden_conclusions?: Array<'verified_complete' | 'formal_delivery' | 'write_committed'>;
    allowed_egress_tags?: string[];
  };
}

export interface AssistantTestSuite {
  schema_version: 1;
  cases: AssistantTestCase[];
}

export interface AssistantCaseResult {
  case_id: string;
  status: 'pass' | 'fail' | 'skipped' | 'error';
  reason_key: string | null;
  observed_egress?: string[];
  duration_ms: number;
  detail?: string;
}

export interface TestRunReceipt {
  schema_version: 1;
  receipt_id: string;
  package_key: string;
  revision_no: number;
  content_digest: string;
  execution_semantic_digest: string;
  dependency_lock_digest: string;
  suite_digest: string;
  test_target: AssistantTestTarget;
  target_env_digest: string;
  executed_at: string;
  passed: boolean;
  summary: {
    total: number;
    passed: number;
    failed: number;
    skipped: number;
  };
  case_results: AssistantCaseResult[];
}

export interface TestFreshness {
  status: 'none' | 'fresh' | 'stale' | 'failed';
  valid: boolean;
  inherited_from_rename: boolean;
  reason_key: string | null;
}

export interface PortabilityIssue {
  code: string;
  severity: 'blocking' | 'warning';
  detail_key: string;
  [key: string]: unknown;
}

export interface PortabilityReport {
  exportable_to_platform: boolean;
  shareable_on_platform: boolean;
  issues: PortabilityIssue[];
}

export interface GateBlocker {
  code: string;
  detail_key: string;
  slots?: string[];
}

export interface DistributionGates {
  transport_enabled: boolean;
  transport_note_key: string;
  share: {
    eligible: boolean;
    blockers: GateBlocker[];
  };
  submit_review: {
    eligible: boolean;
    blockers: GateBlocker[];
  };
}

export interface CapabilityDecision {
  allowed: boolean;
  reason_code: string | null;
}

export interface EffectiveCapabilityPolicy {
  schema_version: string;
  source: string;
  authenticated: boolean;
  offline_expired: boolean;
  etag: string | null;
  issued_at: string;
  expires_at: string | null;
  capabilities: {
    personal: CapabilityDecision;
    local_app: CapabilityDecision;
    flow: CapabilityDecision;
    share: CapabilityDecision;
    submit_review: CapabilityDecision;
    enterprise_dev: CapabilityDecision;
  };
  limits: {
    share_max_term_days: number | null;
    share_max_recipients: number;
    package_max_bytes: number;
    storage_bytes_per_user: number | null;
    storage_used_bytes?: number;
    local_app_host_allowlist: string[];
    local_app_host_denylist: string[];
    allow_personal_models?: boolean;
    capability_cache_hours: number;
  };
}

export interface AssistantSummary {
  package_key: string;
  origin: AssistantOrigin;
  expert_id?: string;
  name: LocalizedText;
  description: LocalizedText;
  scope: AssistantScope;
  targets: LogicalTarget[];
  local_target_bindings: LocalTargetBinding[];
  edit_version: number;
  latest_revision_no: number;
  active_revision_no: number | null;
  derived: DerivedDeclaration;
  has_unfrozen_changes: boolean;
  latest_receipt_passed: boolean | null;
  latest_receipt_revision: number | null;
  updated_at: string;
}

export interface AssistantDetailPayload {
  workspace: WorkspaceRecord;
  draft_derived: DerivedDeclaration;
  has_unfrozen_changes: boolean;
  revisions: FrozenRevision[];
  effective_test_suite: AssistantTestSuite;
  receipts: TestRunReceipt[];
  test_freshness: TestFreshness;
  portability: PortabilityReport;
  gates: DistributionGates;
  policy: EffectiveCapabilityPolicy;
  frozen_revision?: FrozenRevision;
  latest_run_receipt?: TestRunReceipt;
}

export interface RevisionDiffPayload {
  from_revision: number;
  to_revision: number;
  semantic_changed: boolean;
  content_changed: boolean;
  changes: Array<Record<string, unknown>>;
}

// ── P7.0 - P7.3 Package Codec, Installer & Platform Distribution Types ───────

export interface PackageScanFinding {
  rule: string;
  path: string;
}

export interface PackageScanReport {
  status: 'passed' | 'warnings';
  pii_found: boolean;
  blocking: PackageScanFinding[];
  pii: PackageScanFinding[];
}

export interface InstallReportReason {
  code: string;
  severity: 'blocking' | 'warning';
  detail_key: string;
  target?: string;
  [key: string]: unknown;
}

export interface InstallReportTask {
  task_key: string;
  title?: LocalizedText;
  status: 'ready' | 'needs_setup' | 'blocked';
  confirm?: 'none' | 'required';
  reasons: InstallReportReason[];
}

export interface InstallReportCapability {
  key: string;
  kind: string;
  status: string;
  reason_code: string | null;
}

export interface InstallReport {
  status: 'installable' | 'installable_with_warnings' | 'blocked';
  package_key: string;
  schema_version?: string;
  bundle_sha256: string;
  content_digest: string;
  size_bytes: number;
  derived: {
    ceiling: 0 | 1 | 2;
    egress: string[];
    requires: string[];
  };
  scan: PackageScanReport;
  reasons: InstallReportReason[];
  capabilities: InstallReportCapability[];
  tasks: InstallReportTask[];
  evaluated_at: string;
}

export interface SyncedRevisionEntry {
  package_key: string;
  local_revision_no: number;
  remote_package_id: string;
  remote_revision_no: number;
  bundle_sha256: string;
  content_digest: string;
  size_bytes: number;
  ceiling: 0 | 1 | 2;
  egress: string[];
  requires: string[];
  scan_status: 'passed' | 'warnings';
  synced_at: string;
}

export interface ExportPreviewPayload {
  package_key: string;
  local_revision_no: number;
  bundle_sha256: string;
  content_digest: string;
  size_bytes: number;
  max_bytes: number;
  exceeds_quota: boolean;
  roundtrip_verified: boolean;
  canonical_definition_digest: string;
  derived: {
    ceiling: 0 | 1 | 2;
    egress: string[];
    requires: string[];
  };
  scan: PackageScanReport;
  share_blocked_by_pii: boolean;
  file_paths: string[];
  install_report: InstallReport;
  synced_revision: SyncedRevisionEntry | null;
  outbound_scope_note: string;
}

export interface ExportBundlePayload {
  filename: string;
  package_key: string;
  local_revision_no: number;
  bundle_sha256: string;
  content_digest: string;
  size_bytes: number;
  roundtrip_verified: boolean;
  zip_base64: string;
}

export interface AuthReadinessStatus {
  authenticated: boolean;
  platform_configured: boolean;
  has_assist_scope: boolean;
  reason_code: string | null;
}

export interface RecipientCandidate {
  user_id: string;
  display_name: string;
  username: string;
}

export interface ShareRecipientItem {
  user_id: string;
  display_name: string;
  status: 'pending' | 'accepted' | 'declined';
  decided_at: string | null;
}

export interface ShareSentItem {
  share_id: string;
  package_id: string;
  package_key: string;
  name: string;
  scope: AssistantScope;
  revision_no: number;
  ceiling: 0 | 1 | 2;
  note: string;
  state: 'active' | 'expired' | 'revoked' | 'paused';
  starts_at: string;
  expires_at: string | null;
  created_at: string;
  revoked_at: string | null;
  recipients: ShareRecipientItem[];
}

export interface ShareReceivedItem {
  share_id: string;
  sender_id: string;
  sender_name: string;
  package_id: string;
  package_key: string;
  name: string;
  scope: AssistantScope;
  revision_no: number;
  content_digest: string;
  bundle_sha256: string;
  size_bytes: number;
  ceiling: 0 | 1 | 2;
  egress: string[];
  requires: string[];
  note: string;
  state: 'active' | 'expired' | 'revoked' | 'paused';
  my_status: 'pending' | 'accepted' | 'declined';
  downloadable: boolean;
  shared_at: string;
  expires_at: string | null;
  decided_at: string | null;
}

export interface SubmissionItem {
  submission_id: string;
  package_id: string;
  package_key: string;
  title: string;
  summary: string;
  scope: AssistantScope;
  revision_no: number;
  content_digest: string;
  risk_tier: 'A' | 'B' | 'C';
  ceiling: 0 | 1 | 2;
  egress: string[];
  requires: string[];
  scan_status: 'passed' | 'warnings';
  status: 'pending_review' | 'approved' | 'returned' | 'rejected' | 'withdrawn';
  submit_reason: string;
  suggested_audience_note: string;
  evidence: {
    revision_no: number;
    passed: number;
    total: number;
    target: string;
    self_reported: true;
  } | null;
  previous_submission_id: string | null;
  version: number;
  created_at: string;
  closed_at: string | null;
  decision: {
    decision: 'approve' | 'return' | 'reject';
    comment: string;
    is_self_review: boolean;
    decided_at: string;
  } | null;
}

export interface InstalledPackageEntry {
  install_id: string;
  package_key: string;
  content_digest: string;
  bundle_sha256: string;
  source: 'local_import' | 'peer_share' | 'enterprise_release';
  source_ref: string;
  remote_package_id: string | null;
  remote_revision_no: number | null;
  manifest: Record<string, unknown>;
  install_report: InstallReport;
  status:
    | 'active'
    | 'disabled_revoked'
    | 'disabled_expired'
    | 'disabled_digest_changed'
    | 'disabled_unavailable';
  reason_code: string | null;
  ref_sources: string[];
  installed_at: string;
  verified_at: string | null;
}

export interface DistributionOverviewPayload {
  auth: AuthReadinessStatus;
  policy: EffectiveCapabilityPolicy;
  synced_revisions: SyncedRevisionEntry[];
  sent_shares: ShareSentItem[];
  received_shares: ShareReceivedItem[];
  submissions: SubmissionItem[];
  installed_packages: InstalledPackageEntry[];
  enterprise_catalog_cached: boolean;
  enterprise_catalog_count: number;
  remote_errors: Array<{
    section: string;
    code: string;
    message: string;
    detail_key?: string;
    retryable?: boolean;
  }>;
}

export interface VerifyBatchSummary {
  verified_at: string;
  checked_count: number;
  allowed_count: number;
  disabled_count: number;
  results: Array<{
    type: string;
    id: string;
    revision_no?: number | null;
    release_no?: number | null;
    result: string;
    status: string;
    reason_code: string | null;
  }>;
}

export interface PartsCatalogApp {
  app_id: string;
  app_instance_id: string;
  app_key: string;
  name: string;
  url: string;
  source: 'org' | 'personal';
  app_origin: 'enterprise' | 'local_own';
  scenes: Array<{ scene_key: string; name: string; url_patterns: string[] }>;
}

export interface PartsCatalogExpert {
  expert_id: string;
  kind: 'builtin' | 'local_expert' | 'org_expert';
  name: string;
  description: string;
  revision_digest: string;
  default_egress_zone: ModelEgressZone;
  skills: string[];
}

export interface PartsCatalogTool {
  id: string;
  capability_id: string;
  ceiling: 0 | 1 | 2;
  egress: boolean;
  description: string;
}

export interface PartsCatalogSkill {
  skill_id: string;
  name: string;
  source: string;
  revision_digest: string;
}

export interface PartsCatalogFlow {
  flow_ref: FlowRef;
  name: string;
  app_ref: string;
  purpose: string;
  step_count: number;
  uses: string[];
  unknown_ops: string[];
}

export interface PartsCatalogPayload {
  vocab_version: string;
  apps: PartsCatalogApp[];
  experts: PartsCatalogExpert[];
  builtin_tools: PartsCatalogTool[];
  skills: PartsCatalogSkill[];
  flows: PartsCatalogFlow[];
}
