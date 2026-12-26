import type { WorkbenchAssistantMessage, WorkbenchTurnOutcome } from './types';

const SAFE_DIAG_VALUE_RE = /[^A-Za-z0-9_.:-]+/g;

const GUIDANCE_DETAIL_KEYS = new Set([
  'workbenchPlan.clarify',
  'workbenchPlan.navigationRequired',
  'workbenchPlan.chooseMenu',
  'workbenchPlan.confirmMenu',
  'workbenchPlan.ambiguousTab',
  'workbenchPlan.review',
  'workbenchPlan.reviewSnapshot',
  'workbenchPlan.reviewDraft',
  'workbenchPlan.pending',
  'workbenchPlan.blocked',
]);

const NON_FAULT_ERROR_CODES = new Set(['EMPTY_PROMPT', 'TURN_CANCELLED']);

function cleanDiagValue(raw: string | null | undefined, maxLen = 80): string {
  if (!raw) return '';
  return String(raw).trim().replace(SAFE_DIAG_VALUE_RE, '').slice(0, maxLen);
}

export interface WorkbenchDiagnosticInput {
  sessionId?: string | null;
  turnId?: string | null;
  requestId?: string | null;
  runId?: string | null;
  code?: string | null;
  detailKey?: string | null;
  outcome?: WorkbenchTurnOutcome | null;
}

/**
 * Format a single-line, credential-free diagnostic token for workbench turns.
 * Never includes user prompts, business payloads, URLs, or local file paths.
 */
export function formatWorkbenchDiagnosticCode(input: WorkbenchDiagnosticInput): string {
  const session = cleanDiagValue(input.sessionId);
  const turn = cleanDiagValue(input.turnId);
  const req = cleanDiagValue(input.requestId);
  const run = cleanDiagValue(input.runId);
  if (!session && !turn && !req && !run) return '';

  const parts = ['workpal-diag v1', 'scope=workbench'];
  if (session) parts.push(`session=${session}`);
  if (turn) parts.push(`turn=${turn}`);
  if (req) parts.push(`req=${req}`);
  if (run) parts.push(`run=${run}`);
  const code = cleanDiagValue(input.code || input.outcome);
  if (code) parts.push(`code=${code}`);
  const detail = cleanDiagValue(input.detailKey, 96);
  if (detail) parts.push(`detail=${detail}`);
  return parts.join(' | ');
}

export function formatWorkbenchSessionDiagnosticCode(sessionId: string | null | undefined): string {
  const session = cleanDiagValue(sessionId);
  if (!session) return '';
  return `workpal-diag v1 | scope=workbench | session=${session}`;
}

/**
 * Decide whether regular (non-developer) users should see a subtle "Copy diagnostic code"
 * affordance on an assistant message. Only true failures or unexpected blocks qualify;
 * normal replies, user cancellations, and interactive guidance prompts stay clutter-free.
 */
export function shouldOfferUserDiagnosticCopy(
  message: Pick<
    WorkbenchAssistantMessage,
    'errorCode' | 'errorDetailKey' | 'taskPlan' | 'historyVerification' | 'historyExecution' | 'timeline'
  >,
  turnOutcome: WorkbenchTurnOutcome,
): boolean {
  if (turnOutcome !== 'failed' && turnOutcome !== 'incomplete' && turnOutcome !== 'blocked') return false;
  if (message.historyVerification === 'unknown' && message.historyExecution === 'ended') return false;
  if (message.errorCode && NON_FAULT_ERROR_CODES.has(message.errorCode)) return false;
  if (message.taskPlan) return false;
  // Any concrete non-generic backend fault code (e.g. policy/egress/form errors) MUST
  // always expose the diagnostic code copy button even if paired with a guidance detail key.
  if (message.errorCode && message.errorCode !== 'WORKBENCH_PLAN_UNRESOLVED') {
    return true;
  }
  if (message.errorDetailKey && GUIDANCE_DETAIL_KEYS.has(message.errorDetailKey)) {
    // Clarify/guidance turns stay clutter-free unless an earlier tool or stage errored.
    return Array.isArray(message.timeline) && message.timeline.some((span) => span?.status === 'error');
  }
  return true;
}
