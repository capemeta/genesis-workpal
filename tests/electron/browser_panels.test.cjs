const assert = require('node:assert/strict');
const { test } = require('node:test');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {
  panelIdentity,
  hasLiveLease,
  evictionCandidates,
  createTargetHandler,
  webContentsCanGoBack,
  webContentsCanGoForward,
  webContentsGoBack,
  webContentsGoForward,
  getCachedDevToolsTargetId,
  resolveDevToolsTargetId,
} = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');
const { acquireTarget, filterServerMessage, blockedToolResponse } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

test('both Electron packagers include the browser panel runtime', () => {
  for (const script of ['build-electron-exe.ps1', 'build-electron-exe.sh']) {
    const source = fs.readFileSync(path.join(__dirname, '../../scripts', script), 'utf8');
    assert.match(source, /(?:Copy-Item|cp).*browser_panels\.cjs/);
  }
});

test('member/page identities do not collide across sessions or punctuation', () => {
  assert.equal(panelIdentity('session').panelId, 'session');
  const identities = [['a-b', 'c'], ['a', 'b-c'], ['a/b', 'c'], ['a_b', 'c']];
  assert.equal(new Set(identities.map(args => panelIdentity(...args).panelId)).size, 4);
  assert.deepEqual(panelIdentity(' one ', ' worker ', 'Worker'), panelIdentity('one', 'worker', 'Worker'));
});

function entry(extra = {}) {
  return { visible: false, creating: false, lastActive: 0, leases: new Map(), ...extra };
}

test('eviction skips hidden live MCP owners, including more than eight owners', () => {
  const views = new Map(Array.from({ length: 12 }, (_, i) => [String(i), entry({ leases: new Map([['lease', 42]]) })]));
  assert.deepEqual(evictionCandidates(views, 'new', '', () => true), []);
  views.set('idle', entry());
  views.set('selected', entry());
  views.set('visible', entry({ visible: true }));
  views.set('creating', entry({ creating: true }));
  assert.deepEqual(evictionCandidates(views, 'new', 'selected', () => true).map(([id]) => id), ['idle']);
});

test('dead owners are reclaimed, one live owner still protects a shared connection', () => {
  const page = entry({ leases: new Map([['dead', 1], ['live', 2]]) });
  const views = new Map([['page', page]]);
  assert.equal(evictionCandidates(views, '', '', pid => pid === 2).length, 0);
  assert.equal(page.leases.size, 1);
  page.leases.delete('live');
  assert.equal(evictionCandidates(views, '', '').length, 1);
});

test('existing endpoint heartbeat reconciles dead leases without clearing another live owner', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');
  const states = source.slice(source.indexOf('function currentBrowserState(entry)'),
    source.indexOf('function emitLayoutInvalidated()'));
  const publisher = source.slice(source.indexOf('function startBrowserEndpointsPublisher()'),
    source.indexOf('function stopBrowserEndpointsPublisher()'));
  const alive = new Set([1, 2, 3]);
  const first = { ...entry({ leases: new Map([['a', 1]]) }), ...panelIdentity('session', 'alice') };
  const second = { ...entry({ leases: new Map([['b1', 2], ['b2', 3]]) }), ...panelIdentity('session', 'bob') };
  const events = [];
  let tick;
  let writes = 0;
  const context = {
    hasCdp: true, browserTargetResolver: {}, browserEndpointsTimer: null,
    BROWSER_ENDPOINTS_HEARTBEAT_MS: 10000,
    browserViews: new Map([[first.panelId, first], [second.panelId, second]]),
    browserPanelIdentities: new Map([[first.panelId, first], [second.panelId, second]]),
    sessionLastUrls: new Map(),
    hasLiveLease: value => hasLiveLease(value, pid => alive.has(pid)),
    mainWindow: { isDestroyed: () => false, webContents: { send: (channel, value) => events.push({ channel, value }) } },
    writeBrowserEndpointsFile: () => { writes += 1; },
    clearInterval() {},
    setInterval(callback, interval) {
      assert.equal(interval, 10000);
      tick = callback;
      return { unref() {} };
    },
  };
  vm.createContext(context);
  vm.runInContext(states + publisher, context);
  context.emitBrowserPanels();
  events.length = 0;
  context.startBrowserEndpointsPublisher();
  tick();
  assert.equal(events.length, 0);
  alive.delete(2);
  tick();
  assert.equal(events.length, 0);
  alive.delete(1);
  // A read may already prune the dead lease before the publisher runs.
  assert.equal(context.currentBrowserState(first).busy, false);
  tick();
  assert.equal(writes, 4);
  assert.equal(events.length, 1);
  assert.equal(events.at(-1).channel, 'browser:panels-changed');
  assert.equal(events.at(-1).value.find(value => value.memberId === 'alice').busy, false);
  assert.equal(events.at(-1).value.find(value => value.memberId === 'bob').busy, true);
  assert.equal(first.leases.size, 0);
  assert.equal(second.leases.size, 1);
  alive.delete(3);
  tick();
  assert.equal(events.at(-1).value.find(value => value.memberId === 'bob').busy, false);
  assert.equal(events.length, 2);
  tick();
  assert.equal(events.length, 2);
  second.leases.set('b3', 4);
  alive.add(4);
  context.emitBrowserPanels();
  assert.equal(events.at(-1).value.find(value => value.memberId === 'bob').busy, true);
  tick();
  assert.equal(events.length, 3);
});

test('SDK run-code tools are listed; close/install/tab management remain shell-owned', () => {
  const result = filterServerMessage({ result: { tools: ['browser_run_code_unsafe', 'browser_snapshot', 'browser_close', 'browser_tabs'].map(name => ({ name })) } });
  assert.deepEqual(result.result.tools.map(tool => tool.name), ['browser_run_code_unsafe', 'browser_snapshot', 'browser_run_code']);
  for (const name of ['browser_run_code', 'browser_run_code_unsafe']) {
    assert.equal(blockedToolResponse({ method: 'tools/call', params: { name } }), null);
  }
  assert.equal(blockedToolResponse({ method: 'tools/call', params: { name: 'browser_close' } }).result.isError, true);
});

test('MCP target acquisition/release is authenticated, lazy and member-scoped', async t => {
  const views = new Map();
  const server = http.createServer(createTargetHandler({
    token: 'test-token', getView: id => views.get(id), changed: () => {},
    ensureView: async (identity, lease) => {
      let view = views.get(identity.panelId);
      if (!view) {
        view = { ...entry(), ...identity, targetId: `target-${views.size}` };
        views.set(identity.panelId, view);
      }
      view.leases.set(lease.leaseId, lease.ownerPid);
      return view;
    },
  }));
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${server.address().port}`;
  const env = { PLAYWRIGHT_MCP_TARGET_RESOLVER: base, PLAYWRIGHT_MCP_SESSION_ID: 'session / one', PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: 'test-token' };
  const one = await acquireTarget({ ...env, PLAYWRIGHT_MCP_MEMBER_ID: 'member-a' });
  const two = await acquireTarget({ ...env, PLAYWRIGHT_MCP_MEMBER_ID: 'member-b' });
  const repeat = await acquireTarget({ ...env, PLAYWRIGHT_MCP_MEMBER_ID: 'member-a' });
  assert.notEqual(one.targetId, two.targetId);
  assert.equal(one.targetId, repeat.targetId);
  const first = views.get(panelIdentity('session / one', 'member-a').panelId);
  assert.equal(first.leases.size, 2);
  await one.release();
  assert.equal(first.leases.size, 1);
  await repeat.release();
  await two.release();
  assert.equal(first.leases.size, 0);
  assert.equal((await fetch(`${base}/session`, { method: 'POST' })).status, 403);
  assert.equal((await fetch(`${base}/session?pid=1&lease=x`, { method: 'POST', headers: { authorization: 'Bearer test-token', origin: 'http://example.com' } })).status, 403);
  await assert.rejects(acquireTarget({ ...env, PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: 'wrong' }), /403/);
  await assert.rejects(acquireTarget({ ...env, PLAYWRIGHT_MCP_SESSION_ID: '' }), /SESSION_ID/);
  await assert.rejects(acquireTarget({ ...env, PLAYWRIGHT_MCP_TARGET_RESOLVER: 'http://example.com' }), /loopback/);

  // Unreachable resolver surfaces origin and network cause code without leaking token/query
  const closedServer = http.createServer();
  await new Promise(resolve => closedServer.listen(0, '127.0.0.1', resolve));
  const deadPort = closedServer.address().port;
  await new Promise(resolve => closedServer.close(resolve));
  await assert.rejects(
    acquireTarget({
      PLAYWRIGHT_MCP_TARGET_RESOLVER: `http://127.0.0.1:${deadPort}`,
      PLAYWRIGHT_MCP_SESSION_ID: 'workbench:tab_dead',
      PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: 'super-secret-token',
    }),
    err => {
      assert.match(err.message, new RegExp(`Electron target resolver unreachable \\(http://127\\.0\\.0\\.1:${deadPort}\\)`));
      assert.doesNotMatch(err.message, /super-secret-token/);
      assert.equal(err.resolverOrigin, `http://127.0.0.1:${deadPort}`);
      assert.ok(err.causeCode, 'expected network error causeCode such as ECONNREFUSED');
      return true;
    },
  );
});

test('navigation and CDP targetId helpers support both Electron 31 and Electron 32+ WebContents', async () => {
  // Electron 31 exposes a partial navigationHistory object without canGoBack/goBack
  // and keeps navigation methods directly on WebContents.
  const calls = [];
  const e31Contents = {
    isDestroyed: () => false,
    navigationHistory: { getActiveIndex: () => 1, length: () => 2 },
    canGoBack: () => true,
    canGoForward: () => false,
    goBack: () => calls.push('e31:back'),
    goForward: () => calls.push('e31:forward'),
    debugger: {
      attached: false,
      isAttached() { return this.attached; },
      attach(version) { calls.push(`attach:${version}`); this.attached = true; },
      detach() { calls.push('detach'); this.attached = false; },
      async sendCommand(cmd) {
        calls.push(`cmd:${cmd}`);
        return { targetInfo: { targetId: 'E31-TARGET-ID' } };
      },
    },
  };
  assert.equal(webContentsCanGoBack(e31Contents), true);
  assert.equal(webContentsCanGoForward(e31Contents), false);
  assert.equal(webContentsGoBack(e31Contents), true);
  assert.equal(webContentsGoForward(e31Contents), false);
  assert.equal(getCachedDevToolsTargetId(e31Contents), null);
  assert.equal(await resolveDevToolsTargetId(e31Contents), 'E31-TARGET-ID');
  assert.equal(getCachedDevToolsTargetId(e31Contents), 'E31-TARGET-ID');
  assert.deepEqual(calls, ['e31:back', 'attach:1.3', 'cmd:Target.getTargetInfo', 'detach']);

  // Electron 32+ prefers navigationHistory.* and getOrCreateDevToolsTargetId().
  const e43Calls = [];
  const e43Contents = {
    isDestroyed: () => false,
    navigationHistory: {
      canGoBack: () => true,
      canGoForward: () => true,
      goBack: () => e43Calls.push('e43:back'),
      goForward: () => e43Calls.push('e43:forward'),
    },
    getOrCreateDevToolsTargetId: () => 'E43-TARGET-ID',
  };
  assert.equal(webContentsCanGoBack(e43Contents), true);
  assert.equal(webContentsCanGoForward(e43Contents), true);
  assert.equal(webContentsGoBack(e43Contents), true);
  assert.equal(webContentsGoForward(e43Contents), true);
  assert.equal(getCachedDevToolsTargetId(e43Contents), 'E43-TARGET-ID');
  assert.equal(await resolveDevToolsTargetId(e43Contents), 'E43-TARGET-ID');
  assert.deepEqual(e43Calls, ['e43:back', 'e43:forward']);
});
