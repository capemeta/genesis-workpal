import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  stdin: {
    contents: "export * from './src/genesis/workbench/useWorkbenchStore'; export * from './src/genesis/library/libraryChatBridge'; export { default as i18n } from './src/i18n';",
    resolveDir: process.cwd(),
    loader: 'ts',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  define: {
    'import.meta.env': JSON.stringify({}),
  },
  outfile: 'node_modules/.cache/workbench-budget-resume/useWorkbenchStore.mjs',
});

const {
  discardComposerInjections,
  dispatchLibraryToChat,
  enqueueComposerInjection,
  i18n,
  registerLibraryComposerConsumer,
  useWorkbenchStore,
} = await import('../node_modules/.cache/workbench-budget-resume/useWorkbenchStore.mjs');

test('a scoped handoff waits for the intended draft composer and can be discarded', () => {
  const pick = { path: 'fixture.xlsx', filename: 'fixture.xlsx', size: 20, kind: 'document' };
  assert.equal(dispatchLibraryToChat({ mode: 'new', picks: [pick], requireNewDraft: true }), false);
  const delivered = [];
  const unregisterOld = registerLibraryComposerConsumer((payload) => delivered.push(payload), 'previous');
  enqueueComposerInjection({ picks: [pick], targetSessionId: 'new' });
  assert.deepEqual(delivered, []);
  unregisterOld();
  const unregisterNew = registerLibraryComposerConsumer((payload) => delivered.push(payload), 'new');
  assert.equal(delivered.length, 1);
  assert.deepEqual(delivered[0].picks, [pick]);
  unregisterNew();
  enqueueComposerInjection({ picks: [pick], targetSessionId: 'new' });
  discardComposerInjections('new');
  const unregisterLater = registerLibraryComposerConsumer((payload) => delivered.push(payload), 'new');
  assert.equal(delivered.length, 1);
  unregisterLater();
});

function setupBrowserAndElectronEnv({ onExecuteAction } = {}) {
  const leaseState = { acquired: 0, released: 0, aiActiveChanges: [] };
  const fakeWindow = {
    location: { origin: 'http://127.0.0.1:8100' },
    dispatchEvent: () => true,
    jiuwenDesktop: {
      workbench: {
        acquireLease: async () => {
          leaseState.acquired += 1;
          return { ok: true };
        },
        releaseLease: async () => {
          leaseState.released += 1;
          return true;
        },
        setAiActive: async (_tabId, active) => {
          leaseState.aiActiveChanges.push(active);
          return true;
        },
        inspectPage: async () => ({
          url: 'http://127.0.0.1:8100/genesis-studio/agents',
          title: '智能体列表',
          textExcerpt: '测试页面',
          forms: [],
          submitButtons: [],
          interactiveElements: [
            { elementId: 'ga-f0-1', tag: 'button', role: 'button', text: '下一页', highRisk: false, inNav: false },
          ],
          passwordFieldCount: 0,
        }),
        listApis: async () => ({
          apis: [{ reqId: 'api-1', method: 'GET', kind: 'list', urlPath: '/api/v1/agents', itemsPath: 'items', itemCount: 2, totalCount: 2, sampleKeys: ['id', 'name'] }],
        }),
        getApiData: async () => ({
          reqId: 'api-1',
          method: 'GET',
          urlPath: '/api/v1/agents',
          itemsPath: 'items',
          totalCount: 2,
          data: { items: [{ id: 'a1', name: '智能体1' }, { id: 'a2', name: '智能体2' }] },
        }),
        executeAction: async (_tabId, action) => {
          if (typeof onExecuteAction === 'function') {
            return onExecuteAction(action);
          }
          return { ok: true, status: 'executed', targetText: action.label || '下一页', url: 'http://127.0.0.1:8100/genesis-studio/agents' };
        },
      },
    },
  };
  globalThis.window = fakeWindow;
  return leaseState;
}

function resetTabState(tabId) {
  useWorkbenchStore.setState({
    openTabs: [
      {
        tabId,
        appId: tabId,
        title: '启元AI Studio',
        url: 'http://127.0.0.1:8100/genesis-studio/agents',
        source: 'org',
        loading: false,
        embedded: true,
        hibernated: false,
        canGoBack: false,
        canGoForward: false,
      },
    ],
    activeTabId: tabId,
    execModeByTab: { [tabId]: 'guided_auto' },
    messagesByTab: { [tabId]: [] },
    attachmentsByTab: { [tabId]: [] },
    analyzingByTab: { [tabId]: false },
    automationRunByTab: {},
    referencedTabsByTab: {},
  });
}

test('the runtime receives current-page chart requests and can deliver a chart and Word in the same turn', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'atomic-analysis-runtime';
  const chart = {
    dateColumn: '预约时间', unit: 'week', rowCount: 3, excludedCount: 0,
    points: [{ period: '2026-03-02', count: 2 }, { period: '2026-03-09', count: 1 }],
  };
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    window.jiuwenDesktop.workbench.readCurrentTable = async () => assert.fail('The default turn must go through the runtime');
    const calls = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/sessions')) return Response.json({});
      calls.push(String(url));
      assert.match(JSON.parse(init.body).user_prompt, /当前页/);
      const events = [
        ['turn.started', { turn_id: 'atomic' }],
        ['ui.trend', { dataset_id: 'ds_chart', chart }],
        ['ui.artifact', { kind: 'docx', filename: '周统计.docx', file_path: '/weekly.docx' }],
        ['text.final', { text: '已按周统计' }],
        ['turn.done', {}],
      ];
      return new Response(`: workbench keepalive\r\n\r\n${events.map(([event, data]) =>
        `event: ${event}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`).join('')}`, {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '当前页按周画折线图并附一份 Word');
    assert.equal(calls.length, 1);
    assert.match(calls[0], /\/runtime\/turn$/);
    const message = useWorkbenchStore.getState().messagesByTab[tabId].at(-1);
    assert.deepEqual(message.analysisCharts, [{ datasetId: 'ds_chart', chart }]);
    assert.equal(message.artifacts[0].filename, '周统计.docx');
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('stopping a runtime turn retains a chart delivered before the stop', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'partially-delivered-chart';
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    const chart = {
      dateColumn: '预约时间', unit: 'week', rowCount: 1, excludedCount: 0,
      points: [{ period: '2026-03-02', count: 1 }],
    };
    let streamController;
    globalThis.fetch = async (url, init = {}) => {
      if (String(url).endsWith('/cancel')) {
        assert.equal(JSON.parse(init.body).turn_id, 'partial');
        streamController.enqueue(new TextEncoder().encode('event: turn.error\ndata: {"code":"TURN_CANCELLED","message":"已中止"}\n\n'));
        streamController.close();
        return Response.json({ ok: true, cancelled: true });
      }
      const frames = [
        ['turn.started', { turn_id: 'partial' }],
        ['ui.trend', { dataset_id: 'ds_partial', chart }],
        ['step.trace', { step: 1, label: '图表已显示' }],
      ].map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('');
      return new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(frames));
          streamController = controller;
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } });
    };
    const chartTraced = new Promise((resolve) => {
      const unsubscribe = useWorkbenchStore.subscribe((state) => {
        if (state.automationRunByTab[tabId]?.trace.length) {
          unsubscribe();
          resolve();
        }
      });
    });
    const running = useWorkbenchStore.getState().runAiAnalysis(tabId, null, '当前页按周画折线图并给一份 Word');
    await chartTraced;
    useWorkbenchStore.getState().abortTabAutomation(tabId);
    await running;
    const message = useWorkbenchStore.getState().messagesByTab[tabId].at(-1);
    assert.deepEqual(message.analysisCharts, [{ datasetId: 'ds_partial', chart }]);
    assert.match(message.content, /中止/);
    assert.equal(message.errorCode, 'TURN_CANCELLED');
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('runtime startup errors terminate the request even with a historical engine preference', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-unavailable';
  try {
    setupBrowserAndElectronEnv({ onExecuteAction: () => assert.fail('A failed runtime must not take a browser action') });
    resetTabState(tabId);
    window.localStorage = { getItem: (key) => key.endsWith('runtime_mode') ? 'legacy_loop' : null };
    window.jiuwenDesktop.workbench.readCurrentTable = async () => assert.fail('A failed runtime must not read via the old engine');
    const calls = [];
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions')) return Response.json({});
      calls.push(String(url));
      return Response.json({ error: { code: 'WORKBENCH_RUNTIME_UNAVAILABLE', message: '工作台执行服务未就绪' } }, { status: 503 });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '只看当前页，按周画趋势图');
    const state = useWorkbenchStore.getState();
    const message = state.messagesByTab[tabId].at(-1);
    assert.equal(calls.length, 1);
    assert.match(calls[0], /runtime\/turn$/);
    assert.equal(state.automationRunByTab[tabId], undefined);
    assert.equal(message.errorCode, 'WORKBENCH_RUNTIME_UNAVAILABLE');
    assert.match(message.content, /未就绪/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('workbench discloses an unavailable live browser alongside results for existing files', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'browser-unavailable';
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions')) return Response.json({});
      const events = [
        ['turn.started', { turn_id: 'no-browser', browser_unavailable: true }],
        ['text.final', { text: '已有文件已汇总' }],
        ['turn.done', { can_compile_skill: false }],
      ];
      return new Response(events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join(''), {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '汇总已有文件');
    const result = useWorkbenchStore.getState().messagesByTab[tabId].at(-1);
    assert.equal(result.error, false);
    assert.equal(result.content, `${i18n.t('workbenchTrace.browserUnavailable')}\n\n已有文件已汇总`);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('the iteration limit preserves the confirmed summary and delivered Word without marking execution failed', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'iteration-limit';
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions')) return Response.json({});
      const events = [
        ['turn.started', { turn_id: 'bounded' }],
        ['ui.artifact', { kind: 'docx', filename: '阶段摘要.docx', file_path: '/stage.docx' }],
        ['text.final', { text: '已生成阶段摘要' }],
        ['turn.incomplete', { code: 'WORKBENCH_ITERATION_LIMIT', message: '本轮已达到 50 轮执行上限。' }],
      ];
      return new Response(events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join(''), {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '继续分析');
    const result = useWorkbenchStore.getState().messagesByTab[tabId].at(-1);
    assert.equal(result.error, false);
    assert.equal(result.canCompileSkill, false);
    assert.equal(result.artifacts[0].filename, '阶段摘要.docx');
    assert.match(result.content, /已生成阶段摘要\s+本轮已达到 50 轮/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('runtime interruption preserves partial output and reports the interrupted turn without executing a second request', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-interruption';
  const requests = [];
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions')) return Response.json({});
      requests.push(String(url));
      return new Response(
        'event: turn.started\ndata: {"turn_id":"new-turn"}\n\n' +
          'event: text.delta\ndata: {"delta":"部分结果"}\n\n' +
          'event: ui.artifact\ndata: {"kind":"docx","filename":"报告.docx","file_path":"/report.docx"}\n\n',
        { headers: { 'Content-Type': 'text/event-stream' } },
      );
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '读取页面');
    assert.equal(requests.length, 1);
    assert.match(requests[0], /\/runtime\/turn$/);
    const message = useWorkbenchStore.getState().messagesByTab[tabId].at(-1);
    assert.equal(message.error, true);
    assert.match(message.content, /部分结果/);
    assert.match(message.content, /中断/);
    assert.equal(message.artifacts[0].filename, '报告.docx');
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('a failed runtime approval request preserves the pending card and the turn identity', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-approval-failure';
  const pending = {
    tabId, targetTabId: tabId, action: { type: 'click' }, targetText: 'Submit', pageUrl: '', reason: 'Review',
    runtimeApprovalId: 'approval-current', runtimeSessionId: 'wb_case', runtimeTurnId: 'turn-current',
  };
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    useWorkbenchStore.setState({
      automationRunByTab: { [tabId]: { status: 'waiting_approval', pendingApproval: pending } },
    });
    const attempts = [];
    globalThis.fetch = async (_url, init) => {
      attempts.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ ok: attempts.length > 1 }), {
        status: attempts.length > 1 ? 200 : 503,
        headers: { 'Content-Type': 'application/json' },
      });
    };
    await useWorkbenchStore.getState().resolveTabApproval(tabId, 'approve_once');
    assert.equal(useWorkbenchStore.getState().automationRunByTab[tabId].pendingApproval, pending);
    assert.equal(attempts[0].turn_id, 'turn-current');
    await useWorkbenchStore.getState().resolveTabApproval(tabId, 'approve_once');
    assert.equal(useWorkbenchStore.getState().automationRunByTab[tabId].pendingApproval, null);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('a new tab opens addresses in an isolated browser session', async () => {
  const originalWindow = globalThis.window;
  try {
    setupBrowserAndElectronEnv();
    resetTabState('existing-browser');
    const opened = [];
    const wb = globalThis.window.jiuwenDesktop.workbench;
    wb.open = async (tabId, url, title, options) => {
      opened.push({ tabId, url, options });
      return { tabId, url, title: 'Example', embedded: true };
    };
    const store = useWorkbenchStore.getState();
    const newId = store.openBlankTab();
    assert.equal(await store.navigateTab(newId, 'javascript:alert(1)'), false);
    assert.equal(await store.navigateTab(newId, 'example.com/orders'), true);
    assert.deepEqual(opened, [
      { tabId: newId, url: 'https://example.com/orders', options: { appId: null, embedded: true, sandbox: true } },
    ]);
    const tabs = useWorkbenchStore.getState().openTabs;
    assert.equal(tabs.find((tab) => tab.tabId === newId).url, 'https://example.com/orders');
    assert.equal(tabs.find((tab) => tab.tabId === newId).appId, null);
    assert.equal(tabs.find((tab) => tab.tabId === 'existing-browser').url, 'http://127.0.0.1:8100/genesis-studio/agents');
  } finally {
    globalThis.window = originalWindow;
  }
});

test('a temporary tab that finishes opening after cancellation is closed and removed', async () => {
  const originalWindow = globalThis.window;
  try {
    setupBrowserAndElectronEnv();
    resetTabState('existing-browser');
    const wb = globalThis.window.jiuwenDesktop.workbench;
    let completeOpen;
    const closed = [];
    wb.open = async (tabId, url) => new Promise((resolve) => {
      completeOpen = () => resolve({ tabId, url, title: 'Example', embedded: true });
    });
    wb.close = async (tabId) => closed.push(tabId);

    const store = useWorkbenchStore.getState();
    const newId = store.openBlankTab(true);
    const controller = new AbortController();
    const navigation = store.navigateTab(newId, 'https://example.com/orders', true, controller.signal);
    await new Promise((resolve) => setImmediate(resolve));
    controller.abort();
    completeOpen();

    assert.equal(await navigation, false);
    assert.deepEqual(closed, [newId]);
    assert.equal(useWorkbenchStore.getState().openTabs.some((tab) => tab.tabId === newId), false);
  } finally {
    globalThis.window = originalWindow;
  }
});

test('same-application tabs keep distinct browser identities and task sessions', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const firstId = 'tab_' + 'a'.repeat(32);
  const secondId = 'tab_' + 'b'.repeat(32);
  try {
    setupBrowserAndElectronEnv();
    resetTabState(firstId);
    const [first] = useWorkbenchStore.getState().openTabs;
    useWorkbenchStore.setState({
      openTabs: [
        { ...first, appId: 'orders', title: 'Orders' },
        { ...first, tabId: secondId, appId: 'orders', title: 'Orders B' },
      ],
      activeSessionIdByTab: {},
    });
    const sent = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/sessions')) return Response.json({});
      sent.push(JSON.parse(init.body));
      return new Response('event: turn.started\ndata: {"turn_id":"active"}\n\nevent: turn.done\ndata: {}\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    };
    const store = useWorkbenchStore.getState();
    await store.runAiAnalysis(firstId, null, '读取本页并参考 @Orders B');
    await store.runAiAnalysis(secondId, null, '查看当前页');
    assert.equal(sent[0].context_tab_id, firstId);
    assert.equal(sent[1].context_tab_id, secondId);
    assert.equal(sent[0].app_id, 'orders');
    assert.equal(sent[1].app_id, 'orders');
    assert.equal(sent[0].referenced_tabs[0].tab_id, secondId);
    assert.notEqual(sent[0].wb_session_id, sent[1].wb_session_id);
    await store.closeTab(firstId);
    assert.deepEqual(useWorkbenchStore.getState().openTabs.map((tab) => tab.tabId), [secondId]);
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('runtime opens the selected catalog app and explicit address in background tabs', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const originalAbortSignalAny = AbortSignal.any;
  const tabId = 'tab_' + 'e'.repeat(32);
  const opened = [];
  const promotedApp = { app_id: 'customers', name: '客户系统', url: 'https://customers.example.com/', source: 'personal' };
  const userAddress = 'https://docs.example.com/start';
  const targets = [
    { kind: 'app', app_id: promotedApp.app_id },
    { kind: 'url', url: userAddress, origin: 'https://docs.example.com' },
    { kind: 'url', url: 'https://docs.example.com/other', origin: 'https://docs.example.com' },
  ];
  const receipts = [];
  const turnId = 'wbt_aaaaaaaaaaaa';
  let stream;
  let sessionId;
  let replySequence = 0;
  const push = (event, data) => stream.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
  const requestTarget = () => push('browser.open.requested', {
    wb_session_id: sessionId, turn_id: turnId, opening_id: `opening-${replySequence}`, target: targets[replySequence],
  });
  try {
    AbortSignal.any = undefined;
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    useWorkbenchStore.setState({ personalApps: [promotedApp], orgApps: [], activeSessionIdByTab: {} });
    window.jiuwenDesktop.workbench.open = async (id, url, title, options) => {
      opened.push({ id, url, options });
      return { tabId: id, url, title, embedded: true, loading: false };
    };
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/sessions')) return Response.json({});
      const body = JSON.parse(init.body);
      if (String(url).endsWith('/runtime/browser-open')) {
        receipts.push(body);
        replySequence += 1;
        if (replySequence < targets.length) requestTarget();
        else {
          push('turn.done', {});
          stream.close();
        }
        return Response.json({ ok: true });
      }
      assert.deepEqual(body.mentioned_apps, [{ app_id: 'customers', title: '客户系统' }]);
      sessionId = body.wb_session_id;
      return new Response(new ReadableStream({
        start(controller) {
          stream = controller;
          push('turn.started', { turn_id: turnId });
          requestTarget();
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, `打开 @客户系统 和 ${userAddress}`, {
      mentionAppIds: ['customers'],
    });
    assert.equal(useWorkbenchStore.getState().activeTabId, tabId);
    assert.deepEqual(opened.map((item) => item.url), [promotedApp.url, userAddress]);
    assert.equal(opened[0].options.appId, promotedApp.app_id);
    assert.deepEqual(opened[1].options, { appId: null, embedded: true, sandbox: true, pinOrigin: true });
    assert.equal(receipts[0].tab_id, opened[0].id);
    assert.equal(receipts[1].tab_id, opened[1].id);
    assert.equal(receipts[2].error, 'TAB_OPEN_FAILED');
  } finally {
    AbortSignal.any = originalAbortSignalAny;
    useWorkbenchStore.setState({ personalApps: [], orgApps: [] });
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('runtime resumes a saved session, submits selected targets, and clears a denied session', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-restored';
  const otherTab = 'runtime-reference';
  const sessionId = 'wb_12345678-1234-1234-1234-123456789abc';
  const storageKey = `workpal.workbench.last-session.${tabId}`;
  const stored = new Map([[storageKey, JSON.stringify({ agentId: 'default-general', sessionId })]]);
  try {
    setupBrowserAndElectronEnv();
    globalThis.window.localStorage = {
      getItem: (key) => stored.get(key) ?? null,
      setItem: (key, value) => stored.set(key, value),
      removeItem: (key) => stored.delete(key),
    };
    resetTabState(tabId);
    const [primary] = useWorkbenchStore.getState().openTabs;
    useWorkbenchStore.setState({
      openTabs: [primary, { ...primary, tabId: otherTab, appId: otherTab, title: 'Customers' }],
      referencedTabsByTab: { [tabId]: [otherTab] },
      selectedAgentByTab: { [tabId]: 'default-general' },
    });
    const inspect = globalThis.window.jiuwenDesktop.workbench.inspectPage;
    globalThis.window.jiuwenDesktop.workbench.inspectPage = async (id) => {
      if (id === otherTab) throw new Error('Snapshot unavailable');
      return inspect(id);
    };
    const requests = [];
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/sessions')) return Response.json({});
      requests.push(JSON.parse(init.body));
      const event = requests.length === 1
        ? 'event: turn.error\ndata: {"code":"WORKBENCH_SESSION_UNAVAILABLE","message":"无法继续此工作台会话"}\n\n'
        : 'event: turn.started\ndata: {"turn_id":"new-turn"}\n\nevent: turn.done\ndata: {}\n\n';
      return new Response(event, { headers: { 'Content-Type': 'text/event-stream' } });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '继续核对');
    assert.equal(requests[0].wb_session_id, sessionId);
    assert.deepEqual(requests[0].referenced_tabs, [{ app_id: otherTab, title: 'Customers' }]);
    assert.equal(stored.has(storageKey), false);
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '开始新核对');
    assert.notEqual(requests[1].wb_session_id, sessionId);
    assert.equal(JSON.parse(stored.get(storageKey)).sessionId, requests[1].wb_session_id);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('a history save that completes late cannot reactivate the previous conversation', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-history-race';
  const sessionId = 'wb_previous';
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    const messages = [{ id: 'old', role: 'user', content: 'Previous question', createdAt: Date.now() }];
    useWorkbenchStore.setState({ activeSessionIdByTab: { [tabId]: sessionId }, messagesByTab: { [tabId]: messages } });
    let returnSave;
    const pendingResponse = new Promise((resolve) => { returnSave = resolve; });
    globalThis.fetch = () => pendingResponse;

    const save = useWorkbenchStore.getState().persistTabSession(tabId);
    useWorkbenchStore.getState().startNewAppSession(tabId);
    returnSave(Response.json({ session: { wb_session_id: sessionId, updated_at: Date.now() }, messages }));
    await save;

    const state = useWorkbenchStore.getState();
    assert.equal(state.activeSessionIdByTab[tabId], null);
    assert.deepEqual(state.messagesByTab[tabId], []);
    assert.equal(state.sessionHistoryByApp[tabId][0].wb_session_id, sessionId);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test('a round keeps all spreadsheet deliveries and defers mode changes until it ends', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const tabId = 'runtime-multiple-excel';
  try {
    setupBrowserAndElectronEnv();
    resetTabState(tabId);
    useWorkbenchStore.setState({ execModeByTab: { [tabId]: 'guided_auto' } });
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions')) return Response.json({});
      useWorkbenchStore.getState().setTabExecMode(tabId, 'read_only');
      useWorkbenchStore.getState().setTabAgent(tabId, 'new-agent');
      const excel = (filename) => ({ kind: 'excel', filename, file_path: `/${filename}`, excel_artifact: { filename, file_path: `/${filename}` } });
      const events = [
        ['turn.started', { turn_id: 'two-workbooks' }],
        ['ui.artifact', excel('orders.xlsx')],
        ['ui.artifact', excel('customers.xlsx')],
        ['ui.artifact', excel('customers.xlsx')],
        ['turn.done', {}],
      ];
      return new Response(events.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join(''), {
        headers: { 'Content-Type': 'text/event-stream' },
      });
    };
    await useWorkbenchStore.getState().runAiAnalysis(tabId, null, '分别输出订单和客户工作簿');
    const state = useWorkbenchStore.getState();
    const result = state.messagesByTab[tabId].at(-1);
    assert.equal(result.excelArtifact.filename, 'orders.xlsx');
    assert.deepEqual(result.artifacts.map(({ filename }) => filename), ['customers.xlsx']);
    assert.equal(state.execModeByTab[tabId], 'guided_auto');
    assert.notEqual(state.selectedAgentByTab[tabId], 'new-agent');
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});
