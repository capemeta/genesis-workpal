/**
 * Transient in-memory UI receipt tracker for governed messages.
 *
 * Receipt handles live strictly in memory (never written to history, logs,
 * URLs, or model input). Reporting happens ONLY after the final bubble
 * component is actually mounted, visible, and confirmed on screen.
 */

import { reportGovernanceReceipt } from '../workbench/workbenchApi';

export interface PendingGovernanceReceipt {
  handle: string;
  surface: 'main_chat' | 'workbench';
  scopeId: string;
  registeredAt: number;
  selectionGen?: number;
  sent?: boolean;
}

const MAX_PENDING_RECEIPTS = 128;
const pendingReceipts = new Map<string, PendingGovernanceReceipt>();

function makeKey(surface: 'main_chat' | 'workbench', messageId: string): string {
  return `${surface}:${messageId}`;
}

export function registerPendingGovernanceReceipt(
  surface: 'main_chat' | 'workbench',
  messageId: string,
  handle: string,
  meta: { scopeId: string; selectionGen?: number },
): void {
  if (!messageId || !handle) return;
  if (pendingReceipts.size >= MAX_PENDING_RECEIPTS) {
    const oldest = pendingReceipts.keys().next().value;
    if (oldest) pendingReceipts.delete(oldest);
  }
  pendingReceipts.set(makeKey(surface, messageId), {
    handle,
    surface,
    scopeId: meta.scopeId,
    selectionGen: meta.selectionGen,
    registeredAt: Date.now(),
    sent: false,
  });
}

export function getPendingGovernanceReceipt(
  surface: 'main_chat' | 'workbench',
  messageId: string,
): PendingGovernanceReceipt | undefined {
  return pendingReceipts.get(makeKey(surface, messageId));
}

export function clearPendingGovernanceReceipt(
  surface: 'main_chat' | 'workbench',
  messageId: string,
): void {
  pendingReceipts.delete(makeKey(surface, messageId));
}

export function clearPendingGovernanceReceiptsForScope(
  surface: 'main_chat' | 'workbench',
  scopeId: string,
): void {
  for (const [key, entry] of pendingReceipts.entries()) {
    if (entry.surface === surface && entry.scopeId === scopeId) {
      pendingReceipts.delete(key);
    }
  }
}

export function confirmGovernanceReceiptOnVisibleMount(
  surface: 'main_chat' | 'workbench',
  messageId: string,
  verifyVisible: () => boolean,
  reporter: typeof reportGovernanceReceipt = reportGovernanceReceipt,
): () => void {
  const key = makeKey(surface, messageId);
  const entry = pendingReceipts.get(key);
  if (!entry || entry.sent) {
    return () => {};
  }

  const controller = new AbortController();
  let cancelled = false;
  let rafId: number | null = null;
  let timerId: ReturnType<typeof setTimeout> | null = null;
  let listeningVisibility = false;

  const isDocumentVisible = (): boolean =>
    typeof document === 'undefined' || document.visibilityState === 'visible';

  const cleanupVisibilityListener = (): void => {
    if (listeningVisibility && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', scheduleCheck);
      listeningVisibility = false;
    }
  };

  const attemptConfirm = (): void => {
    if (cancelled || controller.signal.aborted) return;
    const current = pendingReceipts.get(key);
    if (!current || current.sent) {
      cleanupVisibilityListener();
      return;
    }
    if (!isDocumentVisible() || !verifyVisible()) {
      return;
    }
    cleanupVisibilityListener();
    current.sent = true;
    void reporter(current.handle, 'rendered', { signal: controller.signal }).then((confirmed) => {
      if (confirmed) {
        pendingReceipts.delete(key);
      } else if (!cancelled && !controller.signal.aborted) {
        // Leave unknown on failure; never fabricate a failed receipt for a shown message.
        pendingReceipts.delete(key);
      }
    });
  };

  const scheduleCheck = (): void => {
    if (cancelled || controller.signal.aborted) return;
    if (!isDocumentVisible() || !verifyVisible()) return;
    if (rafId !== null || timerId !== null) return;
    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        attemptConfirm();
      });
    } else {
      timerId = setTimeout(() => {
        timerId = null;
        attemptConfirm();
      }, 0);
    }
  };

  // Verify immediately AND again after browser paint frame so detached/virtualized nodes never report.
  if (isDocumentVisible() && verifyVisible()) {
    scheduleCheck();
  } else if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    listeningVisibility = true;
    document.addEventListener('visibilitychange', scheduleCheck);
  }

  return () => {
    cancelled = true;
    controller.abort();
    cleanupVisibilityListener();
    if (rafId !== null && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
      window.cancelAnimationFrame(rafId);
    }
    if (timerId !== null) {
      clearTimeout(timerId);
    }
  };
}

export function resetPendingGovernanceReceiptsForTest(): void {
  pendingReceipts.clear();
}
