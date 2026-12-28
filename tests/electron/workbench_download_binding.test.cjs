'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

function createMinimalViewsHarness(initialUrl = 'https://erp.example.local/orders') {
  const createdViews = [];
  const owner = {
    isDestroyed: () => false,
    contentView: { addChildView() {}, removeChildView() {} },
    once() {},
  };

  class FakeBaseWindow {
    constructor() {
      this.contentView = { addChildView() {}, removeChildView() {} };
    }
    setMenuBarVisibility() {}
    isDestroyed() { return false; }
    isMinimized() { return false; }
    restore() {}
    show() {}
    hide() {}
    focus() {}
    getContentBounds() { return { width: 1200, height: 800 }; }
    on() {}
    destroy() {}
  }

  class FakeWebContentsView {
    constructor() {
      this.url = initialUrl;
      this.closed = false;
      this.listeners = new Map();
      this.webContents = {
        isDestroyed: () => this.closed,
        getURL: () => this.url,
        isLoadingMainFrame: () => false,
        getTitle: () => 'Orders',
        getOrCreateDevToolsTargetId: () => 'target-erp',
        loadURL: async (u) => { this.url = u; },
        reload() {},
        focus() {},
        close: () => { this.closed = true; },
        setWindowOpenHandler() {},
        capturePage: async () => ({ isEmpty: () => false, toDataURL: () => 'data:image/png;base64,AAA' }),
        executeJavaScript: async () => ({ ok: true }),
        executeJavaScriptInIsolatedWorld: async () => ({ ok: true }),
        navigationHistory: { canGoBack: () => false, canGoForward: () => false, goBack() {}, goForward() {} },
        on: (evt, fn) => { this.listeners.set(evt, fn); },
        once: (evt, fn) => { this.listeners.set(evt, fn); },
      };
      createdViews.push(this);
    }
    setBounds() {}
    setVisible() {}
  }

  const views = createWorkbenchViews({
    BaseWindow: FakeBaseWindow,
    WebContentsView: FakeWebContentsView,
    session: { fromPartition: () => ({ cookies: { get: async () => [], set: async () => {}, remove: async () => {} } }) },
    shell: { openExternal: async () => {} },
    getOwner: () => owner,
    getIcon: () => undefined,
  });
  return { views, createdViews };
}

function createFakeDownloadItem({ filename = 'orders.csv', totalBytes = 128, receivedBytes = 128, doneState = 'completed', autoDone = true } = {}) {
  let savePath = '';
  let cancelled = false;
  const doneHandlers = [];
  const item = {
    getFilename: () => filename,
    setSavePath: (p) => { savePath = p; },
    getSavePath: () => savePath,
    getTotalBytes: () => totalBytes,
    getReceivedBytes: () => receivedBytes,
    cancel: () => { cancelled = true; },
    once: (evt, fn) => {
      if (evt === 'done') {
        doneHandlers.push(fn);
        if (autoDone) {
          fn({}, doneState);
        }
      }
    },
    triggerDone: (state = doneState) => {
      for (const fn of doneHandlers.splice(0)) fn({}, state);
    },
    isCancelled: () => cancelled,
  };
  return item;
}

test('D-2 Electron download binding: requires lease & authorization, pins savePath inside allowedDir, blocks replay/duplicates', async () => {
  const { views, createdViews } = createMinimalViewsHarness('https://erp.example.local/orders');
  const openRes = await views.open('erp', 'https://erp.example.local/orders', 'Orders');
  assert.ok(openRes && openRes.tabId, JSON.stringify(openRes));
  const tabId = openRes.tabId;
  const wc = createdViews[0].webContents;
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'gwb-dl-'));

  try {
    // 0. Calling without an active automation lease is rejected by owned()
    const noLease = await views.beginControlledDownload(tabId, {
      bindingId: 'dlb_no_lease',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
    });
    assert.equal(noLease.ok, false);

    // Acquire automation lease
    const begunLease = await views.beginAutomation(tabId, {
      runId: 'run_dl_1',
      expectedOrigin: 'https://erp.example.local',
      ownerPid: process.pid,
    });
    assert.equal(begunLease.ok, true, JSON.stringify(begunLease));
    const auth = { runId: 'run_dl_1', credential: begunLease.credential };

    // 1. Unauthorized begin is rejected
    const unauth = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_unauth',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: false,
      allowedDir: tmpDir,
    });
    assert.equal(unauth.ok, false);
    assert.equal(unauth.error, 'EXPORT_NOT_AUTHORIZED');
    const unverified = await views.beginControlledDownload(tabId, {
      ...auth, bindingId: 'dlb_filter', origin: 'https://erp.example.local',
      exportAuthorized: true, allowedDir: tmpDir, exportScope: 'current_filter',
      requireVerifiedQueryScope: true, queryDigest: 'a'.repeat(64), queryGeneration: 5,
    });
    assert.deepEqual(unverified, { ok: false, error: 'EXPORT_QUERY_UNVERIFIED' });

    // 2. Authorized begin + async done -> EXPORT_PENDING before done, then receipt after done
    const begun = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_ok_1',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
      exportScope: 'all',
      expectedTotalRows: 4,
    });
    assert.equal(begun.ok, true);

    const pendingItem = createFakeDownloadItem({ filename: 'po_export.csv', autoDone: false });
    views.recordDownload(wc, pendingItem);
    assert.equal(
      pendingItem.getSavePath(),
      path.join(tmpDir, '.staging', 'dlb_ok_1_po_export.csv'),
      'savePath must be prefixed with bindingId inside allowedDir to prevent stale same-name collision',
    );
    const beforeDone = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_ok_1' });
    assert.equal(beforeDone.ok, false);
    assert.equal(beforeDone.error, 'EXPORT_PENDING');

    pendingItem.triggerDone('completed');
    const consumed = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_ok_1' });
    assert.equal(consumed.ok, true);
    assert.equal(consumed.receipt.binding_id, 'dlb_ok_1');
    assert.equal(consumed.receipt.state, 'completed');
    assert.equal(consumed.receipt.file_path, path.join(tmpDir, '.staging', 'dlb_ok_1_po_export.csv'));
    assert.equal(consumed.receipt.expected_total_rows, 4);
    assert.equal(consumed.duplicateCount, 0);

    // 3. Re-consuming the same bindingId fails closed with EXPORT_DUPLICATE_ARRIVAL
    const replay = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_ok_1' });
    assert.equal(replay.ok, false);
    assert.equal(replay.error, 'EXPORT_DUPLICATE_ARRIVAL');

    // 4. Forbidden executable extension is cancelled immediately
    await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_exe_1',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
    });
    const exeItem = createFakeDownloadItem({ filename: 'report.exe' });
    views.recordDownload(wc, exeItem);
    assert.equal(exeItem.isCancelled(), true);
    const exeReceipt = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_exe_1' });
    assert.equal(exeReceipt.ok, true);
    assert.equal(exeReceipt.receipt.state, 'rejected');
    assert.equal(exeReceipt.receipt.error, 'FORBIDDEN_FILE_TYPE');

    // 5. Duplicate arrival within same binding is counted AND the duplicate download item is cancelled
    await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_dup_1',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
    });
    const firstDup = createFakeDownloadItem({ filename: 'a.csv' });
    const secondDup = createFakeDownloadItem({ filename: 'b.csv' });
    views.recordDownload(wc, firstDup);
    views.recordDownload(wc, secondDup);
    assert.equal(firstDup.isCancelled(), false);
    assert.equal(secondDup.isCancelled(), true);
    const dupRes = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_dup_1' });
    assert.equal(dupRes.ok, true);
    assert.equal(dupRes.duplicateCount, 1);

    // 5b. Relative allowedDir is rejected with EXPORT_PATH_OUTSIDE_ROOT
    const relDirRes = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_rel_1',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: '../outside',
    });
    assert.equal(relDirRes.ok, false);
    assert.equal(relDirRes.error, 'EXPORT_PATH_OUTSIDE_ROOT');

    // 6. Origin mismatch is rejected AND the download item is cancelled
    await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_origin_1',
      origin: 'https://other.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
    });
    const badOriginItem = createFakeDownloadItem({ filename: 'orders.csv' });
    views.recordDownload(wc, badOriginItem);
    assert.equal(badOriginItem.isCancelled(), true);
    const originRes = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_origin_1' });
    assert.equal(originRes.ok, true);
    assert.equal(originRes.receipt.state, 'rejected');
    assert.equal(originRes.receipt.error, 'EXPORT_ORIGIN_MISMATCH');

    // 7. Ending automation lease clears any pending controlledDownload so later manual downloads are not hijacked
    await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_cleanup_1',
      origin: 'https://erp.example.local',
      queryDigest: 'q_orders',
      exportAuthorized: true,
      allowedDir: tmpDir,
    });
    await views.endAutomation(tabId, auth);
    const manualItem = createFakeDownloadItem({ filename: 'manual.csv' });
    views.recordDownload(wc, manualItem);
    assert.equal(manualItem.getSavePath(), '');
    assert.equal(manualItem.isCancelled(), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
