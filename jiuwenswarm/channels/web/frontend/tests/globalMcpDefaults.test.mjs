import assert from 'node:assert/strict';
import test, { beforeEach } from 'node:test';

import {
  GLOBAL_MCP_DEFAULTS_STORAGE_KEY,
  __configureGlobalMcpDefaultsForTest,
  __resetGlobalMcpDefaultsForTest,
  getGlobalDefaultMcps,
  getGlobalMcpDefaultsSnapshot,
  syncGlobalDefaultMcps,
  syncSessionWithGlobalDefaultMcps,
  toggleGlobalDefaultMcp,
} from '../node_modules/.cache/global-mcp-defaults/genesis/connectors/globalMcpDefaults.mjs';
import {
  buildExtensionSendPayload,
  restoreSessionEquipment,
} from '../node_modules/.cache/global-mcp-defaults/utils/enabledExtensions.mjs';
import { useSessionStore } from '../node_modules/.cache/global-mcp-defaults/stores/sessionStore.mjs';

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: (key) => map.delete(key),
    _map: map,
  };
}

let storage;

beforeEach(() => {
  __resetGlobalMcpDefaultsForTest();
  storage = createMemoryStorage();
  globalThis.localStorage = storage;
  useSessionStore.setState({ runtimes: {} });
});

test('toggling a connector ON persists globally and enables it across other eligible sessions', async () => {
  let serverRuntime = [];
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({ mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] }),
    setDefaults: async (next) => {
      serverRuntime = [...next];
      return { mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] };
    },
  });

  useSessionStore.getState().ensureRuntime('session-a');
  useSessionStore.getState().ensureRuntime('session-b');
  useSessionStore.getState().ensureRuntime('session-team');
  useSessionStore.getState().setMode('session-team', 'team');

  await syncGlobalDefaultMcps();
  await toggleGlobalDefaultMcp('github', true);

  assert.deepEqual(serverRuntime, ['github']);
  assert.deepEqual(getGlobalDefaultMcps(), ['github']);
  assert.deepEqual(useSessionStore.getState().runtimes['session-a'].enabledMcps, ['github']);
  assert.deepEqual(useSessionStore.getState().runtimes['session-b'].enabledMcps, ['github']);
  // Team sessions must not be modified by global connector defaults.
  assert.deepEqual(useSessionStore.getState().runtimes['session-team'].enabledMcps, []);
  assert.deepEqual(JSON.parse(storage.getItem(GLOBAL_MCP_DEFAULTS_STORAGE_KEY)), ['github']);
});

test('toggling a connector OFF removes it globally and disables it across other sessions', async () => {
  let serverRuntime = ['github', 'qichacha'];
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({ mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] }),
    setDefaults: async (next) => {
      serverRuntime = [...next];
      return { mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] };
    },
  });

  useSessionStore.getState().ensureRuntime('session-a');
  useSessionStore.getState().ensureRuntime('session-b');
  await syncGlobalDefaultMcps();

  assert.deepEqual(useSessionStore.getState().runtimes['session-a'].enabledMcps, ['github', 'qichacha']);
  assert.deepEqual(useSessionStore.getState().runtimes['session-b'].enabledMcps, ['github', 'qichacha']);

  await toggleGlobalDefaultMcp('github', false);

  assert.deepEqual(serverRuntime, ['qichacha']);
  assert.deepEqual(useSessionStore.getState().runtimes['session-a'].enabledMcps, ['qichacha']);
  assert.deepEqual(useSessionStore.getState().runtimes['session-b'].enabledMcps, ['qichacha']);
});

test('fresh sessions and restored historical sessions inherit the latest global default state', async () => {
  let serverRuntime = ['qichacha'];
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({ mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] }),
    setDefaults: async (next) => {
      serverRuntime = [...next];
      return { mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] };
    },
  });

  await syncGlobalDefaultMcps();

  // Brand-new conversation inherits global defaults immediately.
  useSessionStore.getState().ensureRuntime('new');
  syncSessionWithGlobalDefaultMcps('new');
  assert.deepEqual(buildExtensionSendPayload('new').mcp, ['qichacha']);

  // Historical session with stale empty snapshot still gets global default ON.
  restoreSessionEquipment('hist-1', { plugin_names: [], mcp: [] });
  assert.deepEqual(buildExtensionSendPayload('hist-1').mcp, ['qichacha']);

  // Turning qichacha OFF makes another historical session with stale ON snapshot default OFF.
  await toggleGlobalDefaultMcp('qichacha', false);
  restoreSessionEquipment('hist-2', { plugin_names: [], mcp: ['qichacha'] });
  assert.deepEqual(buildExtensionSendPayload('hist-2').mcp, []);
});

test('preserves disconnected default entries in runtime when toggling another connector', async () => {
  const written = [];
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({
      mcp: ['github'],
      runtime: ['github', 'offline-mcp'],
      unavailable: ['offline-mcp'],
    }),
    setDefaults: async (next) => {
      written.push([...next]);
      const live = next.filter((n) => n !== 'offline-mcp');
      const unavail = next.filter((n) => n === 'offline-mcp');
      return { mcp: live, runtime: [...next], unavailable: unavail };
    },
  });

  await syncGlobalDefaultMcps();
  await toggleGlobalDefaultMcp('qichacha', true);

  assert.equal(written.length, 1);
  assert.deepEqual(written[0].sort(), ['github', 'offline-mcp', 'qichacha']);
  assert.deepEqual(getGlobalMcpDefaultsSnapshot().unavailableMcps, ['offline-mcp']);
});

test('rapid consecutive toggles are serialized without losing earlier changes', async () => {
  let serverRuntime = [];
  let releaseFirst;
  const firstWriteGate = new Promise((resolve) => {
    releaseFirst = resolve;
  });
  let writeCount = 0;

  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({ mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] }),
    setDefaults: async (next) => {
      writeCount += 1;
      if (writeCount === 1) await firstWriteGate;
      serverRuntime = [...next];
      return { mcp: [...serverRuntime], runtime: [...serverRuntime], unavailable: [] };
    },
  });

  useSessionStore.getState().ensureRuntime('s1');
  await syncGlobalDefaultMcps();

  const p1 = toggleGlobalDefaultMcp('github', true);
  const p2 = toggleGlobalDefaultMcp('qichacha', true);
  const p3 = toggleGlobalDefaultMcp('kaipuyun', true);

  // Optimistic state already reflects all three toggles before server finishes.
  assert.deepEqual(
    useSessionStore.getState().runtimes['s1'].enabledMcps.slice().sort(),
    ['github', 'kaipuyun', 'qichacha'],
  );

  releaseFirst();
  await Promise.all([p1, p2, p3]);

  assert.deepEqual(serverRuntime.slice().sort(), ['github', 'kaipuyun', 'qichacha']);
  assert.deepEqual(
    useSessionStore.getState().runtimes['s1'].enabledMcps.slice().sort(),
    ['github', 'kaipuyun', 'qichacha'],
  );
});

test('falls back to localStorage memory when defaults RPC is unavailable', async () => {
  storage.setItem(GLOBAL_MCP_DEFAULTS_STORAGE_KEY, JSON.stringify(['github']));
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => {
      throw new Error('METHOD_NOT_FOUND');
    },
    setDefaults: async () => {
      throw new Error('METHOD_NOT_FOUND');
    },
  });

  useSessionStore.getState().ensureRuntime('s1');
  useSessionStore.getState().ensureRuntime('s2');

  await syncGlobalDefaultMcps();
  assert.equal(getGlobalMcpDefaultsSnapshot().rpcUnavailable, true);
  assert.deepEqual(useSessionStore.getState().runtimes['s1'].enabledMcps, ['github']);
  assert.deepEqual(useSessionStore.getState().runtimes['s2'].enabledMcps, ['github']);

  await toggleGlobalDefaultMcp('qichacha', true);
  assert.deepEqual(useSessionStore.getState().runtimes['s2'].enabledMcps, ['github', 'qichacha']);
  assert.deepEqual(JSON.parse(storage.getItem(GLOBAL_MCP_DEFAULTS_STORAGE_KEY)), ['github', 'qichacha']);
});

test('validation error from backend rolls back optimistic toggle and surfaces error when requested', async () => {
  __configureGlobalMcpDefaultsForTest({
    getDefaults: async () => ({ mcp: [], runtime: [], unavailable: [] }),
    setDefaults: async () => {
      const err = new Error('default mcps must be connected first: broken-mcp (state=disconnected)');
      err.code = 'BAD_REQUEST';
      throw err;
    },
  });

  useSessionStore.getState().ensureRuntime('s1');
  await syncGlobalDefaultMcps();

  await assert.rejects(
    () => toggleGlobalDefaultMcp('broken-mcp', true, { throwOnError: true }),
    /must be connected first/,
  );

  assert.deepEqual(useSessionStore.getState().runtimes['s1'].enabledMcps, []);
  assert.deepEqual(getGlobalDefaultMcps(), []);
});
