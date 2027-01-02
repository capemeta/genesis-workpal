import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildExecutePayload,
  buildPreflightPayload,
  canSubmitRowResolution,
  classifyExplicitScalar,
  clearPendingSubmission,
  createStableRequestId,
  describeLedgerRowState,
  extractDatasetIdFromDraft,
  formatOptionalInteger,
  isLegacyUnverifiedClientReceipt,
  isReadOnlyAutomationDraft,
  bindRuntimeUpload,
  isStrictlyCompletedReceipt,
  loadPendingSubmission,
  parseOaDraftPrefillReview,
  reviewOaReadback,
  pendingAdmissionStorageKey,
  resolveRunOutcomeSummary,
  resolveRunTraversals,
  savePendingSubmission,
  shortKeyFingerprint,
  suggestDatasetColumnMapping,
  buildDatasetColumnOptions,
  validateDatasetMappingBeforeSubmit,
} from '../node_modules/.cache/workbench-automation-admission/automationAdmission.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
  };
}

test('preflight and execute reuse identical parameters with confirm_write_batch, token, and stable request_id', () => {
  const params = {
    tab_id: 'tab_orders',
    expected_origin: 'https://orders.local',
    execution_mode: 'sample_trial',
    sample_limit: 2,
    dataset_id: 'ds_0123456789abcdef01234567',
    inputs: { dept: 'finance' },
    resume_run_id: 'run_prev1234',
    checkpoint_id: "human_pause_1",
  };
  const prePayload = buildPreflightPayload(params);
  assert.deepEqual(prePayload, {
    tab_id: 'tab_orders',
    expected_origin: 'https://orders.local',
    execution_mode: 'sample_trial',
    sample_limit: 2,
    dataset_id: 'ds_0123456789abcdef01234567',
    inputs: { dept: 'finance' },
    resume_run_id: 'run_prev1234',
    checkpoint_id: "human_pause_1",
  });

  const requestId = createStableRequestId();
  assert.match(requestId, /^req_[0-9a-f]{16}$/);
  const submission = {
    draft_id: 'wbd_' + 'a'.repeat(64),
    confirmation_token: 'wbc_' + 'b'.repeat(32),
    request_id: requestId,
    params,
    preflight: {
      draft_id: 'wbd_' + 'a'.repeat(64),
      name: '订单提交',
      revision: 2,
      definition_digest: 'c'.repeat(64),
      risk_tier: 'write_batch',
      max_pages: 1,
      max_rows: 100,
      confirmation_token: 'wbc_' + 'b'.repeat(32),
      expires_in_seconds: 300,
      execution_mode: 'sample_trial',
      total: 4,
      prior_confirmed: 0,
      approved_keys: ['hmac:' + '1'.repeat(32), 'hmac:' + '2'.repeat(32)],
    },
    created_at: Date.now(),
  };

  const execPayload = buildExecutePayload(submission);
  assert.equal(execPayload.confirm_write_batch, true);
  assert.equal(execPayload.confirmation_token, submission.confirmation_token);
  assert.equal(execPayload.request_id, requestId);
  assert.equal(execPayload.execution_mode, 'sample_trial');
  assert.equal(execPayload.sample_limit, 2);
  assert.equal(execPayload.dataset_id, params.dataset_id);
  assert.equal(execPayload.resume_run_id, 'run_prev1234');
  assert.equal(execPayload.checkpoint_id, "human_pause_1");
  assert.deepEqual(execPayload.inputs, { dept: 'finance' });
});

test('pending submission persists across refresh/disconnect and reuses original request_id without creating a new request', () => {
  const storage = makeMemoryStorage();
  const key = pendingAdmissionStorageKey({
    app_id: 'app_orders',
    agent_id: 'default-general',
    mode: 'guided_auto',
    draft_id: 'wbd_' + 'a'.repeat(64),
    tab_id: 'tab_orders',
  });
  const submission = {
    draft_id: 'wbd_' + 'a'.repeat(64),
    confirmation_token: 'wbc_' + 'd'.repeat(32),
    request_id: 'req_fixed0000000001',
    params: {
      tab_id: 'tab_orders',
      expected_origin: 'https://orders.local',
      execution_mode: 'execute',
      sample_limit: 3,
      inputs: {},
    },
    preflight: {
      draft_id: 'wbd_' + 'a'.repeat(64),
      name: '订单放量',
      revision: 3,
      definition_digest: 'e'.repeat(64),
      risk_tier: 'write_batch',
      max_pages: 1,
      max_rows: 100,
      confirmation_token: 'wbc_' + 'd'.repeat(32),
      expires_in_seconds: 300,
      execution_mode: 'execute',
      total: 4,
      prior_confirmed: 2,
      approved_keys: ['hmac:' + '3'.repeat(32), 'hmac:' + '4'.repeat(32)],
    },
    created_at: 1700000000000,
  };

  savePendingSubmission(key, submission, storage);
  const restored = loadPendingSubmission(key, storage);
  assert.ok(restored);
  assert.equal(restored.request_id, 'req_fixed0000000001');
  assert.equal(restored.confirmation_token, submission.confirmation_token);
  assert.equal(buildExecutePayload(restored).request_id, 'req_fixed0000000001');

  clearPendingSubmission(key, storage);
  assert.equal(loadPendingSubmission(key, storage), null);
});

test('row resolution requires non-empty evidence_ref, draft read-only check blocks clicks/fields, and legacy receipts are flagged', () => {
  assert.equal(canSubmitRowResolution(''), false);
  assert.equal(canSubmitRowResolution('   '), false);
  assert.equal(canSubmitRowResolution(null), false);
  assert.equal(canSubmitRowResolution('RCPT-2026-001'), true);
  assert.equal(shortKeyFingerprint('hmac:0123456789abcdef0123456789abcdef'), '#89abcdef');

  assert.equal(
    isReadOnlyAutomationDraft({
      definition: { steps: [{ id: 's1', op: 'browser.wait_for' }, { id: 's2', op: 'data.extract_fields' }] },
    }),
    true,
  );
  assert.equal(
    isReadOnlyAutomationDraft({
      definition: { steps: [{ id: 's1', op: 'browser.click', mutating: false }] },
    }),
    false,
  );
  assert.equal(
    isReadOnlyAutomationDraft({
      definition: { steps: [{ id: 's1', op: 'browser.fill' }] },
    }),
    false,
  );
  assert.equal(
    extractDatasetIdFromDraft({
      definition: { steps: [{ id: 'loop_1', op: 'dataset.for_each', dataset_ref: 'ds_0123456789abcdef01234567' }] },
    }),
    'ds_0123456789abcdef01234567',
  );

  const legacyReceipt = {
    run_id: 'run_old1',
    status: 'completed',
    execution_mode: 'execute',
    stop_reason: null,
    llm_calls: 0,
    counters: {
      pages_scanned: 1,
      rows_seen: 4,
      matched: 4,
      succeeded: 4,
      skipped_condition: 0,
      skipped_already_done: 0,
      failed: 0,
      uncertain: 0,
      unknown_outcome: 0,
    },
    ledger_preview: [],
    ledger_total: 0,
  };
  assert.equal(isLegacyUnverifiedClientReceipt(legacyReceipt), true);
  assert.equal(resolveRunOutcomeSummary(legacyReceipt), null);

  const modernReceipt = {
    ...legacyReceipt,
    outcome_summary: {
      prior_confirmed: 2,
      succeeded: 2,
      failed: 0,
      skipped_condition: 0,
      uncertain: 0,
      unknown_outcome: 0,
      not_started: 0,
    },
  };
  assert.equal(isLegacyUnverifiedClientReceipt(modernReceipt), false);
  assert.equal(resolveRunOutcomeSummary(modernReceipt)?.prior_confirmed, 2);
});

test('zh.json and en.json keep all A-3 stop reasons and admission UI keys symmetric and non-empty', () => {
  const zh = JSON.parse(fs.readFileSync(path.join(__dirname, '../src/i18n/locales/zh.json'), 'utf8'));
  const en = JSON.parse(fs.readFileSync(path.join(__dirname, '../src/i18n/locales/en.json'), 'utf8'));

  const zhStops = zh.workbenchSkills.fieldStops;
  const enStops = en.workbenchSkills.fieldStops;
  assert.deepEqual(Object.keys(zhStops).sort(), Object.keys(enStops).sort());
  for (const code of [
    'ADMISSION_UNKNOWN',
    'ROW_VERIFICATION_UNAVAILABLE',
    'BUSINESS_REJECTED',
    'BATCH_INCOMPLETE',
    'PERSISTENCE_OR_ACCESS_STOP',
    'CHECKPOINT_FAILED',
    'WORKBENCH_WRITE_CONFIRMATION_REQUIRED',
    'WORKBENCH_MISSING_REQUIRED_MAPPING',
    'HEAL_CONFIRMED',
    'NO_PAGE_PROGRESS',
    'COLLECTION_PAGE_GAP',
    'PAGER_NOT_FOUND',
    'PAGER_AMBIGUOUS',
    'PAGES_MISSING',
    'PAGER_ACTION_FAILED',
    'WORKBENCH_TARGET_UNVERIFIED',
    'PAGE_LIMIT_REACHED',
    'MAX_ROWS_REACHED',
    'RESCAN_LIMIT_REACHED',
    'COLLECTION_TIMEOUT',
    'COLLECTION_SNAPSHOT_CHANGED',
    'COLLECTION_SCOPE_MISMATCH',
    'COLLECTION_TOTAL_CONFLICT',
  ]) {
    assert.ok(typeof zhStops[code] === 'string' && zhStops[code].trim().length > 0, `zh missing ${code}`);
    assert.ok(typeof enStops[code] === 'string' && enStops[code].trim().length > 0, `en missing ${code}`);
  }

  for (const key of [
    'trialConfirmTitle',
    'trialConfirmDesc',
    'trialConfirmSubmitBtn',
    'resumeConfirmTitle',
    'executeScopeSummary',
    'approvedKeysLabel',
    'pendingAdmissionTitle',
    'pendingAdmissionCheckBtn',
    'resolveEvidenceRequired',
    'legacyReceiptCoverageNotice',
    'healConfirmedReapproveHint',
    'healSavedReapproveHint',
    'runCounterPriorConfirmed',
    'runCounterUncertain',
    'runCounterNotStarted',
    'unknownValue',
    'traversalSummary',
    'rowState_confirmed',
    'rowState_dispatched_pending',
    'rowState_field_unverified',
    'rowState_not_dispatched',
    'rowState_rejected',
    'rowState_skipped',
    'rowState_dry_run',
  ]) {
    assert.ok(zh.workbenchFlow.studio[key]?.trim(), `zh studio missing ${key}`);
    assert.ok(en.workbenchFlow.studio[key]?.trim(), `en studio missing ${key}`);
  }
  assert.ok(zh.workbenchProposal.execRestricted?.trim());
  assert.ok(en.workbenchProposal.execRestricted?.trim());
  assert.ok(zh.workbenchVerification.unknownCount?.trim());
  assert.ok(en.workbenchVerification.unknownCount?.trim());
});

test('A-6 / section 14.3 cross-end contract: preserves explicit 0/false/null/missing and blocks partial or legacy green completed', () => {
  const sample = { zero: 0, flag: false, empty: null, present: 'ok' };
  assert.equal(classifyExplicitScalar(sample, 'zero').kind, 'zero');
  assert.equal(classifyExplicitScalar(sample, 'flag').kind, 'false');
  assert.equal(classifyExplicitScalar(sample, 'empty').kind, 'null');
  assert.equal(classifyExplicitScalar(sample, 'absent').kind, 'missing');
  assert.equal(formatOptionalInteger(0, '未知'), '0');
  assert.equal(formatOptionalInteger(null, '未知'), '未知');
  assert.equal(formatOptionalInteger(undefined, '未知'), '未知');

  // Partial or blocked traversal MUST NOT be strictly completed even if status were tampered to 'completed'
  const blockedTraversalReceipt = {
    run_id: 'run_trav_1',
    status: 'completed',
    execution_mode: 'execute',
    stop_reason: 'NO_PAGE_PROGRESS',
    llm_calls: 0,
    traversal: {
      batch_rows_1: {
        scope: 'all_pages',
        state: 'blocked',
        confirmed_pages: 1,
        last_page: 1,
        expected_rows: 30,
        distinct_keys: 10,
        reason: 'NO_PAGE_PROGRESS',
      },
    },
    outcome_summary: {
      prior_confirmed: 0,
      succeeded: 3,
      failed: 0,
      skipped_condition: 7,
      uncertain: 0,
      unknown_outcome: 0,
      not_started: 20,
    },
    counters: {
      pages_scanned: 1, rows_seen: 10, matched: 3, succeeded: 3,
      skipped_condition: 7, skipped_already_done: 0, failed: 0, uncertain: 0, unknown_outcome: 0,
    },
    ledger_preview: [],
    ledger_total: 0,
  };
  assert.equal(isStrictlyCompletedReceipt(blockedTraversalReceipt), false);
  assert.equal(resolveRunTraversals(blockedTraversalReceipt).length, 1);

  // Unknown outcome blocks green completion
  const unknownReceipt = {
    ...blockedTraversalReceipt,
    traversal: null,
    outcome_summary: {
      prior_confirmed: 2, succeeded: 1, failed: 0, skipped_condition: 0,
      uncertain: 0, unknown_outcome: 1, not_started: 0,
    },
  };
  assert.equal(isStrictlyCompletedReceipt(unknownReceipt), false);

  // Clean fully verified run passes strict completion
  const cleanReceipt = {
    ...blockedTraversalReceipt,
    stop_reason: null,
    traversal: {
      batch_rows_1: {
        scope: 'all_pages', state: 'exhausted', confirmed_pages: 3,
        last_page: 3, expected_rows: 30, distinct_keys: 30, reason: 'LAST_PAGE_CONFIRMED',
      },
    },
    outcome_summary: {
      prior_confirmed: 2, succeeded: 2, failed: 0, skipped_condition: 0,
      uncertain: 0, unknown_outcome: 0, not_started: 0,
    },
  };
  assert.equal(isStrictlyCompletedReceipt(cleanReceipt), true);

  // Distinct row state semantics
  assert.equal(describeLedgerRowState({ outcome: 'succeeded', error_code: null }), 'confirmed');
  assert.equal(describeLedgerRowState({ outcome: 'unknown_outcome', error_code: 'ROW_VERIFICATION_UNAVAILABLE' }), 'dispatched_pending');
  assert.equal(describeLedgerRowState({ outcome: 'failed', error_code: 'FIELD_UNVERIFIED' }), 'field_unverified');
  assert.equal(describeLedgerRowState({ outcome: 'failed', error_code: 'BUSINESS_REJECTED' }), 'rejected');
  assert.equal(describeLedgerRowState({ outcome: 'failed', error_code: 'NOT_FOUND' }), 'not_dispatched');
  assert.equal(describeLedgerRowState({ outcome: 'skipped_condition', error_code: null }), 'skipped');
});

test('E-2 OA draft prefill review card contract preserves source/transform/readback and never fabricates submitted state', () => {
  const zh = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'i18n', 'locales', 'zh.json'), 'utf8'));
  const en = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'i18n', 'locales', 'en.json'), 'utf8'));
  assert.deepEqual(Object.keys(zh.workbenchPrefill).sort(), Object.keys(en.workbenchPrefill).sort());
  assert.deepEqual(Object.keys(zh.workbenchPrefill.status).sort(), Object.keys(en.workbenchPrefill.status).sort());

  // 1. Parses real `build_oa_draft_prefill_plan` payload (`drafts[*].fields`)
  const fromPlan = parseOaDraftPrefillReview({
    target_app_id: 'oa_app',
    target_tab_id: 'tab_a',
    fill_guard: 'guard_1',
    doc_generation: 2,
    allow_submit: false,
    excluded_review_count: 2,
    drafts: [
      {
        order_no: '001',
        difference_yuan: '30.00',
        fields: [
          {
            field_id: 'f_order_no',
            label: '订单编号',
            source_dataset_ref: 'purchase.payment_difference',
            transform: 'preserve_leading_zero',
            target_app_id: 'oa_app',
            original_value: '',
            proposed_value: '001',
            review_status: 'pending_review',
          },
        ],
      },
    ],
  });
  assert.ok(fromPlan);
  assert.equal(fromPlan.submitted, false);
  assert.equal(fromPlan.excluded_review_count, 2);
  assert.equal(fromPlan.fields.length, 1);
  assert.equal(fromPlan.fields[0].proposed_value, '001');
  assert.equal(fromPlan.fields[0].review_status, 'pending_review');

  // 2. Parses real `execute_oa_draft_prefill` payload (`field_results`, `submitted_pending_verify` must NOT claim submitted=true)
  const fromExec = parseOaDraftPrefillReview({
    status: 'submitted_pending_verify',
    allow_submit: true,
    submit_dispatched: 1,
    excluded_review_count: 2,
    summary_text: '已提交 1 条，待业务回查确认。',
    field_results: [
      {
        field_id: 'f_order_no',
        label: '订单编号',
        source_dataset_ref: 'purchase.payment_difference',
        transform: 'preserve_leading_zero',
        original_value: '',
        proposed_value: '001',
        actual_value: '001',
        review_status: 'confirmed',
      },
      {
        field_id: 'f_dept',
        label: '部门',
        source_dataset_ref: 'purchase.payment_difference',
        transform: 'verbatim',
        original_value: '手动填写值',
        proposed_value: '采购部',
        actual_value: '手动填写值',
        review_status: 'skipped_user_modified',
        reason: 'USER_MODIFIED_PRESERVED',
      },
    ],
  });
  assert.ok(fromExec);
  assert.equal(fromExec.submitted, false);
  assert.equal(fromExec.needs_human_review, true);
  assert.equal(fromExec.fields[0].review_status, 'confirmed');
  assert.equal(fromExec.fields[0].actual_value, '001');
  assert.equal(fromExec.fields[1].review_status, 'skipped_user_modified');
  assert.equal(fromExec.fields[1].error_code, 'USER_MODIFIED_PRESERVED');
});

test('G5-07 dataset column mapping forbids substring/positional fallback, distinguishes duplicate headers, and requires explicit key', () => {
  const zh = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'i18n', 'locales', 'zh.json'), 'utf8'));
  const en = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'src', 'i18n', 'locales', 'en.json'), 'utf8'));
  assert.ok(zh.workbenchTeaching.compileNameConflict?.trim());
  assert.ok(en.workbenchTeaching.compileNameConflict?.trim());
  for (const k of ['datasetKeySelectPlaceholder', 'datasetKeyRequired', 'datasetMappingInvalid', 'datasetColLetterSuffix']) {
    assert.ok(zh.workbenchFlow.studio[k]?.trim(), `zh missing ${k}`);
    assert.ok(en.workbenchFlow.studio[k]?.trim(), `en missing ${k}`);
  }

  // Case 1: "金额" vs "含税金额" (substring) and duplicate "amount" MUST NOT auto-select; no positional fallback!
  const meta = {
    headers: ['order_no', '含税金额', 'amount', 'amount_3', 'amount_2'],
    columns: [
      { source_index: 1, col_letter: 'A', raw_header: 'order_no', normalized_header: 'order_no', storage_key: 'order_no', duplicate_header: false },
      { source_index: 2, col_letter: 'B', raw_header: '含税金额', normalized_header: '含税金额', storage_key: '含税金额', duplicate_header: false },
      { source_index: 3, col_letter: 'C', raw_header: 'amount', normalized_header: 'amount', storage_key: 'amount', duplicate_header: true },
      { source_index: 4, col_letter: 'D', raw_header: 'amount', normalized_header: 'amount', storage_key: 'amount_3', duplicate_header: true },
      { source_index: 5, col_letter: 'E', raw_header: 'amount_2', normalized_header: 'amount_2', storage_key: 'amount_2', duplicate_header: false },
    ],
  };
  const fields = [
    { stepId: 'step_1', label: 'order_no' },
    { stepId: 'step_2', label: '金额' },
    { stepId: 'step_3', label: 'amount' },
    { stepId: 'step_4', label: '不存在的字段' },
  ];
  const suggested = suggestDatasetColumnMapping(fields, meta);
  assert.equal(suggested.step_1, 'order_no'); // unique exact match allowed
  assert.equal(suggested.step_2, ''); // substring "含税金额" MUST NOT auto-select
  assert.equal(suggested.step_3, ''); // duplicate header "amount" MUST NOT auto-select
  assert.equal(suggested.step_4, ''); // NO positional fallback to headers[3]

  const options = buildDatasetColumnOptions(meta, (c) => `（${c} 列）`);
  assert.equal(options[2].display_label, 'amount（C 列）');
  assert.equal(options[3].display_label, 'amount（D 列）');
  assert.equal(options[4].display_label, 'amount_2');

  // Missing explicit business key MUST be blocked before submission
  assert.deepEqual(validateDatasetMappingBeforeSubmit(fields, suggested, '', meta), { ok: false, code: 'KEY_COLUMN_REQUIRED' });
  assert.deepEqual(validateDatasetMappingBeforeSubmit(fields, suggested, 'order_no', meta), { ok: true });
});

test('runtime mapping requires complete column identity and a matching business key', () => {
  const meta = { columns_digest: 'digest', dataset_id: 'ds', columns: [
    { storage_key: 'amount', source_index: 1 }, { storage_key: 'amount_2', source_index: 2 },
  ] };
  const args = ['draft', meta, { key: 'amount_2' }, 'amount_2', ['key'], 'key'];
  const binding = bindRuntimeUpload(...args);
  assert.equal(binding.key_column_index, 2);
  assert.deepEqual(binding.column_indices, { key: 2 });
  assert.deepEqual(buildPreflightPayload({ dataset_binding: binding, inputs: {} }).dataset_binding, binding);
  args[3] = 'amount';
  assert.equal(bindRuntimeUpload(...args), null);
  assert.equal(isReadOnlyAutomationDraft({ definition: { steps: [
    { op: 'table.for_each_row', body: [{ op: 'data.extract_fields' }] },
  ] } }), true);
});

test('OA review only reports matching complete host readback', () => {
  const review = parseOaDraftPrefillReview({ fields: [
    { field_id: 'order', proposed_value: '001' }, { field_id: 'diff', proposed_value: '30.00' },
  ] });
  const plan = review.fields.map(field => ({ field_id: field.field_id, value: field.proposed_value }));
  const ok = { appliedCount: 2, skipped: [] };
  assert.deepEqual(reviewOaReadback(review, plan, ok).fields.map(f => f.actual_value), ['001', '30.00']);
  for (const result of [{ appliedCount: 1, skipped: [{ fieldId: 'diff' }] }, ok]) {
    const fields = reviewOaReadback(review, result === ok ? plan.slice(1) : plan, result).fields;
    assert.ok(fields.every(f => f.actual_value === null && f.review_status === 'blocked'));
  }
});
