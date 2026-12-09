import { useSyncExternalStore } from 'react';

/**
 * Heartbeat task entry visibility preference (Genesis downstream isolated layer).
 *
 * - Default is OFF (`false`) to keep the chat header clean for regular users.
 * - Stored locally in `localStorage` so it takes effect immediately without backend mutations.
 * - Syncs across browser tabs via the `storage` event.
 */
export const HEARTBEAT_PANEL_STORAGE_KEY = 'genesis.heartbeatPanelEnabled.v1';

export interface HeartbeatSettingStorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem?(key: string): void;
}

function browserLocalStorage(): HeartbeatSettingStorageLike | null {
  try {
    return typeof window === 'undefined' || !window.localStorage ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** Read heartbeat panel flag from storage; defaults to `false` when absent or invalid. */
export function readHeartbeatPanelEnabled(storage: HeartbeatSettingStorageLike | null): boolean {
  if (!storage) return false;
  try {
    const raw = storage.getItem(HEARTBEAT_PANEL_STORAGE_KEY);
    if (!raw) return false;
    const normalized = raw.trim().toLowerCase();
    return normalized === 'true' || normalized === '1';
  } catch {
    return false;
  }
}

/** Persist heartbeat panel flag to storage; degrades silently if storage is unavailable. */
export function writeHeartbeatPanelEnabled(storage: HeartbeatSettingStorageLike | null, enabled: boolean): void {
  if (!storage) return;
  try {
    storage.setItem(HEARTBEAT_PANEL_STORAGE_KEY, enabled ? 'true' : 'false');
  } catch {
    // Storage unavailable: preference stays active for the current session only.
  }
}

let initialized = false;
let storageListenerBound = false;
let heartbeatPanelEnabled = false;
const listeners = new Set<() => void>();

function notifyListeners(): void {
  listeners.forEach((listener) => listener());
}

function ensureInitialized(): void {
  if (!initialized) {
    heartbeatPanelEnabled = readHeartbeatPanelEnabled(browserLocalStorage());
    initialized = true;
  }
  if (!storageListenerBound && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    storageListenerBound = true;
    window.addEventListener('storage', (event: StorageEvent) => {
      if (event.key !== null && event.key !== HEARTBEAT_PANEL_STORAGE_KEY) return;
      const next = readHeartbeatPanelEnabled(browserLocalStorage());
      if (next !== heartbeatPanelEnabled) {
        heartbeatPanelEnabled = next;
        notifyListeners();
      }
    });
  }
}

export function isHeartbeatPanelEnabled(): boolean {
  ensureInitialized();
  return heartbeatPanelEnabled;
}

export function setHeartbeatPanelEnabled(enabled: boolean): void {
  const next = Boolean(enabled);
  ensureInitialized();
  writeHeartbeatPanelEnabled(browserLocalStorage(), next);
  if (heartbeatPanelEnabled === next) return;
  heartbeatPanelEnabled = next;
  notifyListeners();
}

export function syncHeartbeatPanelEnabledFromStorage(
  storage: HeartbeatSettingStorageLike | null = browserLocalStorage(),
): boolean {
  const next = readHeartbeatPanelEnabled(storage);
  initialized = true;
  if (heartbeatPanelEnabled !== next) {
    heartbeatPanelEnabled = next;
    notifyListeners();
  }
  return heartbeatPanelEnabled;
}

export function subscribeHeartbeatPanelEnabled(listener: () => void): () => void {
  ensureInitialized();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useHeartbeatPanelEnabled(): boolean {
  return useSyncExternalStore(subscribeHeartbeatPanelEnabled, isHeartbeatPanelEnabled, () => false);
}
