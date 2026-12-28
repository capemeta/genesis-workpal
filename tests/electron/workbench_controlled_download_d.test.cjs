const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { EventEmitter } = require('node:events');

const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

function createFakeDownloadItem({ filename = 'orders.csv', totalBytes = 64, receivedBytes = 64 } = {}) {
  const emitter = new EventEmitter();
  let savePath = '';
  let cancelled = false;
  return Object.assign(emitter, {
    getFilename: () => filename,
    setSavePath: (p) => { savePath = p; },
    getSavePath: () => savePath,
    getTotalBytes: () => totalBytes,
    getReceivedBytes: () => receivedBytes,
    cancel: () => { cancelled = true; },
    isCancelled: () => cancelled,
  });
}

function createIsolatedViewsHarness(liveUrl = 'https://erp.example.local/orders') {
  let currentUrl = liveUrl;
  const fakeWebContents = {
    getURL: () => currentUrl,
    isDestroyed: () => false,
    isLoadingMainFrame: () => false,
    getTitle: () => 'ERP Orders',
    getOrCreateDevToolsTargetId: () => 'target-dl-d1',
    loadURL: async (u) => { currentUrl = u; },
    reload: () => {},
    focus: () => {},
    close: () => {},
    setBackgroundThrottling: () => {},
    executeJavaScriptInIsolatedWorld: async () => ({ ok: true }),
    on: () => {},
    once: () => {},
    removeListener: () => {},
    setWindowOpenHandler: () => {},
    session: { on: () => {} },
  };
  class FakeBaseWindow {}
  class FakeWebContentsView {
    constructor() {
      this.webContents = fakeWebContents;
    }
    setBounds() {}
    setVisible() {}
  }
  const fakeWindow = {
    isDestroyed: () => false,
    once: () => {},
    contentView: { addChildView: () => {}, removeChildView: () => {} },
    webContents: { isDestroyed: () => false, send: () => {} },
  };
  const views = createWorkbenchViews({
    BaseWindow: FakeBaseWindow,
    WebContentsView: FakeWebContentsView,
    session: { fromPartition: () => ({ on: () => {}, cookies: { get: async () => [] } }) },
    shell: { openExternal: async () => {} },
    getOwner: () => fakeWindow,
    getIcon: () => undefined,
  });
  return { views, fakeWebContents };
}

test('Task D Electron host: controlled download lifecycle, pending phases, rejection, duplicate & late-callback isolation (G2-20..21)', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-dl-d-'));
  try {
    const { views, fakeWebContents } = createIsolatedViewsHarness('https://erp.example.local/orders');
    const tabId = 'tab_dl_d1';
    await views.open(tabId, 'https://erp.example.local/orders', 'ERP', { appId: 'erp', embedded: true });
    const lease = await views.beginAutomation(tabId, {
      runId: 'run_dl_d1',
      appId: 'erp',
      expectedOrigin: 'https://erp.example.local',
      ownerPid: process.pid,
    });
    assert.equal(lease.ok, true);
    const auth = { runId: 'run_dl_d1', credential: lease.credential };

    // 1. Unauthorized begin -> EXPORT_NOT_AUTHORIZED
    const unauth = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_unauth',
      origin: 'https://erp.example.local',
      exportAuthorized: false,
    });
    assert.equal(unauth.ok, false);
    assert.equal(unauth.error, 'EXPORT_NOT_AUTHORIZED');

    // 2. Authorized begin -> awaiting_event -> downloading -> completed (staged under .staging/) -> consumed once
    const b1 = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_001',
      origin: 'https://erp.example.local',
      queryDigest: 'qscope_hash_abc',
      allowedDir: tmpDir,
      exportAuthorized: true,
      exportScope: 'all',
    });
    assert.equal(b1.ok, true);

    const pWait = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_001' });
    assert.equal(pWait.ok, false);
    assert.equal(pWait.error, 'EXPORT_PENDING');
    assert.equal(pWait.phase, 'awaiting_event');
    assert.equal(pWait.downloadCaptured, false);

    const item1 = createFakeDownloadItem({ filename: 'orders.csv', totalBytes: 32, receivedBytes: 32 });
    views.recordDownload(fakeWebContents, item1);
    assert.ok(item1.getSavePath().includes(`${path.sep}.staging${path.sep}dlb_001_orders.csv`));

    const pDown = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_001' });
    assert.equal(pDown.ok, false);
    assert.equal(pDown.error, 'EXPORT_PENDING');
    assert.equal(pDown.phase, 'downloading');
    assert.equal(pDown.downloadCaptured, true);

    // Duplicate arrival while attempt 1 is in progress -> cancels 2nd item and increments duplicateCount
    const itemDup = createFakeDownloadItem({ filename: 'orders.csv' });
    views.recordDownload(fakeWebContents, itemDup);
    assert.equal(itemDup.isCancelled(), true);

    item1.emit('done', {}, 'completed');
    const c1 = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_001' });
    assert.equal(c1.ok, true);
    assert.equal(c1.duplicateCount, 1);
    assert.equal(c1.receipt.state, 'completed');
    assert.equal(c1.receipt.query_digest, undefined);
    assert.equal(c1.receipt.query_generation, undefined);

    // Second consume on already-consumed binding -> EXPORT_DUPLICATE_ARRIVAL
    const c1Again = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_001' });
    assert.equal(c1Again.ok, false);
    assert.equal(c1Again.error, 'EXPORT_DUPLICATE_ARRIVAL');

    // 3. G2-21 Late callback isolation: close attempt on timeout -> late done NEVER mutates receipt or bleeds into attempt 2!
    const b2 = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_002',
      origin: 'https://erp.example.local',
      queryDigest: 'qscope_2',
      allowedDir: tmpDir,
      exportAuthorized: true,
    });
    assert.equal(b2.ok, true);
    const item2 = createFakeDownloadItem({ filename: 'slow.csv' });
    views.recordDownload(fakeWebContents, item2);
    await views.closeControlledDownload(tabId, { ...auth, bindingId: 'dlb_002', reason: 'timeout' });
    assert.equal(item2.isCancelled(), true);
    // Simulate late done firing after timeout
    item2.emit('done', {}, 'completed');
    const c2AfterClose = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_002' });
    assert.equal(c2AfterClose.ok, false);
    assert.equal(c2AfterClose.error, 'EXPORT_ATTEMPT_CLOSED');

    // Next attempt b3 starts completely clean; late unattributed download after b2 does not bleed into b3
    const b3 = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_003',
      origin: 'https://erp.example.local',
      queryDigest: 'qscope_3',
      allowedDir: tmpDir,
      exportAuthorized: true,
    });
    assert.equal(b3.ok, true);
    const p3 = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_003' });
    assert.equal(p3.error, 'EXPORT_PENDING');
    assert.equal(p3.phase, 'awaiting_event');

    // 4. Forbidden extension & interrupted terminal states
    const itemBadExt = createFakeDownloadItem({ filename: 'payload.exe' });
    views.recordDownload(fakeWebContents, itemBadExt);
    assert.equal(itemBadExt.isCancelled(), true);
    const c3Bad = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_003' });
    assert.equal(c3Bad.ok, true);
    assert.equal(c3Bad.receipt.state, 'rejected');
    assert.equal(c3Bad.receipt.error, 'FORBIDDEN_FILE_TYPE');

    const b4 = await views.beginControlledDownload(tabId, {
      ...auth,
      bindingId: 'dlb_004',
      origin: 'https://erp.example.local',
      allowedDir: tmpDir,
      exportAuthorized: true,
    });
    assert.equal(b4.ok, true);
    const itemInt = createFakeDownloadItem({ filename: 'orders.csv' });
    views.recordDownload(fakeWebContents, itemInt);
    itemInt.emit('done', {}, 'interrupted');
    const c4 = await views.consumeControlledDownload(tabId, { ...auth, bindingId: 'dlb_004' });
    assert.equal(c4.ok, true);
    assert.equal(c4.receipt.state, 'interrupted');

    const begin = (bindingId) => views.beginControlledDownload(tabId, {
      ...auth, bindingId, origin: 'https://erp.example.local', allowedDir: tmpDir, exportAuthorized: true,
    });
    assert.equal((await begin('old')).ok, true);
    await views.closeControlledDownload(tabId, { ...auth, bindingId: 'old', reason: 'timeout' });
    assert.equal((await begin('new')).ok, false);
    const orphan = createFakeDownloadItem();
    views.recordDownload(fakeWebContents, orphan);
    assert.equal(orphan.isCancelled(), true);
    await views.endAutomation(tabId, auth);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
