import assert from 'node:assert/strict';
import { test } from 'node:test';
import { useGenesisAuthStore } from '../node_modules/.cache/genesis-auth/auth/useGenesisAuthStore.mjs';
import { useGenesisModelsStore } from '../node_modules/.cache/genesis-auth/models/useGenesisModelsStore.mjs';

function deferred() {
  let resolve;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function setupWindow(t) {
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    dispatchEvent() {},
  };
  t.after(() => {
    delete globalThis.window;
  });
}

test('logout stays signed out when older auth responses arrive', async (t) => {
  setupWindow(t);
  const refresh = deferred();
  const status = deferred();
  t.mock.method(globalThis, 'fetch', (url) => {
    if (url.endsWith('/refresh')) return refresh.promise;
    if (url.endsWith('/status')) return status.promise;
    assert.equal(url, '/api/genesis/auth/logout');
    return Promise.resolve(Response.json({ logged_out: true }));
  });
  const session = { has_refresh_token: true, expires_at: 1 };
  useGenesisAuthStore.setState({ authenticated: true, session, status: 'authenticated' });

  const oldRefresh = useGenesisAuthStore.getState().refreshSession(true);
  const oldStatus = useGenesisAuthStore.getState().refreshStatus();
  await useGenesisAuthStore.getState().logout();
  refresh.resolve(Response.json({ authenticated: true, session }));
  status.resolve(Response.json({ authenticated: true, session, status: 'authenticated' }));
  await Promise.all([oldRefresh, oldStatus]);

  const next = useGenesisAuthStore.getState();
  assert.equal(next.status, 'signed_out');
  assert.equal(next.session, null);
  assert.equal(next.loading || next.refreshing, false);
});

test('a catalog response started before logout cannot restore enterprise models', async (t) => {
  setupWindow(t);
  const catalog = deferred();
  t.mock.method(globalThis, 'fetch', (url) => {
    if (url.startsWith('/api/genesis/models/')) return catalog.promise;
    assert.equal(url, '/api/genesis/auth/logout');
    return Promise.resolve(Response.json({ logged_out: true }));
  });

  const oldCatalog = useGenesisModelsStore.getState().fetchCatalog();
  await useGenesisAuthStore.getState().logout();
  catalog.resolve(Response.json({ gateway_ready: true, models: [{ id: 'previous-model' }] }));
  await oldCatalog;

  const next = useGenesisModelsStore.getState();
  assert.deepEqual(next.models, []);
  assert.equal(next.gatewayReady, false);
});

test('startLogin and openEcosystemApp use Electron openAppLink (RFC 8252) and SSO handoff launch_url', async (t) => {
  const openedLinks = [];
  const listeners = new Map();
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    jiuwenDesktop: {
      openAppLink: async (url) => {
        openedLinks.push(url);
        return true;
      },
    },
    open() {
      throw new Error('window.open must not be called in Electron when openAppLink exists');
    },
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    dispatchEvent(evt) {
      const fn = listeners.get(evt.type);
      if (fn) fn(evt);
    },
    setInterval() {
      return 1;
    },
    clearInterval() {},
    setTimeout() {
      return 1;
    },
    clearTimeout() {},
  };
  globalThis.document = {
    visibilityState: 'visible',
    addEventListener() {},
  };
  t.after(() => {
    delete globalThis.window;
    delete globalThis.document;
  });

  t.mock.method(globalThis, 'fetch', (url, init) => {
    if (url === '/api/genesis/auth/login/start') {
      return Promise.resolve(
        Response.json({
          flow_id: 'flow-1',
          authorize_url: 'http://127.0.0.1:9100/genesis-auth/oauth2/authorize?state=abc',
          redirect_uri: 'http://127.0.0.1:19199/api/genesis/auth/callback',
          expires_in: 600,
        }),
      );
    }
    if (url === '/api/genesis/auth/login/cancel') {
      return Promise.resolve(Response.json({ flow_id: 'flow-1', status: 'cancelled' }));
    }
    if (url === '/api/genesis/auth/sso/launch') {
      const parsed = JSON.parse(String(init?.body || '{}'));
      assert.equal(parsed.target_app, 'genesis-studio');
      assert.equal(parsed.surface, 'external_browser');
      return Promise.resolve(
        Response.json({
          supported: true,
          mode: 'handoff_redirect',
          launch_url: 'http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-999',
          expires_in: 30,
        }),
      );
    }
    return Promise.resolve(Response.json({ ok: true }));
  });

  useGenesisAuthStore.setState({ authenticated: false, status: 'signed_out', session: null, loggingOut: false });
  await useGenesisAuthStore.getState().startLogin();
  assert.equal(openedLinks[0], 'http://127.0.0.1:9100/genesis-auth/oauth2/authorize?state=abc');
  assert.equal(useGenesisAuthStore.getState().popupBlocked, false);
  await useGenesisAuthStore.getState().cancelLogin();

  useGenesisAuthStore.setState({ authenticated: true, status: 'authenticated' });
  await useGenesisAuthStore.getState().openEcosystemApp('genesis-studio', 'http://127.0.0.1:8100/genesis-studio');
  assert.equal(openedLinks[1], 'http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-999');
});

test('openEcosystemApp aborts and does not open stale handoff link if logout occurs in flight', async (t) => {
  const openedLinks = [];
  const launchDeferred = deferred();
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    jiuwenDesktop: {
      openAppLink: async (url) => {
        openedLinks.push(url);
        return true;
      },
    },
    dispatchEvent() {},
    addEventListener() {},
  };
  t.after(() => {
    delete globalThis.window;
  });

  t.mock.method(globalThis, 'fetch', (url) => {
    if (url === '/api/genesis/auth/sso/launch') return launchDeferred.promise;
    if (url === '/api/genesis/auth/logout') return Promise.resolve(Response.json({ logged_out: true }));
    return Promise.resolve(Response.json({ ok: true }));
  });

  useGenesisAuthStore.setState({ authenticated: true, status: 'authenticated', loggingOut: false });
  const pendingLaunch = useGenesisAuthStore
    .getState()
    .openEcosystemApp('genesis-studio', 'http://127.0.0.1:8100/genesis-studio');
  await useGenesisAuthStore.getState().logout();
  launchDeferred.resolve(
    Response.json({
      supported: true,
      mode: 'handoff_redirect',
      launch_url: 'http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=stale-ticket',
    }),
  );
  await pendingLaunch;

  assert.deepEqual(openedLinks, []);
});




test('refresh switches browser ownership on issuer, tenant or subject changes only', async (t) => {
  setupWindow(t);
  const previous = useGenesisAuthStore.getState();
  t.after(() => useGenesisAuthStore.setState(previous));
  let resets = 0;
  window.jiuwenDesktop = { workbench: { async clearSessionData() { resets++; } } };
  let session = { issuer: 'a', user: { tenant_id: 'x', sub: 'person' }, has_refresh_token: false };
  useGenesisAuthStore.setState({ authenticated: true, session });
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.endsWith('/catalog')) return Response.json({ authenticated: true });
    assert.ok(url.endsWith('/refresh'));
    return Response.json({ authenticated: true, ok: true, session });
  });
  const refresh = async () => assert.equal(await previous.refreshSession(true), true);
  await refresh();
  assert.equal(resets, 0);
  session = { ...session, issuer: 'b' };
  await refresh();
  assert.equal(resets, 1);
  session = { ...session, user: { ...session.user, tenant_id: 'y' } };
  await refresh();
  assert.equal(resets, 2);
  session = { ...session, user: { ...session.user, sub: 'someone' } };
  await refresh();
  await refresh();
  assert.equal(resets, 3);
});
