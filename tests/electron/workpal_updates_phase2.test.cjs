'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');

const { createWorkpalUpdates } = require('../../jiuwenswarm/channels/desktop/electron/workpal_updates');

function seedSignedIdentity(dir, overrides = {}) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
  const pubPem = publicKey.export({ type: 'spki', format: 'pem' }).toString('utf8');
  const edition = overrides.edition || 'enterprise';
  const targetKey = overrides.target_key || `wp-${edition}-win-x64-user-exe`;
  const buildNo = overrides.build_no || 231;
  const description = {
    schema_version: 1,
    product: 'workpal',
    edition,
    series: 'regular',
    target_key: targetKey,
    profile_id: 'win-x64-user-exe',
    os_profile: 'windows-x64-desktop',
    package_arch: 'x86_64',
    native_arch_tag: 'x64',
    package_type: 'exe',
    install_scope: 'user',
    update_method: 'direct',
    app_id: `workpal.${edition}`,
    build_no: buildNo,
    display_version: '0.2.11',
    native_version: `0.2.11.${buildNo}`,
    update_source: {
      source_id: 'workpal-official',
      trust_domain: 'workpal-production',
    },
  };
  const payloadBytes = Buffer.from(JSON.stringify(description), 'utf8');
  const signature = crypto.sign(null, payloadBytes, privateKey).toString('base64');
  const sigDoc = {
    schema_version: 1,
    algorithm: 'ed25519',
    key_id: 'k1',
    signer: 'WorkPal Test',
    payload_sha256: crypto.createHash('sha256').update(payloadBytes).digest('hex'),
    signature,
  };
  const trustDoc = {
    schema_version: 1,
    product: 'workpal',
    trust_domain: 'workpal-production',
    keys: [{ key_id: 'k1', algorithm: 'ed25519', signer: 'WorkPal Test', public_key_pem: pubPem }],
    revoked_key_ids: [],
  };
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, 'install-description.json'), payloadBytes);
  fs.writeFileSync(path.join(dir, 'install-description.sig.json'), JSON.stringify(sigDoc));
  fs.writeFileSync(path.join(dir, 'trust.json'), JSON.stringify(trustDoc));
}

test('enterprise check attaches Bearer token and stable install_instance_id, and pushes download progress', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-p2-'));
  const installDir = path.join(tmp, 'install');
  const userDataDir = path.join(tmp, 'userdata');
  seedSignedIdentity(installDir, { edition: 'enterprise' });

  let seenAuth = '';
  let seenBody = null;
  const pushedStates = [];

  const updates = createWorkpalUpdates({
    installDir,
    userDataDir,
    isOnline: () => true,
    apiBaseUrl: 'https://platform.example.com',
    portalUrl: 'https://portal.example.com/genesis-portal/downloads',
    autoUpdateEnabled: true,
    platformDetector: () => ({
      os: 'windows', device_type: 'desktop', native_arch: 'x86_64', process_arch: 'x86_64', os_build: 26100,
    }),
    getAuthToken: async ({ minTtlSeconds }) => ({ ok: true, access_token: `tok-${minTtlSeconds}` }),
    fetchImpl: async (_url, init) => {
      seenAuth = init.headers.authorization || '';
      seenBody = JSON.parse(init.body);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          schema_version: 1,
          decision: 'optional',
          action: 'download',
          reason: 'UPDATE_AVAILABLE',
          decision_ref: 'wpt1.fake-decision.sig',
          next_check_seconds: 3600,
          target: {
            target_key: 'wp-enterprise-win-x64-user-exe',
            artifact_id: 'art-232',
            build_no: 232,
            display_version: '0.2.12',
            native_version: '0.2.12.232',
            metadata_ref: 'manifest:workpal-production:stable',
            manifest_url: '/api/v1/client-updates/manifests/workpal-production',
            publisher_ref: 'unsigned',
          },
        }),
      };
    },
    directBridge: {
      download: async ({ stateDir, attemptId, authToken, onProgress }) => {
        assert.equal(authToken, 'tok-120');
        onProgress({ downloaded: 512, total: 1024, percent: 50, speed_bps: 256 });
        const attemptFile = path.join(stateDir, 'attempts', `${attemptId}.json`);
        const current = JSON.parse(fs.readFileSync(attemptFile, 'utf8'));
        assert.equal(current.verification.manifest.manifest_url, 'https://platform.example.com/api/v1/client-updates/manifests/workpal-production');
        fs.writeFileSync(attemptFile, JSON.stringify({ ...current, stage: 'verified', sha256: 'a'.repeat(64) }));
        return { ok: true, code: '' };
      },
      install: async ({ authToken }) => {
        assert.equal(authToken, 'tok-180');
        return { ok: true, code: '' };
      },
      observeHealth: async () => ({
        ok: true,
        evaluated: [{ attempt_id: 'att-prev', stage: 'healthy', build_no: 231, failure_category: '', health_blockers: [] }],
      }),
    },
  });

  updates.subscribe(snap => pushedStates.push(snap));
  const checked = await updates.check();
  assert.equal(seenAuth, 'Bearer tok-60');
  assert.ok(seenBody.install_instance_id && seenBody.device_key === seenBody.install_instance_id);
  assert.equal(checked.update.action, 'download');

  const dl = await updates.download();
  assert.equal(dl.ok, true);
  assert.ok(pushedStates.some(s => s.attempt && s.attempt.progress && s.attempt.progress.percent === 50));

  const inst = await updates.install(dl.state.attempt.attempt_id);
  assert.equal(inst.ok, true);

  const health = await updates.observeStartupHealth();
  assert.equal(health.stage, 'healthy');
  assert.equal(updates.getState().startupHealth.stage, 'healthy');
});

test('install blocks when active tasks exist or enterprise token cannot be refreshed to 180s', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-p2-guard-'));
  const installDir = path.join(tmp, 'install');
  const userDataDir = path.join(tmp, 'userdata');
  seedSignedIdentity(installDir, { edition: 'enterprise' });

  let tasksRunning = true;
  let tokenFresh = true;
  const updates = createWorkpalUpdates({
    installDir,
    userDataDir,
    isOnline: () => true,
    apiBaseUrl: 'https://platform.example.com',
    portalUrl: 'https://portal.example.com/genesis-portal/downloads',
    autoUpdateEnabled: true,
    platformDetector: () => ({
      os: 'windows', device_type: 'desktop', native_arch: 'x86_64', process_arch: 'x86_64', os_build: 26100,
    }),
    hasActiveTasks: () => tasksRunning,
    getAuthToken: async ({ minTtlSeconds }) => (
      minTtlSeconds >= 180 && !tokenFresh
        ? { ok: false, reason: 'TOKEN_EXPIRED' }
        : { ok: true, access_token: 'tok-ok' }
    ),
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        schema_version: 1,
        decision: 'optional',
        action: 'download',
        reason: 'UPDATE_AVAILABLE',
        decision_ref: 'wpt1.dec.sig',
        target: {
          target_key: 'wp-enterprise-win-x64-user-exe',
          artifact_id: 'art-232',
          build_no: 232,
          display_version: '0.2.12',
          native_version: '0.2.12.232',
          metadata_ref: 'manifest:workpal-production:stable',
        },
      }),
    }),
    directBridge: {
      download: async ({ stateDir, attemptId }) => {
        const file = path.join(stateDir, 'attempts', `${attemptId}.json`);
        const cur = JSON.parse(fs.readFileSync(file, 'utf8'));
        fs.writeFileSync(file, JSON.stringify({ ...cur, stage: 'verified', sha256: 'b'.repeat(64) }));
        return { ok: true, code: '' };
      },
      install: async () => ({ ok: true, code: '' }),
    },
  });

  await updates.check();
  const dl = await updates.download();
  const attemptId = dl.state.attempt.attempt_id;

  const blockedTask = await updates.install(attemptId);
  assert.equal(blockedTask.ok, false);
  assert.equal(blockedTask.reason, 'TASKS_ACTIVE');

  tasksRunning = false;
  tokenFresh = false;
  const blockedAuth = await updates.install(attemptId);
  assert.equal(blockedAuth.ok, false);
  assert.equal(blockedAuth.reason, 'ENTERPRISE_AUTH_REQUIRED');
});
