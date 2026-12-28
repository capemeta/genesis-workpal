/**
 * Global default connector (MCP) memory & cross-session synchronization.
 *
 * Turning a connector ON or OFF in the chat extension picker or connector
 * detail page persists the choice as the global default (`state.json`
 * `is_default` via `session_equipment.defaults.get/set`) and mirrors it across
 * non-team/non-auto_harness sessions so other conversations and fresh
 * conversations inherit the latest toggle state automatically.
 */

import { useSyncExternalStore } from 'react';
import {
  getEquipmentDefaults,
  setEquipmentDefaults,
  type EquipmentDefaultsView,
} from '../../services/equipmentDefaultsApi';
import { useSessionStore } from '../../stores/sessionStore';

export const GLOBAL_MCP_DEFAULTS_STORAGE_KEY = 'workpal_global_default_mcps_v1';

export interface GlobalMcpDefaultsSnapshot {
  /** Authoritative server view when the defaults RPC succeeded; null before load or when unavailable. */
  view: EquipmentDefaultsView | null;
  /** Effective globally enabled connector names (includes optimistic pending toggles). */
  effectiveMcps: string[];
  /** Runtime flagged names (includes disconnected defaults + optimistic pending toggles). */
  runtimeMcps: string[];
  /** Flagged names that are currently disconnected on the backend. */
  unavailableMcps: string[];
  /** True once server defaults or a user toggle / fallback load has established state. */
  loaded: boolean;
  /** True when the server defaults RPC is unavailable (e.g. unsupported transport). */
  rpcUnavailable: boolean;
  /** True while a write is in flight. */
  busy: boolean;
}

export interface GlobalMcpDefaultsDeps {
  getDefaults: () => Promise<EquipmentDefaultsView>;
  setDefaults: (mcp: string[]) => Promise<EquipmentDefaultsView>;
}

const defaultDeps: GlobalMcpDefaultsDeps = {
  getDefaults: getEquipmentDefaults,
  setDefaults: setEquipmentDefaults,
};

let deps: GlobalMcpDefaultsDeps = defaultDeps;

let serverView: EquipmentDefaultsView | null = null;
let fallbackMcps: string[] | null = null;
let loaded = false;
let rpcUnavailable = false;
let busy = false;
const pendingDesired = new Map<string, boolean>();
let flushPromise: Promise<void> | null = null;
let flushDirty = false;
let inFlightSync: Promise<string[] | null> | null = null;

const listeners = new Set<() => void>();
let cachedSnapshot: GlobalMcpDefaultsSnapshot | null = null;

function normalizeNames(names: readonly unknown[] | undefined | null): string[] {
  if (!Array.isArray(names)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const item of names) {
    if (typeof item !== 'string') continue;
    const trimmed = item.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

function sameNameSet(left: readonly string[], right: readonly string[]): boolean {
  if (left.length !== right.length) return false;
  const set = new Set(left);
  return right.every((name) => set.has(name));
}

function readFallbackStorage(): string[] | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(GLOBAL_MCP_DEFAULTS_STORAGE_KEY);
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return null;
    return normalizeNames(parsed);
  } catch {
    return null;
  }
}

function writeFallbackStorage(names: readonly string[]): void {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(GLOBAL_MCP_DEFAULTS_STORAGE_KEY, JSON.stringify(normalizeNames(names)));
  } catch {
    // Ignore storage quota or private-mode restrictions.
  }
}

function applyPendingToList(base: readonly string[]): string[] {
  const next = new Set(base);
  for (const [name, enabled] of pendingDesired.entries()) {
    if (enabled) next.add(name);
    else next.delete(name);
  }
  return Array.from(next);
}

function computeEffectiveMcps(): string[] {
  const base = serverView ? normalizeNames(serverView.mcp) : normalizeNames(fallbackMcps);
  return applyPendingToList(base);
}

function computeRuntimeMcps(): string[] {
  const base = serverView ? normalizeNames(serverView.runtime) : normalizeNames(fallbackMcps);
  return applyPendingToList(base);
}

function computeUnavailableMcps(runtimeMcps: readonly string[]): string[] {
  if (!serverView) return [];
  const runtimeSet = new Set(runtimeMcps);
  return normalizeNames(serverView.unavailable).filter((name) => runtimeSet.has(name));
}

function buildSnapshot(): GlobalMcpDefaultsSnapshot {
  const effectiveMcps = computeEffectiveMcps();
  const runtimeMcps = computeRuntimeMcps();
  const unavailableMcps = computeUnavailableMcps(runtimeMcps);
  const view: EquipmentDefaultsView | null = serverView
    ? {
        mcp: effectiveMcps,
        runtime: runtimeMcps,
        unavailable: unavailableMcps,
      }
    : null;
  return {
    view,
    effectiveMcps,
    runtimeMcps,
    unavailableMcps,
    loaded,
    rpcUnavailable,
    busy,
  };
}

function emitChange(): void {
  cachedSnapshot = buildSnapshot();
  for (const listener of listeners) {
    listener();
  }
}

export function getGlobalMcpDefaultsSnapshot(): GlobalMcpDefaultsSnapshot {
  if (!cachedSnapshot) {
    cachedSnapshot = buildSnapshot();
  }
  return cachedSnapshot;
}

export function subscribeGlobalMcpDefaults(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useGlobalDefaultMcps(): GlobalMcpDefaultsSnapshot {
  return useSyncExternalStore(
    subscribeGlobalMcpDefaults,
    getGlobalMcpDefaultsSnapshot,
    getGlobalMcpDefaultsSnapshot,
  );
}

/**
 * Returns the globally remembered MCP list once loaded (or null before
 * initialization so isolated unit tests keep snapshot-only semantics).
 */
export function getGlobalDefaultMcps(): string[] | null {
  if (!loaded) return null;
  return computeEffectiveMcps();
}

function isEligibleSessionMode(mode: string | undefined): boolean {
  const normalized = (mode ?? '').trim().toLowerCase();
  if (!normalized) return true;
  return !normalized.startsWith('team') && normalized !== 'auto_harness';
}

function mergeWithSessionPresets(
  sessionId: string,
  defaults: readonly string[],
): string[] {
  const runtime = useSessionStore.getState().runtimes[sessionId];
  if (!runtime) return normalizeNames(defaults);
  const appliedPresets = new Set(runtime.appliedPresetMcps ?? []);
  const keptPresets = runtime.enabledMcps.filter((name) => appliedPresets.has(name));
  return normalizeNames([...defaults, ...keptPresets]);
}

/**
 * Sync one session runtime with the global default MCP set (preserving any
 * enterprise preset connector decisions already made on that session).
 */
export function syncSessionWithGlobalDefaultMcps(
  sessionId: string,
  options?: { force?: boolean },
): boolean {
  if (!sessionId || !loaded) return false;
  const sessionStore = useSessionStore.getState();
  const runtime = sessionStore.runtimes[sessionId];
  if (runtime && !isEligibleSessionMode(runtime.mode)) return false;
  if (!options?.force && runtime?.extensionsHydrated && pendingDesired.size === 0) {
    return false;
  }
  const defaults = computeEffectiveMcps();
  const merged = mergeWithSessionPresets(sessionId, defaults);
  sessionStore.setEnabledMcps(sessionId, merged, { hydrate: true });
  return true;
}

function broadcastDeltaToAllSessions(name: string, enabled: boolean): void {
  const sessionStore = useSessionStore.getState();
  for (const [sessionId, runtime] of Object.entries(sessionStore.runtimes)) {
    if (!runtime || !isEligibleSessionMode(runtime.mode)) continue;
    const next = enabled
      ? normalizeNames([...runtime.enabledMcps, name])
      : runtime.enabledMcps.filter((item) => item !== name);
    sessionStore.setEnabledMcps(sessionId, next, { hydrate: true });
  }
}

function broadcastDefaultsToAllSessions(defaults: readonly string[]): void {
  const sessionStore = useSessionStore.getState();
  for (const [sessionId, runtime] of Object.entries(sessionStore.runtimes)) {
    if (!runtime || !isEligibleSessionMode(runtime.mode)) continue;
    const merged = mergeWithSessionPresets(sessionId, defaults);
    sessionStore.setEnabledMcps(sessionId, merged, { hydrate: true });
  }
}

function isValidationFailure(err: unknown): boolean {
  if (err && typeof err === 'object') {
    const code = String((err as { code?: unknown }).code ?? '').toUpperCase();
    if (code === 'BAD_REQUEST' || code === 'MCP_NOT_FOUND') return true;
  }
  const msg = err instanceof Error ? err.message : String(err ?? '');
  return /must be connected first|not installed|mcp \(list of names\) is required/i.test(msg);
}

/**
 * Fetch authoritative global default MCPs from the backend (`state.json`
 * `is_default`) and sync eligible sessions. Falls back to `localStorage` if
 * the RPC is unavailable on the current transport.
 */
export async function syncGlobalDefaultMcps(options?: {
  applyToSessionId?: string;
}): Promise<string[] | null> {
  if (options?.applyToSessionId && loaded) {
    syncSessionWithGlobalDefaultMcps(options.applyToSessionId);
  }
  if (inFlightSync) {
    const result = await inFlightSync;
    if (options?.applyToSessionId) {
      syncSessionWithGlobalDefaultMcps(options.applyToSessionId);
    }
    return result;
  }

  const run = (async (): Promise<string[] | null> => {
    const wasLoaded = loaded;
    const prevEffective = wasLoaded ? computeEffectiveMcps() : null;
    try {
      const view = await deps.getDefaults();
      const normalizedView: EquipmentDefaultsView = {
        mcp: normalizeNames(view.mcp),
        runtime: normalizeNames(view.runtime),
        unavailable: normalizeNames(view.unavailable),
      };
      serverView = normalizedView;
      fallbackMcps = normalizedView.mcp;
      loaded = true;
      rpcUnavailable = false;
      const effective = computeEffectiveMcps();
      writeFallbackStorage(effective);
      emitChange();

      const changed = !wasLoaded || !prevEffective || !sameNameSet(prevEffective, effective);
      if (changed) {
        broadcastDefaultsToAllSessions(effective);
      } else if (options?.applyToSessionId) {
        syncSessionWithGlobalDefaultMcps(options.applyToSessionId);
      }
      return effective;
    } catch {
      rpcUnavailable = true;
      if (!loaded) {
        const stored = readFallbackStorage();
        if (stored !== null) {
          fallbackMcps = stored;
          loaded = true;
          const effective = computeEffectiveMcps();
          emitChange();
          broadcastDefaultsToAllSessions(effective);
          return effective;
        }
      }
      emitChange();
      return loaded ? computeEffectiveMcps() : null;
    } finally {
      inFlightSync = null;
    }
  })();

  inFlightSync = run;
  return run;
}

async function flushPendingWrites(throwOnError: boolean): Promise<void> {
  if (flushPromise) {
    flushDirty = true;
    await flushPromise;
    return;
  }

  let capturedError: unknown = null;
  busy = true;
  emitChange();

  const runner = (async () => {
    try {
      do {
        flushDirty = false;
        if (pendingDesired.size === 0) break;

        if (!serverView && !rpcUnavailable) {
          try {
            const baseline = await deps.getDefaults();
            serverView = {
              mcp: normalizeNames(baseline.mcp),
              runtime: normalizeNames(baseline.runtime),
              unavailable: normalizeNames(baseline.unavailable),
            };
          } catch {
            rpcUnavailable = true;
          }
        }

        const committed = new Map(pendingDesired);
        const baseRuntime = serverView ? normalizeNames(serverView.runtime) : normalizeNames(fallbackMcps);
        const nextRuntimeSet = new Set(baseRuntime);
        for (const [name, enabled] of committed.entries()) {
          if (enabled) nextRuntimeSet.add(name);
          else nextRuntimeSet.delete(name);
        }
        const nextRuntime = Array.from(nextRuntimeSet);

        if (rpcUnavailable) {
          fallbackMcps = nextRuntime;
          for (const [name, value] of committed.entries()) {
            if (pendingDesired.get(name) === value) pendingDesired.delete(name);
          }
          writeFallbackStorage(computeEffectiveMcps());
          emitChange();
          continue;
        }

        try {
          const resp = await deps.setDefaults(nextRuntime);
          serverView = {
            mcp: normalizeNames(resp.mcp),
            runtime: normalizeNames(resp.runtime),
            unavailable: normalizeNames(resp.unavailable),
          };
          fallbackMcps = serverView.mcp;
          rpcUnavailable = false;
          for (const [name, value] of committed.entries()) {
            if (pendingDesired.get(name) === value) pendingDesired.delete(name);
          }
          const effective = computeEffectiveMcps();
          writeFallbackStorage(effective);
          emitChange();
        } catch (err) {
          if (isValidationFailure(err)) {
            for (const [name, value] of committed.entries()) {
              if (pendingDesired.get(name) === value) pendingDesired.delete(name);
            }
            const effective = computeEffectiveMcps();
            writeFallbackStorage(effective);
            broadcastDefaultsToAllSessions(effective);
            emitChange();
            capturedError = err;
            break;
          }
          // Transport / unavailable RPC: degrade cleanly to localStorage memory.
          rpcUnavailable = true;
          fallbackMcps = nextRuntime;
          for (const [name, value] of committed.entries()) {
            if (pendingDesired.get(name) === value) pendingDesired.delete(name);
          }
          writeFallbackStorage(computeEffectiveMcps());
          emitChange();
          if (throwOnError) {
            capturedError = err;
          }
        }
      } while (flushDirty && pendingDesired.size > 0);
    } finally {
      busy = false;
      flushPromise = null;
      emitChange();
    }
  })();

  flushPromise = runner;
  await runner;
  if (throwOnError && capturedError) {
    throw capturedError;
  }
}

/**
 * Toggle a connector's global default state, immediately syncing all open
 * non-team sessions and persisting to `state.json` via serialized PUT writes.
 */
export async function toggleGlobalDefaultMcp(
  mcpName: string,
  enabled: boolean,
  options?: { throwOnError?: boolean },
): Promise<void> {
  const normalized = mcpName.trim();
  if (!normalized) return;

  if (!loaded) {
    const stored = readFallbackStorage();
    if (stored !== null) fallbackMcps = stored;
    else if (fallbackMcps === null) fallbackMcps = [];
    loaded = true;
  }

  pendingDesired.set(normalized, enabled);
  const optimisticEffective = computeEffectiveMcps();
  writeFallbackStorage(optimisticEffective);
  broadcastDeltaToAllSessions(normalized, enabled);
  emitChange();

  await flushPendingWrites(Boolean(options?.throwOnError));
}

/** Test-only hooks for dependency injection and clean state reset. */
export function __configureGlobalMcpDefaultsForTest(
  overrides: Partial<GlobalMcpDefaultsDeps>,
): void {
  deps = { ...defaultDeps, ...overrides };
}

export function __resetGlobalMcpDefaultsForTest(): void {
  deps = defaultDeps;
  serverView = null;
  fallbackMcps = null;
  loaded = false;
  rpcUnavailable = false;
  busy = false;
  pendingDesired.clear();
  flushPromise = null;
  flushDirty = false;
  inFlightSync = null;
  listeners.clear();
  cachedSnapshot = null;
}
