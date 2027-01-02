'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { extractVisibleTable } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
const {
  WORKBENCH_PARTITION,
  SESSION_COOKIE_TTL_SECONDS,
  buildPersistentCookieDetails,
  createWorkbenchViews,
  parseSafeWebUrl,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

function recordedBatch(script, events, documentId = 'd'.repeat(32)) {
  const [recording] = JSON.parse(script.slice(script.lastIndexOf('(...[') + 4, script.lastIndexOf(', function testAttributes')));
  const hints = { 1: { tag: 'button', textExact: 'Find' } };
  return { recording, documentId, hints, seq: events.length, events: events.map((e, i) =>
    ({ seq: i + 1, control: 1, time: e.timestamp, kind: e.kind })) };
}

function createElectronMocks() {
  const childViews = new Set();
  const ownerListeners = new Map();
  const owner = {
    isDestroyed: () => false,
    contentView: {
      addChildView: v => childViews.add(v),
      removeChildView: v => childViews.delete(v),
    },
    once: (evt, fn) => ownerListeners.set(evt, fn),
  };

  class FakeBaseWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      this.visible = false;
      this.children = new Set();
      this.listeners = new Map();
      this.contentView = {
        addChildView: v => this.children.add(v),
        removeChildView: v => this.children.delete(v),
      };
    }
    setMenuBarVisibility() {}
    isDestroyed() { return this.destroyed; }
    isMinimized() { return false; }
    restore() {}
    show() { this.visible = true; }
    hide() { this.visible = false; }
    focus() {}
    getContentBounds() { return { width: 1200, height: 800 }; }
    on(evt, fn) { this.listeners.set(evt, fn); }
    destroy() { this.destroyed = true; }
  }

  class FakeWebContentsView {
    constructor(opts) {
      this.opts = opts;
      this.bounds = null;
      this.visible = false;
      this.closed = false;
      this.url = '';
      this.listeners = new Map();
      this.executedScripts = [];
      this.executeResult = { appliedCount: 1, matchedIds: ['gf-1'], skipped: [], snapshot: [{ fieldId: 'gf-1', isChecked: false, prevValue: '' }], submitGuardHighlighted: 1 };
      this.webContents = {
        isDestroyed: () => this.closed,
        getURL: () => this.url,
        isLoadingMainFrame: () => false,
        getTitle: () => 'Mock Page',
        getOrCreateDevToolsTargetId: () => `target-${this.url || 'mock'}`,
        loadURL: async u => { this.url = u; },
        reload: () => {},
        focus: () => {},
        close: () => { this.closed = true; },
        setWindowOpenHandler: () => {},
        capturePage: async () => ({ isEmpty: () => false, toDataURL: () => 'data:image/png;base64,AAA' }),
        executeJavaScript: async script => {
          this.executedScripts.push(script);
          if (typeof this.executeResult === 'function') return this.executeResult(script);
          return this.executeResult;
        },
        executeJavaScriptInIsolatedWorld: async (worldId, scripts) => {
          assert.ok(worldId > 999);
          return this.webContents.executeJavaScript(scripts[0].code);
        },
        navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack: () => {}, goForward: () => {} },
        on: (evt, fn) => this.listeners.set(evt, fn),
      };
    }
    setBounds(rect) { this.bounds = rect; }
    getBounds() { return this.bounds; }
    setVisible(v) { this.visible = v; }
  }

  let clearedStorage = 0;
  let clearedCache = 0;
  const session = {
    fromPartition: partition => ({
      partition,
      clearStorageData: async () => { clearedStorage += 1; },
      clearCache: async () => { clearedCache += 1; },
    }),
  };

  const openedExternal = [];
  const shell = { openExternal: async u => { openedExternal.push(u); } };

  return {
    owner,
    childViews,
    FakeBaseWindow,
    FakeWebContentsView,
    session,
    shell,
    openedExternal,
    getClearedCounts: () => ({ clearedStorage, clearedCache }),
  };
}

test('both Windows and macOS Electron packagers include workbench_views.cjs and workbench_session_preload.cjs', () => {
  for (const script of ['build-electron-exe.ps1', 'build-electron-exe.sh']) {
    const source = fs.readFileSync(path.join(__dirname, '../../scripts', script), 'utf8');
    assert.match(source, /(?:Copy-Item|cp).*workbench_views\.cjs/);
    assert.match(source, /workbench_views\.cjs/);
    assert.match(source, /(?:Copy-Item|cp).*workbench_session_preload\.cjs/);
    assert.match(source, /workbench_session_preload\.cjs/);
  }
});

test('parseSafeWebUrl rejects non-http protocols and embedded credentials', () => {
  assert.equal(parseSafeWebUrl('https://oa.corp.example/home').href, 'https://oa.corp.example/home');
  assert.throws(() => parseSafeWebUrl('javascript:alert(1)'));
  assert.throws(() => parseSafeWebUrl('file:///etc/passwd'));
  assert.throws(() => parseSafeWebUrl('https://admin:123@oa.corp.example'));
});

test('a classic HTML table can expose column headers in its first body row', () => {
  const element = props => ({ getClientRects: () => [1], ...props });
  const cell = (tagName, innerText) => element({ tagName, innerText, rowSpan: 1, colSpan: 1 });
  const heading = element({ cells: [cell('TH', '业务类型'), cell('TH', '预约时间')] });
  const record = element({ cells: [cell('TD', '行政许可'), cell('TD', '2025-03-26 14:00')], matches: () => false });
  const table = element({ tHead: null, tBodies: [{ rows: [heading, record] }], rows: [heading, record], querySelector: () => null });
  const url = 'https://local.example.test/reservations?page=2';
  const args = { index: 1, expectedUrl: url, expectedHeaders: [], requireUniqueTable: true };
  const output = vm.runInNewContext(`(${extractVisibleTable.toString()})(args)`, {
    args, window: { location: { href: url } }, document: { querySelectorAll: selector => selector === 'table' ? [table] : [] },
    getComputedStyle: () => ({ visibility: 'visible' }),
  });
  assert.deepEqual(JSON.parse(JSON.stringify(output)), {
    pagination: { page: 1, table: 1, hasNext: false, numbered: false },
    columns: ['业务类型', '预约时间'],
    records: [{ 业务类型: '行政许可', 预约时间: '2025-03-26 14:00' }],
  });
  const otherHeading = element({ cells: [cell('TH', '产品'), cell('TH', '价格')] });
  const otherTable = element({ tHead: null, tBodies: [{ rows: [otherHeading] }], rows: [otherHeading], querySelector: () => null });
  const selected = vm.runInNewContext(`(${extractVisibleTable.toString()})(args)`, {
    args: { ...args, expectedHeaders: ['预约时间'] },
    window: { location: { href: url } }, document: { querySelectorAll: selector => selector === 'table' ? [otherTable, table] : [] },
    getComputedStyle: () => ({ visibility: 'visible' }),
  });
  assert.deepEqual(JSON.parse(JSON.stringify(selected)), { ...JSON.parse(JSON.stringify(output)),
    pagination: { ...JSON.parse(JSON.stringify(output.pagination)), table: 2 } });
});

test('an unlabelled select-all checkbox does not invalidate labelled data columns', () => {
  const cell = (innerText, checkbox = false) => ({
    innerText, rowSpan: 1, colSpan: 1, getClientRects: () => [1],
    querySelector: () => checkbox ? {} : null,
  });
  const row = cells => ({ cells, getClientRects: () => [1], matches: () => false });
  const heading = row([cell('', true), cell('业务类型'), cell('预约时间')]);
  const record = row([cell('', true), cell('行政许可'), cell('2025-03-26')]);
  const table = {
    tHead: { rows: [heading] }, tBodies: [{ rows: [record] }], querySelector: () => null,
    getClientRects: () => [1],
  };
  const url = 'https://local.example.test/reservations';
  const result = () => vm.runInNewContext(`(${extractVisibleTable.toString()})(args)`, {
    args: { index: 1, expectedUrl: url, expectedHeaders: [], requireUniqueTable: true },
    window: { location: { href: url } }, document: { querySelectorAll: selector => selector === 'table' ? [table] : [] },
    getComputedStyle: () => ({ visibility: 'visible' }),
  });
  assert.deepEqual(JSON.parse(JSON.stringify(result())), {
    pagination: { page: 1, table: 1, hasNext: false, numbered: false },
    columns: ['业务类型', '预约时间'],
    records: [{ 业务类型: '行政许可', 预约时间: '2025-03-26' }],
  });
  record.cells[0].innerText = '未命名业务数据';
  assert.equal(result().error, 'TABLE_HEADERS_UNSUPPORTED');
});

test('explicit prefill uses one snapshot, rejects a changed document and refuses duplicate field IDs', async () => {
  const mocks = createElectronMocks();
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow, WebContentsView: mocks.FakeWebContentsView, session: mocks.session,
    shell: mocks.shell, getOwner: () => mocks.owner, getIcon: () => undefined,
  });
  await wb.open('form', 'https://local.example.test/form', 'Form', { embedded: true });
  const view = [...mocks.childViews][0];
  let applied = 0;
  view.executeResult = script => {
    if (script.includes('const SAFE_FORM_BTN_RE')) {
      return {
        url: view.url,
        documentTimeOrigin: 1,
        forms: [{ fieldId: 'gf-1', name: 'customer', inputType: 'text', currentValue: '' }],
        interactiveElements: [],
      };
    }
    if (script.includes('guardedFields')) {
      if (script.endsWith(', true)')) return { matchedIds: ['gf-1'], skipped: [] };
      applied += 1;
      return { appliedCount: 1, matchedIds: ['gf-1'], skipped: [], snapshot: [], submitGuardHighlighted: 1 };
    }
    return {};
  };
  const first = await wb.inspectPage('form');
  const items = [{ fieldId: 'gf-1', value: 'test customer' }];
  assert.ok(first.fillGuard);
  await assert.rejects(wb.applyFillPlan('form', [...items, ...items], 'guided_auto', first.fillGuard), /FILL_PLAN_STALE/);
  assert.equal(applied, 0);
  assert.equal((await wb.applyFillPlan('form', items, 'guided_auto', first.fillGuard)).appliedCount, 1);
  await assert.rejects(wb.applyFillPlan('form', items, 'guided_auto', first.fillGuard), /FILL_PLAN_STALE/);
  const second = await wb.inspectPage('form');
  view.listeners.get('did-start-navigation')();
  await assert.rejects(wb.applyFillPlan('form', items, 'guided_auto', second.fillGuard), /FILL_PLAN_STALE/);
  assert.equal(applied, 1);
});

test('workbench leases an exact tab and keeps application identity separate', async () => {
  const mocks = createElectronMocks();
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow, WebContentsView: mocks.FakeWebContentsView, session: mocks.session,
    shell: mocks.shell, getOwner: () => mocks.owner, getIcon: () => undefined,
  });
  const first = await wb.open('tab_a', 'https://corp.example/a', 'Orders', { appId: 'orders' });
  const second = await wb.open('tab_b', 'https://corp.example/b', 'Orders', { appId: 'orders' });
  const temporary = await wb.open('tab_temp', 'https://corp.example/temp', '', { appId: null, sandbox: true });
  assert.notEqual(first.tabId, second.tabId);
  assert.equal(first.appId, second.appId);
  assert.equal(temporary.appId, null);
  const lease = { leaseId: 'tab-b-lease', ownerPid: process.pid };
  assert.equal(wb.acquireMcpTarget('orders', lease), null);
  assert.equal(wb.acquireMcpTarget(second.tabId, { ...lease, expectedAppId: 'customers' }), null);
  assert.equal(wb.acquireMcpTarget(temporary.tabId, { ...lease, expectedAppId: 'orders' }), null);
  const selected = wb.acquireMcpTarget(second.tabId, { ...lease, expectedAppId: 'orders' });
  assert.equal(selected.targetId, 'target-https://corp.example/b');
  await assert.rejects(wb.navigate(first.tabId, 'https://other.example/'), /temporary tab/);
  await wb.navigate(first.tabId, 'https://corp.example/a?page=2');
  assert.equal(wb.getCdpTargetId(second.tabId).url, 'https://corp.example/b');
  wb.close(first.tabId);
  assert.equal(wb.acquireMcpTarget(first.tabId, { ...lease, expectedAppId: 'orders', autoOpen: true }), null);
});

test('workbench views support embedded viewport, popout/dock, thumbnail, and logout cleanup', async () => {
  const mocks = createElectronMocks();
  const stateEvents = [];
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: mocks.FakeWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
    getIcon: () => undefined,
    onStateChanged: s => stateEvents.push(s),
  });

  assert.equal(wb.WORKBENCH_PARTITION, WORKBENCH_PARTITION);

  // Open org app embedded and set viewport.
  const opened = await wb.open('oa', 'https://oa.corp.example', 'OA 审批', { embedded: true, source: 'org' });
  assert.equal(opened.tabId, 'oa');
  assert.equal(opened.embedded, true);
  assert.equal(wb.setViewport('oa', { x: 80, y: 90, width: 900, height: 600 }, false), true);

  // Capture thumbnail and hideAll for overlay avoidance.
  const thumb = await wb.captureThumbnail('oa');
  assert.equal(thumb, 'data:image/png;base64,AAA');
  assert.equal(wb.hideAllEmbedded(), true);

  // Popout to standalone window and dock back without losing tab.
  assert.equal(wb.popout('oa'), true);
  assert.equal(wb.listTabs().find(t => t.tabId === 'oa').embedded, false);
  assert.equal(wb.dock('oa'), true);
  assert.equal(wb.listTabs().find(t => t.tabId === 'oa').embedded, true);

  // Personal tabs also hold live DOM, session storage and cached API responses.
  await wb.open('personal-1', 'https://notes.example.com', '我的笔记', { embedded: true, source: 'personal' });
  await wb.clearSessionData();
  assert.ok(stateEvents.some(e => e.tabId === 'oa' && e.closed === true));
  const remaining = wb.listTabs();
  assert.deepEqual(remaining, []);
  assert.deepEqual(mocks.getClearedCounts(), { clearedStorage: 1, clearedCache: 1 });
});

test('workbench views hibernate oldest background embedded tabs past MAX_LIVE_VIEWS', async () => {
  const mocks = createElectronMocks();
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: mocks.FakeWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  for (let i = 1; i <= 7; i += 1) {
    await wb.open(`tab-${i}`, `https://app${i}.example.com`, `App ${i}`, { embedded: true });
    wb.setViewport(`tab-${i}`, { x: 0, y: 0, width: 800, height: 600 }, false);
  }
  const tabs = wb.listTabs();
  const liveCount = tabs.filter(t => !t.hibernated).length;
  assert.ok(liveCount <= 5, `expected <= 5 live views, got ${liveCount}`);
});

test('workbench views expose CDP target, reject read_only fill, and support applyFillPlan + undoLastFill', async () => {
  const mocks = createElectronMocks();
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: mocks.FakeWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  await wb.open('crm', 'https://crm.corp.example/order', 'CRM 报单', { embedded: true, source: 'org' });

  // CDP Target exposure for both renderer status and target_mcp_wrapper resolver.
  const cdp = wb.getCdpTargetId('crm');
  assert.equal(cdp.tabId, 'crm');
  assert.equal(cdp.targetId, 'target-https://crm.corp.example/order');
  const leaseTarget = wb.acquireMcpTarget('crm', { leaseId: 'lease-1', ownerPid: process.pid });
  assert.equal(wb.acquireMcpTarget('crm', { leaseId: 'other-mcp', ownerPid: process.pid }), null);
  assert.equal(wb.acquireLease('crm', { leaseId: 'other-agent' }).ok, false);
  assert.equal(leaseTarget.targetId, 'target-https://crm.corp.example/order');
  assert.equal(wb.getMcpTarget('crm').leases.get('lease-1'), process.pid);

  // Hard-reject applyFillPlan in read_only mode.
  await assert.rejects(
    () => wb.applyFillPlan('crm', [{ fieldId: 'gf-1', value: '张三' }], 'read_only'),
    /READ_ONLY_POLICY_BLOCKED/,
  );

  // Execute applyFillPlan in guided_auto mode and push undo snapshot.
  const applied = await wb.applyFillPlan(
    'crm',
    [{ fieldId: 'gf-1', value: '启元科技有限公司', sourceReason: '合同.docx' }],
    'guided_auto',
  );
  assert.equal(applied.appliedCount, 1);
  assert.equal(applied.undoAvailable, true);
  assert.equal(applied.submitGuardHighlighted, 1);

  // Undo restores snapshot and empties stack.
  const undone = await wb.undoLastFill('crm');
  assert.equal(undone.undoAvailable, false);
});

test('workbench views inspect/fill across cross-origin framesInSubtree, capture visual fallback, and record skills', async () => {
  const mocks = createElectronMocks();
  const selectionEvents = [];
  const menuTemplates = [];
  const fakeMenu = {
    buildFromTemplate: tpl => {
      menuTemplates.push(tpl);
      return { popup: () => {} };
    },
  };

  class MultiFrameView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      this.frame0Calls = 0;
      this.frame1Calls = 0;
      const frame0 = {
        executeJavaScript: async script => {
          this.frame0Calls += 1;
          if (script.includes('__workpalTeachingV3')) return recordedBatch(script, [{ kind: 'input', timestamp: 100 }]);
          if (script.includes('genesis-ai-filled') && script.includes('matchedIds')) {
            return { appliedCount: 1, skipped: [], matchedIds: ['gf-f0-1'], snapshot: [{ fieldId: 'gf-f0-1', prevValue: '' }], submitGuardHighlighted: 0 };
          }
          if (script.includes('canvasCount')) {
            return {
              url: 'https://erp.corp.example/main',
              title: 'ERP 主页',
              textExcerpt: '主页面',
              forms: [],
              submitButtons: [],
              passwordFieldCount: 0,
              canvasCount: 1,
              hasRichText: false,
            };
          }
          return 1;
        },
      };
      const frame1 = {
        executeJavaScript: async script => {
          this.frame1Calls += 1;
          if (script.includes('__workpalTeachingV3')) return recordedBatch(script, [{ kind: 'click', timestamp: 200 }]);
          if (script.includes('genesis-ai-filled') && script.includes('matchedIds')) {
            return { appliedCount: 1, skipped: [], matchedIds: ['gf-f1-1'], snapshot: [{ fieldId: 'gf-f1-1', isContentEditable: true, prevValue: '' }], submitGuardHighlighted: 1 };
          }
          if (script.includes('canvasCount')) {
            return {
              url: 'https://iframe-vendor.other-origin.example/form',
              title: '子框架表单',
              textExcerpt: '跨源 iframe 内嵌表单正文',
              forms: [{ fieldId: 'gf-f1-1', tag: 'contenteditable', inputType: 'richtext', label: '审批备注' }],
              submitButtons: [{ buttonId: 'gs-f1-1', text: '提交审批', highRisk: true }],
              passwordFieldCount: 1,
              canvasCount: 0,
              hasRichText: true,
            };
          }
          return 1;
        },
      };
      this.webContents.mainFrame = frame0;
      frame0.framesInSubtree = [frame0, frame1];
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: MultiFrameView,
    session: mocks.session,
    shell: mocks.shell,
    Menu: fakeMenu,
    getOwner: () => mocks.owner,
    onSelectionAction: payload => selectionEvents.push(payload),
  });

  await wb.open('erp', 'https://erp.corp.example/main', 'ERP', { embedded: true, source: 'org' });

  // Inspect spans both main frame and cross-origin iframe, plus visual screenshot when requested.
  const snap = await wb.inspectPage('erp', { includeVisualFallback: true });
  assert.equal(snap.frameCount, 2);
  assert.equal(snap.canvasCount, 1);
  assert.equal(snap.hasRichText, true);
  assert.equal(snap.forms.length, 1);
  assert.equal(snap.forms[0].fieldId, 'gf-f1-1');
  assert.equal(snap.passwordFieldCount, 1);
  assert.equal(snap.screenshotDataUrl, 'data:image/png;base64,AAA');

  // Apply fill routes across both frames without false skipped items for cross-frame IDs.
  const filled = await wb.applyFillPlan(
    'erp',
    [
      { fieldId: 'gf-f0-1', value: '主框字段' },
      { fieldId: 'gf-f1-1', value: '跨源富文本备注' },
    ],
    'guided_auto',
  );
  assert.equal(filled.appliedCount, 2);
  assert.equal(filled.skipped.length, 0);
  assert.equal(filled.submitGuardHighlighted, 1);

  // Only main-frame actions are replayable, even when a child has the same control number.
  await wb.startRecording('erp');
  const status = await wb.getRecordingStatus('erp');
  assert.equal(status.recording, true);
  assert.equal(status.stepCount, 1);
  const stopped = await wb.stopRecording('erp', status.recordingId);
  assert.equal(stopped.steps.length, 1);
  assert.equal(stopped.steps[0].kind, 'input');
  assert.ok(stopped.gaps.some(gap => gap.reason === 'frame'));
});

test('Electron mainWindow routes external popups to system browser via shell.openExternal (RFC 8252)', () => {
  const mainSource = fs.readFileSync(
    path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'),
    'utf8',
  );
  assert.match(mainSource, /mainWindow\.webContents\.setWindowOpenHandler\(/);
  assert.match(mainSource, /shell\.openExternal\(target\.href\)/);
});



test('workbench views protect leased tabs from LRU eviction, enforce multi-tab locks, execute actions, and handle Esc interrupt', async () => {
  const mocks = createElectronMocks();
  const interrupts = [];
  const createdViews = [];

  class ActionView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      createdViews.push(this);
      const origExec = this.webContents.executeJavaScript.bind(this.webContents);
      this.webContents.executeJavaScript = async script => {
        if (script.includes('genesis-ai-click-aim')) {
          if (script.includes('"ga-f0-submit"') && script.includes('"approvalId":null')) {
            return { found: true, highRiskBlocked: true, targetText: '提交审批', elementId: 'ga-f0-submit' };
          }
          if (script.includes('"ga-f0-submit"') && script.includes('"approvalId":"')) {
            return { found: true, clicked: true, targetText: '提交审批', elementId: 'ga-f0-submit' };
          }
          if (script.includes('"ga-f0-agents"')) {
            return { found: true, clicked: true, targetText: '智能体', elementId: 'ga-f0-agents' };
          }
          return { found: false };
        }
        if (script.includes('__genesis_workbench_ai_active_ring__')) return true;
        if (script.includes('window.scrollBy')) return { scrollY: 560, scrollHeight: 1600 };
        return origExec(script);
      };
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: ActionView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
    onAutomationInterrupt: payload => interrupts.push(payload),
  });

  // Open 6 tabs while holding an active lease on app-0: app-0 must NOT be evicted by LRU.
  await wb.open('app-0', 'https://app0.example.com', 'App 0', { embedded: true });
  const leaseRes = wb.acquireLease('app-0', { leaseId: 'lease-active', mode: 'exclusive', ownerType: 'agent' });
  assert.equal(leaseRes.ok, true);

  for (let i = 1; i <= 5; i += 1) {
    await wb.open(`app-${i}`, `https://app${i}.example.com`, `App ${i}`, { embedded: true });
    wb.setViewport(`app-${i}`, { x: 0, y: 0, width: 900, height: 600 }, false);
  }
  const tabsAfter = wb.listTabs();
  assert.equal(tabsAfter.find(t => t.tabId === 'app-0').hibernated, false);
  assert.equal(tabsAfter.find(t => t.tabId === 'app-1').hibernated, true);

  // Atomic multi-tab lease rejects on conflict and leaves no partial locks.
  const conflict = wb.acquireMultiLease(
    [
      { tabId: 'app-2', mode: 'exclusive' },
      { tabId: 'app-0', mode: 'exclusive' },
    ],
    { leaseId: 'lease-other', ownerType: 'agent' },
  );
  assert.equal(conflict.ok, false);
  assert.equal(conflict.failedTabId, 'app-0');
  // app-2 must have been rolled back so a fresh lease succeeds.
  assert.equal(wb.acquireLease('app-2', { leaseId: 'lease-clean', mode: 'exclusive' }).ok, true);
  wb.releaseLease('app-2', 'lease-clean');
  wb.releaseLease('app-0', 'lease-active');

  // Auto-open background target for scheduled skill runner.
  const autoOpened = wb.acquireMcpTarget('bg-skill-app', {
    leaseId: 'lease-bg',
    ownerPid: process.pid,
    autoOpen: true,
    url: 'https://studio.corp.example/agents',
    title: 'Studio',
  });
  assert.ok(autoOpened && autoOpened.targetId.includes('studio.corp.example'));

  // executePageAction enforces read_only hard block and guided_auto real click + high-risk guard.
  await assert.rejects(
    () => wb.executePageAction('app-0', { type: 'click', elementId: 'ga-f0-agents' }, 'read_only'),
    /READ_ONLY_POLICY_BLOCKED/,
  );
  const clicked = await wb.executePageAction('app-0', { type: 'click', elementId: 'ga-f0-agents', label: '智能体' }, 'guided_auto');
  assert.equal(clicked.ok, true);
  assert.equal(clicked.status, 'executed');

  const blockedHighRisk = await wb.executePageAction('app-0', { type: 'click', elementId: 'ga-f0-submit' }, 'guided_auto');
  assert.equal(blockedHighRisk.ok, false);
  assert.equal(blockedHighRisk.status, 'requires_human_confirmation');

  assert.ok(blockedHighRisk.approvalGuard);
  const unbound = await wb.executePageAction(
    'app-0', { type: 'click', elementId: 'ga-f0-submit', humanApproved: true }, 'guided_auto',
  );
  assert.equal(unbound.status, 'approval_stale');
  const approvedHighRisk = await wb.executePageAction(
    'app-0',
    { type: 'click', elementId: 'ga-f0-submit', humanApproved: true, approvalGuard: blockedHighRisk.approvalGuard },
    'guided_auto',
  );
  assert.equal(approvedHighRisk.ok, true);

  // Domain allowlist rejects out-of-scope navigation.
  await assert.rejects(
    () =>
      wb.executePageAction(
        'app-0',
        { type: 'navigate', url: 'https://evil.example.com/phish', allowedOrigins: ['https://app0.example.com'] },
        'guided_auto',
      ),
    /ORIGIN_NOT_ALLOWED/,
  );

  // Main-process Esc interrupt fires when aiActive is true.
  await wb.setAiActiveVisual('app-0', true);
  const app0View = createdViews[0];
  const beforeInput = app0View.listeners.get('before-input-event');
  assert.equal(typeof beforeInput, 'function');
  beforeInput({}, { type: 'keyDown', key: 'Escape' });
  assert.equal(interrupts.length, 1);
  assert.equal(interrupts[0].tabId, 'app-0');
  assert.equal(interrupts[0].reason, 'escape_key');
});


test('workbench views enforce read-only API pagination gates (template required, allowlist pageParam, POST approval)', async () => {
  const mocks = createElectronMocks();
  class ApiView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      const origExec = this.webContents.executeJavaScript.bind(this.webContents);
      this.webContents.executeJavaScript = async script => {
        if (script.includes('__genesisApiTapInstalled')) return true;
        if (script.includes('requires_post_approval')) {
          if (script.includes('"api-post"') && script.includes(', false)')) {
            return { ok: false, status: 'requires_post_approval', method: 'POST', urlPath: '/api/query', pageParam: 'page', items: [], pagesFetched: 0 };
          }
          return { ok: true, status: 'completed', method: 'GET', urlPath: '/api/agents', pagesFetched: 2, totalCount: 3, items: [{ id: 1 }, { id: 2 }, { id: 3 }] };
        }
        if (script.includes('__genesisApiRing') && script.includes('sampleKeys')) {
          return [{ reqId: 'api-1', method: 'GET', urlPath: '/api/agents?page=1', status: 200, itemsPath: 'items', itemCount: 2, totalCount: 3, sampleKeys: ['id', 'name'] }];
        }
        return origExec(script);
      };
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: ApiView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });
  await wb.open('studio', 'http://127.0.0.1:8100/genesis-studio', 'Studio', { embedded: true });

  const listed = await wb.listCapturedApis('studio');
  assert.equal(listed.apis.length, 1);
  assert.equal(listed.apis[0].reqId, 'api-1');

  await assert.rejects(() => wb.fetchPaginatedApi('studio', {}), /TEMPLATE_REQUIRED/);
  await assert.rejects(
    () => wb.fetchPaginatedApi('studio', { templateReqId: 'api-1', pageParam: 'sql_inject' }),
    /INVALID_PAGE_PARAM/,
  );

  const postGate = await wb.fetchPaginatedApi('studio', { templateReqId: 'api-post', pageParam: 'page' });
  assert.equal(postGate.ok, false);
  assert.equal(postGate.status, 'requires_post_approval');

  const fetched = await wb.fetchPaginatedApi('studio', { templateReqId: 'api-1', pageParam: 'page', maxPages: 5 });
  assert.equal(fetched.ok, true);
  assert.equal(fetched.items.length, 3);
});


test('cross-page recording harvests before will-navigate, autoOpen wakes registered apps only, and logout clears all leases', async () => {
  const mocks = createElectronMocks();
  const createdViews = [];
  let currentPageSteps = [{ kind: 'click', tag: 'a', label: '智能体菜单', valuePreview: '', timestamp: 100 }];

  class NavRecordView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      createdViews.push(this);
      this.webContents.mainFrame = this.webContents;
      this.webContents.executeJavaScript = async script => {
        if (script.includes('__workpalTeachingV3')) {
          return recordedBatch(script, currentPageSteps, currentPageSteps[0]?.kind === 'input' ? 'c'.repeat(32) : 'b'.repeat(32));
        }
        return true;
      };
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: NavRecordView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  // 1) autoOpen only wakes registered catalog apps (never arbitrary unregistered IDs).
  wb.registerCatalogApps([{ app_id: 'crm-app', url: 'https://crm.corp.example/home', name: 'CRM' }]);
  assert.equal(wb.acquireMcpTarget('unregistered-app', { autoOpen: true, leaseId: 'l0', ownerPid: process.pid }), null);
  const woken = wb.acquireMcpTarget('crm-app', { autoOpen: true, leaseId: 'l1', ownerPid: process.pid });
  assert.ok(woken && woken.targetId);
  wb.releaseLease('crm-app', 'l1');

  // 2) Cross-page recording preserves Page 1 steps via will-navigate before Page 2 replaces DOM.
  const first = await wb.startRecording('crm-app');
  const view = createdViews[0];
  const willNavHandler = view.listeners.get('will-navigate');
  assert.equal(typeof willNavHandler, 'function');
  willNavHandler({}, 'https://crm.corp.example/page2');
  await new Promise(r => setTimeout(r, 20));
  // Simulate full page unload -> Page 2 only has its own new step.
  currentPageSteps = [{ kind: 'input', tag: 'input', label: '检索关键词', valuePreview: '华东', timestamp: 250 }];
  const stopped = await wb.stopRecording('crm-app', first.recordingId);
  assert.equal(stopped.steps.length, 2);
  assert.equal(stopped.steps[0].kind, 'click');
  assert.equal(stopped.steps[1].kind, 'input');
  assert.deepEqual(stopped.gaps, [{ after: 1, reason: 'navigation' }]);
  assert.equal(stopped.limitReached, false);

  // Manual reload at the same URL creates a new document. Keep the gap
  // without turning the native action into a reusable replay capability.
  currentPageSteps = [{ kind: 'click', label: 'Before', timestamp: 300 }];
  const manual = await wb.startRecording('crm-app');
  view.webContents.reload = () => {
    currentPageSteps = [{ kind: 'input', label: 'After', timestamp: 350 }];
  };
  assert.equal(wb.reload('crm-app'), true);
  const refreshed = await wb.stopRecording('crm-app', manual.recordingId);
  assert.deepEqual(refreshed.gaps, [{ after: 1, reason: 'navigation' }]);
  assert.deepEqual(refreshed.steps.map(step => step.kind), ['click', 'input']);
  assert.doesNotMatch(JSON.stringify(refreshed), /workbench_.*reload|operation_id|observation_id/);

  currentPageSteps = Array.from({ length: 241 }, (_, i) => ({
    kind: 'click', label: `Step ${i}`, timestamp: 1000 + i,
  }));
  const next = await wb.startRecording('crm-app');
  const limited = await wb.stopRecording('crm-app', next.recordingId);
  assert.equal(limited.steps.length, 240);
  assert.equal(limited.limitReached, true);

  // 3) clearSessionData revokes leases even on personal tabs.
  const lease = wb.acquireLease('crm-app', { leaseId: 'l-personal', mode: 'exclusive', ownerType: 'agent' });
  assert.equal(lease.ok, true);
  await wb.clearSessionData();
  const reacquired = wb.acquireLease('crm-app', { leaseId: 'l-after-logout', mode: 'exclusive', ownerType: 'agent' });
  assert.equal(reacquired.ok, false);
  assert.equal(reacquired.reason, 'TAB_NOT_FOUND');
});

test('smart auto-vision triggers for large canvas/PDF even with nav controls and respects disableAutoVisual', async () => {
  const mocks = createElectronMocks();
  class DashboardView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      this.webContents.executeJavaScript = async () => ({
        url: 'https://bi.corp.example/dashboard',
        title: '经营看板',
        textExcerpt: '导航 首页 报表 筛选器 今日概览',
        forms: [],
        submitButtons: [],
        interactiveElements: [{ elementId: 'ga-f0-1', tag: 'a', role: 'link', text: '首页', ariaLabel: '', href: '/', highRisk: false, inNav: true }],
        passwordFieldCount: 0,
        canvasCount: 1,
        largeCanvasCount: 1,
        hasEmbeddedPdf: false,
        hasRichText: false,
      });
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: DashboardView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  await wb.open('bi', 'https://bi.corp.example/dashboard', '经营看板', { embedded: true });

  // Auto-captures screenshot on large canvas even though interactive nav elements exist.
  const autoSnap = await wb.inspectPage('bi', {});
  assert.equal(autoSnap.screenshotDataUrl, 'data:image/png;base64,AAA');

  // Throttling option skips redundant auto-screenshot on unchanged page.
  const throttledSnap = await wb.inspectPage('bi', { disableAutoVisual: true });
  assert.equal(throttledSnap.screenshotDataUrl, null);
});

test('5D click matcher waits for async render, passes aria/container locators, and pickTargetElement captures & cancels cleanly', async () => {
  const mocks = createElectronMocks();
  let clickAttempts = 0;
  let pickerPollCalls = 0;
  let pickerReplayed = false;
  const capturedClickScripts = [];

  class RichClickAndPickView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      this.webContents.executeJavaScript = async script => {
        if (script.includes('__genesisPickerReplay') && script.includes('typeof fn === "function"')) {
          pickerReplayed = true;
          return true;
        }
        if (script.includes('ariaLabelHint') && script.includes('containerTextHint')) {
          capturedClickScripts.push(script);
          clickAttempts += 1;
          // Simulate SPA async render: first attempt not found, second attempt succeeds!
          if (clickAttempts === 1) return { found: false };
          return {
            found: true,
            clicked: true,
            targetText: '进入Kubernetes 知识图谱评测',
            elementId: 'ga-f0-9',
            locator: {
              role: 'button',
              testId: '',
              cssHint: 'button[aria-label="进入Kubernetes 知识图谱评测"]',
              ariaLabel: '进入Kubernetes 知识图谱评测',
              text: '进入',
              href: '/genesis-studio/kb/k8s',
              containerText: 'Kubernetes 知识图谱评测',
            },
          };
        }
        if (script.includes('__genesisPickerCleanup')) {
          return true;
        }
        if (script === 'window.__genesisPickerResult || null') {
          pickerPollCalls += 1;
          if (pickerPollCalls >= 2) {
            return {
              picked: true,
              label: '进入Kubernetes 知识图谱评测',
              locator: {
                role: 'button',
                name: '进入Kubernetes 知识图谱评测',
                text: '进入',
                aria_label: '进入Kubernetes 知识图谱评测',
                test_id: '',
                css_hint: 'button[aria-label="进入Kubernetes 知识图谱评测"]',
                href: '/genesis-studio/kb/k8s',
                container_text: 'Kubernetes 知识图谱评测',
              },
            };
          }
          return null;
        }
        return true;
      };
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: RichClickAndPickView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  await wb.open('studio', 'http://127.0.0.1:8100/genesis-studio/knowledge-base', '启元AI Studio', { embedded: true });

  // 1) Click action passes 5D locator fields & retries across SPA async delay.
  const res = await wb.executePageAction(
    'studio',
    {
      type: 'click',
      label: '进入Kubernetes 知识图谱评测',
      ariaLabel: '进入Kubernetes 知识图谱评测',
      text: '进入',
      containerText: 'Kubernetes 知识图谱评测',
      waitTimeoutMs: 1200,
    },
    'guided_auto',
  );
  assert.equal(res.ok, true);
  assert.equal(clickAttempts, 2);
  assert.equal(res.locator.ariaLabel, '进入Kubernetes 知识图谱评测');
  assert.equal(res.locator.containerText, 'Kubernetes 知识图谱评测');
  assert.ok(capturedClickScripts[0].includes('进入Kubernetes 知识图谱评测'));

  // Picking must never dispatch an action, even when an isolated host is unavailable.
  wb.setViewport('studio', { x: 0, y: 0, width: 900, height: 600 }, false);
  const picked = await wb.pickTargetElement('studio', { stepLabel: '进入Kubernetes 知识图谱评测', timeoutMs: 5000 });
  assert.equal(pickerReplayed, false);
  assert.equal(picked.ok, false);
  assert.equal(picked.reason, 'PICKER_UNAVAILABLE');

  // 3) cancelPickTarget cancels cleanly.
  assert.equal(await wb.cancelPickTarget('studio'), true);
});

test('inspectPage frame script executes cleanly on card DOM (no SECRET_RE ReferenceError) and prioritizes dialog/viewport controls', async () => {
  const mocks = createElectronMocks();

  class FakeElement {
    constructor({ tagName, text = '', className = '', attrs = {}, rect = { top: 100, bottom: 130, left: 20, right: 120, width: 100, height: 30 }, parent = null }) {
      this.tagName = tagName.toUpperCase();
      this.innerText = text;
      this.textContent = text;
      this.className = className;
      this.attrs = { ...attrs };
      this.id = attrs.id || '';
      this.disabled = false;
      this.parentElement = parent;
      this.children = [];
      this._rect = rect;
      if (parent) parent.children.push(this);
    }
    getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
    setAttribute(name, val) { this.attrs[name] = String(val); }
    getBoundingClientRect() { return this._rect; }
    matches(sel) {
      return sel.split(',').map(s => s.trim()).some(part => {
        if (!part) return false;
        if (part.startsWith('[') && part.endsWith(']')) {
          const inner = part.slice(1, -1);
          const eq = inner.indexOf('=');
          if (eq === -1) return this.getAttribute(inner) !== null;
          const k = inner.slice(0, eq).trim();
          const v = inner.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
          return this.getAttribute(k) === v;
        }
        if (part.startsWith('.')) {
          return this.className.split(/\s+/).includes(part.slice(1));
        }
        if (part.includes('[')) {
          const [tagPart, attrPart] = part.split('[');
          return this.tagName.toLowerCase() === tagPart.toLowerCase() && this.matches('[' + attrPart);
        }
        return this.tagName.toLowerCase() === part.toLowerCase();
      });
    }
    closest(sel) {
      let cur = this;
      while (cur) {
        if (cur.matches(sel)) return cur;
        cur = cur.parentElement;
      }
      return null;
    }
    querySelector(sel) {
      const stack = [...this.children];
      while (stack.length) {
        const node = stack.shift();
        if (node.matches(sel)) return node;
        stack.push(...node.children);
      }
      return null;
    }
    querySelectorAll(sel) {
      const out = [];
      const stack = [...this.children];
      while (stack.length) {
        const node = stack.shift();
        if (node.matches(sel)) out.push(node);
        stack.push(...node.children);
      }
      return out;
    }
  }

  // Build realistic enterprise page DOM with > 400 total controls BEFORE portal modal:
  // 70 nav links + 360 off-screen table buttons + 2 card buttons (1 secret heading) + 1 portal dialog at end of body.
  const body = new FakeElement({ tagName: 'body', text: '工作台系统正文' });
  const nav = new FakeElement({ tagName: 'nav', parent: body });
  const actionNodes = [];
  for (let i = 1; i <= 70; i += 1) {
    const a = new FakeElement({
      tagName: 'a',
      text: `导航菜单${i}`,
      attrs: { href: `/nav/${i}` },
      rect: { top: 20, bottom: 50, left: 10, right: 110, width: 100, height: 30 },
      parent: nav,
    });
    actionNodes.push(a);
  }
  const main = new FakeElement({ tagName: 'main', parent: body });
  for (let i = 1; i <= 360; i += 1) {
    const offBtn = new FakeElement({
      tagName: 'button',
      text: `折叠底部按钮${i}`,
      rect: { top: 1800 + i * 40, bottom: 1830 + i * 40, left: 20, right: 120, width: 100, height: 30 },
      parent: main,
    });
    actionNodes.push(offBtn);
  }
  const cardSpecs = [
    { heading: '智能体工作流A', btnText: '详情' },
    { heading: '密码口令管理', btnText: '查看' },
  ];
  for (const spec of cardSpecs) {
    const card = new FakeElement({ tagName: 'div', className: 'agent-card', parent: main });
    new FakeElement({ tagName: 'h3', text: spec.heading, parent: card });
    const btn = new FakeElement({
      tagName: 'button',
      text: spec.btnText,
      rect: { top: 260, bottom: 290, left: 200, right: 280, width: 80, height: 30 },
      parent: card,
    });
    actionNodes.push(btn);
  }
  const dialog = new FakeElement({ tagName: 'div', attrs: { role: 'dialog' }, parent: body });
  const dialogConfirm = new FakeElement({
    tagName: 'button',
    text: '弹窗下一步',
    rect: { top: 300, bottom: 336, left: 400, right: 500, width: 100, height: 36 },
    parent: dialog,
  });
  actionNodes.push(dialogConfirm);

  class RealScriptExecView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      const frame0 = {
        executeJavaScript: async script => {
          const fakeWindow = {
            innerWidth: 1280,
            innerHeight: 800,
            location: { href: 'https://erp.corp.example/list' },
            getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
          };
          const fakeDocument = {
            title: '企业中后台',
            body,
            documentElement: { clientWidth: 1280, clientHeight: 800 },
            querySelector: () => null,
            querySelectorAll: sel => {
              if (sel.includes('[role="dialog"]')) return [dialog];
              if (sel.includes('a, button, [role="button"]')) return actionNodes;
              return [];
            },
          };
          const sandbox = {
            window: fakeWindow,
            document: fakeDocument,
            HTMLElement: FakeElement,
            CSS: { escape: s => s },
          };
          return vm.runInNewContext(script, sandbox);
        },
      };
      const frame1 = {
        executeJavaScript: async () => ({
          url: 'https://iframe.corp.example/modal',
          title: '子框弹窗',
          textExcerpt: '子框内容',
          forms: [],
          submitButtons: [],
          interactiveElements: [
            { elementId: 'ga-f1-1', tag: 'button', role: 'button', text: '子框弹窗确认', ariaLabel: '', href: '', highRisk: false, inNav: false, _priorityTier: 0 },
          ],
          passwordFieldCount: 0,
          canvasCount: 0,
          largeCanvasCount: 0,
          hasEmbeddedPdf: false,
          hasRichText: false,
        }),
      };
      this.webContents.mainFrame = { framesInSubtree: [frame0, frame1] };
    }
  }

  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: RealScriptExecView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  await wb.open('erp-real', 'https://erp.corp.example/list', 'ERP', { embedded: true });
  const snap = await wb.inspectPage('erp-real', { disableAutoVisual: true });

  // Must not throw ReferenceError on card heading regex check and must cap at 80 controls.
  assert.equal(snap.interactiveElements.length, 80);
  // Internal _priorityTier must be stripped from returned objects.
  assert.equal(snap.interactiveElements.every(el => !('_priorityTier' in el)), true);

  // Dialog buttons (main frame + iframe) must be ranked FIRST ahead of 70 nav items and off-screen items.
  assert.equal(snap.interactiveElements[0].text, '弹窗下一步');
  assert.equal(snap.interactiveElements[1].text, '子框弹窗确认');

  // Card heading extracted cleanly for normal card, and redacted/omitted for secret heading.
  const normalCardBtn = snap.interactiveElements.find(el => el.text === '详情');
  const secretCardBtn = snap.interactiveElements.find(el => el.text === '查看');
  assert.ok(normalCardBtn);
  assert.equal(normalCardBtn.containerText, '智能体工作流A');
  assert.ok(secretCardBtn);
  assert.equal(secretCardBtn.containerText, undefined);
});

test('buildPersistentCookieDetails preserves hostOnly, domain, path, flags and ignores non-session cookies', () => {
  const now = 1_700_000_000;
  // Host-only session cookie (e.g., RuoYi Admin-Token): must omit `domain` so it stays host-only.
  const hostOnly = buildPersistentCookieDetails(
    {
      name: 'Admin-Token',
      value: 'jwt-abc',
      domain: 'cloudcertify.remoteinquest.com',
      hostOnly: true,
      path: '/',
      secure: true,
      httpOnly: false,
      session: true,
      sameSite: 'lax',
    },
    SESSION_COOKIE_TTL_SECONDS,
    now,
  );
  assert.equal(hostOnly.url, 'https://cloudcertify.remoteinquest.com/');
  assert.equal(hostOnly.name, 'Admin-Token');
  assert.equal(hostOnly.value, 'jwt-abc');
  assert.equal('domain' in hostOnly, false);
  assert.equal(hostOnly.expirationDate, now + SESSION_COOKIE_TTL_SECONDS);
  assert.equal(hostOnly.sameSite, 'lax');

  // Domain session cookie: must keep leading-dot domain.
  const domainCookie = buildPersistentCookieDetails(
    {
      name: 'JSESSIONID',
      value: 'sess-123',
      domain: '.corp.example',
      hostOnly: false,
      path: '/app',
      secure: false,
      httpOnly: true,
      session: true,
      sameSite: 'no_restriction',
    },
    3600,
    now,
  );
  assert.equal(domainCookie.url, 'http://corp.example/app');
  assert.equal(domainCookie.domain, '.corp.example');
  assert.equal(domainCookie.httpOnly, true);
  // SameSite=None without Secure must be dropped so Chromium does not reject the cookie.
  assert.equal('sameSite' in domainCookie, false);

  // Already persistent cookie must be ignored.
  assert.equal(
    buildPersistentCookieDetails({
      name: 'persist',
      value: '1',
      domain: 'corp.example',
      session: false,
    }),
    null,
  );
});

test('workbench session persistence promotes session cookies, flushes stores, and persists encrypted sessionStorage across restarts', async () => {
  const os = require('node:os');
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'wb-persist-'));
  try {
    const cookieListeners = new Map();
    const setCookies = [];
    let flushStoreCount = 0;
    let flushStorageDataCount = 0;
    let clearedStorage = 0;
    const partitionSessions = new Map();
    const getPartitionSession = partition => {
      if (!partitionSessions.has(partition)) {
        partitionSessions.set(partition, {
          partition,
          cookies: {
            on: (evt, fn) => cookieListeners.set(evt, fn),
            get: async () => [],
            set: async details => { setCookies.push(details); },
            flushStore: async () => { flushStoreCount += 1; },
          },
          flushStorageData: () => { flushStorageDataCount += 1; },
          clearStorageData: async () => { clearedStorage += 1; },
          clearCache: async () => {},
        });
      }
      return partitionSessions.get(partition);
    };

    // Fake safeStorage using reversible prefix so we verify disk bytes are not plaintext JSON.
    const fakeSafeStorage = {
      isEncryptionAvailable: () => true,
      encryptString: str => Buffer.from(`ENC:${Buffer.from(str, 'utf8').toString('base64')}`, 'utf8'),
      decryptString: buf => {
        const text = buf.toString('utf8');
        assert.ok(text.startsWith('ENC:'));
        return Buffer.from(text.slice(4), 'base64').toString('utf8');
      },
    };

    const mocks = createElectronMocks();
    const preloadPath = path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/workbench_session_preload.cjs');
    const wb1 = createWorkbenchViews({
      BaseWindow: mocks.FakeBaseWindow,
      WebContentsView: mocks.FakeWebContentsView,
      session: { fromPartition: getPartitionSession },
      shell: mocks.shell,
      safeStorage: fakeSafeStorage,
      getUserDataDir: () => tmpDir,
      sessionPreloadPath: preloadPath,
      getOwner: () => mocks.owner,
    });

    assert.equal(wb1.ensureSessionPersistence(), true);
    const onChanged = cookieListeners.get('changed');
    assert.equal(typeof onChanged, 'function');

    // Emit a RuoYi-style host-only session cookie -> must be promoted with expirationDate and no `domain`.
    onChanged(
      {},
      {
        name: 'Admin-Token',
        value: 'token-xyz',
        domain: 'cloudcertify.remoteinquest.com',
        hostOnly: true,
        path: '/',
        secure: true,
        httpOnly: false,
        session: true,
      },
      'explicit',
      false,
    );
    // Removed session cookie must NEVER be re-inserted.
    onChanged(
      {},
      {
        name: 'Admin-Token',
        value: 'token-xyz',
        domain: 'cloudcertify.remoteinquest.com',
        hostOnly: true,
        path: '/',
        secure: true,
        session: true,
      },
      'explicit',
      true,
    );
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(setCookies.length, 1);
    assert.equal(setCookies[0].name, 'Admin-Token');
    assert.equal('domain' in setCookies[0], false);
    assert.ok(setCookies[0].expirationDate > Math.floor(Date.now() / 1000));

    // Open a non-sandbox tab and a sandbox tab.
    await wb1.open('gov', 'https://cloudcertify.remoteinquest.com:8443/index', '政务协同', { embedded: true });
    await wb1.open('sbx', 'https://cloudcertify.remoteinquest.com:8443/index', '沙盒', { embedded: true, sandbox: true });
    const views = [...mocks.childViews];
    const govView = views[0];
    const sbxView = views[1];
    assert.equal(govView.opts.webPreferences.preload, preloadPath);
    assert.equal(sbxView.opts.webPreferences.preload, undefined);

    // Sandbox tab and cross-origin requests must be rejected.
    assert.equal(
      wb1.handleSessionStorageSave(sbxView.webContents, {
        origin: 'https://cloudcertify.remoteinquest.com:8443',
        entries: { token: 'bad' },
      }),
      false,
    );
    assert.equal(
      wb1.handleSessionStorageSave(govView.webContents, {
        origin: 'https://evil.example',
        entries: { token: 'bad' },
      }),
      false,
    );

    // Non-sandbox tab saves sessionStorage for its own origin.
    assert.equal(
      wb1.handleSessionStorageSave(govView.webContents, {
        origin: 'https://cloudcertify.remoteinquest.com:8443',
        entries: { token: 'sess-jwt-1', user: 'admin' },
      }),
      true,
    );

    // Flush before simulated restart.
    govView.executeResult = { token: 'sess-jwt-1', user: 'admin' };
    await wb1.flushSessionPersistence();
    assert.ok(flushStoreCount >= 1);
    assert.ok(flushStorageDataCount >= 1);

    const encPath = path.join(tmpDir, 'workbench-session-storage.enc');
    assert.equal(fs.existsSync(encPath), true);
    const rawDisk = fs.readFileSync(encPath, 'utf8');
    assert.equal(rawDisk.includes('sess-jwt-1'), false);

    // Simulate desktop restart: new createWorkbenchViews instance reads encrypted snapshot.
    const mocks2 = createElectronMocks();
    const wb2 = createWorkbenchViews({
      BaseWindow: mocks2.FakeBaseWindow,
      WebContentsView: mocks2.FakeWebContentsView,
      session: { fromPartition: getPartitionSession },
      shell: mocks2.shell,
      safeStorage: fakeSafeStorage,
      getUserDataDir: () => tmpDir,
      sessionPreloadPath: preloadPath,
      getOwner: () => mocks2.owner,
    });
    await wb2.open('gov', 'https://cloudcertify.remoteinquest.com:8443/index', '政务协同', { embedded: true });
    const govView2 = [...mocks2.childViews][0];
    const restored = wb2.handleSessionStorageLoad(govView2.webContents, 'https://cloudcertify.remoteinquest.com:8443');
    assert.deepEqual(restored, { token: 'sess-jwt-1', user: 'admin' });

    // Site logout clears sessionStorage -> must delete origin snapshot and not resurrect.
    assert.equal(
      wb2.handleSessionStorageSave(govView2.webContents, {
        origin: 'https://cloudcertify.remoteinquest.com:8443',
        entries: {},
      }),
      true,
    );
    assert.deepEqual(
      wb2.handleSessionStorageLoad(govView2.webContents, 'https://cloudcertify.remoteinquest.com:8443'),
      {},
    );

    // Re-populate and verify clearSessionData wipes both partition storage and encrypted snapshot file.
    govView2.executeResult = { token: 'temp' };
    wb2.handleSessionStorageSave(govView2.webContents, {
      origin: 'https://cloudcertify.remoteinquest.com:8443',
      entries: { token: 'temp' },
    });
    await wb2.flushSessionPersistence();
    assert.equal(fs.existsSync(encPath), true);
    await wb2.clearSessionData();
    assert.equal(clearedStorage, 1);
    assert.equal(fs.existsSync(encPath), false);
    assert.deepEqual(
      wb2.handleSessionStorageLoad(govView2.webContents, 'https://cloudcertify.remoteinquest.com:8443'),
      {},
    );
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('embedded View keeps full layout, captures the clipped viewport, and forwards focus/Alt+K events', async () => {
  const mocks = createElectronMocks();
  const clipHosts = [];
  class FakeView {
    constructor() {
      this.bounds = null;
      this.visible = false;
      this.children = new Set();
      clipHosts.push(this);
    }
    addChildView(v) { this.children.add(v); }
    removeChildView(v) { this.children.delete(v); }
    setBounds(rect) { this.bounds = rect; }
    getBounds() { return this.bounds; }
    setVisible(v) { this.visible = v; }
  }

  const focusEvents = [];
  const shortcutEvents = [];
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    View: FakeView,
    WebContentsView: mocks.FakeWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
    onViewFocused: p => focusEvents.push(p),
    onToggleDrawerShortcut: p => shortcutEvents.push(p),
  });

  await wb.open('gov', 'https://gov.example.test/list', '政务协同', { embedded: true });
  assert.equal(clipHosts.length, 1);
  const clipHost = clipHosts[0];
  const pageView = [...clipHost.children][0];
  assert.ok(pageView);
  const captureBounds = [];
  const capturePage = pageView.webContents.capturePage;
  pageView.webContents.capturePage = async bounds => {
    captureBounds.push(bounds);
    return capturePage();
  };

  // Overlay mode: visible area clipped to 986px while internal layout stays 1376px (100% full width).
  wb.setViewport(
    'gov',
    { x: 64, y: 102, width: 986, height: 700 },
    false,
    { layoutBounds: { width: 1376, height: 700 } },
  );
  assert.deepEqual(clipHost.bounds, { x: 64, y: 102, width: 986, height: 700 });
  assert.equal(clipHost.visible, true);
  assert.deepEqual(pageView.bounds, { x: 0, y: 0, width: 1376, height: 700 });
  assert.equal(pageView.visible, true);
  assert.equal(await wb.captureThumbnail('gov'), 'data:image/png;base64,AAA');
  assert.deepEqual(captureBounds, [{ x: 0, y: 0, width: 986, height: 700 }]);

  // Split mode: no layoutBounds -> internal width matches visible area.
  wb.setViewport('gov', { x: 64, y: 102, width: 986, height: 700 }, false);
  assert.deepEqual(clipHost.bounds, { x: 64, y: 102, width: 986, height: 700 });
  assert.deepEqual(pageView.bounds, { x: 0, y: 0, width: 986, height: 700 });
  assert.equal(await wb.captureThumbnail('gov'), 'data:image/png;base64,AAA');
  assert.equal(captureBounds[1], undefined);

  // Focus & mouseDown inside embedded view trigger onViewFocused; Alt+K triggers shortcut.
  pageView.listeners.get('focus')();
  let prevented = false;
  pageView.listeners.get('before-input-event')(
    { preventDefault: () => { prevented = true; } },
    { type: 'mouseDown' },
  );
  pageView.listeners.get('before-input-event')(
    { preventDefault: () => { prevented = true; } },
    { type: 'keyDown', key: 'k', alt: true, control: false, meta: false },
  );
  assert.equal(focusEvents.length, 2);
  assert.equal(shortcutEvents.length, 1);
  assert.equal(prevented, true);

  // hideAllEmbedded hides the clip host too.
  wb.hideAllEmbedded();
  assert.equal(clipHost.visible, false);
  assert.equal(pageView.visible, false);
});

test('closing a popped-out standalone window docks the live page back without closing the main tab', async () => {
  const mocks = createElectronMocks();
  const createdWindows = [];
  const createdViews = [];
  class TrackingBaseWindow extends mocks.FakeBaseWindow {
    constructor(opts) {
      super(opts);
      createdWindows.push(this);
    }
    simulateUserClose() {
      const closeHandler = this.listeners.get('close');
      let prevented = false;
      if (closeHandler) {
        closeHandler({ preventDefault: () => { prevented = true; } });
      }
      if (prevented) return false;
      // Electron destroys any child views still attached when the native window closes.
      for (const child of [...this.children]) {
        child.closed = true;
      }
      this.children.clear();
      this.destroyed = true;
      const closedHandler = this.listeners.get('closed');
      if (closedHandler) closedHandler();
      return true;
    }
  }
  class TrackingWebContentsView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      createdViews.push(this);
    }
  }

  const stateEvents = [];
  let ownerDestroyed = false;
  mocks.owner.isDestroyed = () => ownerDestroyed;

  const wb = createWorkbenchViews({
    BaseWindow: TrackingBaseWindow,
    WebContentsView: TrackingWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
    onStateChanged: s => stateEvents.push(s),
  });

  // Open two tabs: tab A stays embedded and visible, tab B pops out into a standalone window.
  await wb.open('tab-a', 'https://a.example.test/home', '应用 A', { embedded: true });
  wb.setViewport('tab-a', { x: 0, y: 0, width: 900, height: 600 }, false);
  await wb.open('tab-b', 'https://b.example.test/login', '政务数据协同平台', { embedded: true });
  const tabAView = createdViews[0];
  const tabBView = createdViews[1];

  assert.equal(wb.popout('tab-b'), true);
  assert.equal(createdWindows.length, 1);
  const firstStandalone = createdWindows[0];
  assert.equal(firstStandalone.children.has(tabBView), true);
  assert.equal(tabBView.visible, true);

  // User clicks the close button on the standalone window.
  stateEvents.length = 0;
  assert.equal(firstStandalone.simulateUserClose(), true);

  // Tab B must remain open (never emitted closed: true), re-embedded, hidden so it doesn't cover tab A,
  // and reusing the exact same live WebContentsView without destroying or reloading it.
  assert.equal(stateEvents.some(e => e.tabId === 'tab-b' && e.closed === true), false);
  const tabBState = wb.listTabs().find(t => t.tabId === 'tab-b');
  assert.ok(tabBState);
  assert.equal(tabBState.embedded, true);
  assert.equal(tabBState.visible, false);
  assert.equal(tabBState.hibernated, false);
  assert.equal(tabBView.closed, false);
  assert.equal(tabBView.visible, false);
  assert.equal(mocks.childViews.has(tabBView), true);
  assert.equal(tabAView.visible, true);

  // Switching to tab B in the main window shows the existing view without creating a new one.
  assert.equal(wb.setViewport('tab-b', { x: 10, y: 20, width: 960, height: 640 }, false), true);
  assert.equal(createdViews.length, 2);
  assert.equal(tabBView.visible, true);
  assert.equal(tabAView.visible, false);

  // Popping tab B out again creates a fresh standalone window around the same live view.
  assert.equal(wb.popout('tab-b'), true);
  assert.equal(createdWindows.length, 2);
  const secondStandalone = createdWindows[1];
  assert.equal(secondStandalone.children.has(tabBView), true);
  assert.equal(tabBView.visible, true);

  // Explicitly closing the tab via main-window tab close button closes both the tab and standalone window.
  stateEvents.length = 0;
  assert.equal(wb.close('tab-b'), true);
  assert.equal(secondStandalone.isDestroyed(), true);
  assert.equal(tabBView.closed, true);
  assert.equal(wb.listTabs().some(t => t.tabId === 'tab-b'), false);
  assert.equal(stateEvents.some(e => e.tabId === 'tab-b' && e.closed === true), true);

  // Opening directly with embedded: false creates a standalone window, and if main owner is already destroyed
  // when that standalone window closes, the tab cleans up normally.
  await wb.open('tab-c', 'https://c.example.test/app', '直开独立窗', { embedded: false });
  assert.equal(createdWindows.length, 3);
  const thirdStandalone = createdWindows[2];
  assert.equal(wb.listTabs().find(t => t.tabId === 'tab-c').embedded, false);
  ownerDestroyed = true;
  stateEvents.length = 0;
  assert.equal(thirdStandalone.simulateUserClose(), true);
  assert.equal(wb.listTabs().some(t => t.tabId === 'tab-c'), false);
  assert.equal(stateEvents.some(e => e.tabId === 'tab-c' && e.closed === true), true);
});

test('P5.3 real DOM recording preserves repeated actions, redacts at source and isolates pauses', {
  skip: !process.env.SWARM_TEST_MODULES,
}, async () => {
  const { chromium } = require(path.resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM });
  try {
    const page = await browser.newPage();
    await page.setContent('<button id="a">Find</button><button data-testid="b">Find</button>' +
      '<input id="query"><input type="password"><input autocomplete="one-time-code">' +
      '<input type="checkbox"><select><option>A</option><option>private-option</option></select>' +
      '<iframe srcdoc="<button>Find</button>"></iframe>');
    const mocks = createElectronMocks();
    const batches = [];
    class View extends mocks.FakeWebContentsView {
      constructor(opts) {
        super(opts);
        const frames = page.frames().map(frame => ({
          executeJavaScript: async script => {
            const result = await frame.evaluate(script);
            batches.push(result);
            return result;
          },
        }));
        this.webContents.mainFrame = frames[0];
        frames[0].framesInSubtree = frames;
      }
    }
    const wb = createWorkbenchViews({ BaseWindow: mocks.FakeBaseWindow, WebContentsView: View,
      session: mocks.session, shell: mocks.shell, getOwner: () => mocks.owner });
    await wb.open('test', 'https://local.test/?ticket=private-url', 'private-title', { embedded: true });
    const { recordingId } = await wb.startRecording('test');
    try {
      await page.locator('#query').fill('private-query');
      await page.locator('#a').dblclick();
      await page.locator('button').nth(1).click();
      const live = await wb.getRecordingStatus('test');
      assert.equal(live.stepCount, 4);
      assert.deepEqual(live.latest, { kind: 'click', frame: 1, control: 3, controlRef: 'c_1_3', hintLabel: 'Find' });
      assert.equal((await wb.getRecordingStatus('test')).stepCount, 4);
      await wb.pauseRecording('test', recordingId, true);
      await page.locator('#query').fill('paused-value');
      await page.locator('#a').click();
      await wb.pauseRecording('test', recordingId, false);
      await page.locator('#query').fill('');
      await page.locator('input[type=password]').fill('private-pass');
      await page.locator('[autocomplete]').fill('private-otp');
      await page.locator('select').press('ArrowDown');
      await page.locator('input[type=checkbox]').check();
      await page.frameLocator('iframe').locator('button').click();
      await page.locator('#a').press('Enter');
      const end = await wb.stopRecording('test', recordingId);
      assert.equal(end.version, 3);
      assert.deepEqual(end.steps.map(s => s.kind), ['input', 'click', 'click', 'click', 'clear', 'select', 'check', 'enter']);
      assert.equal(new Set(end.steps.map(s => s.eventId)).size, end.steps.length);
      assert.equal(end.steps[1].control, end.steps[2].control);
      assert.notEqual(end.steps[1].control, end.steps[3].control);
      assert.ok(end.steps.every(s => s.frame_origin === 'main'));
      assert.ok(end.gaps.some(g => g.reason === 'frame'));
      assert.ok(end.gaps.some(g => g.reason === 'sensitive'));
      assert.doesNotMatch(JSON.stringify([batches, end]), /private-|paused-value/);
      await page.locator('input[type=password],[autocomplete]').evaluateAll(nodes => nodes.forEach(el => el.remove()));
      const next = await wb.startRecording('test');
      await assert.rejects(wb.stopRecording('test', recordingId));
      for (let i = 0; i < 61; i++) await page.keyboard.press('Enter');
      const many = await wb.stopRecording('test', next.recordingId);
      assert.equal(many.steps.length, 61);
      assert.ok(many.gaps.every(g => g.reason === 'unsupported'));
    } finally { wb.close('test'); }
  } finally { await browser.close(); }
});

test('P5.3 partial batches, duplicate delivery, obsolete document and timeout cannot look complete', async () => {
  const { createRecorder } = require('../../jiuwenswarm/channels/desktop/electron/workbench_recording.cjs');
  let scenario = 'gap';
  const frame = { async executeJavaScript(code) {
    if (scenario === 'timeout') return new Promise(() => {});
    const result = recordedBatch(code, [{ kind: 'click', timestamp: 1 }, { kind: 'click', timestamp: 2 }]);
    if (scenario === 'gap') result.events.shift();
    if (scenario === 'reject') throw Error('detached private-error');
    return result;
  } };
  const recorder = createRecorder({ isDestroyed: () => false, mainFrame: frame }, () => [frame], 1);
  await recorder.tick();
  await recorder.tick();
  scenario = 'reject';
  await recorder.tick();
  scenario = 'timeout';
  const final = await recorder.stop();
  assert.equal(final.steps.length, 1);
  assert.deepEqual(final.gaps.map(g => g.reason), ['sequence', 'frame', 'timeout']);
  assert.doesNotMatch(JSON.stringify(final), /private-error/);
});

test('P5.3 popup, download, close and overlapping tabs cannot grant a recording lease or certify a result', async () => {
  const mocks = createElectronMocks();
  let view;
  class RecordingView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      view = this;
      this.webContents.mainFrame = this.webContents;
      this.webContents.setWindowOpenHandler = handler => { this.popup = handler; };
      this.webContents.executeJavaScript = async code =>
        code.includes('__workpalTeachingV3') ? recordedBatch(code, []) : true;
    }
  }
  const wb = createWorkbenchViews({ BaseWindow: mocks.FakeBaseWindow, WebContentsView: RecordingView,
    session: mocks.session, shell: mocks.shell, getOwner: () => mocks.owner });
  await wb.open('second', 'https://second.test/', 'Second', { embedded: true });
  await wb.open('demo', 'https://demo.test/', 'Demo', { embedded: true });
  const first = await wb.startRecording('demo');
  try {
    await assert.rejects(wb.startRecording('second'));
    assert.equal(wb.acquireLease('second', { leaseId:'other', mode:'exclusive', ownerType:'agent' }).ok, false);
    await assert.rejects(wb.startRecording('demo'));
    assert.equal(wb.acquireLease('demo', { leaseId:'job', mode:'exclusive', ownerType:'agent' }).ok, false);
    await assert.rejects(wb.inspectPage('demo'), /RECORDING/);
    assert.equal(wb.getCdpTargetId('demo'), null);
    assert.equal(await wb.captureThumbnail('demo'), null);
    assert.equal(wb.acquireLease('demo', { leaseId:'other', ownerType:'recorder' }).ok, false);
    assert.deepEqual(await wb.listCapturedApis('demo'), { apis: [] });
    view.popup({url:'https://demo.test/login'});
    wb.recordDownload(view.webContents);
    view.listeners.get('render-process-gone')();
    const stopped = await wb.stopRecording('demo', first.recordingId);
    assert.deepEqual(stopped.gaps.map(g => g.reason), ['popup','download','closed']);
    const next = await wb.startRecording('demo');
    wb.close('demo');
    await assert.rejects(wb.stopRecording('demo', next.recordingId));
  } finally { wb.close('second'); wb.close('demo'); }
});

test('desktop payloads include the runtime dependencies of the Workbench view and MCP wrapper', () => {
  const root = require('node:path').resolve(__dirname, '../..');
  const files = ['scripts/build-electron-exe.ps1','scripts/build-electron-exe.sh','packaging/linux/common/build-payload.sh'];
  for (const path of files) {
    const source = require('node:fs').readFileSync(root + '/' + path, 'utf8');
    for (const name of ['workbench_targets.cjs','workbench_recording.cjs']) {
      assert.ok(source.split(name).length >= 3, path + ' must copy and verify ' + name);
    }
  }
});

test('workbench open suppresses benign ERR_ABORTED/closed ERR_FAILED and translates network errors', async () => {
  const mocks = createElectronMocks();
  let mode = 'aborted';
  class FlakyLoadView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      const origLoad = this.webContents.loadURL.bind(this.webContents);
      this.webContents.loadURL = async url => {
        if (mode === 'aborted') {
          const err = new Error('ERR_ABORTED (-3)');
          err.code = 'ERR_ABORTED';
          err.errno = -3;
          throw err;
        }
        if (mode === 'closed_failed') {
          wb.close('tab-close-race');
          const err = new Error('ERR_FAILED (-2)');
          err.code = 'ERR_FAILED';
          err.errno = -2;
          throw err;
        }
        if (mode === 'dns') {
          const err = new Error('ERR_NAME_NOT_RESOLVED (-105)');
          err.code = 'ERR_NAME_NOT_RESOLVED';
          err.errno = -105;
          throw err;
        }
        return origLoad(url);
      };
    }
  }
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: FlakyLoadView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
  });

  // Reload/navigation abort (-3) should not throw an uncaught IPC error.
  const abortedState = await wb.open('tab-aborted', 'https://app.example.test/', 'App', { embedded: true });
  assert.equal(abortedState.tabId, 'tab-aborted');

  // Manual close mid-load (-2) should resolve cleanly without throwing.
  mode = 'closed_failed';
  const closedState = await wb.open('tab-close-race', 'https://app.example.test/', 'App', { embedded: true });
  assert.equal(closedState.tabId, 'tab-close-race');

  // DNS failure (-105) keeps the tab open so the user can reload after VPN/network recovers,
  // while surfacing a friendly Chinese loadError + original code.
  mode = 'dns';
  const dnsState = await wb.open('tab-dns', 'https://unreachable.example.test/', 'App', { embedded: true });
  assert.equal(dnsState.tabId, 'tab-dns');
  assert.equal(dnsState.loadErrorCode, 'ERR_NAME_NOT_RESOLVED');
  assert.match(dnsState.loadError, /无法连接目标站点/);
  wb.close('tab-aborted');
  wb.close('tab-dns');
});

test('repeated setViewport calls on an already visible live tab do not emit redundant tab-state IPC', async () => {
  const mocks = createElectronMocks();
  const stateEvents = [];
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow,
    WebContentsView: mocks.FakeWebContentsView,
    session: mocks.session,
    shell: mocks.shell,
    getOwner: () => mocks.owner,
    onStateChanged: s => stateEvents.push(s),
  });

  await wb.open('tab-loop', 'https://app.example.test/index', 'App', { embedded: true });
  stateEvents.length = 0;

  // First setViewport transitions visible false -> true and emits once.
  assert.equal(wb.setViewport('tab-loop', { x: 0, y: 40, width: 900, height: 600 }, false), true);
  assert.equal(stateEvents.length, 1);

  // Repeated setViewport updates (same or resized bounds) on an already visible live view emit 0 events.
  assert.equal(wb.setViewport('tab-loop', { x: 0, y: 40, width: 900, height: 600 }, false), true);
  assert.equal(wb.setViewport('tab-loop', { x: 0, y: 40, width: 820, height: 600 }, false), true);
  assert.equal(stateEvents.length, 1);

  // Hiding transitions visible true -> false and emits once; redundant null bounds emit 0 events.
  assert.equal(wb.setViewport('tab-loop', null, false), true);
  assert.equal(stateEvents.length, 2);
  assert.equal(wb.setViewport('tab-loop', null, false), true);
  assert.equal(stateEvents.length, 2);
  wb.close('tab-loop');
});

test('popout resizes view to full standalone content bounds, supports alwaysOnTop & multi-monitor, and allows highlight_verify', async () => {
  const mocks = createElectronMocks();
  const createdWindows = [];
  const createdViews = [];

  class TrackingBaseWindow extends mocks.FakeBaseWindow {
    constructor(opts) {
      super(opts);
      this.maximized = false;
      this.alwaysOnTopState = false;
      this.contentBounds = { width: opts.width || 1240, height: opts.height || 820 };
      createdWindows.push(this);
    }
    getContentBounds() { return this.contentBounds; }
    maximize() {
      this.maximized = true;
      this.contentBounds = { width: 1920, height: 1040 };
      this.listeners.get('maximize')?.();
    }
    setAlwaysOnTop(flag) { this.alwaysOnTopState = Boolean(flag); }
  }

  class TrackingView extends mocks.FakeWebContentsView {
    constructor(opts) {
      super(opts);
      createdViews.push(this);
      this.executeResult = script => {
        if (script.includes('highlight_verify')) {
          return { ok: true, status: 'unique', matchCount: 1, sampleTexts: ['证明申请'] };
        }
        return { ok: true };
      };
    }
  }

  mocks.owner.getBounds = () => ({ x: 0, y: 0, width: 1400, height: 900 });

  // Single-monitor popout: full-bounds resize (no half-white bug) + default alwaysOnTop=true + toggleable
  const singleScreen = {
    getDisplayMatching: () => ({ id: 1, workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
    getAllDisplays: () => [{ id: 1, workArea: { x: 0, y: 0, width: 1920, height: 1040 } }],
  };
  const wbSingle = createWorkbenchViews({
    BaseWindow: TrackingBaseWindow,
    WebContentsView: TrackingView,
    session: mocks.session,
    shell: mocks.shell,
    screen: singleScreen,
    getOwner: () => mocks.owner,
  });

  await wbSingle.open('gov', 'https://gov.example.test/proofApply', '政务平台', { embedded: true });
  wbSingle.setViewport('gov', { x: 80, y: 60, width: 580, height: 760 }, false);
  assert.deepEqual(createdViews[0].getBounds(), { x: 80, y: 60, width: 580, height: 760 });

  assert.equal(wbSingle.popout('gov'), true);
  const win1 = createdWindows[0];
  // View must immediately fill the entire standalone window content bounds (not stay stuck at 580px!)
  assert.deepEqual(createdViews[0].getBounds(), {
    x: 0,
    y: 0,
    width: win1.getContentBounds().width,
    height: win1.getContentBounds().height,
  });
  assert.equal(win1.alwaysOnTopState, true);
  assert.equal(wbSingle.listTabs().find(t => t.tabId === 'gov').alwaysOnTop, true);

  // Maximize event must re-sync view bounds to maximized width/height
  win1.maximize();
  assert.deepEqual(createdViews[0].getBounds(), { x: 0, y: 0, width: 1920, height: 1040 });

  // Highlight verify must succeed while popped out (embedded === false)
  const verified = await wbSingle.pickTargetElement('gov', {
    kind: 'highlight_verify',
    strategies: [{ by: 'text', value: '证明申请', match: 'exact' }],
  });
  assert.equal(verified.ok, true);
  assert.equal(verified.status, 'unique');

  // Toggle alwaysOnTop off & dock back resets alwaysOnTop, and re-popout restores single-monitor alwaysOnTop
  assert.equal(wbSingle.setAlwaysOnTop('gov', false), false);
  assert.equal(win1.alwaysOnTopState, false);
  assert.equal(wbSingle.dock('gov'), true);
  assert.equal(wbSingle.listTabs().find(t => t.tabId === 'gov').alwaysOnTop, false);
  assert.equal(wbSingle.popout('gov'), true);
  assert.equal(win1.alwaysOnTopState, true);
  assert.equal(wbSingle.listTabs().find(t => t.tabId === 'gov').alwaysOnTop, true);
  assert.deepEqual(createdViews[0].getBounds(), {
    x: 0,
    y: 0,
    width: win1.getContentBounds().width,
    height: win1.getContentBounds().height,
  });
  wbSingle.close('gov');

  // Multi-monitor popout: targets secondary display, maximizes, and does not force alwaysOnTop
  const dualScreen = {
    getDisplayMatching: () => ({ id: 1, workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
    getAllDisplays: () => [
      { id: 1, workArea: { x: 0, y: 0, width: 1920, height: 1040 } },
      { id: 2, workArea: { x: 1920, y: 0, width: 2560, height: 1400 } },
    ],
  };
  const wbDual = createWorkbenchViews({
    BaseWindow: TrackingBaseWindow,
    WebContentsView: TrackingView,
    session: mocks.session,
    shell: mocks.shell,
    screen: dualScreen,
    getOwner: () => mocks.owner,
  });
  await wbDual.open('gov2', 'https://gov.example.test/proofApply', '政务平台2', { embedded: true });
  assert.equal(wbDual.popout('gov2'), true);
  const win2 = createdWindows[1];
  assert.equal(win2.opts.x, 1920);
  assert.equal(win2.maximized, true);
  assert.equal(win2.alwaysOnTopState, false);
  wbDual.close('gov2');
});

test('A30 automation ownership fences stale releases, competing leases and in-flight actions', async () => {
  const mocks = createElectronMocks();
  let view;
  class TestView extends mocks.FakeWebContentsView {
    constructor(opts) { super(opts); view = this; }
  }
  const wb = createWorkbenchViews({
    BaseWindow: mocks.FakeBaseWindow, WebContentsView: TestView, session: mocks.session,
    shell: mocks.shell, getOwner: () => mocks.owner, getIcon: () => undefined,
  });
  const { tabId } = await wb.open('orders', 'https://corp.example/a', 'Orders');
  const spec = { runId: 'run_test1', expectedOrigin: 'https://corp.example', ownerPid: process.pid };
  view.executeResult = { ok: true };
  assert.equal((await wb.beginAutomation(tabId, { ...spec, appId: 'inventory' })).ok, false);
  assert.equal((await wb.beginAutomation(tabId, { ...spec, expectedOrigin: 'https://other.example' })).ok, false);
  const owner = await wb.beginAutomation(tabId, spec);
  assert.ok(owner.credential);
  const auth = { credential: owner.credential, runId: spec.runId };
  assert.equal((await wb.beginAutomation(tabId, spec)).ok, false);
  assert.equal(wb.acquireLease(tabId, { leaseId: 'reader', mode: 'shared_read' }).ok, false);
  await assert.rejects(wb.executePageAction(tabId, { type: 'click' }, 'guided_auto'), /TAB_BUSY_WITH_AI/);
  await assert.rejects(wb.applyFillPlan(tabId, [], 'guided_auto'), /TAB_BUSY_WITH_AI/);
  await assert.rejects(wb.undoLastFill(tabId), /TAB_BUSY_WITH_AI/);
  assert.equal(wb.getMcpTarget(tabId, 'other'), null);
  assert.equal(await wb.setAiActiveVisual(tabId, true), false);
  assert.equal((await wb.execAutomationStep(tabId, {})).ok, false);
  assert.equal((await wb.execAutomationStep(tabId, { ...auth, credential: 'expired' })).ok, false);
  assert.equal((await wb.endAutomation(tabId, { ...auth, credential: 'expired' })).ok, false);
  assert.equal((await wb.setExecutionMask(tabId, { mode: 'off' })).ok, false);
  assert.equal((await wb.scanTablePage(tabId, { ...auth, runId: 'other' })).ok, false);
  view.executeResult = code => {
    assert.ok(!code.includes(owner.credential));
    if (code.includes('readMaskControlDom')) return 'none';
    return { ok: true, candidates: [] };
  };
  for (const fn of [wb.scanTablePage, wb.execAutomationStep, wb.observeAutomationCandidates, wb.setExecutionMask]) {
    assert.equal((await fn(tabId, auth)).ok, true);
  }
  // A24: in-flight mask interruption returned by execAutomationStepDom must preserve maskControl
  view.executeResult = code => {
    if (code.includes('readMaskControlDom')) return 'none';
    return { ok: false, status: 'mask_interrupted', maskControl: 'abort_requested', observed: { dispatch: 'not_dispatched' } };
  };
  const abortedStep = await wb.execAutomationStep(tabId, auth);
  assert.equal(abortedStep.ok, false);
  assert.equal(abortedStep.status, 'mask_interrupted');
  assert.equal(abortedStep.maskControl, 'abort_requested');
  let finish;
  view.executeResult = code => code.includes('readMaskControlDom')
    ? new Promise(resolve => { finish = resolve; }) : { ok: true };
  const pending = wb.scanTablePage(tabId, auth);
  assert.equal((await wb.endAutomation(tabId, auth)).ok, true);
  assert.equal((await wb.beginAutomation(tabId, spec)).ok, false);
  view.executeResult = { ok: true };
  finish('none');
  assert.equal((await pending).ok, false);
  view.executeResult = { ok: true };
  const next = await wb.beginAutomation(tabId, spec);
  assert.equal((await wb.beginAutomation(tabId, { ...spec, runId: 'run_second' })).ok, false);
  assert.equal((await wb.execAutomationStep(tabId, auth)).ok, false);
  assert.equal((await wb.endAutomation(tabId, { ...auth, runId: 'run_second' })).ok, false);
  assert.ok(next.credential && next.credential !== owner.credential);
  assert.equal((await wb.endAutomation(tabId, auth)).ok, false);
  view.listeners.get('did-start-navigation')();
  assert.equal((await wb.execAutomationStep(tabId, { ...auth, credential: next.credential })).ok, false);
  assert.ok((await wb.endAutomation(tabId, { ...auth, credential: next.credential })).ok);
  assert.ok(wb.acquireLease(tabId, { leaseId: 'reader', mode: 'shared_read' }).ok);
  assert.equal((await wb.beginAutomation(tabId, spec)).ok, false);
});

test('X01 X02 A30 host binding rechecks organization, version, live edit and document in Chromium',
  { skip: !require('./workbench_nav/fixtures.cjs').loadPlaywright() }, async t => {
    const { loadPlaywright, launchBrowser } = require('./workbench_nav/fixtures.cjs');
    const browser = await launchBrowser(loadPlaywright());
    t.after(() => browser.close());
    const page = await browser.newPage();
    await page.route('https://corp.example/**', route => route.fulfill({
      contentType: 'text/html',
      body: '<main data-org-id="A"><table><tbody><tr data-version="1"><td>001</td><td><button>Save</button></td></tr></tbody></table></main>',
    }));
    await page.goto('https://corp.example/orders');
    const mocks = createElectronMocks();
    let view;
    class TestView extends mocks.FakeWebContentsView {
      constructor(opts) { super(opts); view = this; }
    }
    const wb = createWorkbenchViews({
      BaseWindow: mocks.FakeBaseWindow, WebContentsView: TestView, session: mocks.session,
      shell: mocks.shell, getOwner: () => mocks.owner, getIcon: () => undefined,
    });
    const { tabId } = await wb.open('orders', page.url(), 'Orders');
    view.executeResult = code => page.evaluate(code);
    await page.evaluate(() => {
      window.saved = [];
      document.onclick = e => window.saved.push(e.target.closest('tr').cells[0].textContent);
    });
    const css = selector => [{ by: 'css_safe', selector }];
    const spec = { runId: 'run_live1', expectedOrigin: 'https://corp.example', ownerPid: process.pid };
    const table = {
      tableStrategies: css('table'), rowStrategies: css('tbody > tr'),
      columns: { id: { by: 'col_index', index: 0 } }, keyColumnRefs: ['id'],
    };
    for (const [name, change] of [
      ['stable', () => {}],
      ['organization', () => document.querySelector('main').dataset.orgId = 'B'],
      ['version', () => document.querySelector('tr').dataset.version = '2'],
      ['table replaced', () => document.querySelector('table').outerHTML = document.querySelector('table').outerHTML],
      ['edit', () => {
        document.querySelector('tr').insertAdjacentHTML('beforeend', '<td><input></td>');
        const input = document.querySelector('input');
        input.value = 'manual';
        input.focus();
      }],
    ]) {
      await t.test(name, async () => {
        await page.evaluate(() => { window.saved = []; });
        const owner = await wb.beginAutomation(tabId, spec);
        assert.ok(owner.ok);
        const auth = { credential: owner.credential, runId: spec.runId };
        try {
          const scan = await wb.scanTablePage(tabId, { ...auth, ...table });
          assert.ok(scan.ok, scan.status);
          const record = scan.rows[0];
          await page.evaluate(change);
          const res = await wb.execAutomationStep(tabId, {
            ...auth, op: 'browser.click', strategies: css('button'),
            withinRow: {
              ...table, expectedKeyParts: ['001'], expectedCells: record.cells,
              tableInstance: record.tableInstance, recordVersion: record.recordVersion,
            },
          });
          assert.deepEqual(await page.evaluate(() => window.saved), name === 'stable' ? ['001'] : []);
          assert.equal(res.ok, name === 'stable');
        } finally {
          await wb.endAutomation(tabId, auth);
        }
      });
    }
  });
