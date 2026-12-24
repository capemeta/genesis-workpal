'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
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

function downloadResponse(extra = {}) {
  return {
    schema_version: 1,
    decision: 'optional',
    action: 'download',
    reason: 'UPDATE_AVAILABLE',
    policy_generation: 1,
    decision_ref: 'private-decision-ref',
    expires_at: '2026-12-17T10:10:00Z',
    target: {
      target_key: 'wp-personal-win-x64-user-exe',
      artifact_id: 'artifact-232',
      build_no: 232,
      display_version: '0.2.10',
      native_version: '0.2.10.232',
      destination_ref: 'workpal-client-portal',
      metadata_ref: 'release-232-win-x64',
      release_notes: '修复启动恢复问题',
      required_free_bytes: 80 * 1024 * 1024,
    },
    ...extra,
  };
}

function createService(options = {}) {
  let body = downloadResponse();
  return updates.createWorkpalUpdates({
    installDir: INSTALL_DIR,
    apiBaseUrl: API_BASE,
    portalUrl: PORTAL_URL,
    isOnline: () => true,
    platformDetector: () => PLATFORM,
    fetchImpl: async () => ({ status: 200, ok: true, json: async () => body }),
    autoUpdateEnabled: true,
    directBridge: {
      download: async () => ({ ok: true, code: '' }),
      install: async () => ({ ok: true, code: '' }),
    },
    ...options,
  });
}

test('direct download action is accepted only when auto update is explicitly enabled', async () => {
  const service = createService({ autoUpdateEnabled: true });
  const state = await service.check();
  assert.equal(state.update.status, 'available');
  assert.equal(state.update.action, 'download');
  assert.equal(state.update.download_available, true);
  assert.equal(state.update.target.metadata_ref, 'release-232-win-x64');
  assert.equal(state.update.target.build_no, 232);
  assert.equal(state.capabilities.download, true);
  assert.equal(state.capabilities.install, true);
  assert.doesNotMatch(JSON.stringify(state), /private-decision-ref/);
});

test('safe disable defaults to off and turns download into recovery without leaking decision ref', async () => {
  const service = createService({ autoUpdateEnabled: false });
  const state = await service.check();
  assert.equal(state.update.status, 'recovery');
  assert.equal(state.update.action, 'show_recovery');
  assert.equal(state.update.reason, 'UPDATE_PATH_UNSUPPORTED');
  assert.equal(state.update.target, null);
  assert.equal(state.capabilities.download, false);
  assert.doesNotMatch(JSON.stringify(state), /private-decision-ref/);
});

test('download response without metadata_ref or decision_ref fails closed', async () => {
  const noMeta = createService({
    fetchImpl: async () => ({
      status: 200, ok: true,
      json: async () => downloadResponse({ target: { ...downloadResponse().target, metadata_ref: '' } }),
    }),
  });
  const missingMeta = await noMeta.check();
  assert.equal(missingMeta.update.status, 'recovery');
  assert.equal(missingMeta.update.reason, 'UPDATE_RESPONSE_INVALID');

  const noDecision = createService({
    fetchImpl: async () => ({
      status: 200, ok: true,
      json: async () => downloadResponse({ decision_ref: '' }),
    }),
  });
  const missingDecision = await noDecision.check();
  assert.equal(missingDecision.update.status, 'recovery');
  assert.equal(missingDecision.update.reason, 'UPDATE_RESPONSE_INVALID');
});

const fs = require('node:fs');
const os = require('node:os');

test('direct bridge downloads into attempt log and hands off installer with IDs only', async t => {
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-p04-bridge-'));
  t.after(() => fs.rmSync(userDataDir, { recursive: true, force: true }));
  const calls = [];
  const bridge = {
    download: async ({ stateDir, attemptId, apiBaseUrl }) => {
      calls.push(['download', attemptId, apiBaseUrl]);
      const file = path.join(stateDir, 'attempts', `${attemptId}.json`);
      const payload = JSON.parse(fs.readFileSync(file, 'utf8'));
      assert.equal(payload.decision_ref, 'private-decision-ref');
      assert.equal(payload.artifact_id, 'artifact-232');
      assert.equal(payload.decision_ref.includes('attempt'), false);
      fs.writeFileSync(file, JSON.stringify({ ...payload, stage: 'verified', sha256: 'a'.repeat(64) }));
      return { ok: true, code: '' };
    },
    install: async ({ stateDir, attemptId, installedBuildNo }) => {
      calls.push(['install', attemptId, installedBuildNo]);
      const file = path.join(stateDir, 'attempts', `${attemptId}.json`);
      const payload = JSON.parse(fs.readFileSync(file, 'utf8'));
      fs.writeFileSync(file, JSON.stringify({ ...payload, stage: 'handed_off', permit_ref: 'permit-1' }));
      return { ok: true, code: '' };
    },
  };
  const service = createService({ userDataDir, directBridge: bridge });
  assert.equal(service.getState().capabilities.install, true);
  await service.check();
  const downloaded = await service.download();
  assert.equal(downloaded.ok, true);
  assert.equal(downloaded.state.attempt.stage, 'verified');
  const attemptId = downloaded.state.attempt.attempt_id;
  assert.equal(calls[0][0], 'download');
  assert.equal(calls[0][2], API_BASE);
  assert.equal((await service.install('wrong-attempt')).ok, false);
  const installed = await service.install(attemptId);
  assert.equal(installed.ok, true);
  assert.equal(installed.state.attempt.stage, 'handed_off');
  assert.equal(calls[1][2], 230);
  assert.equal((await service.cancel(attemptId)).ok, false);

  // 下载完成前可取消；交接后不可再取消
  const second = await service.download();
  const secondId = second.state.attempt.attempt_id;
  const cancelled = await service.cancel(secondId);
  assert.equal(cancelled.ok, true);
  assert.equal(cancelled.state.attempt.stage, 'cancelled');
  assert.equal((await service.install(secondId)).ok, false);
});

test('restricted decision preserves valid repair action and falls back to recovery without target', async () => {
  const repairable = createService({
    fetchImpl: async () => ({
      status: 200, ok: true,
      json: async () => downloadResponse({ decision: 'restricted', action: 'download', reason: 'BUILD_REVOKED' }),
    }),
  });
  const repairState = await repairable.check();
  assert.equal(repairState.update.decision, 'restricted');
  assert.equal(repairState.update.status, 'required');
  assert.equal(repairState.update.action, 'download');
  assert.equal(repairState.update.download_available, true);
  assert.equal(repairState.update.target.build_no, 232);

  const unrepairable = createService({
    fetchImpl: async () => ({
      status: 200, ok: true,
      json: async () => downloadResponse({ decision: 'restricted', action: 'show_recovery', reason: 'BUILD_REVOKED', target: null }),
    }),
  });
  const recoveryState = await unrepairable.check();
  assert.equal(recoveryState.update.status, 'recovery');
  assert.equal(recoveryState.update.action, 'show_recovery');
  assert.equal(recoveryState.update.target, null);
});

test('wait_window and contact_it actions are accepted and platform detection distinguishes WOW64 and highest GLIBCXX', async () => {
  const waitService = createService({
    fetchImpl: async () => ({
      status: 200, ok: true,
      json: async () => ({
        schema_version: 1, decision: 'optional', action: 'wait_window',
        reason: 'WINDOW_CLOSED', policy_generation: 2, next_check_seconds: 1800,
      }),
    }),
  });
  const waitState = await waitService.check();
  assert.equal(waitState.update.status, 'wait_window');
  assert.equal(waitState.update.next_check_seconds, 1800);

  const winWow64 = updates.detectPlatform({
    platform: 'win32',
    arch: 'x64',
    processArch: 'x64',
    env: { PROCESSOR_ARCHITEW6432: 'ARM64' },
    osRelease: '10.0.26100',
  });
  assert.equal(winWow64.native_arch, 'arm64');
  assert.equal(winWow64.process_arch, 'x86_64');

  const linuxHighest = updates.detectPlatform({
    platform: 'linux',
    arch: 'loong64',
    processArch: 'loong64',
    fs: {
      readFileSync: file => (file === '/etc/os-release'
        ? 'ID=kylin\nVERSION_ID="v10"\nVERSION="V10 (SP1)"\nKYLIN_RELEASE_ID="2403"\n'
        : 'Features : lsx\n'),
      existsSync: file => file === '/lib64/ld.so.1',
    },
    execFileSync: (cmd) => {
      if (cmd === 'dpkg') return 'loongarch64';
      if (cmd === 'getconf') return 'glibc 2.28';
      if (cmd === 'strings') return 'GLIBCXX_3.4.0\nGLIBCXX_3.4.9\nGLIBCXX_3.4.25\nGLIBCXX_3.4.20\n';
      return '';
    },
  });
  assert.equal(linuxHighest.glibcxx, '3.4.25');
});

test('use_package_manager requires local probe approval and never exposes install or decision ref', async () => {
  const body = downloadResponse({ action: 'use_package_manager', decision_ref: '', target: {
    target_key: 'wp-personal-kylin10-la1-deb', artifact_id: 'artifact-230', build_no: 230,
    display_version: '0.2.10', native_version: '0.2.10-230', destination_ref: 'kylin10-la1-apt-stable',
    metadata_ref: '', publisher_ref: 'workpal', release_notes: '', required_free_bytes: null,
  } });
  const disabled = updates.createWorkpalUpdates({
    installDir: INSTALL_DIR, apiBaseUrl: API_BASE, portalUrl: PORTAL_URL, isOnline: () => true,
    platformDetector: () => PLATFORM,
    fetchImpl: async () => ({ status: 200, ok: true, json: async () => body }),
    autoUpdateEnabled: true,
  });
  const denied = await disabled.check();
  assert.equal(denied.update.status, 'recovery');
  assert.equal(denied.update.reason, 'PACKAGE_MANAGER_UNAVAILABLE');
  const calls = [];
  const allowed = updates.createWorkpalUpdates({
    installDir: INSTALL_DIR, apiBaseUrl: API_BASE, portalUrl: PORTAL_URL, isOnline: () => true,
    platformDetector: () => PLATFORM,
    fetchImpl: async () => ({ status: 200, ok: true, json: async () => body }),
    autoUpdateEnabled: true,
    packageManagerVerifier: async input => {
      calls.push(input.destinationRef);
      return { ok: true, action: 'use_package_manager', reason: 'UPDATE_AVAILABLE' };
    },
  });
  const state = await allowed.check();
  assert.equal(state.update.action, 'use_package_manager');
  assert.equal(state.update.status, 'available');
  assert.equal(state.update.system_update_available, true);
  assert.equal(state.update.download_available, false);
  assert.equal(state.update.manual_portal_available, false);
  assert.deepEqual(calls, ['kylin10-la1-apt-stable']);
  assert.doesNotMatch(JSON.stringify(state), /decision_ref=/);
});

test('signing policy supports advisory unsigned mode with warnings and auto-switches to strict when publisher is set', async t => {
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-p04-advisory-'));
  t.after(() => fs.rmSync(userDataDir, { recursive: true, force: true }));
  const advisoryService = createService({
    userDataDir,
    verificationConfig: { windows: { publisher: '', require_signature: false } },
    directBridge: {
      download: async ({ stateDir, attemptId }) => {
        const file = path.join(stateDir, 'attempts', `${attemptId}.json`);
        const payload = JSON.parse(fs.readFileSync(file, 'utf8'));
        assert.equal(payload.package_type, 'exe');
        assert.equal(payload.verification.windows.require_signature, false);
        fs.writeFileSync(file, JSON.stringify({
          ...payload,
          stage: 'verified',
          sha256: 'b'.repeat(64),
          signature_status: 'unsigned',
          warnings: ['WINDOWS_SIGNATURE_UNVERIFIED'],
        }));
        return { ok: true, code: '' };
      },
      install: async () => ({ ok: true, code: '' }),
    },
  });
  assert.equal(advisoryService.getState().signing.mode, 'advisory');
  await advisoryService.check();
  const downloaded = await advisoryService.download();
  assert.equal(downloaded.ok, true);
  assert.equal(downloaded.state.attempt.signature_status, 'unsigned');
  assert.deepEqual(downloaded.state.attempt.warnings, ['WINDOWS_SIGNATURE_UNVERIFIED']);

  const strictService = createService({
    verificationConfig: { windows: { publisher: 'CN=WorkPal Corp' } },
  });
  assert.equal(strictService.getState().signing.mode, 'strict');
  assert.equal(strictService.getState().signing.require_signature, true);

  // verifyWindowsInstaller: advisory 模式允许未签名但仍校验版本并拦截 HashMismatch
  const fakeExe = path.join(userDataDir, 'setup.exe');
  fs.writeFileSync(fakeExe, 'stub');
  const allowedUnsigned = updates.verifyWindowsInstaller({
    filePath: fakeExe,
    expectedNativeVersion: '0.2.10.232',
    expectedPublisher: '',
    allowUnsigned: true,
    verifyAuthenticode: () => ({ valid: false, status: 'NotSigned', publisher: '' }),
    readPeVersion: () => '0.2.10.232',
  });
  assert.equal(allowedUnsigned.ok, true);
  assert.equal(allowedUnsigned.signed, false);
  assert.equal(allowedUnsigned.warning, 'WINDOWS_SIGNATURE_UNVERIFIED');

  const blockedTamper = updates.verifyWindowsInstaller({
    filePath: fakeExe,
    expectedNativeVersion: '0.2.10.232',
    expectedPublisher: '',
    allowUnsigned: true,
    verifyAuthenticode: () => ({ valid: false, status: 'HashMismatch', publisher: '' }),
    readPeVersion: () => '0.2.10.232',
  });
  assert.equal(blockedTamper.ok, false);
  assert.equal(blockedTamper.code, 'SIGNATURE_TAMPERED');
});
