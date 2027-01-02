'use strict';

const assert = require('node:assert/strict');
const { once, getEventListeners } = require('node:events');
const http = require('node:http');
const { app, session, webContents } = require('electron');
const { createListProbe } = require('./workbench_reload_isolated.guard.cjs');

app.setPath('userData', process.env.SWARM_TEST_PROFILE);
app.on('window-all-closed', () => {});

const LIST = 'GET /list';
const ROWS = 'GET /rows';
// Fault tests need a real request before the readout finishes. Only "late" tests the tail window.
const deniedRequest = 'await fetch("/mark").catch(() => {});';
const scripts = {
  missing: deniedRequest,
  callback: deniedRequest,
  networkError: deniedRequest,
  blocked: 'await Promise.allSettled([fetch("/opaque",{method:"POST"}),fetch("/mark"),fetch("/rows?a=1&a=2")]);',
  late: 'setTimeout(() => fetch("/mark").catch(() => {}), 100);',
  history: 'history.pushState({}, "", "#x"); history.replaceState({}, "", "/list");',
};
const partitions = new Set();

// Faults on the native event boundary, installed before the isolated host takes ownership.
function injectFault(partition, name) {
  const requests = partition.webRequest;
  if (name === 'register') {
    requests.onCompleted = () => { throw new Error('Simulated registration failure'); };
  }
  if (name === 'missing' || name === 'networkError') {
    const install = requests.onErrorOccurred.bind(requests);
    requests.onErrorOccurred = handler => install(handler && (d => {
      if (!d.url.endsWith('/mark')) return handler(d);
      if (name === 'networkError') handler({ ...d, error: 'net::ERR_CONNECTION_RESET' });
    }));
  }
  if (name === 'callback') {
    const install = requests.onBeforeRequest.bind(requests);
    requests.onBeforeRequest = handler => install(handler && ((d, reply) => handler(d, decision => {
      reply(decision);
      if (decision.cancel) throw new Error('Simulated callback failure');
    })));
  }
}

async function scenario(name, expected, expectedHits) {
  const hits = [];
  const controller = new AbortController();
  let first = true;
  let leakedCookie = false;
  const server = http.createServer((req, res) => {
    hits.push(req.method + ' ' + req.url);
    res.setHeader('Cache-Control', 'no-store');
    if (req.url === '/rows') {
      if (name === 'cancel') {
        controller.abort();
        return;
      }
      if (name === 'timeout') return;
      res.setHeader('Content-Type', 'application/json');
      return res.end(JSON.stringify(name === 'empty' ? [] : ['fresh']));
    }
    if (req.url !== '/list') {
      res.writeHead(404);
      return res.end();
    }
    const cold = first;
    first = false;
    if (cold) {
      leakedCookie = !!req.headers.cookie;
      res.setHeader('Set-Cookie', 'isolated=1; HttpOnly; SameSite=Strict');
    }
    if (!cold && name === 'redirect') {
      res.writeHead(303, { Location: '/login' });
      return res.end();
    }
    res.setHeader('Content-Type', 'text/html');
    if (!cold && name === 'download') res.setHeader('Content-Disposition', 'attachment');
    res.setHeader('Content-Security-Policy', "default-src 'none'; script-src 'nonce-fixture'; connect-src 'self'; " +
      "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; worker-src 'none'");
    if (!cold && name === 'login') return res.end('<title>Login</title>');
    res.end(`<link rel="icon" href="data:,"><script nonce="fixture">
      window.fixtureReady = (async () => {
        const rows = ${cold ? 'null' : 'await (await fetch("/rows")).json()'};
        ${cold ? '' : scripts[name] || ''}
        return { version: 1, rows };
      })()
    </script>`);
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  let page;
  let reloads = 0;
  const capture = (_event, wc) => {
    page = wc;
    const nativeReload = wc.reload.bind(wc);
    wc.reload = () => {
      reloads++;
      if (name === 'throw') throw new Error('Simulated synchronous dispatch failure');
      return nativeReload();
    };
  };
  app.once('web-contents-created', capture);
  const inject = partition => injectFault(partition, name);
  app.once('session-created', inject);
  let probe;
  try {
    if (name === 'preCancelled') controller.abort();
    probe = createListProbe(server.address().port, controller.signal, name === 'timeout' ? 3000 : 8000);
    if (name === 'preCancelled' || name === 'register') {
      assert.equal(await probe.ready, false);
      const outcome = await probe.result;
      assert.equal(outcome.error, expected);
      assert.equal(outcome.dispatch, 'not_dispatched');
      assert.equal(outcome.released, true);
      assert.equal(page, undefined);
      assert.deepEqual(hits, []);
      assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
      console.log(name, outcome.error);
      return;
    }
    if (!await probe.ready) assert.fail(name + ' initial: ' + JSON.stringify(await probe.result));
    assert.notEqual(page.session, session.defaultSession);
    assert.equal(page.session.isPersistent(), false);
    assert.equal(partitions.has(page.session), false);
    partitions.add(page.session);
    assert.equal(leakedCookie, false);
    assert.deepEqual(hits, [LIST]);
    if (name === 'cancelAtClose') page.once('destroyed', () => controller.abort());
    if (name === 'replace') {
      assert.throws(() => page.session.webRequest.onBeforeRequest(null), /Reserved fixture listener/);
    } else if (name === 'revoke') {
      controller.abort();
    } else if (name === 'destroy') {
      const destroyed = once(page, 'destroyed');
      page.close();
      await destroyed;
    }
    const prepared = ['replace', 'revoke', 'destroy'].includes(name);
    if (prepared) {
      assert.equal((await probe.execute('read')).error, 'refused');
    } else {
      assert.equal(probe.execute('read'), probe.result);
      assert.equal(probe.execute('read'), probe.result);
    }
    assert.equal((await probe.execute('other')).error, 'refused');
    const receipt = await probe.result;
    console.log(name, JSON.stringify(receipt), hits.join(','));
    if (!prepared) assert.equal(probe.execute('read'), probe.result);
    assert.equal(reloads, prepared ? 0 : 1);
    const dispatch = name === 'throw' ? 'unknown' : 'dispatched';
    assert.equal(receipt.dispatch, prepared ? 'not_dispatched' : dispatch);
    assert.equal(receipt.error, expected);
    assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
    assert.equal(receipt.destroyed, true);
    assert.ok(page.isDestroyed());
    assert.equal(receipt.released, name !== 'missing');
    assert.equal(receipt.pending, name === 'missing' ? 1 : 0);
    assert.deepEqual(hits, expectedHits);
    if (['success', 'empty'].includes(name)) {
      assert.equal(receipt.ok, true);
      assert.equal(receipt.generation, 2);
      assert.deepEqual(receipt.rows, name === 'empty' ? [] : ['fresh']);
      assert.equal(receipt.unsafe, false);
    } else {
      assert.equal(receipt.ok, false);
      assert.equal(receipt.rows, undefined);
      if (expected === 'blocked') {
        assert.equal(receipt.blocked, name === 'blocked' ? 3 : 1);
        assert.equal(receipt.unsafe, false);
      } else {
        assert.equal(receipt.unsafe, !prepared);
      }
    }
  } finally {
    app.removeListener('session-created', inject);
    app.removeListener('web-contents-created', capture);
    controller.abort();
    await probe?.result;
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
}

app.whenReady().then(async () => {
  console.log('Electron', process.versions.electron, 'Chromium', process.versions.chrome);
  const initial = [LIST];
  const documents = [LIST, LIST];
  const complete = [LIST, LIST, ROWS];
  await scenario('success', null, complete);
  await scenario('cancelAtClose', 'cancelled', complete);
  await scenario('empty', null, complete);
  await scenario('blocked', 'blocked', complete);
  await scenario('late', 'blocked', complete);
  await scenario('login', 'document_identity', documents);
  await scenario('history', 'navigation', complete);
  await scenario('redirect', 'redirect', documents);
  await scenario('download', 'headers', documents);
  await scenario('replace', 'listener_replaced', initial);
  await scenario('preCancelled', 'cancelled', []);
  await scenario('register', 'setup', []);
  await scenario('revoke', 'cancelled', initial);
  await scenario('destroy', 'destroyed', initial);
  await scenario('throw', 'dispatch_unknown', initial);
  await scenario('callback', 'callback', complete);
  await scenario('networkError', 'unverified_block', complete);
  await scenario('missing', 'incomplete', complete);
  await scenario('cancel', 'cancelled', complete);
  await scenario('timeout', 'timeout', complete);
  await scenario('success', null, complete);
  assert.equal(webContents.getAllWebContents().length, 0);
  console.log('isolated reload complete');
  app.exit(0);
}).catch(error => {
  console.error(error);
  app.exit(1);
});

