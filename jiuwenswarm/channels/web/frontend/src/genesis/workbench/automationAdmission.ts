import type {
  AutomationDatasetBinding,
  AutomationDatasetMeta,
  AutomationOutcomeSummary,
  AutomationPreflightResult,
  AutomationRunResult,
  AutomationTraversalEntry,
  TaskDraft,
} from './workbenchApi';

export type AutomationWriteParams = {
  tab_id: string;
  expected_origin?: string;
  execution_mode: 'sample_trial' | 'execute';
  sample_limit: number;
  dataset_id?: string;
  dataset_binding?: AutomationDatasetBinding;
  inputs: Record<string, string>;
  resume_run_id?: string;
  checkpoint_id?: string;
};

export type PendingWriteSubmission = {
  draft_id: string;
  confirmation_token: string;
  request_id: string;
  params: AutomationWriteParams;
  preflight: AutomationPreflightResult;
  created_at: number;
};

const STORAGE_PREFIX = 'workpal_wfs_pending_admission_v1:';
const READONLY_OPS = new Set(['browser.wait_for', 'data.extract_fields']);

export function createStableRequestId(): string {
  const bytes = new Uint32Array(2);
  if (typeof globalThis.crypto?.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    bytes[0] = Math.floor(Math.random() * 0xffffffff);
    bytes[1] = Date.now() >>> 0;
  }
  return `req_${bytes[0].toString(16).padStart(8, '0')}${bytes[1].toString(16).padStart(8, '0')}`;
}

export function bindRuntimeUpload(
  draftId: string,
  meta: AutomationDatasetMeta,
  mapping: Record<string, string>,
  key: string,
  required: string[],
  keyRef?: string,
): AutomationDatasetBinding | null {
  if (!meta.columns_digest || !meta.columns?.length || meta.truncated || !required.length) return null;
  const indexes = new Map(meta.columns.map(col => [col.storage_key, col.source_index]));
  const keyIndex = indexes.get(key);
  if (!keyIndex || (keyRef && mapping[keyRef] !== key)) return null;
  const indices: Record<string, number> = {};
  for (const id of required) {
    const index = indexes.get(mapping[id]);
    if (!index) return null;
    indices[id] = index;
  }
  return {
    draft_id: draftId, dataset_id: meta.dataset_id, columns_digest: meta.columns_digest,
    column_indices: indices, key_column_index: keyIndex,
  };
}

export function buildPreflightPayload(params: AutomationWriteParams) {
  return {
    tab_id: params.tab_id,
    ...(params.expected_origin ? { expected_origin: params.expected_origin } : {}),
    execution_mode: params.execution_mode,
    sample_limit: params.sample_limit,
    ...(params.dataset_id ? { dataset_id: params.dataset_id } : {}),
    ...(params.dataset_binding ? { dataset_binding: params.dataset_binding } : {}),
    inputs: { ...params.inputs },
    ...(params.resume_run_id ? { resume_run_id: params.resume_run_id } : {}),
    ...(params.checkpoint_id ? { checkpoint_id: params.checkpoint_id } : {}),
  };
}

export function buildExecutePayload(submission: PendingWriteSubmission) {
  return {
    ...buildPreflightPayload(submission.params),
    confirm_write_batch: true as const,
    confirmation_token: submission.confirmation_token,
    request_id: submission.request_id,
  };
}

export function pendingAdmissionStorageKey(scope: {
  app_id: string;
  agent_id: string;
  mode: string;
  draft_id: string;
  tab_id: string;
}): string {
  return `${STORAGE_PREFIX}${scope.app_id}:${scope.agent_id}:${scope.mode}:${scope.draft_id}:${scope.tab_id}`;
}

export function savePendingSubmission(
  key: string,
  submission: PendingWriteSubmission,
  storage?: Pick<Storage, 'setItem'> | null,
): void {
  try {
    const target = storage ?? (typeof window !== 'undefined' ? window.sessionStorage : null);
    target?.setItem(key, JSON.stringify(submission));
  } catch {
    // Ignore storage quota or private mode restrictions; in-memory state still guards the active view.
  }
}

export function loadPendingSubmission(
  key: string,
  storage?: Pick<Storage, 'getItem' | 'removeItem'> | null,
): PendingWriteSubmission | null {
  try {
    const target = storage ?? (typeof window !== 'undefined' ? window.sessionStorage : null);
    const raw = target?.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PendingWriteSubmission>;
    if (
      !parsed ||
      typeof parsed.draft_id !== 'string' ||
      typeof parsed.confirmation_token !== 'string' ||
      typeof parsed.request_id !== 'string' ||
      !parsed.params ||
      !parsed.preflight
    ) {
      target?.removeItem(key);
      return null;
    }
    return parsed as PendingWriteSubmission;
  } catch {
    return null;
  }
}

export function clearPendingSubmission(
  key: string,
  storage?: Pick<Storage, 'removeItem'> | null,
): void {
  try {
    const target = storage ?? (typeof window !== 'undefined' ? window.sessionStorage : null);
    target?.removeItem(key);
  } catch {
    // Ignore storage errors on cleanup.
  }
}

export function canSubmitRowResolution(evidenceRef: string | null | undefined): boolean {
  return typeof evidenceRef === 'string' && evidenceRef.trim().length > 0 && evidenceRef.trim().length <= 128;
}

export function shortKeyFingerprint(hash: string): string {
  const clean = String(hash || '').trim();
  if (clean.startsWith('hmac:') && clean.length > 13) {
    return `#${clean.slice(-8)}`;
  }
  return clean.slice(0, 12);
}

export function extractDatasetIdFromDraft(draft: Pick<TaskDraft, 'definition' | 'pending'> | null | undefined): string | undefined {
  const def = draft?.pending ?? draft?.definition;
  const rawSteps = Array.isArray(def?.steps) ? def.steps : [];
  for (const raw of rawSteps) {
    if (!raw || typeof raw !== 'object') continue;
    const step = raw as Record<string, unknown>;
    if (step.op === 'dataset.for_each' && typeof step.dataset_ref === 'string' && /^ds_[0-9a-f]{24}$/.test(step.dataset_ref)) {
      return step.dataset_ref;
    }
  }
  return undefined;
}

export function isReadOnlyAutomationDraft(draft: Pick<TaskDraft, 'definition' | 'pending' | 'catalog'> | null | undefined): boolean {
  if (draft?.catalog?.recording_blocked) return false;
  if (!draft?.pending && draft?.catalog?.admission_category) {
    return draft.catalog.admission_category === 'strict_readonly';
  }
  const def = draft?.pending ?? draft?.definition;
  const rawSteps = Array.isArray(def?.steps) ? def.steps : [];
  if (rawSteps.length === 0) return false;
  const visit = (nodes: unknown[]): boolean => {
    for (const raw of nodes) {
      if (!raw || typeof raw !== 'object') return false;
      const step = raw as Record<string, unknown>;
      const op = typeof step.op === 'string' ? step.op : '';
      if (READONLY_OPS.has(op)) continue;
      if (op === 'table.for_each_row') {
        const pagination = step.pagination as { mode?: string } | undefined;
        if ((pagination?.mode ?? 'current_page') !== 'current_page') return false;
        if (!Array.isArray(step.body) || !step.body.length || !visit(step.body)) return false;
        continue;
      }
      if (op === 'flow.if') {
        const thenBranch = Array.isArray(step.then) ? step.then : [];
        const elseBranch = Array.isArray(step.else) ? step.else : [];
        if (thenBranch.length === 0 || !visit(thenBranch)) return false;
        if (elseBranch.length > 0 && !visit(elseBranch)) return false;
        continue;
      }
      return false;
    }
    return true;
  };
  return visit(rawSteps);
}

export function resolveRunOutcomeSummary(result: AutomationRunResult): AutomationOutcomeSummary | null {
  if (result.outcome_summary && typeof result.outcome_summary === 'object') {
    return result.outcome_summary;
  }
  return null;
}

export function resolveRunTraversals(result: AutomationRunResult): Array<[string, AutomationTraversalEntry]> {
  if (!result.traversal || typeof result.traversal !== 'object') return [];
  return Object.entries(result.traversal).filter(
    (entry): entry is [string, AutomationTraversalEntry] => Boolean(entry[1] && typeof entry[1] === 'object'),
  );
}

export function isLegacyUnverifiedClientReceipt(result: AutomationRunResult): boolean {
  return (
    result.execution_mode !== 'dry_run' &&
    !result.single_step_id &&
    !result.outcome_summary &&
    (!result.traversal || Object.keys(result.traversal).length === 0)
  );
}

/**
 * Strictly verify that a run receipt may render a green completed state.
 * Partial results, blocked/limited traversals, unknown/failed rows, or unverified legacy write receipts NEVER pass.
 */
export function isStrictlyCompletedReceipt(result: AutomationRunResult): boolean {
  if (result.status !== 'completed') return false;
  if (isLegacyUnverifiedClientReceipt(result)) return false;
  const summary = resolveRunOutcomeSummary(result);
  if (summary) {
    if (
      summary.failed > 0 ||
      summary.uncertain > 0 ||
      summary.unknown_outcome > 0 ||
      (summary.not_started !== null && summary.not_started > 0)
    ) {
      return false;
    }
  }
  const traversals = resolveRunTraversals(result);
  if (
    result.execution_mode === 'execute' &&
    traversals.some(([, info]) => info.state === 'blocked' || info.state === 'limited')
  ) {
    return false;
  }
  return true;
}

export type ExplicitScalarKind = 'zero' | 'false' | 'null' | 'missing' | 'value';

export function classifyExplicitScalar(
  obj: Record<string, unknown> | null | undefined,
  key: string,
): { kind: ExplicitScalarKind; value: unknown } {
  if (!obj || !Object.prototype.hasOwnProperty.call(obj, key)) {
    return { kind: 'missing', value: undefined };
  }
  const value = obj[key];
  if (value === undefined) return { kind: 'missing', value: undefined };
  if (value === null) return { kind: 'null', value: null };
  if (value === false) return { kind: 'false', value: false };
  if (value === 0) return { kind: 'zero', value: 0 };
  return { kind: 'value', value };
}

export function formatOptionalInteger(value: number | null | undefined, unknownText: string): string {
  if (typeof value === 'number' && Number.isSafeInteger(value)) {
    return String(value);
  }
  return unknownText;
}

const LOCAL_FIELD_STOP_CODES = new Set([
  'FIELD_EFFECT_UNKNOWN',
  'FIELD_PREFLIGHT_FAILED',
  'FIELD_INPUT_MISSING',
  'FIELD_UNVERIFIED',
  'FIELD_DEPENDENCY_CHANGED',
  'FIELD_CONTEXT_MISSING',
  'FIELD_READBACK_REQUIRED',
  'FIELD_GROUP_INCOMPLETE',
]);

export type LedgerRowStateKey =
  | 'confirmed'
  | 'dispatched_pending'
  | 'field_unverified'
  | 'not_dispatched'
  | 'rejected'
  | 'skipped'
  | 'dry_run';

export function describeLedgerRowState(row: { outcome?: string | null; error_code?: string | null }): LedgerRowStateKey {
  if (row.outcome === 'succeeded') return 'confirmed';
  if (row.outcome === 'unknown_outcome') return 'dispatched_pending';
  if (row.outcome === 'skipped_condition') return 'skipped';
  if (row.outcome === 'dry_run_matched') return 'dry_run';
  if (row.error_code && LOCAL_FIELD_STOP_CODES.has(row.error_code)) return 'field_unverified';
  if (row.error_code === 'BUSINESS_REJECTED') return 'rejected';
  return 'not_dispatched';
}

export type OaDraftFieldReviewStatus =
  | 'pending_review'
  | 'confirmed'
  | 'contradicted'
  | 'blocked'
  | 'skipped_user_modified'
  | 'manual_region_hint';

export interface OaDraftPrefillFieldItem {
  field_id: string;
  label: string;
  source_dataset_ref: string;
  transform: string;
  target_app_id: string;
  original_value: string;
  proposed_value: string;
  actual_value: string | null;
  review_status: OaDraftFieldReviewStatus;
  error_code: string | null;
}

export interface OaDraftPrefillReviewCardModel {
  status: string;
  target_app_id: string;
  target_tab_id: string;
  doc_generation: number | null;
  allow_submit: boolean;
  submit_dispatched: number;
  submitted: boolean;
  blocked_reason: string | null;
  excluded_review_count: number;
  needs_human_review: boolean;
  summary_text: string | null;
  fields: OaDraftPrefillFieldItem[];
}

const VALID_OA_REVIEW_STATUSES = new Set<OaDraftFieldReviewStatus>([
  'pending_review',
  'confirmed',
  'contradicted',
  'blocked',
  'skipped_user_modified',
  'manual_region_hint',
]);

export function parseOaDraftPrefillReview(raw: unknown): OaDraftPrefillReviewCardModel | null {
  if (!raw || typeof raw !== 'object') return null;
  const src = raw as Record<string, unknown>;

  // Accept both `execute_oa_draft_prefill` (`field_results`) and `build_oa_draft_prefill_plan` (`drafts[*].fields`)
  const rawFields: unknown[] = [];
  if (Array.isArray(src.field_results)) {
    rawFields.push(...src.field_results);
  } else if (Array.isArray(src.fields)) {
    rawFields.push(...src.fields);
  } else if (Array.isArray(src.drafts)) {
    for (const draft of src.drafts) {
      if (draft && typeof draft === 'object' && Array.isArray((draft as Record<string, unknown>).fields)) {
        rawFields.push(...((draft as Record<string, unknown>).fields as unknown[]));
      }
    }
  }

  const fields: OaDraftPrefillFieldItem[] = rawFields
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
    .map((item) => {
      const rawStatus = String(item.review_status || 'pending_review') as OaDraftFieldReviewStatus;
      const review_status: OaDraftFieldReviewStatus = VALID_OA_REVIEW_STATUSES.has(rawStatus)
        ? rawStatus
        : 'pending_review';
      const errCode =
        typeof item.reason === 'string' && item.reason
          ? item.reason
          : typeof item.error_code === 'string' && item.error_code
            ? item.error_code
            : null;
      return {
        field_id: String(item.field_id || ''),
        label: String(item.label || item.field_id || ''),
        source_dataset_ref: String(item.source_dataset_ref || ''),
        transform: String(item.transform || 'verbatim'),
        target_app_id: String(item.target_app_id || src.target_app_id || ''),
        original_value: item.original_value == null ? '' : String(item.original_value),
        proposed_value: item.proposed_value == null ? '' : String(item.proposed_value),
        actual_value: item.actual_value == null ? null : String(item.actual_value),
        review_status,
        error_code: errCode,
      };
    });

  const status = typeof src.status === 'string' && src.status ? src.status : 'prefill_plan_ready';
  const allow_submit = src.allow_submit === true;
  const submit_dispatched =
    typeof src.submit_dispatched === 'number' && Number.isSafeInteger(src.submit_dispatched)
      ? Math.max(0, src.submit_dispatched)
      : 0;
  // Never claim a document was submitted unless formal submit was authorized, dispatched, and externally confirmed.
  const submitted = allow_submit && submit_dispatched > 0 && status === 'submitted_confirmed';
  const excluded_review_count =
    typeof src.excluded_review_count === 'number' && Number.isSafeInteger(src.excluded_review_count)
      ? Math.max(0, src.excluded_review_count)
      : 0;
  const doc_generation =
    typeof src.doc_generation === 'number' && Number.isSafeInteger(src.doc_generation)
      ? src.doc_generation
      : null;
  const blocked_reason =
    typeof src.blocked_reason === 'string' && src.blocked_reason
      ? src.blocked_reason
      : typeof src.reason === 'string' && src.reason && (status === 'blocked' || src.ok === false)
        ? src.reason
        : null;
  const summary_text = typeof src.summary_text === 'string' && src.summary_text ? src.summary_text : null;

  return {
    status,
    target_app_id: String(src.target_app_id || ''),
    target_tab_id: String(src.target_tab_id || ''),
    doc_generation,
    allow_submit,
    submit_dispatched,
    submitted,
    blocked_reason,
    excluded_review_count,
    needs_human_review: !submitted,
    summary_text,
    fields,
  };
}

export interface DatasetColumnIdentity {
  source_index: number;
  col_letter: string;
  raw_header: string;
  normalized_header: string;
  storage_key: string;
  duplicate_header: boolean;
  truncated_header?: boolean;
  empty_header?: boolean;
}

export interface DatasetColumnOption {
  storage_key: string;
  display_label: string;
  col_letter: string | null;
  duplicate_header: boolean;
}

/**
 * Suggest initial column mappings strictly for unique exact-name matches (G5-07).
 * Never falls back to substring `includes()` or positional index, and never pre-selects duplicate headers.
 */
export function suggestDatasetColumnMapping(
  formFields: Array<{ stepId: string; label: string }>,
  meta: { headers: string[]; columns?: DatasetColumnIdentity[] },
): Record<string, string> {
  const result: Record<string, string> = {};
  const cols: DatasetColumnIdentity[] = Array.isArray(meta.columns) && meta.columns.length > 0
    ? meta.columns
    : meta.headers.map((h, i) => ({
        source_index: i + 1,
        col_letter: '',
        raw_header: h,
        normalized_header: h,
        storage_key: h,
        duplicate_header: false,
      }));

  // Count how many columns share the same trimmed normalized header
  const normCounts = new Map<string, number>();
  for (const col of cols) {
    const key = (col.normalized_header || col.raw_header || col.storage_key).trim();
    if (!key) continue;
    normCounts.set(key, (normCounts.get(key) ?? 0) + 1);
  }

  for (const field of formFields) {
    const target = field.label.trim();
    if (!target) {
      result[field.stepId] = '';
      continue;
    }
    const exactMatches = cols.filter((col) => {
      if (col.duplicate_header || col.empty_header) return false;
      const raw = col.raw_header.trim();
      const norm = col.normalized_header.trim();
      return (raw === target || norm === target) && (normCounts.get(norm) ?? 0) === 1;
    });
    result[field.stepId] = exactMatches.length === 1 ? exactMatches[0].storage_key : '';
  }
  return result;
}

export function buildDatasetColumnOptions(
  meta: { headers: string[]; columns?: DatasetColumnIdentity[] },
  formatColSuffix: (colLetter: string) => string = (letter) => ` (${letter})`,
): DatasetColumnOption[] {
  if (Array.isArray(meta.columns) && meta.columns.length > 0) {
    return meta.columns.map((col) => {
      const baseTitle = col.raw_header || col.normalized_header || col.storage_key;
      const showLetter = Boolean(col.col_letter && (col.duplicate_header || col.empty_header || col.truncated_header));
      return {
        storage_key: col.storage_key,
        display_label: showLetter ? `${baseTitle}${formatColSuffix(col.col_letter)}` : baseTitle,
        col_letter: col.col_letter || null,
        duplicate_header: Boolean(col.duplicate_header),
      };
    });
  }
  return meta.headers.map((h) => ({
    storage_key: h,
    display_label: h,
    col_letter: null,
    duplicate_header: false,
  }));
}

export function validateDatasetMappingBeforeSubmit(
  formFields: Array<{ stepId: string; label: string }>,
  mapping: Record<string, string>,
  keyHeader: string,
  meta: { headers: string[] } | null,
): { ok: true } | { ok: false; code: 'DATASET_REQUIRED' | 'KEY_COLUMN_REQUIRED' | 'INVALID_COLUMN_MAPPING' } {
  if (!meta) return { ok: false, code: 'DATASET_REQUIRED' };
  const validKeys = new Set(meta.headers);
  const trimmedKey = keyHeader.trim();
  if (!trimmedKey || !validKeys.has(trimmedKey)) {
    return { ok: false, code: 'KEY_COLUMN_REQUIRED' };
  }
  for (const field of formFields) {
    const chosen = (mapping[field.stepId] || '').trim();
    if (chosen && !validKeys.has(chosen)) {
      return { ok: false, code: 'INVALID_COLUMN_MAPPING' };
    }
  }
  return { ok: true };
}

export function reviewOaReadback(
  review: OaDraftPrefillReviewCardModel,
  plan: Array<{ field_id: string; value: string }>,
  result: { appliedCount: number; skipped: Array<{ fieldId: string }> },
): OaDraftPrefillReviewCardModel {
  const complete = result.appliedCount === review.fields.length && !result.skipped.length &&
    plan.length === review.fields.length && review.fields.every(field =>
      plan.some(item => item.field_id === field.field_id && item.value === field.proposed_value));
  return {
    ...review,
    fields: review.fields.map(field => ({
      ...field,
      actual_value: complete ? field.proposed_value : null,
      review_status: complete ? 'confirmed' : 'blocked',
    })),
  };
}
export type RuntimeInput = { ref: string; label: string; required: boolean };

export function runtimeInputs(draft?: TaskDraft | null): RuntimeInput[] {
  if (!draft) return [];
  const canonical = draft.catalog?.effective_inputs;
  if (Array.isArray(canonical)) {
    return canonical
      .filter(item => item.referenced)
      .map(item => ({ ref: item.ref, label: item.label || item.ref, required: item.required !== false }));
  }
  return Object.entries(draft.catalog?.input_meta ?? {}).map(([ref, spec]) => ({
    ref, label: spec.label || ref, required: spec.required !== false,
  }));
}

export function missingRuntimeInput(fields: RuntimeInput[], values: Record<string, string>) {
  return fields.find(field => field.required && !values[field.ref]?.trim());
}



export function canPreviewTableRead(draft: TaskDraft, mode: string) {
  return draft.catalog?.admission_category === 'guarded_paging' && draft.catalog.parameterized_page === true &&
    (draft.catalog.read_paging === 'read_next' || draft.catalog.read_paging === 'read_append') && mode === 'guided_auto';
}

export function readReceiptKey(receipt: NonNullable<AutomationRunResult['read_page']>, preview: boolean) {
  if (receipt.scope === 'current_page') {
    return preview ? 'workbenchFlow.studio.pagePreviewReceipt' : 'workbenchFlow.studio.pageResult';
  }
  if (preview) return receipt.scope === 'read_append'
    ? 'workbenchFlow.studio.appendPreview' : 'workbenchFlow.studio.nextPreview';
  return 'workbenchFlow.studio.pagingResult';
}

