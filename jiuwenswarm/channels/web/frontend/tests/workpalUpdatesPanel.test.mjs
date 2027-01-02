import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
for (const [key, value] of Object.entries({
  window: dom.window,
  document: dom.window.document,
  navigator: dom.window.navigator,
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
const resources = Object.fromEntries(
  ['zh', 'en'].map((language) => [
    language,
    {
      translation: JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8')),
    },
  ]),
);
await i18n.use(initReactI18next).init({ resources, lng: 'zh', interpolation: { escapeValue: false } });

const verifiedState = {
  schemaVersion: 1,
  product: 'workpal',
  surface: 'workpal-desktop',
  isWorkpal: true,
  state: 'identity_ready',
  identity: {
    status: 'verified',
    product: 'workpal',
    is_workpal: true,
    reason: '',
    edition: 'enterprise',
    series: 'regular',
    target_key: 'wp-enterprise-win-x64-user-exe',
    app_id: 'workpal-enterprise-example',
    build_no: 231,
    display_version: '0.2.10',
    native_version: '0.2.10.231',
    package_type: 'exe',
    package_arch: 'x86_64',
    native_arch_tag: 'x64',
    install_scope: 'user',
    update_method: 'direct',
    source_id: 'workpal-official',
    trust_domain: 'workpal-test',
    fixture: false,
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

for (const [language, title, editionLabel] of [
  ['zh', '关于与更新', '企业版'],
  ['en', 'About & Updates', 'Enterprise'],
]) {
  test(`renders clean brand hero and collapsible details in ${language}`, async () => {
    await withPanel(verifiedState, language, async (container) => {
      assert.equal(container.querySelector('[data-testid="workpal-updates-title"]').textContent, title);
      assert.equal(container.querySelector('[data-testid="workpal-updates-edition-badge"]').textContent, editionLabel);
      assert.match(container.querySelector('[data-testid="workpal-updates-version-summary"]').textContent, /0\.2\.10/);
      assert.equal(container.querySelector('[data-testid="workpal-updates-state"]').dataset.state, 'identity_ready');
      assert.equal(container.querySelector('[data-testid="workpal-updates-fixture-notice"]'), null);
      // Technical details are collapsed by default for end users
      assert.equal(container.querySelector('[data-testid="workpal-updates-details-body"]'), null);
      // No fake update actions when capabilities are false
      assert.equal(container.querySelector('[data-testid="workpal-updates-check"]'), null);
      assert.equal(container.querySelector('[data-testid="workpal-updates-download"]'), null);

      // Expanding Version & Device Info reveals full diagnostic metadata
      await act(async () => {
        container.querySelector('[data-testid="workpal-updates-details-toggle"]').click();
      });
      const value = (field) =>
        container.querySelector(`[data-testid="workpal-updates-value"][data-field="${field}"]`).textContent;
      assert.equal(value('display_version'), '0.2.10');
      assert.equal(value('build_no'), '231');
      assert.equal(value('edition'), editionLabel);
      assert.equal(value('native_version'), '0.2.10.231');
      assert.equal(value('target_key'), 'wp-enterprise-win-x64-user-exe');
      assert.match(value('package'), /exe · x86_64/);
      assert.equal(value('source'), 'workpal-official');
    });
  });
}

test('offline state stays calm, hides check action, and never claims up to date', async () => {
  const offline = {
    ...verifiedState,
    state: 'offline',
    network: { online: false },
    recovery: { recommended: true, code: 'OFFLINE', guideRef: 'workpal-update-recovery' },
  };
  await withPanel(offline, 'zh', (container) => {
    const stateEl = container.querySelector('[data-testid="workpal-updates-state"]');
    assert.equal(stateEl.dataset.state, 'offline');
    assert.match(container.querySelector('[data-testid="workpal-updates-result-text"]').textContent, /未连接网络/);
    assert.equal(container.querySelector('[data-testid="workpal-updates-check"]'), null);
    assert.equal(container.querySelector('[data-testid="workpal-updates-recovery"]'), null);
  });
});

test('recovery conflict uses plain language on main screen and keeps raw code inside details', async () => {
  const conflict = {
    ...verifiedState,
    updateService: { available: true, reason: '', portal_available: true },
    capabilities: { check: true, download: false, install: false },
    update: {
      status: 'recovery',
      decision: 'recovery',
      action: 'open_recovery',
      reason: 'NATIVE_VERSION_CONFLICT',
      current: false,
      checked_at: '2026-12-31T10:00:00Z',
      deferred: false,
      target: null,
      manual_portal_available: false,
      recovery_guide_ref: 'workpal-update-recovery',
    },
    recovery: { recommended: true, code: 'NATIVE_VERSION_CONFLICT', guideRef: 'workpal-update-recovery' },
  };
  const calls = [];
  await withPanel(
    conflict,
    'zh',
    async (container) => {
      const heroText = container.querySelector('[data-testid="workpal-updates-state"]').textContent;
      assert.match(heroText, /需通过官方安装包更新/);
      assert.doesNotMatch(heroText, /NATIVE_VERSION_CONFLICT/);
      assert.doesNotMatch(heroText, /同源恢复/);
      assert.ok(container.querySelector('[data-testid="workpal-updates-open-recovery"]'));

      await act(async () => {
        container.querySelector('[data-testid="workpal-updates-open-recovery"]').click();
      });
      assert.deepEqual(calls, ['openRecovery']);

      // Diagnostic code is preserved cleanly inside expanded details for IT support
      await act(async () => {
        container.querySelector('[data-testid="workpal-updates-details-toggle"]').click();
      });
      assert.match(
        container.querySelector('[data-testid="workpal-updates-recovery-code"]').textContent,
        /NATIVE_VERSION_CONFLICT/,
      );
    },
    {
      isElectron: true,
      workpalUpdates: {
        getState: async () => conflict,
        check: async () => conflict,
        openRecovery: async () => {
          calls.push('openRecovery');
          return { ok: true, reason: '' };
        },
      },
    },
  );
});

test('never shows commercial code signing / SmartScreen notice even in advisory mode', async () => {
  const advisory = {
    ...verifiedState,
    signing: { mode: 'advisory', require_signature: false, expected_publisher: '' },
    attempt: {
      attempt_id: 'att-1',
      stage: 'verified',
      failure_category: '',
      warnings: ['WINDOWS_SIGNATURE_UNVERIFIED'],
    },
  };
  await withPanel(advisory, 'zh', (container) => {
    assert.equal(container.querySelector('[data-testid="workpal-updates-unsigned-notice"]'), null);
    assert.doesNotMatch(container.textContent, /商业代码签名|SmartScreen/);
  });
});

test('fixture builds show compact badge and missing desktop API fails closed', async () => {
  const fixture = { ...verifiedState, identity: { ...verifiedState.identity, fixture: true } };
  await withPanel(fixture, 'zh', (container) => {
    assert.ok(container.querySelector('[data-testid="workpal-updates-fixture-notice"]'));
  });
  await withPanel(
    null,
    'zh',
    (container) => {
      assert.match(
        container.querySelector('[data-testid="workpal-updates-error"]').textContent,
        /不支持桌面端更新检查/,
      );
    },
    { isElectron: true },
  );
});

test('App uses the WorkPal entry only for WorkPal desktop and skips the upstream startup check', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(app, /import \{[^}]*\bWorkpalUpdatesPanel\b[^}]*\} from '\.\/genesis\/updates'/);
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

test('manual update result shows version, release notes, size, and triggers portal/defer actions', async () => {
  const calls = [];
  const api = {
    getState: async () => availableState,
    check: async () => {
      calls.push('check');
      return availableState;
    },
    openPortal: async () => {
      calls.push('openPortal');
      return { ok: true, reason: '' };
    },
    openRecovery: async () => {
      calls.push('openRecovery');
      return { ok: true, reason: '' };
    },
    defer: async () => {
      calls.push('defer');
      return { ...availableState, update: { ...availableState.update, status: 'deferred', deferred: true } };
    },
    setAccountContext: async () => availableState,
  };
  await withPanel(
    availableState,
    'zh',
    async (container) => {
      const result = container.querySelector('[data-testid="workpal-updates-result"]');
      assert.equal(result.dataset.status, 'available');
      const targetCard = container.querySelector('[data-testid="workpal-updates-target"]');
      assert.ok(targetCard);
      assert.match(targetCard.textContent, /0\.2\.11/);
      assert.match(targetCard.textContent, /修复任务恢复问题/);
      assert.match(container.querySelector('[data-testid="workpal-updates-space"]').textContent, /50\.0 MB/);
      await act(async () => {
        container.querySelector('[data-testid="workpal-updates-check"]').click();
        container.querySelector('[data-testid="workpal-updates-open-portal"]').click();
        container.querySelector('[data-testid="workpal-updates-defer"]').click();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    },
    { isElectron: true, workpalUpdates: api },
  );
  assert.deepEqual(calls, ['check', 'openPortal', 'defer']);
});

test('renders live download progress via onStateChanged, ready state, and auto-download switch', async () => {
  let pushListener = null;
  const prefCalls = [];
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
    localState: {
      last_known_build_no: 230,
      last_attempt_stage: 'downloading',
      last_failure_category: '',
      auto_download_enabled: false,
    },
    startupHealth: { attempt_id: 'att-prev', stage: 'healthy', build_no: 230, health_blockers: [] },
  };
  const api = {
    getState: async () => downloadingState,
    onStateChanged: (cb) => {
      pushListener = cb;
      return () => {
        pushListener = null;
      };
    },
    cancel: async () => ({ ok: true, reason: '', state: downloadingState }),
    setPreferences: async (prefs) => {
      prefCalls.push(prefs);
      return {
        ok: true,
        reason: '',
        state: {
          ...downloadingState,
          localState: { ...downloadingState.localState, auto_download_enabled: Boolean(prefs.autoDownload) },
        },
      };
    },
  };
  await withPanel(
    downloadingState,
    'zh',
    async (container) => {
      const progress = container.querySelector('[data-testid="workpal-updates-progress"]');
      assert.ok(progress);
      assert.match(progress.textContent, /50%/);
      assert.equal(container.querySelector('[data-testid="workpal-updates-health"]').dataset.healthStage, 'healthy');
      assert.ok(pushListener);

      // Toggle auto-download switch
      const toggle = container.querySelector('[data-testid="workpal-updates-auto-download-switch"]');
      assert.ok(toggle);
      await act(async () => {
        toggle.click();
      });
      assert.deepEqual(prefCalls, [{ autoDownload: true }]);

      // Push live verified state via onStateChanged
      await act(async () => {
        pushListener({
          ...downloadingState,
          attempt: { ...downloadingState.attempt, stage: 'verified', progress: null },
          startupHealth: { attempt_id: 'att-prev', stage: 'uncertain', health_blockers: ['SERVICES_UNHEALTHY'] },
        });
      });
      assert.ok(container.querySelector('[data-testid="workpal-updates-verified-ready"]'));
      assert.equal(container.querySelector('[data-testid="workpal-updates-health"]').dataset.healthStage, 'uncertain');
    },
    { isElectron: true, workpalUpdates: api },
  );
});
