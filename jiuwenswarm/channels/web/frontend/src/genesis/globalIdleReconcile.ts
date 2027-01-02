/**
 * Global-idle safeguard helpers for multi-session WS stream recovery.
 *
 * Backend ``task.global_running`` counts active non-team chat streams across all
 * sessions. When it transitions to ``{ running: false, count: 0 }``, any non-team
 * main session that still thinks ``foregroundIsProcessing === true`` after a short
 * debounce may have missed its terminal ``chat.final`` / ``chat.processing_status``
 * frames and should be independently reconciled via ``session.get_metadata``.
 */

export const GLOBAL_IDLE_RECONCILE_DELAY_MS = 1500;

const TEAM_CONVERSATION_KEY_SEPARATOR = '::';

export interface ReconcileRuntimeCandidate {
  foregroundIsProcessing?: boolean;
}

export function isGlobalTaskIdleSignal(
  payload: Record<string, unknown> | null | undefined,
): boolean {
  if (!payload || typeof payload !== 'object') return false;
  return payload.running === false && payload.count === 0;
}

export function collectGlobalIdleReconcileSessionIds(
  runtimes: Record<string, ReconcileRuntimeCandidate | undefined>,
  isTeamSession: (sessionId: string) => boolean = () => false,
): string[] {
  const sessionIds = new Set<string>();
  for (const [key, runtime] of Object.entries(runtimes)) {
    if (!key || key === 'new' || key.includes(TEAM_CONVERSATION_KEY_SEPARATOR)) {
      continue;
    }
    if (!runtime?.foregroundIsProcessing) {
      continue;
    }
    if (isTeamSession(key)) {
      continue;
    }
    sessionIds.add(key);
  }
  return Array.from(sessionIds);
}
