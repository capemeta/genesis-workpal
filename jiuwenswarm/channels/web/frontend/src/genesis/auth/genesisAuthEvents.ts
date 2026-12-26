/**
 * Shared auth lifecycle events so any Genesis API module can report a stale
 * session without duplicating event names, and sibling windows can stay in sync.
 */

export const GENESIS_AUTH_STALE_EVENT = 'genesis-auth-status-stale';
export const GENESIS_AUTH_SYNC_CHANNEL = 'genesis-auth-sync';
export const GENESIS_AUTH_SYNC_STORAGE_KEY = 'genesis_workpal_auth_sync';

export interface GenesisAuthSyncMessage {
  type: 'genesis-auth-changed';
  reason: 'login' | 'logout' | 'expired';
  at: number;
}

let syncChannel: BroadcastChannel | null = null;

function getSyncChannel(): BroadcastChannel | null {
  if (typeof window === 'undefined') return null;
  const BroadcastChannelCtor = (window as unknown as { BroadcastChannel?: typeof BroadcastChannel })
    .BroadcastChannel;
  if (typeof BroadcastChannelCtor !== 'function') return null;
  if (!syncChannel) {
    try {
      syncChannel = new BroadcastChannelCtor(GENESIS_AUTH_SYNC_CHANNEL);
    } catch {
      syncChannel = null;
    }
  }
  return syncChannel;
}

/** Ask the auth store to reconcile its cached session state with the local backend. */
export function notifyGenesisAuthStale(): void {
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
  try {
    window.dispatchEvent(new CustomEvent(GENESIS_AUTH_STALE_EVENT));
  } catch {
    // Ignore environments without CustomEvent support.
  }
}

/** Notify sibling tabs/windows that the local auth state changed. */
export function broadcastGenesisAuthChange(reason: GenesisAuthSyncMessage['reason']): void {
  if (typeof window === 'undefined') return;
  const message: GenesisAuthSyncMessage = { type: 'genesis-auth-changed', reason, at: Date.now() };
  try {
    getSyncChannel()?.postMessage(message);
  } catch {
    // BroadcastChannel is best-effort.
  }
  try {
    window.localStorage?.setItem(GENESIS_AUTH_SYNC_STORAGE_KEY, JSON.stringify(message));
  } catch {
    // Ignore localStorage unavailability.
  }
}

export function subscribeGenesisAuthSync(onChange: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
    return () => undefined;
  }
  const handleStorage = (event: StorageEvent) => {
    if (event.key === GENESIS_AUTH_SYNC_STORAGE_KEY) onChange();
  };
  const channel = getSyncChannel();
  const handleMessage = (event: MessageEvent) => {
    const data = event.data as Partial<GenesisAuthSyncMessage> | null;
    if (data && data.type === 'genesis-auth-changed') onChange();
  };
  window.addEventListener('storage', handleStorage);
  channel?.addEventListener('message', handleMessage);
  return () => {
    window.removeEventListener('storage', handleStorage);
    channel?.removeEventListener('message', handleMessage);
  };
}
