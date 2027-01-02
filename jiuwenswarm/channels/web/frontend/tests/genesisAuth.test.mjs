import assert from 'node:assert/strict';
import { test } from 'node:test';
import { useGenesisAuthStore } from '../node_modules/.cache/genesis-auth/auth/useGenesisAuthStore.mjs';
import { deriveEffectiveAccountState } from '../node_modules/.cache/genesis-auth/auth/effectiveAuthState.mjs';
import {
  broadcastGenesisAuthChange,
  GENESIS_AUTH_SYNC_STORAGE_KEY,
  subscribeGenesisAuthSync,
} from '../node_modules/.cache/genesis-auth/auth/genesisAuthEvents.mjs';
import {
  buildDiagnosticSnapshotText,
  canAccessGenesisAdmin,
  computeDirtyConfigUpdates,
  extractEndpointDisplay,
} from '../node_modules/.cache/genesis-auth/auth/genesisAuthConfigModel.mjs';
import { useGenesisModelsStore } from '../node_modules/.cache/genesis-auth/models/useGenesisModelsStore.mjs';
import {
  getGovernanceStatusSnapshot,
  resetGovernanceModeForTest,
  setGovernanceStatusSnapshot,
  shouldHideLocalCustomModels,
  subscribeGovernanceRefresh,
} from '../node_modules/.cache/genesis-auth/governance/governanceStatus.mjs';
import { useGenesisSkillsStore } from '../node_modules/.cache/genesis-auth/skills/useGenesisSkillsStore.mjs';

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

  const launchBodies = [];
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
      launchBodies.push(parsed);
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
  assert.equal(launchBodies[0].target_app, 'genesis-studio');
  assert.equal('target_path' in launchBodies[0], false);

  await useGenesisAuthStore
    .getState()
    .openEcosystemApp('genesis-admin', 'http://127.0.0.1:8103/genesis-admin/my-usage', '/my-usage');
  assert.equal(openedLinks[2], 'http://127.0.0.1:9100/genesis-auth/sso/handoff?ticket=tkt-999');
  assert.equal(launchBodies[1].target_app, 'genesis-admin');
  assert.equal(launchBodies[1].target_path, '/my-usage');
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
    return Response.json({
      authenticated: true,
      ok: true,
      session,
      config: { studio_web_url: '', admin_web_url: 'http://127.0.0.1:8103/genesis-admin' },
    });
  });
  const refresh = async () => assert.equal(await previous.refreshSession(true), true);
  await refresh();
  assert.equal(resets, 0);
  assert.equal(useGenesisAuthStore.getState().config?.studio_web_url, '');
  assert.equal(useGenesisAuthStore.getState().config?.admin_web_url, 'http://127.0.0.1:8103/genesis-admin');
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

test('session without refresh token schedules expiry reconciliation and clears catalogs', async (t) => {
  const timers = [];
  const storage = new Map();
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    dispatchEvent() {},
    addEventListener() {},
    removeEventListener() {},
    setTimeout(fn, delay) {
      timers.push({ fn, delay });
      return timers.length;
    },
    clearTimeout() {},
    localStorage: {
      getItem(key) {
        return storage.has(key) ? storage.get(key) : null;
      },
      setItem(key, value) {
        storage.set(key, String(value));
      },
      removeItem(key) {
        storage.delete(key);
      },
    },
  };
  globalThis.document = {
    visibilityState: 'visible',
    addEventListener() {},
    removeEventListener() {},
  };
  t.after(() => {
    delete globalThis.window;
    delete globalThis.document;
  });

  const session = {
    issuer: 'http://127.0.0.1:9100/genesis-auth',
    has_refresh_token: false,
    expires_at: Date.now() / 1000 + 30,
    expires_in: 30,
    user: { sub: 'user-expiry', tenant_id: 'tenant-1' },
  };
  let statusCalls = 0;
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (String(url).endsWith('/api/genesis/auth/status')) {
      statusCalls += 1;
      if (statusCalls === 1) {
        return Response.json({ authenticated: true, status: 'authenticated', session, config: null, last_error: null });
      }
      return Response.json({ authenticated: false, status: 'expired', session: null, config: null, last_error: null });
    }
    return Response.json({});
  });

  useGenesisAuthStore.setState({ authenticated: true, status: 'authenticated', session, error: null, loggingOut: false });
  useGenesisModelsStore.setState({ initialized: true, models: [{ id: 'stale-model' }] });
  useGenesisSkillsStore.setState({ initialized: true, items: [{ resource_id: 'stale-skill' }] });

  await useGenesisAuthStore.getState().refreshStatus(true);
  const expiryTimer = timers.find((timer) => timer.delay > 20_000 && timer.delay <= 31_000);
  assert.ok(expiryTimer, 'expected an expiry watcher timer for tokens without refresh_token');

  expiryTimer.fn();
  for (let i = 0; i < 40 && useGenesisAuthStore.getState().status !== 'expired'; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 5));
  }

  const state = useGenesisAuthStore.getState();
  assert.equal(state.authenticated, false);
  assert.equal(state.status, 'expired');
  assert.equal(state.session, null);
  assert.equal(state.error?.code, 'SESSION_EXPIRED');
  assert.deepEqual(useGenesisModelsStore.getState().models, []);
  assert.deepEqual(useGenesisSkillsStore.getState().items, []);
});

test('enterprise model catalog SESSION_EXPIRED marks auth status stale', async (t) => {
  const events = [];
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    dispatchEvent(event) {
      events.push(event?.type);
    },
    addEventListener() {},
  };
  t.after(() => {
    delete globalThis.window;
  });
  t.mock.method(globalThis, 'fetch', () =>
    Promise.resolve(
      Response.json({
        authenticated: false,
        gateway_ready: false,
        tenant_name: '',
        models: [],
        quota: null,
        synced_at: null,
        error: { code: 'SESSION_EXPIRED', message: 'expired' },
      }),
    ),
  );

  await useGenesisModelsStore.getState().fetchCatalog();
  assert.ok(events.includes('genesis-auth-status-stale'));
});

test('transient refresh failure keeps the signed-in state and retries later', async (t) => {
  const timers = [];
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    dispatchEvent() {},
    addEventListener() {},
    setTimeout(fn, delay) {
      timers.push({ fn, delay });
      return timers.length;
    },
    clearTimeout() {},
  };
  t.after(() => {
    delete globalThis.window;
  });
  t.mock.method(globalThis, 'fetch', () =>
    Promise.resolve(
      Response.json(
        { error: { code: 'AUTH_SERVER_ERROR', message: 'idp down', recoverable: true } },
        { status: 502 },
      ),
    ),
  );

  const session = {
    issuer: 'http://127.0.0.1:9100/genesis-auth',
    has_refresh_token: true,
    expires_at: Date.now() / 1000 + 600,
    user: { sub: 'user-transient', tenant_id: 'tenant-1' },
  };
  useGenesisAuthStore.setState({ authenticated: true, status: 'authenticated', session, error: null, loggingOut: false });

  const ok = await useGenesisAuthStore.getState().refreshSession(false, true);
  assert.equal(ok, false);
  const state = useGenesisAuthStore.getState();
  assert.equal(state.authenticated, true);
  assert.equal(state.status, 'authenticated');
  assert.equal(state.session, session);
  assert.ok(timers.some((timer) => timer.delay === 60_000));
});

test('auth sync broadcasts to sibling windows and reacts to storage events', (t) => {
  const storage = new Map();
  const listeners = new Map();
  globalThis.window = {
    location: { origin: 'http://127.0.0.1:19199' },
    localStorage: {
      getItem(key) {
        return storage.has(key) ? storage.get(key) : null;
      },
      setItem(key, value) {
        storage.set(key, String(value));
      },
      removeItem(key) {
        storage.delete(key);
      },
    },
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    removeEventListener(type) {
      listeners.delete(type);
    },
  };
  t.after(() => {
    delete globalThis.window;
  });

  let changes = 0;
  const unsubscribe = subscribeGenesisAuthSync(() => {
    changes += 1;
  });
  broadcastGenesisAuthChange('logout');
  assert.ok(storage.get(GENESIS_AUTH_SYNC_STORAGE_KEY)?.includes('logout'));
  listeners.get('storage')?.({ key: GENESIS_AUTH_SYNC_STORAGE_KEY });
  assert.equal(changes, 1);
  unsubscribe();
  assert.equal(listeners.has('storage'), false);
});

test('canAccessGenesisAdmin respects url presence, roles, and developer mode', () => {
  const adminUrl = 'http://127.0.0.1:8103/genesis-admin';
  assert.equal(canAccessGenesisAdmin({ roles: ['super_admin'] }, '', false), false);
  assert.equal(canAccessGenesisAdmin({ roles: ['super_admin'] }, adminUrl, false), true);
  assert.equal(canAccessGenesisAdmin({ roles: ['tenant_admin'] }, adminUrl, false), true);
  assert.equal(canAccessGenesisAdmin({ roles: ['platform-admin'] }, adminUrl, false), true);
  assert.equal(canAccessGenesisAdmin({ roles: ['member'] }, adminUrl, false), false);
  assert.equal(canAccessGenesisAdmin({ roles: ['member'] }, adminUrl, true), true);
  assert.equal(canAccessGenesisAdmin({ roles: [] }, adminUrl, false), true);
});

test('computeDirtyConfigUpdates emits only modified fields and normalizes trailing slashes', () => {
  const current = {
    auth_issuer: 'http://127.0.0.1:9100/genesis-auth',
    platform_base_url: 'http://127.0.0.1:8200',
    assistant_web_url: 'http://127.0.0.1:8101/genesis-assistant',
    studio_web_url: 'http://127.0.0.1:8100/genesis-studio',
    admin_web_url: 'http://127.0.0.1:8103/genesis-admin',
    client_id: 'genesis-workpal-native',
    scopes: 'openid profile offline_access',
    redirect_uri: '',
    effective_redirect_uri: 'http://127.0.0.1:5173/api/genesis/auth/callback',
  };

  assert.deepEqual(
    computeDirtyConfigUpdates(
      {
        ...current,
        auth_issuer: 'http://127.0.0.1:9100/genesis-auth/',
        scopes: 'openid   profile  offline_access',
      },
      current,
    ),
    {},
  );

  assert.deepEqual(
    computeDirtyConfigUpdates(
      {
        ...current,
        admin_web_url: 'https://admin.example.com/genesis-admin/',
      },
      current,
    ),
    { admin_web_url: 'https://admin.example.com/genesis-admin/' },
  );

  assert.deepEqual(
    computeDirtyConfigUpdates(
      {
        ...current,
        auth_issuer: 'https://auth.example.com/genesis-auth',
        admin_web_url: 'https://admin.example.com/genesis-admin',
      },
      current,
      ['auth_issuer', 'platform_base_url'],
    ),
    { auth_issuer: 'https://auth.example.com/genesis-auth' },
  );
});

test('diagnostic snapshot formats sanitized summary and resetConfig calls DELETE /config', async (t) => {
  setupWindow(t);
  const snapshot = buildDiagnosticSnapshotText({
    environmentLabel: 'Genesis Enterprise',
    authenticated: true,
    config: {
      auth_issuer: 'https://auth.example.com/genesis-auth/',
      platform_base_url: 'https://platform.example.com/',
      assistant_web_url: 'https://assistant.example.com',
      studio_web_url: 'https://studio.example.com',
      admin_web_url: 'https://admin.example.com/genesis-admin',
      portal_web_url: 'https://portal.example.com/genesis-portal',
      client_id: 'genesis-workpal-native',
      scopes: 'openid profile',
      redirect_uri: '',
      effective_redirect_uri: 'http://127.0.0.1:19199/api/genesis/auth/callback',
      has_packaged_env: true,
    },
    effectiveRedirectUri: 'http://127.0.0.1:19199/api/genesis/auth/callback',
    probeResult: {
      auth: { ok: true, latency_ms: 15 },
      platform: { ok: true, latency_ms: 22 },
    },
    error: null,
  });
  assert.match(snapshot, /Environment: Genesis Enterprise/);
  assert.match(snapshot, /Auth Issuer: auth\.example\.com\/genesis-auth/);
  assert.match(snapshot, /Ecosystem Shortcuts: Portal, Assistant, Studio, Admin/);
  assert.equal(extractEndpointDisplay('https://admin.example.com/genesis-admin/'), 'admin.example.com/genesis-admin');

  let calledMethod = '';
  let calledUrl = '';
  t.mock.method(globalThis, 'fetch', (url, init) => {
    calledUrl = String(url);
    calledMethod = String(init?.method || '');
    return Promise.resolve(
      Response.json({
        ok: true,
        config: {
          auth_issuer: 'http://127.0.0.1:9100/genesis-auth',
          platform_base_url: 'http://127.0.0.1:8200',
          assistant_web_url: 'http://127.0.0.1:8101/genesis-assistant',
          studio_web_url: 'http://127.0.0.1:8100/genesis-studio',
          admin_web_url: 'http://127.0.0.1:8103/genesis-admin',
          client_id: 'genesis-workpal-native',
          scopes: 'openid profile offline_access',
          redirect_uri: '',
          effective_redirect_uri: 'http://127.0.0.1:19199/api/genesis/auth/callback',
          has_local_overrides: false,
        },
      }),
    );
  });

  const ok = await useGenesisAuthStore.getState().resetConfig();
  assert.equal(ok, true);
  assert.equal(calledUrl, '/api/genesis/auth/config');
  assert.equal(calledMethod, 'DELETE');
  assert.equal(useGenesisAuthStore.getState().config?.has_local_overrides, false);
});

test('governance status hides local custom models only in enforced managed states and catalog wakes governance', async (t) => {
  setupWindow(t);
  resetGovernanceModeForTest();
  t.after(() => {
    resetGovernanceModeForTest();
  });

  assert.equal(shouldHideLocalCustomModels(), false);

  setGovernanceStatusSnapshot({ managed: true, state: 'verifying' });
  assert.equal(shouldHideLocalCustomModels(), false);

  setGovernanceStatusSnapshot({ managed: true, state: 'observe_only' });
  assert.equal(shouldHideLocalCustomModels(), false);

  setGovernanceStatusSnapshot({
    managed: true,
    state: 'ready',
    allow_personal_pool: true,
    local_custom_models_blocked: false,
  });
  assert.equal(shouldHideLocalCustomModels(), false);

  setGovernanceStatusSnapshot({
    managed: true,
    state: 'ready',
    allow_personal_pool: false,
    local_custom_models_blocked: true,
  });
  assert.equal(shouldHideLocalCustomModels(), true);

  setGovernanceStatusSnapshot({ managed: false, state: 'ordinary' });
  assert.equal(shouldHideLocalCustomModels(), false);

  let wakeupCount = 0;
  const unsubscribe = subscribeGovernanceRefresh(() => {
    wakeupCount += 1;
  });
  t.after(unsubscribe);

  t.mock.method(globalThis, 'fetch', () =>
    Promise.resolve(
      Response.json({
        authenticated: true,
        gateway_ready: false,
        tenant_name: '默认租户',
        models: [],
        quota: null,
        synced_at: Date.now() / 1000,
        error: {
          code: 'GOVERNANCE_NOT_READY',
          message: '受管组织策略同步中',
          hint: '请稍后重试',
          recoverable: true,
        },
      }),
    ),
  );

  await useGenesisModelsStore.getState().fetchCatalog();
  assert.equal(wakeupCount, 1);

  t.mock.method(globalThis, 'fetch', () =>
    Promise.resolve(
      Response.json({
        authenticated: true,
        gateway_ready: false,
        tenant_name: '默认租户',
        models: [],
        quota: null,
        synced_at: Date.now() / 1000,
        error: {
          code: 'GOVERNANCE_REAUTH_REQUIRED',
          message: '组织受管登录态已过期，请重新登录',
          hint: '请重新登录',
          recoverable: true,
        },
      }),
    ),
  );
  await useGenesisModelsStore.getState().syncCatalog();
  assert.equal(wakeupCount, 2);
});

test('deriveEffectiveAccountState downgrades managed reauth_required and notice_required instead of showing green', () => {
  const connectedSession = {
    issuer: 'http://127.0.0.1:9100/genesis-auth',
    client_id: 'genesis-workpal-native',
    scope: 'openid',
    expires_at: Date.now() / 1000 + 3600,
    expires_in: 3600,
    obtained_at: Date.now() / 1000,
    has_refresh_token: true,
    user: { sub: 'u1', display_name: 'Admin', username: 'admin', email: '', avatar_url: '', tenant_id: 't1', tenant_name: 'Default', roles: [] },
    platform_connected: true,
    platform_status_message: '启元平台连接正常',
    platform_auth_degraded: false,
    model_gateway_ready: false,
  };

  resetGovernanceModeForTest();
  setGovernanceStatusSnapshot({
    managed: true,
    state: 'blocked',
    action_required: 'reauth_required',
    local_custom_models_blocked: true,
  });
  const snapReauth = getGovernanceStatusSnapshot();
  assert.equal(snapReauth.actionRequired, 'reauth_required');
  const effReauth = deriveEffectiveAccountState(
    { authenticated: true, status: 'authenticated', session: connectedSession },
    snapReauth,
  );
  assert.equal(effReauth.tone, 'error');
  assert.equal(effReauth.governanceReauthRequired, true);
  assert.equal(effReauth.reauthRequired, true);

  setGovernanceStatusSnapshot({
    managed: true,
    state: 'notice_required',
    action_required: 'notice_required',
    local_custom_models_blocked: true,
  });
  const effNotice = deriveEffectiveAccountState(
    { authenticated: true, status: 'authenticated', session: connectedSession },
    getGovernanceStatusSnapshot(),
  );
  assert.equal(effNotice.tone, 'degraded');
  assert.equal(effNotice.governanceNoticeRequired, true);

  setGovernanceStatusSnapshot({
    managed: true,
    state: 'verifying',
    action_required: '',
    local_custom_models_blocked: false,
  });
  const effHandshake = deriveEffectiveAccountState(
    { authenticated: true, status: 'authenticated', session: connectedSession },
    getGovernanceStatusSnapshot(),
  );
  assert.equal(effHandshake.tone, 'online');
  assert.equal(effHandshake.governanceHandshaking, true);

  setGovernanceStatusSnapshot({
    managed: true,
    state: 'paused',
    action_required: '',
    local_custom_models_blocked: true,
  });
  const effPaused = deriveEffectiveAccountState(
    { authenticated: true, status: 'authenticated', session: connectedSession },
    getGovernanceStatusSnapshot(),
  );
  assert.equal(effPaused.tone, 'degraded');
  assert.equal(effPaused.governanceBlocked, true);

  setGovernanceStatusSnapshot({ managed: false, state: 'ordinary' });
  assert.equal(getGovernanceStatusSnapshot().actionRequired, '');
  const effOrdinary = deriveEffectiveAccountState(
    { authenticated: true, status: 'authenticated', session: connectedSession },
    getGovernanceStatusSnapshot(),
  );
  assert.equal(effOrdinary.tone, 'online');
  resetGovernanceModeForTest();
});

test('openEcosystemApp still opens fallback URL on unsupported_target degraded handoff', async (t) => {
  const openedLinks = [];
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
    if (url === '/api/genesis/auth/sso/launch') {
      return Promise.resolve(
        Response.json({
          supported: false,
          mode: 'direct',
          reason: 'unsupported_target',
          reauth_required: false,
          launch_url: 'http://127.0.0.1:8104/genesis-portal',
          message: '目标应用未在跨端免登白名单中登记',
        }),
      );
    }
    return Promise.resolve(Response.json({ ok: true }));
  });

  useGenesisAuthStore.setState({ authenticated: true, status: 'authenticated', loggingOut: false });
  await useGenesisAuthStore.getState().openEcosystemApp('genesis-portal', 'http://127.0.0.1:8104/genesis-portal');
  assert.deepEqual(openedLinks, ['http://127.0.0.1:8104/genesis-portal']);
});
