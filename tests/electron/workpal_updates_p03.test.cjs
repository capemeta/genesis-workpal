'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');
const FIXTURES = path.join(ROOT, 'tests', 'fixtures', 'workpal_updates', 'cases');
const updates = require(path.join(ROOT, 'jiuwenswarm', 'channels', 'desktop', 'electron', 'workpal_updates'));
const INSTALL_DIR = path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230');
const API_BASE = 'https://updates.example.test';
const PORTAL_URL = 'https://portal.example.test/client-downloads';
const PLATFORM = {
  os: 'windows', device_type: 'desktop', native_arch: 'x86_64',
  process_arch: 'x86_64', os_build: 26100,
};

function tmpdir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-updates-p03-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function response(status, body) {
  return {
    status,
    ok: status >= 200 && status < 300,
    json: async () => body,
  };
}

function serviceWith(options = {}) {
  return updates.createWorkpalUpdates({
    installDir: INSTALL_DIR,
    apiBaseUrl: API_BASE,
    portalUrl: PORTAL_URL,
    isOnline: () => true,
    platformDetector: () => PLATFORM,
    fetchImpl: async () => response(200, {
      schema_version: 1,
      decision: 'optional',
      action: 'open_portal',
      reason: 'UPDATE_AVAILABLE',
      policy_generation: 1,
      handoff_ref: 'private-handoff-ref',
      target: {
        target_key: 'wp-personal-win-x64-user-exe',
        artifact_id: 'artifact-230',
        build_no: 230,
        display_version: '0.2.10',
        native_version: '0.2.10.230',
        destination_ref: 'workpal-client-portal',
        release_notes: '修复窗口恢复问题',
        required_free_bytes: 50 * 1024 * 1024,
      },
    }),
    now: () => new Date('2026-12-17T10:00:00Z'),
    ...options,
  });
}

test('check posts identity and platform to the trusted endpoint and exposes manual update details only', async () => {
  const calls = [];
  const service = serviceWith({
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return response(200, {
        schema_version: 1,
        decision: 'optional',
        action: 'open_portal',
        reason: 'UPDATE_AVAILABLE',
        policy_generation: 1,
        handoff_ref: 'private-handoff-ref',
        target: {
          target_key: 'wp-personal-win-x64-user-exe',
          artifact_id: 'artifact-230',
          build_no: 230,
          display_version: '0.2.10',
          native_version: '0.2.10.230',
          destination_ref: 'workpal-client-portal',
          release_notes: '修复窗口恢复问题',
          required_free_bytes: 50 * 1024 * 1024,
        },
      });
    },
  });
  const state = await service.check();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, `${API_BASE}/api/v1/client-updates/check`);
  assert.equal(calls[0].init.method, 'POST');
  assert.equal(calls[0].init.redirect, 'error');
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.schema_version, 1);
  assert.equal(body.edition, 'personal');
  assert.equal(body.target_key, 'wp-personal-win-x64-user-exe');
  assert.equal(body.build_no, 230);
  assert.equal(body.native_version, '0.2.10.230');
  assert.deepEqual(body.platform, PLATFORM);
  assert.equal(body.capability_bindings, undefined);

  assert.equal(state.update.status, 'available');
  assert.equal(state.update.action, 'open_portal');
  assert.equal(state.update.target.display_version, '0.2.10');
  assert.equal(state.update.target.release_notes, '修复窗口恢复问题');
  assert.equal(state.update.target.required_free_bytes, 50 * 1024 * 1024);
  assert.equal(state.update.manual_portal_available, true);
  assert.equal(state.capabilities.check, true);
  assert.equal(state.capabilities.install, false);
  assert.equal(state.updateService.available, true);
  assert.doesNotMatch(JSON.stringify(state), /private-handoff-ref/);
});

test('openPortal only opens the configured portal origin and requires an approved manual path', async () => {
  const opened = [];
  const service = serviceWith({ openExternal: async url => { opened.push(url); } });
  assert.deepEqual(await service.openPortal(), { ok: false, reason: 'NO_MANUAL_UPGRADE' });
  await service.check();
  assert.deepEqual(await service.openPortal(), { ok: true, reason: '' });
  assert.deepEqual(opened, [PORTAL_URL]);
  assert.doesNotMatch(opened[0], /handoff|token|ticket|selection|private-handoff-ref/);

  const noPortal = serviceWith({ portalUrl: '', openExternal: async url => { opened.push(url); } });
  await noPortal.check();
  assert.deepEqual(await noPortal.openPortal(), { ok: false, reason: 'PORTAL_NOT_CONFIGURED' });
  assert.equal(opened.length, 1);
});

test('defer records local state and keeps the manual path available', async t => {
  const userDataDir = tmpdir(t);
  const service = serviceWith({ userDataDir });
  await service.check();
  const deferredState = await service.defer();
  assert.equal(deferredState.update.status, 'deferred');
  assert.equal(deferredState.update.deferred, true);
  assert.equal(deferredState.localState.last_attempt_stage, 'deferred');
  assert.equal(deferredState.update.target.build_no, 230);
});

test('offline never reports latest and offline check does not call the network', async () => {
  let fetchCalls = 0;
  let online = false;
  const service = serviceWith({
    isOnline: () => online,
    fetchImpl: async () => {
      fetchCalls += 1;
      return response(200, { decision: 'current', action: 'none', reason: 'UP_TO_DATE' });
    },
  });
  const offlineState = await service.check();
  assert.equal(fetchCalls, 0);
  assert.equal(offlineState.state, 'offline');
  assert.equal(offlineState.update.status, 'offline');
  assert.equal(offlineState.update.current, false);
  assert.equal(offlineState.update.target, null);

  online = true;
  const currentState = await service.check();
  assert.equal(fetchCalls, 1);
  assert.equal(currentState.update.status, 'current');
  assert.equal(currentState.update.current, true);

  online = false;
  const afterOffline = service.getState();
  assert.equal(afterOffline.state, 'offline');
  assert.equal(afterOffline.update.status, 'offline');
  assert.equal(afterOffline.update.current, false);
  assert.equal(afterOffline.update.target, null);
});

test('unsupported actions, service errors and missing platform fail closed into recovery', async () => {
  const unsupported = serviceWith({
    fetchImpl: async () => response(200, {
      decision: 'optional', action: 'download', reason: 'UPDATE_AVAILABLE',
      target: { target_key: 'wp-personal-win-x64-user-exe', build_no: 230, display_version: '0.2.10', native_version: '0.2.10.230' },
    }),
  });
  const unsupportedState = await unsupported.check();
  assert.equal(unsupportedState.update.status, 'recovery');
  assert.equal(unsupportedState.update.reason, 'UPDATE_PATH_UNSUPPORTED');

  const unavailable = serviceWith({ fetchImpl: async () => response(503, { detail: { code: 'SERVICE_UNAVAILABLE' } }) });
  const unavailableState = await unavailable.check();
  assert.equal(unavailableState.update.status, 'recovery');
  assert.equal(unavailableState.update.reason, 'SERVICE_UNAVAILABLE');
  assert.equal(unavailableState.update.current, false);

  let fetchCalls = 0;
  const noPlatform = serviceWith({
    platformDetector: () => null,
    fetchImpl: async () => { fetchCalls += 1; return response(200, {}); },
  });
  const platformState = await noPlatform.check();
  assert.equal(fetchCalls, 0);
  assert.equal(platformState.update.reason, 'PLATFORM_UNVERIFIED');

  const thrown = serviceWith({ fetchImpl: async () => { throw new Error('network down'); } });
  const thrownState = await thrown.check();
  assert.equal(thrownState.update.status, 'recovery');
  assert.equal(thrownState.update.reason, 'UPDATE_SERVICE_UNREACHABLE');
});

test('account or tenant change clears private update result without changing install identity', async t => {
  const userDataDir = tmpdir(t);
  const service = serviceWith({ userDataDir });
  service.setAccountContext('user:a');
  const checked = await service.check();
  assert.equal(checked.update.status, 'available');
  assert.equal(checked.update.target.release_notes, '修复窗口恢复问题');
  assert.equal(service.setAccountContext('user:a').update.status, 'available');
  const switched = service.setAccountContext('user:b');
  assert.equal(switched.update.status, 'not_checked');
  assert.equal(switched.update.target, null);
  assert.equal(switched.identity.target_key, 'wp-personal-win-x64-user-exe');
  assert.equal(switched.identity.build_no, 230);
});

test('platform detection only sends minimal whitelisted fields and rejects missing required data', () => {
  const windows = updates.detectPlatform({
    platform: 'win32', arch: 'x64', processArch: 'x64', osRelease: '10.0.26100',
  });
  assert.deepEqual(windows, {
    os: 'windows', device_type: 'desktop', native_arch: 'x86_64',
    process_arch: 'x86_64', os_build: 26100,
  });
  assert.equal(updates.detectPlatform({ platform: 'win32', arch: 'x64', processArch: 'x64', osRelease: '10.0' }), null);
  assert.equal(updates.detectPlatform({ platform: 'darwin', arch: 'arm64', processArch: 'arm64' }), null);
});

test('configured URLs reject insecure or parameterized portal origins', () => {
  assert.equal(updates.normalizeConfiguredUrl('https://portal.example.test/client-downloads'), 'https://portal.example.test/client-downloads');
  assert.equal(updates.normalizeConfiguredUrl('https://portal.example.test/client-downloads?handoff=abc'), '');
  assert.equal(updates.normalizeConfiguredUrl('http://portal.example.test/client-downloads'), '');
  assert.equal(updates.normalizeConfiguredUrl('http://127.0.0.1:8000/client-downloads', { allowLocalHttp: true }), 'http://127.0.0.1:8000/client-downloads');
  assert.equal(updates.normalizeConfiguredUrl('javascript:alert(1)'), '');
});

test('Loongson DEB verification checks signed manifest, digest and real DEB control fields', t => {
  const debDir = path.join(FIXTURES, 'valid-personal-kylin10-la1-deb-230');
  const debPath = path.join(debDir, 'workpal_personal_0.2.10-230_loongarch64.deb');
  const identity = updates.loadInstallIdentity({ installDir: debDir, fsSync: fs, crypto: require('node:crypto') }).identity;
  const verified = updates.verifyLoongsonDeb({
    bundleDir: debDir, artifactPath: debPath, identity, fs, crypto: require('node:crypto'),
  });
  assert.equal(verified.ok, true, verified.code);
  assert.equal(verified.fields.Architecture, 'loongarch64');
  assert.equal(verified.fields.Version, '0.2.10-230');

  const tamperedDir = tmpdir(t);
  for (const entry of fs.readdirSync(debDir)) {
    fs.cpSync(path.join(debDir, entry), path.join(tamperedDir, entry));
  }
  const tamperedDeb = path.join(tamperedDir, 'workpal_personal_0.2.10-230_loongarch64.deb');
  const bytes = fs.readFileSync(tamperedDeb);
  bytes[bytes.length - 1] ^= 0xff;
  fs.writeFileSync(tamperedDeb, bytes);
  const rejected = updates.verifyLoongsonDeb({
    bundleDir: tamperedDir, artifactPath: tamperedDeb, identity, fs, crypto: require('node:crypto'),
  });
  assert.equal(rejected.ok, false);
  assert.equal(rejected.code, 'ARTIFACT_DIGEST_MISMATCH');

  const wrongIdentity = { ...identity, target_key: 'wp-personal-kylin10-la2-deb' };
  const mismatch = updates.verifyLoongsonDeb({
    bundleDir: debDir, artifactPath: debPath, identity: wrongIdentity, fs, crypto: require('node:crypto'),
  });
  assert.equal(mismatch.ok, false);
  assert.equal(mismatch.code, 'RELEASE_IDENTITY_MISMATCH');
});

test('Windows installer verification checks signature, publisher and native version without inferring success', () => {
  const exePath = path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230', 'workpal-personal-230-x64-user.exe');
  const ok = updates.verifyWindowsInstaller({
    filePath: exePath,
    expectedNativeVersion: '0.2.10.230',
    expectedPublisher: 'WorkPal Official Publisher',
    verifyAuthenticode: () => ({ valid: true, publisher: 'WorkPal Official Publisher' }),
    readPeVersion: () => '0.2.10.230',
    fs,
  });
  assert.equal(ok.ok, true);
  assert.equal(updates.verifyWindowsInstaller({
    filePath: exePath,
    expectedNativeVersion: '0.2.10.230',
    expectedPublisher: 'WorkPal Official Publisher',
    verifyAuthenticode: () => ({ valid: false, publisher: 'WorkPal Official Publisher' }),
    readPeVersion: () => '0.2.10.230',
    fs,
  }).code, 'SIGNATURE_INVALID');
  assert.equal(updates.verifyWindowsInstaller({
    filePath: exePath,
    expectedNativeVersion: '0.2.10.230',
    expectedPublisher: 'WorkPal Official Publisher',
    verifyAuthenticode: () => ({ valid: true, publisher: 'Other Publisher' }),
    readPeVersion: () => '0.2.10.230',
    fs,
  }).code, 'PUBLISHER_MISMATCH');
  assert.equal(updates.verifyWindowsInstaller({
    filePath: exePath,
    expectedNativeVersion: '0.2.10.231',
    expectedPublisher: 'WorkPal Official Publisher',
    verifyAuthenticode: () => ({ valid: true, publisher: 'WorkPal Official Publisher' }),
    readPeVersion: () => '0.2.10.230',
    fs,
  }).code, 'NATIVE_VERSION_MISMATCH');
  assert.equal(updates.verifyWindowsInstaller({
    filePath: exePath,
    expectedNativeVersion: '0.2.10.230',
    expectedPublisher: 'WorkPal Official Publisher',
    fs,
  }).code, 'SIGNATURE_VERIFIER_UNAVAILABLE');
});

test('manual install preconditions reject old identity, downgrade, cross target, active tasks and unsaved work', () => {
  const current = {
    status: 'verified', target_key: 'wp-personal-win-x64-user-exe', edition: 'personal',
    app_id: 'workpal-personal-example', package_type: 'exe', package_arch: 'x86_64',
    build_no: 230, native_version: '0.2.10.230',
  };
  const candidate = {
    ...current, build_no: 231, native_version: '0.2.10.231',
  };
  assert.equal(updates.assessManualInstall({
    currentIdentity: current, candidateIdentity: candidate, activeTaskCount: 0, userSavedWork: true,
  }).ok, true);
  assert.ok(updates.assessManualInstall({
    currentIdentity: current, candidateIdentity: current, activeTaskCount: 0, userSavedWork: true,
  }).blockers.includes('DOWNGRADE_NOT_ALLOWED'));
  assert.ok(updates.assessManualInstall({
    currentIdentity: { ...current, status: 'missing' }, candidateIdentity: candidate, activeTaskCount: 0, userSavedWork: true,
  }).blockers.includes('CURRENT_IDENTITY_UNVERIFIED'));
  assert.ok(updates.assessManualInstall({
    currentIdentity: current, candidateIdentity: { ...candidate, target_key: 'wp-enterprise-win-x64-user-exe' },
    activeTaskCount: 0, userSavedWork: true,
  }).blockers.includes('TARGET_CHANGED'));
  assert.ok(updates.assessManualInstall({
    currentIdentity: current, candidateIdentity: candidate, activeTaskCount: 2, userSavedWork: true,
  }).blockers.includes('TASKS_ACTIVE'));
  assert.ok(updates.assessManualInstall({
    currentIdentity: current, candidateIdentity: candidate, activeTaskCount: 0, userSavedWork: false,
  }).blockers.includes('USER_CONFIRM_REQUIRED'));
});

test('new IPC channels enforce trusted main frame and account argument validation', async () => {
  const handlers = new Map();
  const ipcMain = { handle: (channel, handler) => handlers.set(channel, handler) };
  const mainWindow = { isDestroyed: () => false, webContents: { mainFrame: { id: 'main' } } };
  const calls = [];
  updates.registerWorkpalUpdatesIpc({
    ipcMain,
    updates: {
      getState: () => ({ ok: 'state' }),
      check: async () => { calls.push('check'); return { ok: 'check' }; },
      openPortal: async () => { calls.push('openPortal'); return { ok: true, reason: '' }; },
      openRecovery: async () => { calls.push('openRecovery'); return { ok: true, reason: '' }; },
      defer: async () => { calls.push('defer'); return { ok: 'defer' }; },
      setAccountContext: value => { calls.push(`account:${value}`); return { ok: 'account' }; },
    },
    getMainWindow: () => mainWindow,
  });
  const okEvent = { sender: mainWindow.webContents, senderFrame: mainWindow.webContents.mainFrame };
  assert.deepEqual(await handlers.get(updates.CHECK_CHANNEL)(okEvent), { ok: 'check' });
  assert.deepEqual(await handlers.get(updates.OPEN_PORTAL_CHANNEL)(okEvent), { ok: true, reason: '' });
  assert.deepEqual(await handlers.get(updates.OPEN_RECOVERY_CHANNEL)(okEvent), { ok: true, reason: '' });
  assert.deepEqual(await handlers.get(updates.DEFER_CHANNEL)(okEvent), { ok: 'defer' });
  assert.deepEqual(await handlers.get(updates.SET_ACCOUNT_CHANNEL)(okEvent, 'user:a'), { ok: 'account' });
  await assert.rejects(() => handlers.get(updates.CHECK_CHANNEL)({ sender: { other: true } }), /Untrusted IPC sender/);
  await assert.rejects(() => handlers.get(updates.SET_ACCOUNT_CHANNEL)(okEvent, ''), /Invalid account context/);
  await assert.rejects(() => handlers.get(updates.SET_ACCOUNT_CHANNEL)(okEvent, 123), /Invalid account context/);
  assert.deepEqual(calls, ['check', 'openPortal', 'openRecovery', 'defer', 'account:user:a']);
});
