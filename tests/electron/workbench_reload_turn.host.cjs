'use strict';

// Dedicated test binary. No remote debugging port, preload, user partition or desktop bootstrap.
const { app, webContents } = require('electron');
const { createHash, randomBytes } = require('node:crypto');
const http = require('node:http');
const fs = require('node:fs');
const { createListProbe } = require('./workbench_reload_isolated.guard.cjs');

const config = JSON.parse(process.env.RELOAD_TEST);
delete process.env.RELOAD_TEST;
const origin = 'http://127.0.0.1:' + config.port;
const controller = new AbortController();
const abort = () => controller.abort();
let feed;
const token = () => randomBytes(16).toString('hex');
const emit = data => feed.write(JSON.stringify(data) + '\n');
const requireProof = value => { if (!value) throw new Error('Missing host evidence'); };

app.setPath('userData', config.profile);
app.on('window-all-closed', () => {});
const guardDeadline = performance.now() + 25000;
let targetId;
let view;
let seq = 0;
let frame;
let loader;
let documentRequest;
let initialOrder;
let rejectedAt;
let captured = false;
let verified = false;
let nativeCalls = 0;
const started = new Map();
const denied = new Set();
const responses = new Map();

// The Network and Page domains are independent. Never read until both have
// identified the same committed loader, even if loadingFinished arrived first.
async function readBody(id) {
  const owner = started.get(id);
  requireProof(owner && owner === loader);
  const body = await view.debugger.sendCommand('Network.getResponseBody', { requestId: id });
  requireProof(!body.base64Encoded && owner === loader && started.get(id) === owner);
  if (id === documentRequest.id) {
    requireProof(responses.get(id) === 'text/html' &&
      createHash('sha256').update(body.body).digest('hex') === config.templates[seq - 1]);
    verified = true;
  } else {
    requireProof(responses.get(id) === 'application/json' && !captured && seq === 2);
    emit({ event: 'body', id, text: body.body });
    captured = true;
  }
  started.delete(id);
}

// Only these CDP commands are available. Capture at initiation, never infer a
// document from the URL of a response or from data supplied by the renderer.
async function event(method, payload) {
  const id = payload.requestId;
  if (method === 'Page.frameNavigated') {
    const doc = payload.frame;
    if (doc.url === 'about:blank' && !seq) return;
    requireProof(!doc.parentId && doc.url === origin + '/list' && doc.loaderId && doc.loaderId !== loader &&
      documentRequest && documentRequest.frame === doc.id && started.get(documentRequest.id) === doc.loaderId);
    loader = doc.loaderId;
    frame = doc.id;
    seq++;
    verified = false;
    emit({ event: 'commit', seq });
    if (seq === 1) initialOrder = documentRequest.finished ? 'network_first' : 'commit_first';
    if (documentRequest.finished) await readBody(documentRequest.id);
  } else if (method === 'Network.requestWillBeSent') {
    const req = payload.request;
    if (req.url.startsWith('data:')) return;
    requireProof(!payload.redirectResponse && !started.has(id) && !responses.has(id) && started.size < 12);
    if (payload.type === 'Document') {
      requireProof(req.url === origin + '/list' && req.method === 'GET' && payload.frameId && payload.loaderId &&
        (!documentRequest || (seq === 1 && verified && !started.size)));
      documentRequest = { id, frame: payload.frameId, finished: false };
      verified = false;
    } else {
      requireProof(payload.frameId === frame && payload.loaderId === loader && seq === 2);
      if (req.url !== origin + '/rows' || req.method !== 'GET') denied.add(id);
    }
    started.set(id, payload.loaderId);
    emit({ event: 'start', id, url: req.url, method: req.method, seq });
  } else if (method === 'Network.responseReceived' && started.has(id)) {
    const response = payload.response;
    requireProof(response.status === 200 && !response.fromDiskCache && !response.fromServiceWorker &&
      !denied.has(id) && response.url === origin + (id === documentRequest.id ? '/list' : '/rows'));
    responses.set(id, response.mimeType);
  } else if (method === 'Network.loadingFinished' && started.has(id)) {
    requireProof(responses.has(id) && payload.encodedDataLength <= 2 * 1024 * 1024);
    if (id === documentRequest.id) {
      requireProof(!documentRequest.finished);
      documentRequest.finished = true;
      if (started.get(id) !== loader) return;
    }
    await readBody(id);
  } else if (method === 'Network.loadingFailed' && started.has(id)) {
    requireProof(denied.has(id) && payload.errorText === 'net::ERR_BLOCKED_BY_CLIENT');
    started.delete(id);
    emit({ event: 'denied', id });
  }
}

// Test the two orders of the CDP domain notifications with real, unmodified frames.
let heldFrame;
async function observe(name, data) {
  if (config.bodyBeforeCommit && name === 'Page.frameNavigated' && data.frame.url === origin + '/list' &&
      !seq && !documentRequest?.finished) {
    requireProof(!heldFrame);
    heldFrame = data;
    return;
  }
  await event(name, data);
  if (heldFrame && name === 'Network.loadingFinished' && data.requestId === documentRequest.id) {
    const frame = heldFrame;
    heldFrame = undefined;
    await event('Page.frameNavigated', frame);
  }
}

const observer = {
  async attach(page) {
    view = page;
    const reload = page.reload.bind(page);
    page.reload = () => { nativeCalls++; return reload(); };
    page.debugger.attach('1.3');
    page.debugger.on('message', (_, name, data) => observe(name, data).catch(() => {
      rejectedAt ||= name;
      abort();
    }));
    page.debugger.on('detach', () => { if (!terminal) abort(); });
    await page.debugger.sendCommand('Page.enable');
    await page.debugger.sendCommand('Network.enable');
    targetId = (await page.debugger.sendCommand('Target.getTargetInfo')).targetInfo.targetId;
    requireProof(targetId && !page.session.isPersistent());
  },
  async loaded(phase) {
    const initial = phase === 'initial';
    while (!controller.signal.aborted && (!verified || started.size)) {
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    requireProof(!controller.signal.aborted && seq === (initial ? 1 : 2));
    return { version: 1, rows: null };
  },
  hasList: () => captured,
};

let probe;
let binding;
let operation;
let grant;
let expires;
let remaining = 25000;
let deadline = guardDeadline;
let watchdog;
let running;
let terminal;
let consumed = false;
let completed = false;

function arm(until) {
  clearTimeout(watchdog);
  watchdog = setTimeout(abort, Math.max(0, until - performance.now()));
}

function dispatch(path, body) {
  const prepare = path === '/automation/reload-prepare';
  const execute = path === '/automation/reload-execute';
  const finish = path === '/automation/reload-finish';
  requireProof(prepare || execute || finish);
  const fields = [...Object.keys(binding), 'operation_id', 'budget_ms'];
  if (!prepare) fields.push('grant');
  if (finish) fields.push('mode');
  requireProof(Object.keys(body).length === fields.length && fields.every(key => Object.hasOwn(body, key)) &&
    Object.entries(binding).every(([key, value]) => body[key] === value) &&
    typeof body.operation_id === 'string' && /^[a-f0-9]{32}$/.test(body.operation_id) &&
    Number.isSafeInteger(body.budget_ms) && body.budget_ms > 0 && body.budget_ms <= remaining);
  remaining = body.budget_ms;
  deadline = Math.min(deadline, performance.now() + remaining);
  if (prepare) {
    requireProof(!operation && remaining > 2400 && probe.prepared() && seq === 1 && !started.size && verified);
    operation = body.operation_id;
    grant = token();
    expires = Math.min(deadline - 2400, performance.now() + 5000);
    arm(expires);
    return { grant };
  }
  requireProof(operation && operation === body.operation_id && body.grant === grant);
  if (execute) {
    if (running && !completed && !terminal) return running;
    requireProof(!consumed && !terminal && performance.now() < expires && remaining > 2400 &&
      view.debugger.isAttached() && probe.prepared() && verified && !started.size && seq === 1);
    consumed = true;
    arm(deadline - 750);
    probe.execute(operation);
    running = probe.action.then(action => {
      requireProof(action && probe.sealed() && !started.size && action.blocked === denied.size &&
        nativeCalls === 1 && action.generation === seq && seq === 2 && action.dispatch === 'dispatched');
      return action;
    });
    return running;
  }
  if (body.mode === 'complete') {
    requireProof(running && !terminal && probe.sealed() && verified && view.debugger.isAttached() && !started.size);
    completed = true;
    return { sealed: true };
  }
  requireProof(body.mode === 'close' || body.mode === 'stop');
  if (terminal) return terminal;
  consumed = true;
  if (body.mode === 'close') {
    requireProof(completed && probe.sealed() && view.debugger.isAttached());
    probe.close();
  } else abort();
  terminal = probe.result.then(result => {
    const safe = !started.size && result.released && result.destroyed && !result.pending &&
      (body.mode === 'close' ? !result.unsafe && completed : result.dispatch === 'not_dispatched');
    return { destroyed: result.destroyed, guard_settled: safe, unsafe_effect: !safe, pending_count: result.pending };
  });
  return terminal;
}

const server = http.createServer(async (req, res) => {
  try {
    requireProof(req.method === 'POST' && req.headers.authorization === 'Bearer ' + config.secret &&
      !req.headers.origin && req.headers['content-type'] === 'application/json');
    if (req.url === '/observe') {
      const pid = Number(req.headers['x-owner-pid']);
      requireProof(!feed && Number.isSafeInteger(pid) && pid > 0);
      feed = res;
      res.writeHead(200, { 'Content-Type': 'application/x-ndjson' });
      res.flushHeaders();
      res.on('close', abort);
      start(pid).catch(abort);
      return;
    }
    let raw = '';
    for await (const chunk of req) {
      raw += chunk;
      requireProof(raw.length <= 2048);
    }
    const body = JSON.parse(raw);
    requireProof(JSON.stringify(body) === raw);
    const answer = await dispatch(req.url, body);
    res.end(JSON.stringify(answer));
  } catch {
    res.writeHead(409).end();
  }
});
server.requestTimeout = 5000;
async function start(ownerPid) {
  probe = createListProbe(config.port, controller.signal, 25000, observer);
  probe.result.then(result => {
    clearTimeout(watchdog);
    const audit = { event: 'release', destroyed: result.destroyed, released: result.released, nativeCalls,
      initialOrder, rejectedAt, generation: result.generation,
      pending: result.pending, remainingViews: webContents.getAllWebContents().length, reason: result.error };
    fs.writeFileSync(config.trace + '.release', JSON.stringify(audit), { flag: 'wx' });
    if (!feed.destroyed) feed.end(JSON.stringify(audit) + '\n');
    // Drain the event feed AND any concurrent finish reply before exiting.
    // A disconnected peer may already have closed the feed. The release
    // report on disk is still mandatory and is verified independently.
    server.close(() => app.exit(0));
    server.closeIdleConnections();
  });
  if (!await probe.ready) return;
  binding = { protocol: 1, targetId, ownerPid, tabId: config.tab, leaseId: token() };
  emit({ event: 'ready', port: server.address().port, binding });
}

app.whenReady().then(() => {
  setTimeout(() => app.exit(1), 30000).unref();
  server.listen(0, '127.0.0.1', () => process.stdout.write(String(server.address().port) + '\n'));
}).catch(() => app.exit(1));
