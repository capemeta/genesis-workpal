import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  stdin: {
    contents: "export { useWorkbenchStore } from './src/genesis/workbench/useWorkbenchStore'; export { toastStore } from './src/components/ui/Toast/toastStore';",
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
  outfile: 'node_modules/.cache/workbench-open-feedback/useWorkbenchStore.mjs',
});

const { toastStore, useWorkbenchStore } = await import('../node_modules/.cache/workbench-open-feedback/useWorkbenchStore.mjs');

function makeApp(overrides = {}) {
  return {
    app_id: 'orders',
    name: '订单系统',
    short_name: '订单',
    description: '订单处理',
    url: 'https://orders.example.test/home',
    group: '业务系统',
    source: 'personal',
    open_mode: 'embedded',
    allow_user_open_mode_override: true,
    auth_mode: 'none',
    sso_launch_url: null,
    icon: { type: 'text', value: '订单', color: '#2563EB' },
    default_agent_id: null,
    recommended_skill_slugs: [],
    recommended_kb_ids: [],
    badge_count: null,
    badge_text: null,
    default_recommended_favorite: false,
    default_recommended_dock: false,
    sort_order: 0,
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

function makeTab(tabId, overrides = {}) {
  return {
    tabId,
    appId: 'existing',
    title: '已有应用',
    url: 'https://existing.example.test/',
    source: 'personal',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
    ...overrides,
  };
}

function resetStore(extra = {}) {
  toastStore.closeAll();
  useWorkbenchStore.setState({
    openTabs: [],
    activeTabId: null,
    authenticated: false,
    orgId: null,
    orgName: null,
    preferences: { favorite_ids: [], dock_ids: [], org_overrides: {}, updated_at: '' },
    ssoUnsupportedAppIds: {},
    personalApps: [],
    orgApps: [],
    pendingLibraryFile: null,
    ...extra,
  });
}

function installWindow(workbench = {}) {
  const closed = [];
  const fakeWindow = {
    location: { origin: 'http://127.0.0.1:8100', href: 'http://127.0.0.1:8100/' },
    dispatchEvent: () => true,
    localStorage: {
      getItem: () => null,
      setItem: () => {},
      removeItem: () => {},
    },
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    jiuwenDesktop: {
      workbench: {
        close: async (tabId) => {
          closed.push(tabId);
          return true;
        },
        ...workbench,
      },
    },
  };
  globalThis.window = fakeWindow;
  return { closed, fakeWindow };
}

function installFetch() {
  globalThis.fetch = async (url) => {
    if (String(url).includes('/sessions')) return Response.json({ sessions: [] });
    return Response.json({});
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function settle() {
  return new Promise((resolve) => setImmediate(resolve));
}

test('two tabs for one app share a history list request', async () => {
  const originalFetch = globalThis.fetch;
  const response = deferred();
  let requests = 0;
  globalThis.fetch = async () => {
    requests += 1;
    return response.promise;
  };
  try {
    resetStore({ openTabs: [makeTab('first'), makeTab('second')] });
    const store = useWorkbenchStore.getState();
    const first = store.loadAppSessionHistory('first', { autoLoadLatest: false });
    const second = store.loadAppSessionHistory('second', { autoLoadLatest: false });
    assert.equal(requests, 1);
    response.resolve(Response.json({ sessions: [{ wb_session_id: 'history-record' }] }));
    await Promise.all([first, second]);
    assert.equal(useWorkbenchStore.getState().sessionHistoryByApp.first[0].wb_session_id, 'history-record');
    assert.equal(useWorkbenchStore.getState().sessionHistoryByApp.second[0].wb_session_id, 'history-record');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('a cold history switch cannot send to the previously visible session', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  const detail = deferred();
  const { fakeWindow } = installWindow();
  const tabId = 'history-tab';
  let requests = 0;
  globalThis.fetch = async () => {
    requests += 1;
    return detail.promise;
  };
  try {
    resetStore({
      openTabs: [makeTab(tabId)],
      activeSessionIdByTab: { [tabId]: 'old-record' },
      analyzingByTab: {},
      sessionDetailLoadingByTab: {},
      previewHistorySessionByTab: {},
    });
    const store = useWorkbenchStore.getState();
    const switching = store.selectAppSession(tabId, 'new-record');
    assert.equal(useWorkbenchStore.getState().sessionDetailLoadingByTab[tabId], true);
    await store.runAiAnalysis(tabId, null, 'must stay a draft');
    assert.equal(requests, 1);
    assert.equal(useWorkbenchStore.getState().activeSessionIdByTab[tabId], 'old-record');
    detail.resolve(Response.json({
      session: { wb_session_id: 'new-record', app_id: 'existing', updated_at: Date.now() },
      messages: [],
    }));
    await switching;
    assert.equal(useWorkbenchStore.getState().activeSessionIdByTab[tabId], 'old-record');
    assert.equal(useWorkbenchStore.getState().previewHistorySessionByTab[tabId].session.wb_session_id, 'new-record');
    assert.equal(useWorkbenchStore.getState().sessionDetailLoadingByTab[tabId], false);
  } finally {
    globalThis.fetch = originalFetch;
    if (globalThis.window === fakeWindow) globalThis.window = originalWindow;
  }
});

test('the first click shows a loading tab immediately and repeated clicks share one native open', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const openGate = deferred();
    const opened = [];
    installWindow({
      open: async (tabId, url, title, options) => {
        opened.push({ tabId, url, title, options });
        await openGate.promise;
        return {
          tabId,
          url,
          title,
          embedded: true,
          loading: false,
          hibernated: false,
          canGoBack: false,
          canGoForward: false,
        };
      },
    });
    installFetch();
    const app = makeApp();
    resetStore({ personalApps: [app] });
    const store = useWorkbenchStore.getState();

    const first = store.openApp(app);
    const optimistic = useWorkbenchStore.getState();
    assert.equal(optimistic.openTabs.length, 1);
    const tabId = optimistic.openTabs[0].tabId;
    assert.equal(optimistic.openTabs[0].appId, app.app_id);
    assert.equal(optimistic.openTabs[0].title, app.name);
    assert.equal(optimistic.openTabs[0].url, app.url);
    assert.equal(optimistic.openTabs[0].loading, true);
    assert.equal(optimistic.activeTabId, tabId);

    const second = store.openApp(app);
    await Promise.resolve();
    assert.equal(opened.length, 1);
    assert.equal(opened[0].tabId, tabId);
    assert.equal(useWorkbenchStore.getState().openTabs.length, 1);

    openGate.resolve();
    assert.deepEqual(await Promise.all([first, second]), [tabId, tabId]);
    const finalState = useWorkbenchStore.getState();
    assert.equal(finalState.openTabs.length, 1);
    assert.equal(finalState.openTabs[0].tabId, tabId);
    assert.equal(finalState.openTabs[0].loading, false);
    assert.equal(finalState.activeTabId, tabId);
    await settle();
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('explicit new-tab calls still create distinct tabs', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const openGate = deferred();
    const opened = [];
    installWindow({
      open: async (tabId, url, title) => {
        opened.push({ tabId, url, title });
        await openGate.promise;
        return {
          tabId,
          url,
          title,
          embedded: true,
          loading: false,
          hibernated: false,
          canGoBack: false,
          canGoForward: false,
        };
      },
    });
    installFetch();
    const app = makeApp();
    resetStore();
    const store = useWorkbenchStore.getState();

    const first = store.openApp(app, { newTab: true });
    const second = store.openApp(app, { newTab: true });
    assert.equal(useWorkbenchStore.getState().openTabs.length, 2);
    await Promise.resolve();
    assert.equal(opened.length, 2);
    assert.notEqual(opened[0].tabId, opened[1].tabId);

    openGate.resolve();
    const [firstId, secondId] = await Promise.all([first, second]);
    assert.ok(firstId);
    assert.ok(secondId);
    assert.notEqual(firstId, secondId);
    assert.deepEqual(
      useWorkbenchStore.getState().openTabs.map((tab) => tab.tabId),
      [firstId, secondId],
    );
    await settle();
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('closing a pending tab cancels its launch and does not resurrect it when the native open resolves', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const openGate = deferred();
    const { closed } = installWindow({
      open: async (tabId, url, title) => {
        await openGate.promise;
        return {
          tabId,
          url,
          title,
          embedded: true,
          loading: false,
          hibernated: false,
          canGoBack: false,
          canGoForward: false,
        };
      },
    });
    installFetch();
    const app = makeApp();
    resetStore();
    const store = useWorkbenchStore.getState();

    const pendingOpen = store.openApp(app);
    const tabId = useWorkbenchStore.getState().openTabs[0].tabId;
    await Promise.resolve();
    await store.closeTab(tabId);
    assert.equal(useWorkbenchStore.getState().openTabs.length, 0);

    openGate.resolve();
    assert.equal(await pendingOpen, undefined);
    await settle();
    assert.equal(useWorkbenchStore.getState().openTabs.some((tab) => tab.tabId === tabId), false);
    assert.ok(closed.includes(tabId));
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('an aborted background launch releases its caller and cleans up the pending tab', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const openGate = deferred();
    const { closed } = installWindow({
      open: async (tabId, url, title) => {
        await openGate.promise;
        return {
          tabId,
          url,
          title,
          embedded: true,
          loading: false,
          hibernated: false,
          canGoBack: false,
          canGoForward: false,
        };
      },
    });
    installFetch();
    const app = makeApp();
    resetStore();
    const store = useWorkbenchStore.getState();
    const controller = new AbortController();

    const pendingOpen = store.openApp(app, { background: true, signal: controller.signal });
    const tabId = useWorkbenchStore.getState().openTabs[0].tabId;
    assert.equal(useWorkbenchStore.getState().activeTabId, null);
    await Promise.resolve();
    controller.abort();
    assert.equal(await pendingOpen, undefined);

    openGate.resolve();
    await settle();
    assert.equal(useWorkbenchStore.getState().openTabs.some((tab) => tab.tabId === tabId), false);
    assert.ok(closed.includes(tabId));
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('a failed launch rolls back the placeholder, restores the previous active tab, and reports the error', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const { closed } = installWindow({
      open: async () => {
        throw new Error('页面无法打开');
      },
    });
    installFetch();
    const existingTab = makeTab('previous-tab');
    resetStore({ openTabs: [existingTab], activeTabId: existingTab.tabId });
    const app = makeApp();
    const store = useWorkbenchStore.getState();

    const result = await store.openApp(app);
    assert.equal(result, undefined);
    const state = useWorkbenchStore.getState();
    assert.deepEqual(state.openTabs, [existingTab]);
    assert.equal(state.activeTabId, existingTab.tabId);
    assert.ok(closed.length >= 1);
    assert.ok(toastStore.getSnapshot().some((notice) => notice.content.includes('页面无法打开')));
    await settle();
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('switching away while a tab is opening does not steal focus when it finishes late', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    const openGate = deferred();
    installWindow({
      open: async (tabId, url, title) => {
        await openGate.promise;
        return {
          tabId,
          url,
          title,
          embedded: true,
          loading: false,
          hibernated: false,
          canGoBack: false,
          canGoForward: false,
        };
      },
    });
    installFetch();
    const existingTab = makeTab('existing-tab');
    const app = makeApp();
    resetStore({ openTabs: [existingTab], activeTabId: null });
    const store = useWorkbenchStore.getState();

    const pendingOpen = store.openApp(app);
    const newTabId = useWorkbenchStore.getState().openTabs.find((tab) => tab.appId === app.app_id).tabId;
    assert.equal(useWorkbenchStore.getState().activeTabId, newTabId);
    store.setActiveTabId(existingTab.tabId);
    openGate.resolve();
    assert.equal(await pendingOpen, newTabId);
    assert.equal(useWorkbenchStore.getState().activeTabId, existingTab.tabId);
    assert.equal(useWorkbenchStore.getState().openTabs.length, 2);
    await settle();
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('selectAppSession records failed session id and retryAppSessionLoad recovers cleanly', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    installWindow();
    let detailCalls = 0;
    globalThis.fetch = async (url) => {
      if (String(url).includes('/sessions/wb_retry_1')) {
        detailCalls += 1;
        if (detailCalls === 1) {
          return new Response(
            JSON.stringify({ error: { code: 'HTTP_503', message: '服务暂不可用' } }),
            { status: 503, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return Response.json({
          session: {
            wb_session_id: 'wb_retry_1',
            app_id: 'orders',
            app_name: '订单系统',
            title: '订单核对',
            updated_at: 1700000000000,
          },
          messages: [{ id: 'u-1', role: 'user', content: '查订单', createdAt: 1700000000000 }],
        });
      }
      return Response.json({ sessions: [] });
    };

    const tab = makeTab('tab-retry', { appId: 'orders' });
    resetStore({ openTabs: [tab], activeTabId: tab.tabId });
    const store = useWorkbenchStore.getState();

    await store.selectAppSession(tab.tabId, 'wb_retry_1');
    let state = useWorkbenchStore.getState();
    assert.equal(state.sessionDetailErrorByTab[tab.tabId], '服务暂不可用');
    assert.equal(state.failedSessionDetailIdByTab[tab.tabId], 'wb_retry_1');
    assert.equal(state.previewHistorySessionByTab[tab.tabId], undefined);

    await store.retryAppSessionLoad(tab.tabId);
    state = useWorkbenchStore.getState();
    assert.equal(state.sessionDetailErrorByTab[tab.tabId], null);
    assert.equal(state.failedSessionDetailIdByTab[tab.tabId], null);
    assert.equal(state.previewHistorySessionByTab[tab.tabId]?.session.wb_session_id, 'wb_retry_1');
    assert.equal(detailCalls, 2);
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('loadCatalog deduplicates concurrent in-flight /catalog requests', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    installWindow();
    const gate = deferred();
    let catalogCalls = 0;
    globalThis.fetch = async (url) => {
      if (String(url).includes('/catalog')) {
        catalogCalls += 1;
        await gate.promise;
        return Response.json({
          authenticated: true,
          org_id: 'org-1',
          org_name: '测试组织',
          sync_source: 'platform',
          synced_at: '2026-12-23T00:00:00Z',
          sync_error: null,
          max_dock_items: 5,
          org_apps: [],
          personal_apps: [],
          preferences: { favorite_ids: [], dock_ids: [], org_overrides: {}, updated_at: '' },
        });
      }
      return Response.json({});
    };

    resetStore();
    const store = useWorkbenchStore.getState();
    const p1 = store.loadCatalog(true);
    const p2 = store.loadCatalog(true);
    gate.resolve();
    await Promise.all([p1, p2]);
    assert.equal(catalogCalls, 1);
    assert.equal(useWorkbenchStore.getState().orgId, 'org-1');
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('deleteAppSession clears stale failedSessionDetailIdByTab and error banner for that session', async () => {
  const originalWindow = globalThis.window;
  const originalFetch = globalThis.fetch;
  try {
    installWindow();
    globalThis.fetch = async (url, init) => {
      if (String(url).includes('/sessions/wb_del_1') && init?.method === 'DELETE') {
        return Response.json({ deleted: true, wb_session_id: 'wb_del_1', app_id: 'orders' });
      }
      if (String(url).includes('/sessions/wb_del_1')) {
        return new Response(
          JSON.stringify({ error: { code: 'HTTP_503', message: '服务暂不可用' } }),
          { status: 503, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return Response.json({ sessions: [] });
    };

    const tab = makeTab('tab-del', { appId: 'orders' });
    resetStore({
      openTabs: [tab],
      activeTabId: tab.tabId,
      sessionHistoryByApp: {
        [tab.tabId]: [{ wb_session_id: 'wb_del_1', app_id: 'orders', title: '待删会话', updated_at: 1 }],
      },
    });
    const store = useWorkbenchStore.getState();

    await store.selectAppSession(tab.tabId, 'wb_del_1');
    assert.equal(useWorkbenchStore.getState().failedSessionDetailIdByTab[tab.tabId], 'wb_del_1');
    assert.equal(useWorkbenchStore.getState().sessionDetailErrorByTab[tab.tabId], '服务暂不可用');

    await store.deleteAppSession(tab.tabId, 'wb_del_1');
    assert.equal(useWorkbenchStore.getState().failedSessionDetailIdByTab[tab.tabId], null);
    assert.equal(useWorkbenchStore.getState().sessionDetailErrorByTab[tab.tabId], null);
  } finally {
    globalThis.window = originalWindow;
    globalThis.fetch = originalFetch;
  }
});

test('applyElectronTabState is a no-op when tab fields are unchanged and updates when fields change', () => {
  const tab = makeTab('tab-stable', {
    appId: 'cloudcertify',
    title: '政务数据协同平台',
    url: 'https://cloudcertify.example.test/index',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
    pinnedOrigin: 'https://cloudcertify.example.test',
  });
  resetStore({ openTabs: [tab], activeTabId: tab.tabId });
  const beforeTabs = useWorkbenchStore.getState().openTabs;
  let notifyCount = 0;
  const unsub = useWorkbenchStore.subscribe(() => {
    notifyCount += 1;
  });
  try {
    useWorkbenchStore.getState().applyElectronTabState({
      tabId: tab.tabId,
      appId: 'cloudcertify',
      title: '政务数据协同平台',
      url: 'https://cloudcertify.example.test/index',
      loading: false,
      embedded: true,
      visible: true,
      hibernated: false,
      canGoBack: false,
      canGoForward: false,
      pinnedOrigin: 'https://cloudcertify.example.test',
      source: 'personal',
      lastActiveAt: Date.now(),
    });
    assert.equal(notifyCount, 0);
    assert.equal(useWorkbenchStore.getState().openTabs, beforeTabs);

    useWorkbenchStore.getState().applyElectronTabState({
      tabId: tab.tabId,
      appId: 'cloudcertify',
      title: '证明申请',
      url: 'https://cloudcertify.example.test/application',
      loading: false,
      embedded: true,
      visible: true,
      hibernated: false,
      canGoBack: true,
      canGoForward: false,
      pinnedOrigin: 'https://cloudcertify.example.test',
      source: 'personal',
      lastActiveAt: Date.now(),
    });
    assert.equal(notifyCount, 1);
    assert.equal(useWorkbenchStore.getState().openTabs[0].title, '证明申请');
    assert.equal(useWorkbenchStore.getState().openTabs[0].canGoBack, true);
  } finally {
    unsub();
  }
});
