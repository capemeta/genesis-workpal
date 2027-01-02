import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
});

const {
  GLOBAL_IDLE_RECONCILE_DELAY_MS,
  collectGlobalIdleReconcileSessionIds,
  isGlobalTaskIdleSignal,
} = await import('../node_modules/.cache/global-idle-reconcile/genesis/globalIdleReconcile.mjs');
const { webClient } = await import('../node_modules/.cache/global-idle-reconcile/services/webClient.mjs');
const { useChatStore } = await import('../node_modules/.cache/global-idle-reconcile/stores/chatStore.mjs');

test('isGlobalTaskIdleSignal only accepts explicit running=false and count=0', () => {
  assert.equal(isGlobalTaskIdleSignal({ running: false, count: 0 }), true);
  assert.equal(isGlobalTaskIdleSignal({ running: true, count: 1 }), false);
  assert.equal(isGlobalTaskIdleSignal({ running: true, count: 0 }), false);
  assert.equal(isGlobalTaskIdleSignal({ running: false, count: 1 }), false);
  assert.equal(isGlobalTaskIdleSignal({ running: false }), false);
  assert.equal(isGlobalTaskIdleSignal({ count: 0 }), false);
  assert.equal(isGlobalTaskIdleSignal(null), false);
  assert.equal(isGlobalTaskIdleSignal(undefined), false);
});

test('collectGlobalIdleReconcileSessionIds selects all stuck non-team main sessions only', () => {
  const runtimes = {
    'web_session_a': { foregroundIsProcessing: true },
    'web_session_b': { foregroundIsProcessing: true },
    'web_session_idle': { foregroundIsProcessing: false },
    'web_session_team': { foregroundIsProcessing: true },
    'web_session_team::team_1': { foregroundIsProcessing: true },
    'web_session_a::team_sub': { foregroundIsProcessing: true },
    'new': { foregroundIsProcessing: true },
    '': { foregroundIsProcessing: true },
  };

  const result = collectGlobalIdleReconcileSessionIds(
    runtimes,
    (sid) => sid === 'web_session_team',
  );

  assert.deepEqual(result, ['web_session_a', 'web_session_b']);
});

test('GLOBAL_IDLE_RECONCILE_DELAY_MS provides a positive debounce window', () => {
  assert.equal(typeof GLOBAL_IDLE_RECONCILE_DELAY_MS, 'number');
  assert.ok(GLOBAL_IDLE_RECONCILE_DELAY_MS >= 500);
});

function setupProcessingSession(sessionId, { turnRevision = 3, withUnclosedReasoning = false } = {}) {
  useChatStore.getState().ensureRuntime(sessionId);
  useChatStore.setState((state) => ({
    runtimes: {
      ...state.runtimes,
      [sessionId]: {
        ...state.runtimes[sessionId],
        foregroundIsProcessing: true,
        isProcessing: true,
        turnRevision,
        reasoningSegments: withUnclosedReasoning
          ? [{ id: 'rsn-1', content: 'thinking...', closed: false, updatedAt: 1798859000000 }]
          : [],
      },
    },
  }));
}

test('reconcileIdleExecution deduplicates concurrent calls and dispatches history_required when refreshHistory=true', async () => {
  const sid = 'web_reconcile_dedup';
  setupProcessingSession(sid, { turnRevision: 7, withUnclosedReasoning: true });

  const events = [];
  const unsubStatus = webClient.on('chat.processing_status', (evt) => events.push(evt));
  const unsubHistory = webClient.on('runtime.history_required', (evt) => events.push(evt));

  const fakeWs = { readyState: 1 };
  const origWs = webClient.ws;
  const origState = webClient.state;
  const origRequest = webClient.request.bind(webClient);
  let requestCount = 0;
  let resolveRpc;
  webClient.ws = fakeWs;
  webClient.state = 'ready';
  webClient.request = async (method, params) => {
    requestCount += 1;
    assert.equal(method, 'session.get_metadata');
    assert.equal(params.session_id, sid);
    return new Promise((resolve) => {
      resolveRpc = resolve;
    });
  };

  try {
    // Call 1 without refreshHistory, Call 2 concurrently WITH refreshHistory -> must deduplicate & upgrade.
    const p1 = webClient.reconcileIdleExecution(sid);
    const p2 = webClient.reconcileIdleExecution(sid, { refreshHistory: true });
    assert.equal(requestCount, 1);

    resolveRpc({ runtime: { is_processing: false, recovery_pending: false } });
    await Promise.all([p1, p2]);

    assert.equal(requestCount, 1);
    assert.equal(events.length, 2);
    assert.equal(events[0].event, 'chat.processing_status');
    assert.deepEqual(events[0].payload, {
      session_id: sid,
      is_processing: false,
      runtime_recovery_revision: 7,
      timestamp: 1798859000000,
    });
    assert.equal(events[1].event, 'runtime.history_required');
    assert.deepEqual(events[1].payload, { session_id: sid });
  } finally {
    unsubStatus();
    unsubHistory();
    webClient.ws = origWs;
    webClient.state = origState;
    webClient.request = origRequest;
    useChatStore.getState().removeRuntime(sid);
  }
});

test('reconcileIdleExecution does NOT settle when server reports is_processing=true or turnRevision advanced', async () => {
  const sidBusy = 'web_reconcile_still_busy';
  const sidNewTurn = 'web_reconcile_new_turn';
  setupProcessingSession(sidBusy, { turnRevision: 2 });
  setupProcessingSession(sidNewTurn, { turnRevision: 2 });

  const events = [];
  const unsubStatus = webClient.on('chat.processing_status', (evt) => events.push(evt));
  const unsubHistory = webClient.on('runtime.history_required', (evt) => events.push(evt));

  const fakeWs = { readyState: 1 };
  const origWs = webClient.ws;
  const origState = webClient.state;
  const origRequest = webClient.request.bind(webClient);
  webClient.ws = fakeWs;
  webClient.state = 'ready';
  webClient.request = async (_method, params) => {
    if (params.session_id === sidBusy) {
      return { runtime: { is_processing: true, recovery_pending: false } };
    }
    // Simulate a brand-new turn starting before metadata returns.
    useChatStore.setState((state) => ({
      runtimes: {
        ...state.runtimes,
        [sidNewTurn]: { ...state.runtimes[sidNewTurn], turnRevision: 3 },
      },
    }));
    return { runtime: { is_processing: false, recovery_pending: false } };
  };

  try {
    await webClient.reconcileIdleExecution(sidBusy, { refreshHistory: true });
    await webClient.reconcileIdleExecution(sidNewTurn, { refreshHistory: true });
    assert.equal(events.length, 0);
  } finally {
    unsubStatus();
    unsubHistory();
    webClient.ws = origWs;
    webClient.state = origState;
    webClient.request = origRequest;
    useChatStore.getState().removeRuntime(sidBusy);
    useChatStore.getState().removeRuntime(sidNewTurn);
  }
});

test('reconcileIdleExecution preserves default refreshHistory=false without dispatching runtime.history_required', async () => {
  const sid = 'web_reconcile_default';
  setupProcessingSession(sid, { turnRevision: 4 });

  const events = [];
  const unsubStatus = webClient.on('chat.processing_status', (evt) => events.push(evt));
  const unsubHistory = webClient.on('runtime.history_required', (evt) => events.push(evt));

  const fakeWs = { readyState: 1 };
  const origWs = webClient.ws;
  const origState = webClient.state;
  const origRequest = webClient.request.bind(webClient);
  webClient.ws = fakeWs;
  webClient.state = 'ready';
  webClient.request = async () => ({ runtime: { is_processing: false, recovery_pending: false } });

  try {
    await webClient.reconcileIdleExecution(sid);
    assert.equal(events.length, 1);
    assert.equal(events[0].event, 'chat.processing_status');
  } finally {
    unsubStatus();
    unsubHistory();
    webClient.ws = origWs;
    webClient.state = origState;
    webClient.request = origRequest;
    useChatStore.getState().removeRuntime(sid);
  }
});

test('reconcileIdleExecution does not reuse stale in-flight request across a newer turnRevision', async () => {
  const sid = 'web_reconcile_newer_turn';
  setupProcessingSession(sid, { turnRevision: 1 });

  const events = [];
  const unsubStatus = webClient.on('chat.processing_status', (evt) => events.push(evt));
  const unsubHistory = webClient.on('runtime.history_required', (evt) => events.push(evt));

  const fakeWs = { readyState: 1 };
  const origWs = webClient.ws;
  const origState = webClient.state;
  const origRequest = webClient.request.bind(webClient);
  const resolvers = [];
  webClient.ws = fakeWs;
  webClient.state = 'ready';
  webClient.request = async () => new Promise((resolve) => {
    resolvers.push(resolve);
  });

  try {
    // Turn 1 starts a slow reconcile request.
    const p1 = webClient.reconcileIdleExecution(sid);
    assert.equal(resolvers.length, 1);

    // Turn 2 starts and also needs reconciliation while Turn 1's RPC is still in flight.
    useChatStore.setState((state) => ({
      runtimes: {
        ...state.runtimes,
        [sid]: { ...state.runtimes[sid], turnRevision: 2, foregroundIsProcessing: true },
      },
    }));
    const p2 = webClient.reconcileIdleExecution(sid, { refreshHistory: true });
    assert.equal(resolvers.length, 2);

    // Turn 1 resolves first -> ignored because its turnRevision (1) is stale.
    resolvers[0]({ runtime: { is_processing: false, recovery_pending: false } });
    await p1;
    assert.equal(events.length, 0);

    // Turn 2 resolves -> settles turnRevision 2 and requests history refresh.
    resolvers[1]({ runtime: { is_processing: false, recovery_pending: false } });
    await p2;
    assert.equal(events.length, 2);
    assert.equal(events[0].payload.runtime_recovery_revision, 2);
    assert.equal(events[1].event, 'runtime.history_required');
  } finally {
    unsubStatus();
    unsubHistory();
    webClient.ws = origWs;
    webClient.state = origState;
    webClient.request = origRequest;
    useChatStore.getState().removeRuntime(sid);
  }
});
