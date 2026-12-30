'use strict';

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  buildNoProxyValue,
  deriveCompatEnv,
  loadCaCertificatesForNode,
  resolveGenesisEnvironment,
  resolveUpdateEndpoints,
} = require('../../jiuwenswarm/channels/desktop/electron/genesis_env.cjs');
const {
  createWorkpalUpdates,
  normalizeConfiguredUrl,
} = require('../../jiuwenswarm/channels/desktop/electron/workpal_updates/service.cjs');

const FIXTURE_PATH = path.resolve(
  __dirname,
  '../../jiuwenswarm/genesis_env/contract_fixtures.json',
);
const REPO_ROOT = path.resolve(__dirname, '../..');

const fixtureDoc = JSON.parse(fs.readFileSync(FIXTURE_PATH, 'utf8'));

function seedSignedIdentity(dir, overrides = {}) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
  const pubPem = publicKey.export({ type: 'spki', format: 'pem' }).toString('utf8');
  const edition = overrides.edition || 'personal';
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

for (const item of fixtureDoc.cases) {
  test(`genesis_env.cjs parity fixture: ${item.name}`, () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'genesis-env-node-'));
    try {
      const envMap = {
        ...(item.env || {}),
        JIUWENSWARM_DATA_DIR: path.join(tmpDir, 'data'),
      };
      const resolved = resolveGenesisEnvironment({
        envMap,
        packagedRaw: item.packaged,
        localOverrides: item.local_overrides || {},
        bootstrapPayload: item.bootstrap,
        managedOverride: item.managed,
      });

      const exp = item.expected;
      assert.equal(resolved.deployment_mode, exp.deployment_mode);
      assert.equal(resolved.base_url, exp.base_url);
      assert.equal(resolved.config_locked, exp.config_locked);
      assert.equal(resolved.has_local_overrides, exp.has_local_overrides);
      assert.deepEqual(resolved.endpoints, exp.endpoints);
      for (const [k, v] of Object.entries(exp.network)) {
        assert.equal(resolved.network[k], v, `network mismatch: ${k}`);
      }
      assert.equal(resolved.hub.source_id, exp.hub.source_id);
      assert.equal(resolved.hub.edition, exp.hub.edition);
      assert.deepEqual(resolved.effective_download_hosts, exp.effective_download_hosts);
      assert.deepEqual(resolved.validation_errors, exp.validation_errors);
      assert.equal(resolved.environment_fingerprint.length, 16);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
}

test('Python and Node produce identical environment_fingerprint on all contract fixtures', () => {
  const pythonExe = path.join(
    REPO_ROOT,
    process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python',
  );
  if (!fs.existsSync(pythonExe)) {
    return;
  }
  const pyScript = [
    'import json, pathlib, tempfile',
    'from jiuwenswarm.genesis_env import resolve_genesis_environment',
    `doc = json.loads(pathlib.Path(${JSON.stringify(FIXTURE_PATH)}).read_text(encoding="utf-8"))`,
    'out = {}',
    'with tempfile.TemporaryDirectory() as td:',
    '    for c in doc["cases"]:',
    '        env_map = dict(c.get("env") or {})',
    '        env_map["JIUWENSWARM_DATA_DIR"] = td',
    '        r = resolve_genesis_environment(env_map=env_map, packaged_raw=c.get("packaged"), local_overrides=c.get("local_overrides") or {}, bootstrap_payload=c.get("bootstrap"), managed_override=c.get("managed"))',
    '        out[c["name"]] = r.environment_fingerprint',
    'print(json.dumps(out))',
  ].join('\n');
  const pyOut = JSON.parse(
    execFileSync(pythonExe, ['-c', pyScript], { cwd: REPO_ROOT, encoding: 'utf8' }),
  );
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'genesis-env-fp-'));
  try {
    for (const item of fixtureDoc.cases) {
      const resolved = resolveGenesisEnvironment({
        envMap: { ...(item.env || {}), JIUWENSWARM_DATA_DIR: tmpDir },
        packagedRaw: item.packaged,
        localOverrides: item.local_overrides || {},
        bootstrapPayload: item.bootstrap,
        managedOverride: item.managed,
      });
      assert.equal(
        resolved.environment_fingerprint,
        pyOut[item.name],
        `fingerprint mismatch for ${item.name}`,
      );
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('genesis_env.cjs deriveCompatEnv sets isolation flags and preserves general web search', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'genesis-env-compat-'));
  try {
    const resolved = resolveGenesisEnvironment({
      envMap: { JIUWENSWARM_DATA_DIR: tmpDir },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'private',
        base_url: 'https://ai.corp-node.internal',
        network: {
          extra_download_hosts: ['minio.corp-node.internal:9000', '*.oss.corp-node.internal'],
        },
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });

    const derived = deriveCompatEnv(resolved, { existingEnv: { NO_PROXY: 'legacy.internal' } });
    assert.match(derived.GENESIS_COMPAT_ENV_DERIVED, /^v1:/);
    assert.equal(derived.JIUWENSWARM_CONFIG_URL, 'off');
    assert.equal(derived.WORKPAL_UPDATES_ISOLATION, '1');
    assert.equal(derived.TEAM_SKILLS_HUB_BASE_URL, 'https://ai.corp-node.internal/api/hub-gateway');
    assert.equal(derived.GENESIS_PRIVATE_HUB_LOCK, '1');
    assert.equal(derived.WORKPAL_EXTERNAL_DIAGRAM_RENDER, '0');
    assert.equal(derived.WORKPAL_THIRD_PARTY_SKILL_SOURCES, '0');
    assert.equal(derived.FREE_SEARCH_DDG_ENABLED, undefined);
    assert.equal(derived.FREE_SEARCH_BING_ENABLED, undefined);

    const noProxy = buildNoProxyValue(resolved, 'legacy.internal');
    assert.ok(noProxy.includes('legacy.internal'));
    assert.ok(noProxy.includes('ai.corp-node.internal'));
    assert.ok(noProxy.includes('minio.corp-node.internal'));
    assert.ok(noProxy.includes('.oss.corp-node.internal'));
    assert.ok(noProxy.includes('127.0.0.1'));

    // Standard mode NO_PROXY must not include public Hub host swarmskills.openjiuwen.com.
    const stdEnv = resolveGenesisEnvironment({
      envMap: { JIUWENSWARM_DATA_DIR: tmpDir },
      packagedRaw: {},
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    assert.ok(!buildNoProxyValue(stdEnv).includes('swarmskills.openjiuwen.com'));

    // Per-key v1: GENESIS_COMPAT_ENV_DERIVED ignores untouched derived key but honors modified key.
    const hash = crypto.createHash('sha256').update('https://stale.internal/hub', 'utf8').digest('hex').slice(0, 8);
    const v1Derived = resolveGenesisEnvironment({
      envMap: {
        JIUWENSWARM_DATA_DIR: tmpDir,
        GENESIS_COMPAT_ENV_DERIVED: `v1:TEAM_SKILLS_HUB_BASE_URL=${hash}`,
        TEAM_SKILLS_HUB_BASE_URL: 'https://stale.internal/hub',
      },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'standard',
        base_url: 'https://fresh.internal',
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    assert.equal(v1Derived.endpoints.hub_base_url, 'https://fresh.internal/api/hub-gateway');
    const v1Overridden = resolveGenesisEnvironment({
      envMap: {
        JIUWENSWARM_DATA_DIR: tmpDir,
        GENESIS_COMPAT_ENV_DERIVED: `v1:TEAM_SKILLS_HUB_BASE_URL=${hash}`,
        TEAM_SKILLS_HUB_BASE_URL: 'https://explicit-new.internal/hub',
      },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'standard',
        base_url: 'https://fresh.internal',
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    assert.equal(v1Overridden.endpoints.hub_base_url, 'https://explicit-new.internal/hub');
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('genesis_env.cjs loadCaCertificatesForNode validates PEM and fails closed on invalid CA', () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'genesis-env-ca-'));
  try {
    const validPem = path.join(tmpDir, 'valid.pem');
    const certText = require('node:tls').rootCertificates[0];
    fs.writeFileSync(validPem, certText, 'utf8');

    const resolvedAppend = resolveGenesisEnvironment({
      envMap: { JIUWENSWARM_DATA_DIR: tmpDir },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'private',
        base_url: 'https://ai.corp-ca.internal',
        network: { ca_bundle_path: validPem, ca_bundle_mode: 'append' },
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    const appended = loadCaCertificatesForNode(resolvedAppend);
    assert.ok(Array.isArray(appended));
    assert.ok(appended.length > 1);
    assert.equal(appended[appended.length - 1], certText);

    const resolvedReplace = resolveGenesisEnvironment({
      envMap: { JIUWENSWARM_DATA_DIR: tmpDir },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'private',
        base_url: 'https://ai.corp-ca.internal',
        network: { ca_bundle_path: validPem, ca_bundle_mode: 'replace' },
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    const replaced = loadCaCertificatesForNode(resolvedReplace);
    assert.deepEqual(replaced, [certText]);

    const invalidPem = path.join(tmpDir, 'invalid.pem');
    fs.writeFileSync(invalidPem, 'not a pem', 'utf8');
    const resolvedBad = resolveGenesisEnvironment({
      envMap: { JIUWENSWARM_DATA_DIR: tmpDir },
      packagedRaw: {
        schema_version: 2,
        deployment_mode: 'private',
        base_url: 'https://ai.corp-ca.internal',
        network: { ca_bundle_path: invalidPem, ca_bundle_mode: 'append' },
      },
      localOverrides: {},
      bootstrapPayload: {},
      managedOverride: false,
    });
    assert.throws(() => loadCaCertificatesForNode(resolvedBad), /GENESIS_CA_BUNDLE_INVALID/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('workpal_updates normalizeConfiguredUrl supports allowPrivateHttp and check+download resolves relative TUF URL', async () => {
  assert.equal(normalizeConfiguredUrl('http://10.20.30.40:8080'), '');
  assert.equal(
    normalizeConfiguredUrl('http://10.20.30.40:8080/', { allowPrivateHttp: true }),
    'http://10.20.30.40:8080',
  );

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-updates-tuf-'));
  const installDir = path.join(tmpDir, 'install');
  const userDataDir = path.join(tmpDir, 'userdata');
  seedSignedIdentity(installDir, { edition: 'personal' });

  let recordedAttempt = null;
  try {
    const svc = createWorkpalUpdates({
      installDir,
      userDataDir,
      isOnline: () => true,
      apiBaseUrl: 'http://10.20.30.40:8080',
      portalUrl: 'http://10.20.30.40:8080/genesis-portal/downloads',
      allowPrivateHttp: true,
      autoUpdateEnabled: true,
      platformDetector: () => ({
        os: 'windows', device_type: 'desktop', native_arch: 'x86_64', process_arch: 'x86_64', os_build: 26100,
      }),
      fetchImpl: async () => ({
        ok: true,
        status: 200,
        json: async () => ({
          schema_version: 1,
          decision: 'optional',
          action: 'download',
          reason: 'UPDATE_AVAILABLE',
          decision_ref: 'wpt1.fake-decision.sig',
          target: {
            target_key: 'wp-personal-win-x64-user-exe',
            artifact_id: 'art-1',
            build_no: 232,
            display_version: '0.2.12',
            native_version: '0.2.12.232',
            metadata_ref: 'win-stable',
            tuf_metadata_base_url: '/api/v1/client-updates/repositories/win-stable/metadata',
          },
        }),
      }),
      directBridge: {
        download: async ({ stateDir, attemptId }) => {
          const attemptPath = path.join(stateDir, 'attempts', `${attemptId}.json`);
          recordedAttempt = JSON.parse(fs.readFileSync(attemptPath, 'utf8'));
          return { ok: true };
        },
      },
    });
    const state = await svc.check();
    assert.equal(state.update.action, 'download');
    await svc.download();
    assert.ok(recordedAttempt);
    assert.equal(
      recordedAttempt.verification.tuf.metadata_base_url,
      'http://10.20.30.40:8080/api/v1/client-updates/repositories/win-stable/metadata',
    );
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('private mode isolates upstream even with web access and overrides stale signed routing', () => {
  const env = resolveGenesisEnvironment({
    envMap: {},
    packagedRaw: {
      schema_version: 2, deployment_mode: 'private', base_url: 'https://platform.example.test',
      network: { allow_public_egress: true },
    },
    bootstrapPayload: {},
  });
  const compat = deriveCompatEnv(env, { existingEnv: {} });
  assert.equal(compat.JIUWENSWARM_CONFIG_URL, 'off');
  assert.equal(compat.WORKPAL_UPDATES_ISOLATION, '1');
  assert.equal(compat.TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP, '0');
  assert.doesNotMatch(compat.IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS, /huaweicloud/);
  const endpoints = resolveUpdateEndpoints(env, {
    api_base_url: 'https://stale.example.test', portal_url: 'https://old.example.test',
    tuf_metadata_base_url: 'https://tuf.example.test',
  }, { WORKPAL_UPDATE_TUF_METADATA_BASE_URL: 'https://old.example.test' });
  assert.equal(endpoints.apiBaseUrl, 'https://platform.example.test');
  assert.equal(endpoints.portalUrl, 'https://platform.example.test/genesis-portal/downloads');
  assert.equal(endpoints.tufBaseUrl, '');
});

test('explicit operator inputs survive the Electron to Python bridge', t => {
  const python = path.resolve(REPO_ROOT, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
  if (!fs.existsSync(python)) return t.skip('Python virtual environment missing');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-env-'));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  const source = {
    JIUWENSWARM_DATA_DIR: tmp, GENESIS_DEPLOYMENT_MODE: 'private',
    GENESIS_BASE_URL: 'https://platform.example.test', GENESIS_ALLOW_PRIVATE_HTTP: '1',
    TEAM_SKILLS_HUB_BASE_URL: 'http://hub.example.test/gateway',
  };
  const result = resolveGenesisEnvironment({ envMap: source, managedOverride: false });
  const compat = deriveCompatEnv(result, { existingEnv: source });
  const py = [
    'import sys, json',
    'from jiuwenswarm.genesis_env import resolve_genesis_environment',
    'env = resolve_genesis_environment(env_map=json.load(sys.stdin), managed_override=False)',
    'env.require_valid()',
    'print(json.dumps([env.endpoints.hub_base_url, env.network.allow_private_http]))',
  ].join('\n');
  const out = execFileSync(python, ['-B', '-c', py], {
    cwd: REPO_ROOT, encoding: 'utf8', input: JSON.stringify({ ...source, ...compat }),
  });
  assert.deepEqual(JSON.parse(out), [source.TEAM_SKILLS_HUB_BASE_URL, true]);
});

test('packaging and missing or invalid deployment inputs cannot re-enable public defaults', t => {
  for (const file of ['scripts/build-electron-exe.ps1', 'scripts/build-electron-exe.sh',
    'packaging/linux/common/build-payload.sh']) {
    const build = fs.readFileSync(path.resolve(REPO_ROOT, file), 'utf8');
    assert.ok(build.split('genesis_env.cjs').length >= 3, file);
    assert.ok(build.includes('bundle_genesis_env.py'), file);
  }
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-bundle-'));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  fs.writeFileSync(path.join(tmp, 'genesis-env.required'), '1');
  const envMap = { JIUWENSWARM_DATA_DIR: tmp, TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP: '1' };
  const missing = resolveGenesisEnvironment({ envMap, electronDir: tmp, isPackaged: true });
  assert.throws(() => deriveCompatEnv(missing), /GENESIS_ENV_CONFIG_MISSING/);
  for (const base_url of ['http://hub.example.test', 'https://bucket.obs.cn.myhuaweicloud.com', 'https://hub:0']) {
    const env = resolveGenesisEnvironment({ envMap, packagedRaw: { deployment_mode: 'private', base_url } });
    assert.throws(() => deriveCompatEnv(env), /HTTP_NOT_ALLOWED|UPSTREAM_ENDPOINT|INVALID_BASE_URL/);
  }
});

test('managed signed pins must agree with the deployment before checking for updates', () => {
  const env = resolveGenesisEnvironment({
    envMap: {}, managedOverride: true, bootstrapPayload: {},
    packagedRaw: { deployment_mode: 'private', base_url: 'https://platform.example.test' },
  });
  const conflict = resolveUpdateEndpoints(env, { api_base_url: 'https://old.example.test' });
  assert.equal(conflict.pinMismatch, true);
  assert.equal(conflict.apiBaseUrl, '');
  const tuf = 'https://platform.example.test/repository/metadata';
  const matched = resolveUpdateEndpoints(env, { api_base_url: env.base_url, tuf_metadata_base_url: tuf });
  assert.equal(matched.apiBaseUrl, env.base_url);
  assert.equal(matched.tufBaseUrl, tuf);
});
