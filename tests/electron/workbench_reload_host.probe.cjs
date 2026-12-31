'use strict';

// Run with the desktop Electron executable. Diagnostic only, wholly synthetic loopback traffic.
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { mkdtempSync } = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, WebContentsView, session, shell, webContents } = require('electron');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');
const { installWriteGuard } = require('../../jiuwenswarm/channels/desktop/electron/workbench_nav/safety.cjs');

app.setPath('userData', mkdtempSync(path.join(os.tmpdir(), 'workpal-reload-probe-')));
const hits = [];
const server = http.createServer((req, res) => {
  hits.push(req.method + ' ' + req.url);
  res.setHeader('Cache-Control', 'no-store');
  if (req.url === '/redirect') {
    res.writeHead(303, { Location: '/list' });
    return res.end();
  }
  res.setHeader('Content-Type', 'text/html');
  res.end('<input id="memo"><script>window.ready = fetch("/read").then(r => r.status)</script>');
});

// Adapt the Electron debugger transport to the two CDP session operations used by the existing guard.
function debuggerSession(contents) {
  const client = contents.debugger;
  client.attach('1.3');
  const handlers = new Map();
  const dispatch = (_event, method, params) => handlers.get(method)?.(params);
  client.on('message', dispatch);
  return {
    on: (name, handler) => handlers.set(name, handler),
    send: (method, params) => client.sendCommand(method, params),
    detach() {
      client.removeListener('message', dispatch);
      client.detach();
    },
  };
}

async function exercise() {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = 'http://127.0.0.1:' + server.address().port;
  const owner = new BrowserWindow({ show: false });
  const views = createWorkbenchViews({ BaseWindow, WebContentsView, session, shell, getOwner: () => owner });
  const tab = 'probe';
  const partition = session.fromPartition('workbench-sandbox-' + tab);
  const requests = [];
  const terminal = new Map();
  const redirects = [];
  let strict = false;
  partition.webRequest.onBeforeRequest((d, done) => {
    const { origin: targetOrigin, pathname: route } = new URL(d.url);
    const deny = targetOrigin !== origin ||
      (strict && (d.method !== 'GET' || ![origin + '/list', origin + '/read'].includes(d.url)));
    requests.push({ route, method: d.method, type: d.resourceType, wc: d.webContentsId, id: d.id, deny });
    done({ cancel: deny });
  });
  partition.webRequest.onCompleted(d => terminal.set(d.id, 'completed'));
  partition.webRequest.onBeforeRedirect(d => redirects.push([d.id, d.statusCode]));
  partition.webRequest.onErrorOccurred(d => terminal.set(d.id, d.error));
  await views.open(tab, origin + '/list', 'Probe', { sandbox: true, appId: null, pinOrigin: true });
  const page = webContents.getAllWebContents().find(c => c.session === partition && c.getURL() === origin + '/list');
  assert.ok(page);
  const js = expression => page.executeJavaScript(expression);
  assert.equal(await js('window.ready'), 200);
  const documents = () => requests.filter(r => r.type === 'mainFrame');
  assert.equal(documents()[0].wc, page.id);
  assert.equal(documents()[0].method, 'GET');
  const lease = await views.acquireMcpTarget(tab, {
    leaseId: 'probe-lease', ownerPid: process.pid, expectedAppId: '',
  });
  assert.ok(lease?.targetId);
  assert.equal(views.acquireLease(tab, { leaseId: 'another' }).ok, false);
  let inputs = 0;
  page.on('before-input-event', () => { inputs++; });
  await js('document.querySelector("input").value = "draft"');
  assert.equal(await js('document.querySelector("input").value'), 'draft');
  console.log('exclusive lease, programmatic draft, input events', inputs);

  const reload = async () => {
    const finished = once(page, 'did-finish-load');
    page.reload();
    await finished;
    assert.equal(await js('window.ready'), 200);
  };
  const countBeforeHistory = documents().length;
  const changed = once(page, 'did-navigate-in-page');
  await js('history.pushState({}, "", "/list#filter")');
  await changed;
  assert.equal(documents().length, countBeforeHistory);
  const restored = once(page, 'did-navigate-in-page');
  await js('history.replaceState({}, "", "/list")');
  await restored;
  assert.equal(await js('document.querySelector("input").value'), 'draft');
  const fetchStatus = (route, method) => js(
    'fetch(' + JSON.stringify(route) + ', {method:' + JSON.stringify(method) + '}).then(r=>r.status,()=>0)',
  );
  const origins = new Set([origin]);
  const guard = await installWriteGuard({ newCDPSession: () => debuggerSession(page) }, page, origins);
  try {
    assert.ok(guard.active);
    await reload();
    assert.equal(await js('document.querySelector("input").value'), '');
    const start = hits.length;
    assert.equal(await fetchStatus('/delete', 'POST'), 0);
    const opaque = await fetchStatus('/opaque', 'POST');
    const get = await fetchStatus('/mark', 'GET');
    assert.ok(!hits.slice(start).includes('POST /delete'));
    console.log('navigation guard', { blocked: guard.blocked.length, opaque, get, received: hits.slice(start) });
  } finally {
    await guard.stop();
  }
  assert.equal(page.debugger.isAttached(), false);

  // Isolate session interception from the CDP experiment. No production listener is registered here.
  strict = true;
  const start = hits.length;
  await reload();
  for (const [route, method] of [['/opaque', 'POST'], ['/mark', 'GET'], ['/read', 'PATCH']]) {
    assert.equal(await fetchStatus(route, method), 0);
  }
  assert.deepEqual(hits.slice(start), ['GET /list', 'GET /read']);
  console.log('isolated session', { received: hits.slice(start), denied: requests.filter(r => r.deny).length });
  strict = false;
  const sendForm = async action => {
    const finished = once(page, 'did-finish-load');
    await js('const f = document.createElement("form"); f.method="POST"; f.action=' + JSON.stringify(action) +
      '; document.body.append(f); f.submit()');
    await finished;
    assert.equal(await js('window.ready'), 200);
  };
  await sendForm('/list');
  assert.equal(page.getURL(), origin + '/list');
  assert.equal(documents().at(-1).method, 'POST');
  await sendForm('/redirect');
  assert.equal(page.getURL(), origin + '/list');
  assert.deepEqual(documents().slice(-2).map(r => r.method), ['POST', 'GET']);
  assert.equal(documents().at(-1).id, documents().at(-2).id);
  assert.deepEqual(redirects, [[documents().at(-1).id, 303]]);
  assert.ok(documents().every(r => r.wc === page.id && terminal.get(r.id) === 'completed'));
  console.log('main frames', documents().map(r => [r.method, r.route, r.id, r.wc === page.id, terminal.get(r.id)]));
  const cancellations = requests.filter(r => r.deny).map(r => terminal.get(r.id));
  console.log('cancelled request terminals', cancellations);
  assert.deepEqual(cancellations, Array(3).fill('net::ERR_BLOCKED_BY_CLIENT'));
  // A second registration in the same session must not be assumed to compose with the first.
  strict = true;
  let secondListener = 0;
  partition.webRequest.onBeforeRequest((_details, done) => {
    secondListener++;
    done({ cancel: false });
  });
  const firstListener = requests.length;
  const replaced = await fetchStatus('/replacement', 'POST');
  assert.equal(requests.length, firstListener);
  assert.equal(secondListener, 1);
  assert.ok(hits.includes('POST /replacement'));
  console.log('second registration', { first: requests.length - firstListener, secondListener, replaced });
  assert.equal(views.releaseLease(tab, 'probe-lease'), true);
  assert.equal(views.getMcpTarget(tab, 'probe-lease').leases.has('probe-lease'), false);
  partition.webRequest.onBeforeRequest(null);
  partition.webRequest.onBeforeRedirect(null);
  partition.webRequest.onCompleted(null);
  partition.webRequest.onErrorOccurred(null);
  views.close(tab);
  owner.destroy();
}

async function faultInjection() {
  const missing = await installWriteGuard({
    newCDPSession: async () => { throw new Error('synthetic attach failure'); },
  }, {}, new Set());
  assert.equal(missing.active, false);
  await missing.stop();
  const sent = [];
  let paused;
  const broken = {
    on: (_name, handler) => { paused = handler; },
    async send(name) {
      sent.push(name);
      if (name !== 'Fetch.enable') throw new Error('synthetic transport failure');
    },
    async detach() { sent.push('detach'); throw new Error('synthetic detach failure'); },
  };
  const guard = await installWriteGuard({ newCDPSession: () => broken }, {}, new Set());
  paused({ requestId: '1', resourceType: 'Fetch', request: { method: 'POST', url: 'http://127.0.0.1/delete' } });
  paused({ requestId: '2', resourceType: 'Fetch', request: { method: 'GET', url: 'http://127.0.0.1/read' } });
  await guard.stop();
  assert.deepEqual(sent, ['Fetch.enable', 'Fetch.failRequest', 'Fetch.continueRequest', 'Fetch.disable', 'detach']);
  console.log('injected rejected commands', sent, 'reported blocked', guard.blocked.length);
}

app.on('window-all-closed', () => {});
const timer = setTimeout(() => { console.error('probe timeout'); app.exit(1); }, 30000);
app.whenReady().then(async () => {
  console.log('Electron', process.versions.electron, 'Chromium', process.versions.chrome);
  await exercise();
  await faultInjection();
}).finally(() => {
  clearTimeout(timer);
  server.close();
}).then(() => app.exit(0), error => {
  console.error(error);
  app.exit(1);
});
