'use strict';

// Reserved test profile, local fixture server and a dedicated in-memory Workbench partition.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, WebContentsView, session, shell, webContents } = require('electron');
const { createWorkbenchViews } = require('../../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');
const { reserveLoopbackPortSync, waitForOwnedCdpTarget } = require('../../../jiuwenswarm/channels/desktop/electron/cdp_port.cjs');
const { startSystem } = require('./fixtures.cjs');

const profile = process.env.WORKPAL_NAV_TEST_PROFILE;
assert.ok(profile);
app.setPath('userData', profile);
app.on('window-all-closed', () => {});
const port = reserveLoopbackPortSync();
app.commandLine.appendSwitch('remote-debugging-address', '127.0.0.1');
app.commandLine.appendSwitch('remote-debugging-port', String(port));
const timer = setTimeout(() => app.exit(1), 45000);
const send = data => process.stdout.write('NAV_PROOF ' + JSON.stringify(data) + '\n');
const tab = 'nav-fixture';
const leaseId = 'nav-fixture-lease';

app.whenReady().then(async () => {
  const direct = process.env.WORKPAL_NAV_TEST_DIRECT === '1';
  const consecutive = process.env.WORKPAL_NAV_TEST_CONSECUTIVE === '1';
  const system = await startSystem({
    '/index': direct ? '<!doctype html><li role="menuitem"><a href="/orders">订单</a></li>' :
      `<!doctype html><nav><button aria-expanded="false" onclick="expand()">采购</button>
      <ul id="group"></ul></nav><script>
      function expand() {
        document.querySelector("button").setAttribute("aria-expanded","true");
        document.querySelector("nav").insertAdjacentHTML("afterbegin",'<a href="/wrong">其他</a>');
        document.querySelector("#group").innerHTML = '<li role="menuitem"><a href="/orders" ${consecutive ? '' : 'target="_blank"'}>订单</a></li>';
      }</script>`,
    '/orders': '<!doctype html><h1>订单</h1><a href="/index">首页</a>',
    '/wrong': '<h1>错误</h1>',
  });
  const owner = new BrowserWindow({ show: false });
  await owner.loadURL('data:text/html,<title>Workbench fixture</title>');
  const views = createWorkbenchViews({ BaseWindow, WebContentsView, session, shell, getOwner: () => owner });
  const partition = session.fromPartition('workbench-sandbox-' + tab);
  assert.notEqual(partition, session.defaultSession);
  partition.webRequest.onBeforeRequest((request, done) => done({ cancel: !request.url.startsWith(system.origin + '/') }));
  await views.open(tab, system.origin + '/index', 'Fixture', { sandbox: true, appId: null, pinOrigin: true });
  assert.ok(views.setViewport(tab, { x: 0, y: 0, width: 800, height: 600 }));
  const page = webContents.getAllWebContents().find(wc => wc.session === partition && wc.getURL() === system.origin + '/index');
  assert.ok(page);
  const lease = await views.acquireMcpTarget(tab, { leaseId, ownerPid: process.pid, expectedAppId: '' });
  assert.equal(lease.targetId, page.getOrCreateDevToolsTargetId());
  await waitForOwnedCdpTarget({ port, targetId: lease.targetId });
  send({ origin: system.origin, port, target: lease.targetId });
  const done = path.join(profile, 'release');
  const cleanup = setInterval(() => {
    if (!fs.existsSync(done)) return;
    clearInterval(cleanup);
    const released = views.releaseLease(tab, leaseId);
    send({ released, url: page.getURL(), hits: system.hits, sameView: page.session === partition });
    clearTimeout(timer);
    owner.destroy();
    system.close().finally(() => app.exit(0));
  }, 50);
}).catch(error => {
  console.error(error);
  app.exit(1);
});
