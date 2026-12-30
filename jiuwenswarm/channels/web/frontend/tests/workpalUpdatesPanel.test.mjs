import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  IS_REACT_ACT_ENVIRONMENT: true,
})) {
  Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
}
after(() => dom.window.close());

const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: i18n } = await import('i18next');
const { initReactI18next } = await import('react-i18next');
const { WorkpalUpdatesPanel } = await import('../node_modules/.cache/workpal-updates-panel/index.mjs');
const resources = Object.fromEntries(['zh', 'en'].map(language => [language, {
  translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')),
}]));
await i18n.use(initReactI18next).init({ resources, lng: 'zh', interpolation: { escapeValue: false } });

const verifiedState = {
  schemaVersion: 1,
  product: 'workpal',
  surface: 'workpal-desktop',
  isWorkpal: true,
  state: 'identity_ready',
  identity: {
    status: 'verified', product: 'workpal', is_workpal: true, reason: '',
    edition: 'enterprise', series: 'regular',
    target_key: 'wp-enterprise-win-x64-user-exe', app_id: 'workpal-enterprise-example',
    build_no: 231, display_version: '0.2.10', native_version: '0.2.10.231',
    package_type: 'exe', package_arch: 'x86_64', native_arch_tag: 'x64',
    install_scope: 'user', update_method: 'direct', source_id: 'workpal-official',
    trust_domain: 'workpal-test', fixture: false,
  },
  network: { online: true },
  updateService: { available: false, reason: 'UPDATE_SERVICE_NOT_CONFIGURED' },
  recovery: { recommended: false, code: 'UPDATE_SERVICE_NOT_CONFIGURED', guideRef: 'workpal-update-recovery' },
  localState: null,
  capabilities: { check: false, download: false, install: false },
};

async function withPanel(state, language, check, apiOverride) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  if (apiOverride) {
    window.jiuwenDesktop = apiOverride;
  } else {
    window.jiuwenDesktop = {
      isElectron: true,
      workpalUpdates: { getState: async () => state },
    };
  }
  try {
    await act(async () => {
      await i18n.changeLanguage(language);
      root.render(createElement(WorkpalUpdatesPanel));
    });
    await check(container);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    delete window.jiuwenDesktop;
  }
}

for (const [language, title, editionLabel] of [['zh', '关于与更新', '企业版'], ['en', 'About & Updates', 'Enterprise']]) {
  test(`renders verified identity and bilingual labels in ${language}`, async () => {
    await withPanel(verifiedState, language, container => {
      assert.equal(container.querySelector('[data-testid="workpal-updates-title"]').textContent, title);
      const value = field => container.querySelector(`[data-testid="workpal-updates-value"][data-field="${field}"]`).textContent;
      assert.equal(value('display_version'), '0.2.10');
      assert.equal(value('build_no'), '231');
      assert.equal(value('edition'), editionLabel);
      assert.equal(value('native_version'), '0.2.10.231');
      assert.equal(value('target_key'), 'wp-enterprise-win-x64-user-exe');
      assert.match(value('package'), /exe · x86_64 · x64/);
      assert.match(value('update_method'), /direct · user/);
      assert.equal(value('source'), 'workpal-official');
      assert.equal(container.querySelector('[data-testid="workpal-updates-state"]').dataset.state, 'identity_ready');
      assert.equal(container.querySelector('[data-testid="workpal-updates-fixture-notice"]'), null);
      // P0-1 does not fake check/download/install controls.
      assert.equal(container.querySelectorAll('button').length, 0);
    });
  });
}

test('offline state shows recovery guidance without offering fake update actions', async () => {
  const offline = {
    ...verifiedState,
    state: 'offline',
    network: { online: false },
    recovery: { recommended: true, code: 'OFFLINE', guideRef: 'workpal-update-recovery' },
  };
  await withPanel(offline, 'zh', container => {
    const banner = container.querySelector('[data-testid="workpal-updates-state"]');
    assert.equal(banner.dataset.state, 'offline');
    assert.match(banner.textContent, /离线/);
    assert.equal(container.querySelector('[data-testid="workpal-updates-recovery"]').dataset.recommended, 'true');
    assert.match(container.querySelector('[data-testid="workpal-updates-recovery-code"]').textContent, /OFFLINE/);
    assert.equal(container.querySelectorAll('button').length, 0);
  });
});

test('corrupted identity state reports recovery and keeps WorkPal owner', async () => {
  const invalid = {
    ...verifiedState,
    state: 'recovery',
    identity: {
      ...verifiedState.identity,
      status: 'invalid',
      reason: 'INSTALL_DESCRIPTION_UNREADABLE',
      display_version: '',
      build_no: 0,
    },
    recovery: { recommended: true, code: 'INSTALL_DESCRIPTION_UNREADABLE', guideRef: 'workpal-update-recovery' },
  };
  await withPanel(invalid, 'zh', container => {
    assert.equal(container.querySelector('[data-testid="workpal-updates-state"]').dataset.identityStatus, 'invalid');
    assert.match(container.querySelector('[data-testid="workpal-updates-state"]').textContent, /INSTALL_DESCRIPTION_UNREADABLE/);
    const value = field => container.querySelector(`[data-testid="workpal-updates-value"][data-field="${field}"]`).textContent;
    assert.equal(value('display_version'), '-');
    assert.equal(value('build_no'), '-');
  });
});

test('fixture builds are visibly marked and missing API fails closed', async () => {
  const fixture = { ...verifiedState, identity: { ...verifiedState.identity, fixture: true } };
  await withPanel(fixture, 'zh', container => {
    assert.ok(container.querySelector('[data-testid="workpal-updates-fixture-notice"]'));
  });
  const advisory = {
    ...verifiedState,
    signing: { mode: 'advisory', require_signature: false, expected_publisher: '' },
  };
  await withPanel(advisory, 'zh', container => {
    const notice = container.querySelector('[data-testid="workpal-updates-unsigned-notice"]');
    assert.ok(notice);
    assert.match(notice.textContent, /SmartScreen/);
  });
  const strictSigned = {
    ...verifiedState,
    signing: { mode: 'strict', require_signature: true, expected_publisher: 'CN=WorkPal Corp' },
  };
  await withPanel(strictSigned, 'en', container => {
    assert.equal(container.querySelector('[data-testid="workpal-updates-unsigned-notice"]'), null);
  });
  await withPanel(null, 'zh', container => {
    assert.match(container.querySelector('[data-testid="workpal-updates-error"]').textContent, /未提供 WorkPal 更新模块/);
  }, { isElectron: true });
});

test('App uses the WorkPal entry only for WorkPal desktop and skips the upstream startup check', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(app, /import \{ WorkpalUpdatesPanel \} from '\.\/genesis\/updates'/);
  assert.match(app, /window\.jiuwenDesktop\?\.workpalUpdates \? \(\s*<WorkpalUpdatesPanel \/>\s*\) : \(\s*<UpdatePanel/);
  assert.match(app, /\|\| window\.jiuwenDesktop\?\.workpalUpdates\) \{\s*return;\s*\}/);
  assert.match(app, /workpalUpdates\?\.setAccountContext\?\./);
});

const availableState = {
  ...verifiedState,
  updateService: { available: true, reason: '', portal_available: true },
  capabilities: { check: true, download: false, install: false },
  update: {
    status: 'available',
    decision: 'optional',
    action: 'open_portal',
    reason: 'UPDATE_AVAILABLE',
    current: false,
    checked_at: '2026-12-17T10:00:00Z',
    deferred: false,
    target: {
      target_key: 'wp-enterprise-win-x64-user-exe',
      artifact_id: 'artifact-231',
      build_no: 231,
      display_version: '0.2.11',
      native_version: '0.2.11.231',
      destination_ref: 'workpal-client-portal',
      release_notes: '修复任务恢复问题',
      required_free_bytes: 50 * 1024 * 1024,
    },
    manual_portal_available: true,
    recovery_guide_ref: 'workpal-update-recovery',
  },
};

test('offline state with update capability hides the check button and never claims latest', async () => {
  const offline = {
    ...availableState,
    state: 'offline',
    network: { online: false },
    update: {
      ...availableState.update,
      status: 'offline',
      reason: 'OFFLINE',
      current: false,
      target: null,
      manual_portal_available: false,
    },
    recovery: { recommended: true, code: 'OFFLINE', guideRef: 'workpal-update-recovery' },
  };
  await withPanel(offline, 'zh', container => {
    assert.equal(container.querySelector('[data-testid="workpal-updates-check"]'), null);
    assert.equal(container.querySelector('[data-testid="workpal-updates-target"]'), null);
    assert.equal(container.querySelector('[data-testid="workpal-updates-current-note"]'), null);
    assert.notEqual(container.querySelector('[data-testid="workpal-updates-result"]').dataset.status, 'current');
    assert.match(container.querySelector('[data-testid="workpal-updates-result-text"]').textContent, /不会误报为最新版本/);
  }, {
    isElectron: true,
    workpalUpdates: {
      getState: async () => offline,
      check: async () => offline,
      openPortal: async () => ({ ok: false, reason: 'NO_MANUAL_UPGRADE' }),
      openRecovery: async () => ({ ok: true, reason: '' }),
      defer: async () => offline,
      setAccountContext: async () => offline,
    },
  });
});

test('manual update result shows source/version/notes/space and only portal/defer actions', async () => {
  const calls = [];
  const api = {
    getState: async () => availableState,
    check: async () => { calls.push('check'); return availableState; },
    openPortal: async () => { calls.push('openPortal'); return { ok: true, reason: '' }; },
    openRecovery: async () => { calls.push('openRecovery'); return { ok: true, reason: '' }; },
    defer: async () => {
      calls.push('defer');
      return { ...availableState, update: { ...availableState.update, status: 'deferred', deferred: true } };
    },
    setAccountContext: async () => availableState,
  };
  await withPanel(availableState, 'zh', async container => {
    const result = container.querySelector('[data-testid="workpal-updates-result"]');
    assert.equal(result.dataset.status, 'available');
    assert.match(result.textContent, /0\.2\.11/);
    assert.match(result.textContent, /修复任务恢复问题/);
    assert.equal(container.querySelector('[data-testid="workpal-updates-space"]').textContent, '50.0 MB');
    assert.ok(container.querySelector('[data-testid="workpal-updates-target"]'));
    const buttons = [...container.querySelectorAll('button')].map(button => button.dataset.testid);
    assert.deepEqual(buttons, [
      'workpal-updates-check', 'workpal-updates-open-portal', 'workpal-updates-defer',
    ]);
    await act(async () => {
      container.querySelector('[data-testid="workpal-updates-check"]').click();
      container.querySelector('[data-testid="workpal-updates-open-portal"]').click();
      container.querySelector('[data-testid="workpal-updates-defer"]').click();
    });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  }, { isElectron: true, workpalUpdates: api });
  assert.deepEqual(calls, ['check', 'openPortal', 'defer']);
});

test('renders live download progress via onStateChanged and startup health banners', async () => {
  let pushListener = null;
  const downloadingState = {
    ...availableState,
    capabilities: { check: true, download: true, install: true },
    update: {
      ...availableState.update,
      action: 'download',
      manual_portal_available: false,
      download_available: true,
    },
    attempt: {
      attempt_id: 'att-live-1',
      stage: 'downloading',
      failure_category: '',
      warnings: [],
      progress: { downloaded: 5 * 1024 * 1024, total: 10 * 1024 * 1024, percent: 50, speed_bps: 1024 * 1024 },
    },
    startupHealth: { attempt_id: 'att-prev', stage: 'healthy', build_no: 230, health_blockers: [] },
  };
  const api = {
    getState: async () => downloadingState,
    onStateChanged: cb => { pushListener = cb; return () => { pushListener = null; }; },
    cancel: async () => ({ ok: true, reason: '', state: downloadingState }),
  };
  await withPanel(downloadingState, 'zh', async container => {
    const progress = container.querySelector('[data-testid="workpal-updates-progress"]');
    assert.ok(progress);
    assert.match(progress.textContent, /50%/);
    const health = container.querySelector('[data-testid="workpal-updates-health"]');
    assert.equal(health.dataset.healthStage, 'healthy');
    assert.ok(pushListener);
    await act(async () => {
      pushListener({
        ...downloadingState,
        attempt: { ...downloadingState.attempt, stage: 'verified', progress: null },
        startupHealth: { attempt_id: 'att-prev', stage: 'uncertain', health_blockers: ['SERVICES_UNHEALTHY'] },
      });
    });
    assert.ok(container.querySelector('[data-testid="workpal-updates-verified-ready"]'));
    assert.equal(container.querySelector('[data-testid="workpal-updates-health"]').dataset.healthStage, 'uncertain');
  }, { isElectron: true, workpalUpdates: api });
});
