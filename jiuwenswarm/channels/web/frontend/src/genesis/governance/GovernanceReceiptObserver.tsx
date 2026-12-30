import { memo, useEffect, useRef } from 'react';
import {
  confirmGovernanceReceiptOnVisibleMount,
  getPendingGovernanceReceipt,
} from './receiptTracker';

interface GovernanceReceiptObserverProps {
  surface: 'main_chat' | 'workbench';
  messageId: string;
  scopeId: string;
  eligible: boolean;
  verifyExtra?: () => boolean;
}

/**
 * Mount-verified governance UI receipt observer.
 *
 * Renders nothing for ordinary builds and historical/settled messages. When a
 * live governed message has a pending receipt handle, confirms `rendered` only
 * after actual DOM mount, visibility check, and paint frame.
 */
export const GovernanceReceiptObserver = memo(function GovernanceReceiptObserver({
  surface,
  messageId,
  scopeId,
  eligible,
  verifyExtra,
}: GovernanceReceiptObserverProps) {
  const anchorRef = useRef<HTMLSpanElement | null>(null);
  const hasPending = Boolean(eligible && messageId && getPendingGovernanceReceipt(surface, messageId));

  useEffect(() => {
    if (!hasPending) return;
    return confirmGovernanceReceiptOnVisibleMount(surface, messageId, () => {
      const el = anchorRef.current;
      if (!el || !el.isConnected) return false;
      const parent = el.parentElement;
      if (parent && typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
        const style = window.getComputedStyle(parent);
        if (style.display === 'none' || style.visibility === 'hidden') return false;
      }
      if (verifyExtra && !verifyExtra()) return false;
      const pending = getPendingGovernanceReceipt(surface, messageId);
      if (!pending || pending.scopeId !== scopeId) return false;
      return true;
    });
  }, [hasPending, messageId, scopeId, surface, verifyExtra]);

  if (!hasPending) return null;
  return (
    <span
      ref={anchorRef}
      aria-hidden="true"
      data-governance-receipt-anchor={messageId}
      style={{ position: 'absolute', width: 0, height: 0, overflow: 'hidden', pointerEvents: 'none' }}
    />
  );
});
