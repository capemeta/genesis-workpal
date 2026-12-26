import assert from 'node:assert/strict';
import test from 'node:test';

import {
  formatWorkbenchDiagnosticCode,
  formatWorkbenchSessionDiagnosticCode,
  shouldOfferUserDiagnosticCopy,
} from '../node_modules/.cache/workbench-diagnostics/workbenchDiagnostics.mjs';

test('formatWorkbenchDiagnosticCode builds compact single-line token and strips unsafe chars', () => {
  const token = formatWorkbenchDiagnosticCode({
    sessionId: 'wb_demo_01',
    turnId: 'wbt_123456abcdef',
    requestId: 'u-1700000000-abcd',
    runId: 'run_req_99',
    code: 'WORKBENCH_PLAN_UNRESOLVED',
    detailKey: 'workbenchPlan.invalid',
    outcome: 'incomplete',
  });
  assert.equal(
    token,
    'workpal-diag v1 | scope=workbench | session=wb_demo_01 | turn=wbt_123456abcdef | req=u-1700000000-abcd | run=run_req_99 | code=WORKBENCH_PLAN_UNRESOLVED | detail=workbenchPlan.invalid',
  );
  assert.ok(!token.includes('\n'));
});

test('formatWorkbenchDiagnosticCode returns empty string when all identifiers are missing', () => {
  assert.equal(
    formatWorkbenchDiagnosticCode({
      sessionId: null,
      turnId: '',
      requestId: undefined,
      code: 'WORKBENCH_EXECUTION_ERROR',
    }),
    '',
  );
});

test('formatWorkbenchDiagnosticCode works for early errors with only session and request IDs', () => {
  const token = formatWorkbenchDiagnosticCode({
    sessionId: 'wb_early_01',
    requestId: 'u-1700000000-xyz',
    code: 'WORKBENCH_STORAGE_UNAVAILABLE',
    outcome: 'failed',
  });
  assert.equal(
    token,
    'workpal-diag v1 | scope=workbench | session=wb_early_01 | req=u-1700000000-xyz | code=WORKBENCH_STORAGE_UNAVAILABLE',
  );
});

test('formatWorkbenchSessionDiagnosticCode handles valid and empty inputs', () => {
  assert.equal(
    formatWorkbenchSessionDiagnosticCode('wb_session_123'),
    'workpal-diag v1 | scope=workbench | session=wb_session_123',
  );
  assert.equal(formatWorkbenchSessionDiagnosticCode('   '), '');
  assert.equal(formatWorkbenchSessionDiagnosticCode(null), '');
});

test('shouldOfferUserDiagnosticCopy shows only on real failures or unexpected blocks', () => {
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorCode: 'WORKBENCH_PLAN_UNRESOLVED', errorDetailKey: 'workbenchPlan.invalid' },
      'blocked',
    ),
    true,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorCode: 'WORKBENCH_PLAN_UNRESOLVED', errorDetailKey: 'workbenchPlan.sourceNotFound' },
      'blocked',
    ),
    true,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorCode: 'WORKBENCH_PLAN_UNRESOLVED', errorDetailKey: 'workbenchPlan.invalid' },
      'incomplete',
    ),
    true,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorCode: 'WORKBENCH_EXECUTION_ERROR' }, 'failed'),
    true,
  );

  // Normal or guidance states must stay clutter-free for regular users
  assert.equal(shouldOfferUserDiagnosticCopy({}, 'completed'), false);
  assert.equal(shouldOfferUserDiagnosticCopy({}, 'observed'), false);
  assert.equal(shouldOfferUserDiagnosticCopy({}, 'reply'), false);
  assert.equal(shouldOfferUserDiagnosticCopy({ errorCode: 'TURN_CANCELLED' }, 'cancelled'), false);
  assert.equal(shouldOfferUserDiagnosticCopy({ errorCode: 'EMPTY_PROMPT' }, 'failed'), false);
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.clarify' }, 'blocked'),
    false,
  );
  // A clarify turn that followed an actual tool/stage error (e.g. failed menu click) MUST offer diagnostic copy.
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      {
        errorCode: 'WORKBENCH_PLAN_UNRESOLVED',
        errorDetailKey: 'workbenchPlan.clarify',
        timeline: [
          { id: 's1', kind: 'tool', label: '打开菜单', status: 'error', startedAt: 1 },
        ],
      },
      'blocked',
    ),
    true,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.navigationRequired' }, 'blocked'),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.chooseMenu' }, 'blocked'),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.confirmMenu' }, 'blocked'),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.ambiguousTab' }, 'blocked'),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy({ errorDetailKey: 'workbenchPlan.reviewDraft' }, 'incomplete'),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorDetailKey: 'workbenchPlan.review', taskPlan: { token: 't' } },
      'incomplete',
    ),
    false,
  );
  // Historical ended turn (backend P5.0 downgrades turnOutcome='incomplete' with historyExecution='ended')
  // must NOT show fault diagnostic copy for regular users, while genuinely disconnected history STILL shows it.
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { historyVerification: 'unknown', historyExecution: 'ended' },
      'incomplete',
    ),
    false,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { historyVerification: 'unknown', historyExecution: 'disconnected' },
      'incomplete',
    ),
    true,
  );
  // Policy/egress blocks and any concrete non-generic backend fault code MUST always offer diagnostic copy.
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorCode: 'FORCED_TARGET_UNAVAILABLE', errorDetailKey: 'workbenchPlan.policyBlocked' },
      'blocked',
    ),
    true,
  );
  assert.equal(
    shouldOfferUserDiagnosticCopy(
      { errorCode: 'DELEGATE_MODEL_EGRESS_FORBIDDEN', errorDetailKey: 'workbenchPlan.clarify' },
      'blocked',
    ),
    true,
  );
});
