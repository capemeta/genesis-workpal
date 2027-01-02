import { useSyncExternalStore } from 'react';

export type GovernanceReleaseMode = 'unknown' | 'ordinary' | 'managed';

export interface GovernanceStatusSnapshot {
  managed: boolean;
  mode: GovernanceReleaseMode;
  state: string;
  actionRequired: string;
  allowPersonalPool: boolean | null;
  localCustomModelsBlocked: boolean;
  hasManagedNotice: boolean;
}

const DEFAULT_SNAPSHOT: GovernanceStatusSnapshot = {
  managed: false,
  mode: 'unknown',
  state: '',
  actionRequired: '',
  allowPersonalPool: null,
  localCustomModelsBlocked: false,
  hasManagedNotice: false,
};

let releaseMode: GovernanceReleaseMode = 'unknown';
let statusSnapshot: GovernanceStatusSnapshot = DEFAULT_SNAPSHOT;
const refreshListeners = new Set<() => void>();
const statusListeners = new Set<() => void>();
const infoModalListeners = new Set<() => void>();

function emitStatusChange(): void {
  for (const listener of statusListeners) {
    try {
      listener();
    } catch {
      // Ignore individual subscriber errors.
    }
  }
}

function sameSnapshot(a: GovernanceStatusSnapshot, b: GovernanceStatusSnapshot): boolean {
  return (
    a.managed === b.managed &&
    a.mode === b.mode &&
    a.state === b.state &&
    a.actionRequired === b.actionRequired &&
    a.allowPersonalPool === b.allowPersonalPool &&
    a.localCustomModelsBlocked === b.localCustomModelsBlocked &&
    a.hasManagedNotice === b.hasManagedNotice
  );
}

export function getGovernanceMode(): GovernanceReleaseMode {
  return releaseMode;
}

export function setGovernanceMode(mode: GovernanceReleaseMode): void {
  releaseMode = mode;
  const next: GovernanceStatusSnapshot =
    mode === 'managed'
      ? { ...statusSnapshot, managed: true, mode: 'managed' }
      : {
          managed: false,
          mode,
          state: mode === 'ordinary' ? 'ordinary' : '',
          actionRequired: '',
          allowPersonalPool: null,
          localCustomModelsBlocked: false,
          hasManagedNotice: false,
        };
  if (!sameSnapshot(statusSnapshot, next)) {
    statusSnapshot = next;
    emitStatusChange();
  }
}

export function setGovernanceManaged(value: boolean): void {
  setGovernanceMode(value ? 'managed' : 'ordinary');
}

export function setGovernanceStatusSnapshot(raw: {
  managed?: boolean;
  state?: string;
  action_required?: string;
  allow_personal_pool?: boolean;
  local_custom_models_blocked?: boolean;
  managed_notice?: Record<string, unknown> | null;
} | null | undefined): void {
  const managed = Boolean(raw?.managed);
  const mode: GovernanceReleaseMode = managed ? 'managed' : 'ordinary';
  const state = typeof raw?.state === 'string' ? raw.state : managed ? '' : 'ordinary';
  const actionRequired = managed && typeof raw?.action_required === 'string' ? raw.action_required : '';
  const allowPersonalPool =
    managed && typeof raw?.allow_personal_pool === 'boolean' ? raw.allow_personal_pool : null;
  const localCustomModelsBlocked =
    managed &&
    (typeof raw?.local_custom_models_blocked === 'boolean'
      ? raw.local_custom_models_blocked
      : state === 'ready'
        ? allowPersonalPool === false
        : state !== '' && state !== 'ordinary' && state !== 'unauthenticated' && state !== 'verifying' && state !== 'observe_only');
  const hasManagedNotice = managed && Boolean(raw?.managed_notice && typeof raw.managed_notice === 'object');
  releaseMode = mode;
  const next: GovernanceStatusSnapshot = {
    managed,
    mode,
    state,
    actionRequired,
    allowPersonalPool,
    localCustomModelsBlocked,
    hasManagedNotice,
  };
  if (!sameSnapshot(statusSnapshot, next)) {
    statusSnapshot = next;
    emitStatusChange();
  }
}

export function getGovernanceStatusSnapshot(): GovernanceStatusSnapshot {
  return statusSnapshot;
}

export function shouldHideLocalCustomModels(snapshot: GovernanceStatusSnapshot = statusSnapshot): boolean {
  return snapshot.managed && snapshot.localCustomModelsBlocked;
}

export function subscribeGovernanceStatus(listener: () => void): () => void {
  statusListeners.add(listener);
  return () => {
    statusListeners.delete(listener);
  };
}

export function useGovernanceStatus(): GovernanceStatusSnapshot {
  return useSyncExternalStore(
    subscribeGovernanceStatus,
    getGovernanceStatusSnapshot,
    getGovernanceStatusSnapshot,
  );
}

export function isGovernanceManaged(): boolean {
  return releaseMode === 'managed';
}

export function isGovernanceModeKnown(): boolean {
  return releaseMode !== 'unknown';
}

export function resetGovernanceModeForTest(): void {
  releaseMode = 'unknown';
  statusSnapshot = DEFAULT_SNAPSHOT;
  emitStatusChange();
}

export function subscribeGovernanceRefresh(listener: () => void): () => void {
  refreshListeners.add(listener);
  return () => {
    refreshListeners.delete(listener);
  };
}

export function notifyGovernanceRefreshNeeded(): void {
  for (const listener of refreshListeners) {
    try {
      listener();
    } catch {
      // Ignore individual subscriber errors.
    }
  }
}

export function subscribeGovernanceInfoModal(listener: () => void): () => void {
  infoModalListeners.add(listener);
  return () => {
    infoModalListeners.delete(listener);
  };
}

export function openGovernanceInfoModal(): void {
  for (const listener of infoModalListeners) {
    try {
      listener();
    } catch {
      // Ignore individual subscriber errors.
    }
  }
}
