'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');
const FIXTURES = path.join(ROOT, 'tests', 'fixtures', 'workpal_updates', 'cases');
const updates = require(path.join(ROOT, 'jiuwenswarm', 'channels', 'desktop', 'electron', 'workpal_updates'));

function tmpdir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-updates-test-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('reads the installed identity from a valid fixture package', () => {
  const service = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230'),
    isOnline: () => true,
  });
  const state = service.getState();
  assert.equal(state.product, 'workpal');
  assert.equal(state.isWorkpal, true);
  assert.equal(state.state, 'identity_ready');
  assert.equal(state.identity.status, 'verified');
  assert.equal(state.identity.edition, 'personal');
  assert.equal(state.identity.target_key, 'wp-personal-win-x64-user-exe');
  assert.equal(state.identity.display_version, '0.2.10');
  assert.equal(state.identity.build_no, 230);
  assert.equal(state.identity.native_version, '0.2.10.230');
  assert.equal(state.identity.update_method, 'direct');
  assert.equal(state.identity.fixture, true);
  assert.equal(state.updateService.available, false);
  assert.deepEqual(state.capabilities, { check: false, download: false, install: false });
});

test('enterprise and LoongArch identities are distinct from personal Windows', () => {
  const enterprise = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-enterprise-kylin10-la1-deb-231'),
    isOnline: () => true,
  }).getState();
  assert.equal(enterprise.identity.edition, 'enterprise');
  assert.equal(enterprise.identity.target_key, 'wp-enterprise-kylin10-la1-deb');
  assert.equal(enterprise.identity.native_version, '0.2.10-231');
  assert.equal(enterprise.identity.package_type, 'deb');
  assert.equal(enterprise.identity.update_method, 'package_manager');
});

test('offline state reports recovery without pretending the update service works', () => {
  const state = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230'),
    isOnline: () => false,
  }).getState();
  assert.equal(state.state, 'offline');
  assert.equal(state.network.online, false);
  assert.equal(state.recovery.recommended, true);
  assert.equal(state.recovery.code, 'OFFLINE');
  assert.equal(state.updateService.available, false);
  assert.equal(state.capabilities.check, false);
});

test('corrupted install description still identifies WorkPal and enters recovery', t => {
  const dir = tmpdir(t);
  fs.copyFileSync(
    path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230', 'trust.json'),
    path.join(dir, 'trust.json'),
  );
  fs.writeFileSync(path.join(dir, 'install-description.json'), '{broken');
  const state = updates.createWorkpalUpdates({ installDir: dir, isOnline: () => true }).getState();
  assert.equal(state.product, 'workpal');
  assert.equal(state.isWorkpal, true);
  assert.equal(state.state, 'recovery');
  assert.equal(state.identity.status, 'invalid');
  assert.equal(state.identity.reason, 'INSTALL_DESCRIPTION_UNREADABLE');
  assert.equal(state.recovery.recommended, true);
  assert.equal(state.updateService.available, false);
});

test('missing install description still identifies WorkPal instead of upstream', t => {
  const state = updates.createWorkpalUpdates({ installDir: tmpdir(t), isOnline: () => true }).getState();
  assert.equal(state.isWorkpal, true);
  assert.equal(state.state, 'recovery');
  assert.equal(state.identity.status, 'missing');
  assert.equal(state.recovery.code, 'INSTALL_DESCRIPTION_MISSING');
});

test('tampered description signature is rejected as invalid identity', t => {
  const dir = tmpdir(t);
  for (const name of ['install-description.json', 'install-description.sig.json', 'trust.json']) {
    fs.copyFileSync(path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230', name), path.join(dir, name));
  }
  const sigPath = path.join(dir, 'install-description.sig.json');
  const document = JSON.parse(fs.readFileSync(sigPath, 'utf8'));
  const signature = Buffer.from(document.signature, 'base64');
  signature[0] ^= 0xff;
  document.signature = signature.toString('base64');
  fs.writeFileSync(sigPath, JSON.stringify(document));
  const state = updates.createWorkpalUpdates({ installDir: dir, isOnline: () => true }).getState();
  assert.equal(state.state, 'recovery');
  assert.equal(state.identity.status, 'invalid');
  assert.equal(state.identity.reason, 'SIGNATURE_INVALID');
  assert.equal(state.isWorkpal, true);
});

test('ABI 2 identity is rejected for this phase', () => {
  const state = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'negative-abi2'),
    isOnline: () => true,
  }).getState();
  assert.equal(state.isWorkpal, true);
  assert.equal(state.state, 'recovery');
  assert.equal(state.identity.status, 'invalid');
  assert.equal(state.identity.reason, 'TARGET_NOT_ALLOWED');
});

test('local trusted state is read safely', t => {
  const userDataDir = tmpdir(t);
  const stateDir = path.join(userDataDir, 'workpal-updates');
  fs.mkdirSync(stateDir, { recursive: true });
  fs.writeFileSync(path.join(stateDir, 'state.json'), JSON.stringify({
    last_known_build_no: 230,
    last_attempt_stage: 'verified',
    last_failure_category: '',
  }));
  const state = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230'),
    userDataDir,
    isOnline: () => true,
  }).getState();
  assert.deepEqual(state.localState, {
    last_known_build_no: 230,
    last_attempt_stage: 'verified',
    last_failure_category: '',
    skipped_build_no: 0,
    snooze_until: '',
    auto_download_enabled: false,
    install_on_quit_attempt_id: '',
    last_seen_changelog_build_no: 0,
  });
});

test('skipVersion, snooze, setPreferences and markChangelogSeen persist and respect allow_skip', async t => {
  const userDataDir = tmpdir(t);
  let allowSkipResponse = true;
  let decisionResponse = 'optional';
  const svc = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230'),
    userDataDir,
    isOnline: () => true,
    apiBaseUrl: 'https://updates.example.com',
    portalUrl: 'https://portal.example.com/downloads',
    platformDetector: () => ({ os: 'windows', device_type: 'desktop', native_arch: 'x86_64', process_arch: 'x86_64', os_build: 22631 }),
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        schema_version: 1,
        decision: decisionResponse,
        action: 'open_portal',
        reason: decisionResponse === 'required' ? 'MINIMUM_REQUIRED' : 'UPDATE_AVAILABLE',
        allow_skip: allowSkipResponse,
        target: {
          target_key: 'wp-personal-win-x64-user-exe',
          artifact_id: 'art-231',
          build_no: 231,
          display_version: '0.2.11',
          native_version: '0.2.11.231',
          release_notes: '### New\n- Fast update',
        },
      }),
    }),
  });

  const s1 = await svc.check();
  assert.equal(s1.update.allow_skip, true);
  const skipOk = await svc.skipVersion(231);
  assert.equal(skipOk.ok, true);
  assert.equal(skipOk.state.localState.skipped_build_no, 231);

  const snoozeOk = await svc.snooze(3600 * 1000);
  assert.equal(snoozeOk.ok, true);
  assert.ok(snoozeOk.state.localState.snooze_until);

  const prefsOk = await svc.setPreferences({ autoDownload: true, clearSkipped: true });
  assert.equal(prefsOk.ok, true);
  assert.equal(prefsOk.state.localState.auto_download_enabled, true);
  assert.equal(prefsOk.state.localState.skipped_build_no, 0);

  const seenOk = await svc.markChangelogSeen(230);
  assert.equal(seenOk.ok, true);
  assert.equal(seenOk.state.localState.last_seen_changelog_build_no, 230);

  // When server sets allow_skip=false (recommended), skipVersion must be rejected.
  allowSkipResponse = false;
  const s2 = await svc.check();
  assert.equal(s2.update.allow_skip, false);
  const skipBlocked = await svc.skipVersion(231);
  assert.equal(skipBlocked.ok, false);
  assert.equal(skipBlocked.reason, 'SKIP_NOT_ALLOWED');

  // When server sets decision=required, allow_skip is always false.
  decisionResponse = 'required';
  allowSkipResponse = true;
  const s3 = await svc.check();
  assert.equal(s3.update.allow_skip, false);
  const skipRequiredBlocked = await svc.skipVersion(231);
  assert.equal(skipRequiredBlocked.ok, false);
});

test('tryInstallOnQuit passes onQuit=true and clears pending flag without blocking', async t => {
  const userDataDir = tmpdir(t);
  const attemptsDir = path.join(userDataDir, 'workpal-updates', 'direct', 'attempts');
  fs.mkdirSync(attemptsDir, { recursive: true });
  fs.writeFileSync(path.join(attemptsDir, 'att-quit-1.json'), JSON.stringify({
    attempt_id: 'att-quit-1',
    stage: 'verified',
    from_build_no: 230,
  }));
  let receivedOnQuit = null;
  const svc = updates.createWorkpalUpdates({
    installDir: path.join(FIXTURES, 'valid-personal-win-x64-user-exe-230'),
    userDataDir,
    isOnline: () => true,
    apiBaseUrl: 'https://updates.example.com',
    autoUpdateEnabled: true,
    directBridge: {
      download: async () => ({ ok: true }),
      install: async opts => {
        receivedOnQuit = opts.onQuit;
        return { ok: true };
      },
    },
  });
  await svc.setPreferences({ installOnQuitAttemptId: 'att-quit-1' });
  const res = await svc.tryInstallOnQuit({ timeoutMs: 2000 });
  assert.equal(res.attempted, true);
  assert.equal(res.ok, true);
  assert.equal(receivedOnQuit, true);
  assert.equal(svc.getState().localState.install_on_quit_attempt_id, '');
});

test('IPC accepts only the trusted main window top-level frame', async t => {
  const handlers = new Map();
  const ipcMain = { handle: (channel, handler) => handlers.set(channel, handler) };
  const mainWindow = { isDestroyed: () => false, webContents: { mainFrame: { id: 'main' } } };
  const expected = { state: 'identity_ready' };
  updates.registerWorkpalUpdatesIpc({
    ipcMain,
    updates: { getState: () => expected },
    getMainWindow: () => mainWindow,
  });
  const handler = handlers.get(updates.GET_STATE_CHANNEL);
  assert.ok(handler);

  const okEvent = { sender: mainWindow.webContents, senderFrame: mainWindow.webContents.mainFrame };
  assert.deepEqual(await handler(okEvent), expected);

  await assert.rejects(
    () => handler({ sender: { other: true }, senderFrame: mainWindow.webContents.mainFrame }),
    /Untrusted IPC sender/,
  );
  await assert.rejects(
    () => handler({ sender: mainWindow.webContents, senderFrame: { id: 'subframe' } }),
    /Untrusted IPC frame/,
  );
  const destroyedWindow = { isDestroyed: () => true, webContents: mainWindow.webContents };
  updates.registerWorkpalUpdatesIpc({
    ipcMain,
    updates: { getState: () => expected },
    getMainWindow: () => destroyedWindow,
  });
  await assert.rejects(
    () => handlers.get(updates.GET_STATE_CHANNEL)(okEvent),
    /Untrusted IPC sender/,
  );
});

test('preload exposes WorkPal updates getState and removes the old install path IPC', () => {
  const preload = fs.readFileSync(
    path.join(ROOT, 'jiuwenswarm', 'channels', 'desktop', 'electron', 'preload.cjs'),
    'utf8',
  );
  assert.match(preload, /workpalUpdates:\s*Object\.freeze\(\{\s*getState:/);
  assert.doesNotMatch(preload, /installUpdate/);
  assert.doesNotMatch(preload, /install_update/);
  assert.doesNotMatch(preload, /desktop:install-update/);
});

test('desktop main registers WorkPal updates module and isolates the gateway updater', () => {
  const main = fs.readFileSync(
    path.join(ROOT, 'jiuwenswarm', 'channels', 'desktop', 'electron', 'main.cjs'),
    'utf8',
  );
  assert.match(main, /registerWorkpalUpdatesIpc\(\{ ipcMain, updates: workpalUpdates/);
  assert.match(main, /WORKPAL_UPDATES_ISOLATION: '1'/);
  assert.doesNotMatch(main, /desktop:install-update/);
  assert.doesNotMatch(main, /--desktop-install-update/);
  assert.doesNotMatch(main, /launchMacUpdate/);
  assert.doesNotMatch(main, /createShutdownReceipt/);
  assert.doesNotMatch(main, /updater\.check/);
});
