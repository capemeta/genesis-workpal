'use strict';

// Launch with the desktop Electron executable. Only synthetic loopback pages are loaded.
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { mkdtempSync } = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, WebContentsView, session, shell, webContents } = require('electron');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');

app.setPath('userData', mkdtempSync(path.join(os.tmpdir(), 'workpal-a1-electron-')));
const dispatched = [];
const server = http.createServer((req, res) => {
  if (req.url.startsWith('/save/')) dispatched.push(req.url.slice(6));
  res.writeHead(200, { 'Content-Type': 'text/html' });
  res.end(`<main data-org-id="one"><table><tbody>
    <tr data-version="v1"><td>A</td><td><button>Save</button></td></tr>
    <tr data-version="v1"><td>B</td><td><button>Save</button></td></tr>
    </tbody></table></main>
    <script>document.onclick = e => {
      window.delivery = fetch('/save/' + e.target.closest('tr').cells[0].textContent);
    }</script>`);
});

app.whenReady().then(async () => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = 'http://127.0.0.1:' + server.address().port;
  const shellWindow = new BrowserWindow({ show: false });
  const wb = createWorkbenchViews({
    BaseWindow, WebContentsView, session, shell, getOwner: () => shellWindow, getIcon: () => undefined,
  });
  const { tabId } = await wb.open('orders', origin + '/list', 'Orders', { embedded: true });
  const contents = webContents.getAllWebContents().find(c => c.getURL() === origin + '/list');
  wb.setViewport(tabId, { x: 0, y: 0, width: 900, height: 600 });
  contents.setBackgroundThrottling(false);
  assert.ok(await contents.executeJavaScript('innerWidth > 0 && innerHeight > 0'));
  const css = selector => [{ by: 'css_safe', selector }];
  const scan = {
    tableStrategies: css('table'), rowStrategies: css('tbody > tr'),
    columns: { key: { by: 'col_index', index: 0 } }, keyColumnRefs: ['key'],
  };
  const spec = { runId: 'run_fixture', appId: 'orders', expectedOrigin: origin, ownerPid: process.pid };
  const owner = await wb.beginAutomation(tabId, spec);
  assert.ok(owner.ok, owner.status);
  const auth = { runId: spec.runId, credential: owner.credential };
  const restart = async () => {
    const next = await wb.beginAutomation(tabId, spec);
    assert.ok(next.ok, next.status);
    auth.credential = next.credential;
  };
  try {
    const snapshot = await wb.scanTablePage(tabId, { ...auth, ...scan });
    assert.ok(snapshot.ok, snapshot.status);
    const first = snapshot.rows[0];
    const action = {
      ...auth, op: 'browser.click', strategies: css('button'),
      withinRow: {
        ...scan, expectedKeyParts: ['A'], expectedCells: first.cells, tableInstance: first.tableInstance,
        recordVersion: first.recordVersion,
      },
    };
    // A valid layout can change while the requested key and version stay identical.
    await contents.executeJavaScript('document.querySelector("table").createTHead().innerHTML = "<tr><th>ID</th><th>Action</th></tr>"');
    const changed = await wb.execAutomationStep(tabId, action);
    assert.equal(changed.status, 'precondition_changed');
    assert.deepEqual(dispatched, []);
    await restart();
    const fresh = await wb.scanTablePage(tabId, { ...auth, ...scan });
    assert.ok(fresh.ok, fresh.status);
    action.withinRow.tableInstance = fresh.tableInstance;
    await contents.executeJavaScript('document.querySelector("td").rowSpan = 2');
    const rejected = await wb.scanTablePage(tabId, { ...auth, ...scan });
    assert.equal(rejected.status, 'scope_ambiguous');
    assert.deepEqual(rejected.rows, []);
    for (const flags of [{ dryRun: true }, { preflight: true }, {}]) {
      const blocked = await wb.execAutomationStep(tabId, { ...action, ...auth, ...flags });
      assert.equal(blocked.status, 'precondition_changed');
      assert.equal(blocked.observed.dispatch, 'not_dispatched');
      await restart();
    }
    const extract = await wb.execAutomationStep(tabId, {
      ...auth, op: 'data.extract_fields', rowGuard: action.withinRow,
      fields: [{ alias: 'id', strategies: css('td'), scope: { withinRow: action.withinRow } }],
    });
    assert.equal(extract.ok, false);
    assert.deepEqual(dispatched, []);
    await restart();
    Object.assign(action, auth);
    await contents.executeJavaScript('document.querySelector("td").removeAttribute("rowspan")');
    action.withinRow.tableInstance = (await wb.scanTablePage(tabId, { ...auth, ...scan })).tableInstance;
    await contents.executeJavaScript('document.querySelector("tbody").prepend(document.querySelector("tbody").lastElementChild)');
    const applied = await wb.execAutomationStep(tabId, action);
    assert.equal(applied.ok, true, applied.status);
    await contents.executeJavaScript('window.delivery.then(() => true)');
    assert.deepEqual(dispatched, ['A']);
    await contents.executeJavaScript(`
      document.querySelector('tbody').lastElementChild.querySelector('button').disabled = true;
    `);
    const waiting = wb.execAutomationStep(tabId, { ...action, actionWaitMs: 2000 });
    await new Promise(resolve => setTimeout(resolve, 200));
    await wb.endAutomation(tabId, auth);
    await contents.executeJavaScript(`
      document.querySelector('tbody').lastElementChild.querySelector('button').disabled = false;
    `);
    assert.equal((await waiting).ok, false);
    assert.deepEqual(dispatched, ['A']);
    contents.setBackgroundThrottling(false);
    wb.setViewport(tabId, { x: 0, y: 0, width: 700, height: 540 });
    await contents.executeJavaScript(`
      document.onclick = null;
      document.body.insertAdjacentHTML("beforeend",
        '<form><textarea name="notes" id="notes"></textarea><input name="amount" id="amount"><button type="button" id="post" data-genesis-submit-id="post">Save</button></form>');
      notes.value = 'a'.repeat(300) + 'x';
      post.onclick = () => window.delivery = fetch('/save/confirmed');
      true;
    `);
    const page = await wb.inspectPage(tabId);
    const notesField = page.forms.find(item => item.name === 'notes');
    assert.ok(notesField, JSON.stringify(page.forms.map(f => f.name)));
    assert.equal(notesField.currentValue.length, 300);
    await contents.executeJavaScript("notes.value = 'a'.repeat(300) + 'y'");
    await assert.rejects(wb.applyFillPlan(tabId, [{ fieldId: notesField.fieldId, value: 'replace' }],
      'guided_auto', page.fillGuard), /FILL_PLAN_STALE/);
    assert.equal(await contents.executeJavaScript('notes.value.slice(-1)'), 'y');
    const amount = page.forms.find(item => item.name === 'amount');
    const stable = await wb.inspectPage(tabId);
    const prefilled = await wb.applyFillPlan(tabId, [{ fieldId: amount.fieldId, value: '19' }], 'guided_auto', stable.fillGuard);
    assert.equal(prefilled.appliedCount, 1);
    const review = { type: 'click', cssHint: '#post', text: 'Save', requireApprovalGuard: true, waitTimeoutMs: 0 };
    const approve = approvalGuard => wb.executePageAction(tabId, {
      ...review, humanApproved: true, approvalGuard,
    }, 'guided_auto');
    const preview = async () => {
      const res = await wb.executePageAction(tabId, review, 'guided_auto');
      assert.ok(res.approvalGuard, JSON.stringify(res));
      return res.approvalGuard;
    };
    const token = await preview();
    await contents.executeJavaScript('amount.value = "20"');
    assert.equal((await approve(token)).status, 'approval_stale');
    await contents.executeJavaScript(`
      const root = document.querySelector("form");
      root.outerHTML = '<section role="form"><span role="combobox" data-value="person1">Alice</span><button type="button" id="post" data-genesis-submit-id="post">Save</button></section>';
      post.onclick = () => window.delivery = fetch('/save/confirmed');
      true;
    `);
    const second = await preview();
    await contents.executeJavaScript('document.querySelector("[role=combobox]").dataset.value = "person2"');
    assert.equal((await approve(second)).status, 'approval_stale');
    assert.deepEqual(dispatched, ['A']);
    await contents.executeJavaScript('post.scrollIntoView({block:"center"})');
    const stableToken = await preview();
    const approved = await approve(stableToken);
    assert.ok(approved.ok, approved.status);
    await contents.executeJavaScript('window.delivery.then(() => true)');
    assert.deepEqual(dispatched, ['A', 'confirmed']);
    assert.equal((await approve(stableToken)).ok, false);
    await contents.executeJavaScript(`
      document.querySelector("section").outerHTML = '<form><input id="code"><button id="send" type="button">Submit</button></form>';
      send.onclick = () => window.delivery = fetch('/save/verified');
      true;
    `);
    const formOwner = await wb.beginAutomation(tabId, spec);
    assert.ok(formOwner.ok, formOwner.status);
    auth.credential = formOwner.credential;
    const code = {
      ...auth, op: 'browser.fill', strategies: css('#code'), fieldId: 'step_1',
      fieldRule: { effect: 'local' }, value: '001',
    };
    const submit = { ...auth, op: 'browser.click', strategies: css('#send'), requiredFields: ['step_1'], consumeFields: true };
    assert.equal((await wb.execAutomationStep(tabId, { ...code, dryRun: true, preflight: true })).status, 'field_ready');
    const receipt = await wb.execAutomationStep(tabId, { ...code, requiredFields: ['step_1'] });
    assert.equal(receipt.observed?.verification, 'confirmed', JSON.stringify(receipt));
    assert.equal((await wb.execAutomationStep(tabId, submit)).ok, true);
    await contents.executeJavaScript('window.delivery.then(() => true)');
    assert.equal((await wb.execAutomationStep(tabId, submit)).ok, false);
    assert.deepEqual(dispatched.splice(2), ['verified']);
    // Inject browser protocol notifications only. No test answers a user's native prompt.
    for (const type of ['confirm', 'prompt', 'beforeunload', 'other']) {
      contents.debugger.emit('message', {}, 'Page.javascriptDialogOpening', { type });
      assert.equal((await wb.execAutomationStep(tabId, code)).status, 'dialog_outcome_unknown');
    }
    await wb.endAutomation(tabId, auth);
    assert.equal(contents.debugger.isAttached(), false);
    await contents.executeJavaScript('document.querySelector("form").remove()');
    const next = await wb.beginAutomation(tabId, spec);
    assert.ok(next.ok);
    auth.credential = next.credential;
    const newer = await wb.scanTablePage(tabId, { ...auth, ...scan });
    const latest = newer.rows.find(item => item.rawKey === 'A');
    action.withinRow.tableInstance = latest.tableInstance;
    action.credential = next.credential;
    await contents.executeJavaScript('document.querySelector("main").dataset.orgId = "two"');
    const stale = await wb.execAutomationStep(tabId, action);
    assert.equal(stale.ok, false);
    assert.deepEqual(dispatched, ['A', 'confirmed']);
    assert.equal(await contents.executeJavaScript('typeof globalThis.__workpalAutomationGuard'), 'undefined');
  } finally {
    await wb.endAutomation(tabId, auth);
  }
  assert.equal((await wb.execAutomationStep(tabId, auth)).ok, false);
  wb.close(tabId);
  console.log('PASS A-1 Electron isolated world, owner, reorder, organization, requests and cleanup');
}).then(() => app.exit(0), error => {
  console.error(error);
  app.exit(1);
});
