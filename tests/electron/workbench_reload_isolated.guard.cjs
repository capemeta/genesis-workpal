'use strict';

// Test-only host. A single disposable WebContents owns one cold document and one reload.
// The only application is the closed loopback fixture in workbench_reload_isolated.fixture.cjs.
const { randomUUID } = require('node:crypto');
const { session, WebContentsView } = require('electron');

const TAIL_MS = 400;
const CLOSE_MS = 750;
const MAX_REQUESTS = 12;

function createListProbe(port, signal, budgetMs = 8000, observer = null) {
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid fixture port');
  const origin = 'http://127.0.0.1:' + port;
  const url = origin + '/list';
  const partition = session.fromPartition('workpal-list-probe-' + randomUUID(), { cache: false });
  const requests = partition.webRequest;
  const records = new Map();
  const unregister = [];
  const ready = Promise.withResolvers();
  const result = Promise.withResolvers();
  const action = Promise.withResolvers();
  const deadline = performance.now() + budgetMs;
  const watchdog = setTimeout(() => stop('timeout'), budgetMs);
  let phase = 'initial';
  let view;
  let page;
  let pageId;
  let operation;
  let dispatch = 'not_dispatched';
  let generation = 0;
  let cold = false;
  let commits = 0;
  let loaded = false;
  let started = false;
  let documentRequest;
  let listRequest;
  let tail;
  let closing;
  let forceClose;
  let error;
  let rows;
  let blocked = 0;
  let pending = 0;
  let released = false;
  const abort = () => stop('cancelled');

  function settle() {
    if (phase !== 'closing') return;
    const destroyed = !page || page.isDestroyed();
    clearTimeout(forceClose);
    if (destroyed && pending === 0) {
      clearTimeout(closing);
      try {
        for (const remove of unregister) remove();
        partition.removeListener('will-download', denyEvent);
        partition.setPermissionRequestHandler(null);
        partition.setPermissionCheckHandler(null);
        released = true;
      } catch {
        error ||= 'cleanup';
      }
    }
    if (!released) error ||= 'unsettled';
    if (signal.aborted) error = 'cancelled';
    if (performance.now() >= deadline) error ||= 'timeout';
    signal.removeEventListener('abort', abort);
    phase = 'closed';
    view = undefined;
    const ok = !error && !blocked;
    result.resolve(Object.freeze({
      ok, error: error || (blocked ? 'blocked' : null),
      dispatch,
      unsafe: !!error && (!!operation || !released || pending > 0),
      generation, blocked, pending, destroyed, released,
      rows: ok ? rows : undefined,
    }));
  }

  function drain() {
    if (phase !== 'closing' || pending) return;
    if (!page || page.isDestroyed()) setImmediate(settle);
    else closeView();
  }

  function closeView() {
    clearTimeout(forceClose);
    try {
      if (page && !page.isDestroyed()) page.close();
    } catch {
      error ||= 'close';
    }
  }

  function stop(reason) {
    if (phase === 'closed') return;
    error ||= reason;
    if (phase === 'closing') return;
    phase = 'closing';
    ready.resolve(false);
    action.resolve(null);
    clearTimeout(watchdog);
    clearTimeout(tail);
    closing = setTimeout(settle, CLOSE_MS);
    // Give Chromium a chance to report cancellation while the owning WebContents still exists.
    if (pending) {
      forceClose = setTimeout(closeView, 250);
      try {
        if (page && !page.isDestroyed()) page.stop();
      } catch {
        error ||= 'stop_failed';
      }
    }
    drain();
  }

  function denyEvent(event) {
    event.preventDefault();
    stop('unexpected_action');
  }

  function classify(d) {
    if (!page || page.isDestroyed() || d.webContentsId !== page.id ||
        !Number.isSafeInteger(d.id) || records.has(d.id) || records.size >= MAX_REQUESTS ||
        !['initial', 'reload'].includes(phase) || performance.now() >= deadline) {
      return 'invalid';
    }
    if (d.method === 'GET' && !d.uploadData && !blocked) {
      if (d.resourceType === 'mainFrame' && d.url === url && !documentRequest) return 'document';
      if (d.resourceType === 'xhr' && d.url === origin + '/rows' && phase === 'reload' &&
          commits === 1 && !listRequest && d.frame === page.mainFrame) return 'list';
    }
    return 'deny';
  }

  function before(d, reply) {
    let kind = 'invalid';
    try {
      kind = classify(d);
      if (kind !== 'invalid') {
        const record = { kind, url: d.url, method: d.method, type: d.resourceType, done: false };
        records.set(d.id, record);
        pending++;
        if (kind === 'document') documentRequest = record;
        if (kind === 'list') listRequest = record;
        if (kind === 'deny') blocked++;
      }
    } catch {
      kind = 'invalid';
    }
    try {
      reply({ cancel: kind === 'invalid' || kind === 'deny' });
    } catch {
      return stop('callback');
    }
    if (kind === 'invalid') stop('request_identity');
  }

  function terminal(d, completed) {
    const record = records.get(d.id);
    if (!record || record.done || d.url !== record.url || d.method !== record.method ||
        d.resourceType !== record.type || d.webContentsId !== pageId) return stop('terminal_identity');
    record.done = true;
    pending--;
    if (record.kind === 'deny') {
      if (completed || d.error !== 'net::ERR_BLOCKED_BY_CLIENT') stop('unverified_block');
    } else {
      const expected = record.kind === 'document' ? 'text/html' : 'application/json';
      const mime = Object.entries(d.responseHeaders || {}).filter(([name]) => name.toLowerCase() === 'content-type');
      if (!completed || d.statusCode !== 200 || d.fromCache !== false ||
          mime.length !== 1 || mime[0][1].length !== 1 || mime[0][1][0] !== expected) stop('response');
    }
    prepareIfReady();
    drain();
  }

  // Electron replaces an existing callback on registration. Own the instance for its lifetime.
  // This prevents accidental replacement in this isolated app, not arbitrary main-process code.
  function register(name, handler) {
    const install = requests[name].bind(requests);
    install(handler);
    unregister.push(() => install(null));
    Object.defineProperty(requests, name, {
      value() {
        stop('listener_replaced');
        throw new Error('Reserved fixture listener');
      },
      writable: false, configurable: false,
    });
  }

  function current() {
    return !signal.aborted && performance.now() < deadline && !page.isDestroyed() &&
      view.webContents === page && page.session === partition && page.getURL() === url &&
      page.mainFrame.frames.length === 0 &&
      started && commits === 1 && loaded && documentRequest?.done && !pending;
  }

  // The renderer readout and the session completion event can arrive in either order.
  function prepareIfReady() {
    if (phase !== 'initial' || !cold || pending) return;
    if (!current() || blocked) return stop('not_cold');
    phase = 'prepared';
    ready.resolve(true);
  }

  async function didLoad() {
    const loading = phase;
    if (!['initial', 'reload'].includes(loading) || loaded || commits !== 1) return stop('unexpected_load');
    loaded = true;
    try {
      // Only the synthetic application has this fixed readout. Network admission never depends on it.
      const data = observer ? await observer.loaded(loading) : await page.executeJavaScript('window.fixtureReady');
      if (phase !== loading) return;
      if (data?.version !== 1) return stop('document_identity');
      if (loading === 'initial') {
        if (data.rows !== null) return stop('not_cold');
        cold = true;
        prepareIfReady();
        return;
      }
      tail = setTimeout(() => {
        if (observer) {
          const hasList = Boolean(listRequest?.done);
          if (!current() || generation !== 2 || observer.hasList() !== hasList) {
            return stop('incomplete');
          }
          // Seal before handoff. Even a permitted GET is forbidden from now on.
          phase = 'sealed';
          action.resolve({ generation, dispatch, blocked, pending, hasList });
          return;
        }
        if (!current() || generation !== 2 || !listRequest?.done || !Array.isArray(data.rows) ||
            data.rows.length > 1 || data.rows.some(row => row !== 'fresh')) return stop('incomplete');
        rows = Object.freeze(data.rows);
        stop();
      }, TAIL_MS);
    } catch {
      stop('read_failed');
    }
  }

  function execute(id) {
    if (operation && operation === id) return result.promise;
    if (!id || typeof id !== 'string' || phase !== 'prepared') return Promise.resolve({ ok: false, error: 'refused' });
    if (!current() || deadline - performance.now() <= TAIL_MS + CLOSE_MS) {
      stop('expired');
      return result.promise;
    }
    operation = id;
    phase = 'reload';
    commits = 0;
    started = loaded = false;
    documentRequest = undefined;
    dispatch = 'unknown';
    try {
      page.reload();
      dispatch = 'dispatched';
    } catch {
      stop('dispatch_unknown');
    }
    return result.promise;
  }

  signal.addEventListener('abort', abort, { once: true });
  try {
    if (signal.aborted) abort();
    else {
      register('onBeforeRequest', before);
      register('onHeadersReceived', (d, reply) => {
        const redirect = d.statusCode >= 300 && d.statusCode < 400;
        const deny = d.statusCode !== 200 || Object.keys(d.responseHeaders || {})
          .some(key => key.toLowerCase() === 'content-disposition');
        try {
          reply({ cancel: deny });
        } catch {
          return stop('callback');
        }
        if (deny) stop(redirect ? 'redirect' : 'headers');
      });
      register('onBeforeRedirect', () => stop('redirect'));
      register('onCompleted', d => terminal(d, true));
      register('onErrorOccurred', d => terminal(d, false));
      partition.setPermissionRequestHandler((_wc, _permission, reply) => { reply(false); stop('permission'); });
      partition.setPermissionCheckHandler(() => false);
      partition.on('will-download', denyEvent);
      view = new WebContentsView({ webPreferences: {
        session: partition, sandbox: true, contextIsolation: true, nodeIntegration: false,
        devTools: false, disableDialogs: true, backgroundThrottling: false,
      } });
      page = view.webContents;
      pageId = page.id;
      page.setWindowOpenHandler(() => { stop('popup'); return { action: 'deny' }; });
      for (const event of ['will-navigate', 'will-redirect', 'before-input-event']) page.on(event, denyEvent);
      for (const event of ['did-navigate-in-page', 'did-fail-load', 'render-process-gone', 'will-prevent-unload']) {
        page.on(event, () => stop(event));
      }
      let booting = !!observer;
      page.on('did-start-navigation', event => {
        if (booting && event.url === 'about:blank') return;
        if (started || !event.isMainFrame || event.isSameDocument || event.url !== url) return stop('navigation');
        started = true;
      });
      page.on('did-navigate', (_event, target, status) => {
        if (booting && target === 'about:blank') return;
        if (!started || !documentRequest || commits || target !== url || status !== 200) return stop('commit');
        commits++;
        generation++;
      });
      page.on('did-finish-load', () => {
        if (!booting) return didLoad();
        if (page.getURL() !== 'about:blank') stop('unexpected_bootstrap');
      });
      page.once('destroyed', () => {
        if (phase !== 'closing') stop('destroyed');
        drain();
      });
      const load = () => {
        if (phase === 'initial') page.loadURL(url).catch(() => stop('load_failed'));
      };
      // Start a renderer before enabling the read-only debugger domains.
      if (observer) page.loadURL('about:blank').then(() => {
        booting = false;
        return observer.attach(page);
      }).then(load, () => stop('observer'));
      else load();
    }
  } catch {
    stop('setup');
  }
  return {
    ready: ready.promise, execute, result: result.promise,
    action: action.promise,
    prepared: () => phase === 'prepared' && current(),
    sealed: () => phase === 'sealed' && current(),
    close() {
      stop(phase === 'sealed' && current() ? undefined : 'unconfirmed');
      return result.promise;
    },
  };
}

module.exports = { createListProbe };

