'use strict';

/**
 * Electron-side mirror of `jiuwenswarm/genesis_env/` (Single Source of Truth).
 *
 * Keeps identical 4-level discovery, v1/v2 parsing, base_url derivation,
 * bootstrap cache consumption, managed release lock, CA bundle loading,
 * NO_PROXY construction, and upstream-compatible env derivation.
 * Parity with Python is enforced via `jiuwenswarm/genesis_env/contract_fixtures.json`.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const tls = require('node:tls');

const GENESIS_ENV_CONFIG_FILENAME = 'genesis-env.json';
const GENESIS_ENV_CONFIG_PATH_ENV = 'GENESIS_ENV_CONFIG_PATH';
const GENESIS_COMPAT_ENV_DERIVED_ENV = 'GENESIS_COMPAT_ENV_DERIVED';

const PUBLIC_HUB_DEFAULT_BASE_URL = 'https://swarmskills.openjiuwen.com';
const BLOCKED_PUBLIC_HUB_HOSTS = new Set([
  'swarmskills.openjiuwen.com',
  'agentichub.openjiuwen.com',
]);

const DEFAULT_AUTH_ISSUER = 'http://127.0.0.1:9100/genesis-auth';
const DEFAULT_PLATFORM_BASE_URL = 'http://127.0.0.1:8200';
const DEFAULT_ASSISTANT_WEB_URL = 'http://127.0.0.1:8101/genesis-assistant';
const DEFAULT_STUDIO_WEB_URL = 'http://127.0.0.1:8100/genesis-studio';
const DEFAULT_ADMIN_WEB_URL = 'http://127.0.0.1:8103/genesis-admin';
const DEFAULT_PORTAL_WEB_URL = 'http://127.0.0.1:8104/genesis-portal';
const DEFAULT_BROWSER_HOME_STANDARD = 'https://cn.bing.com/';
const DEFAULT_BROWSER_HOME_PRIVATE_FALLBACK = 'about:blank';

const DEFAULT_CLIENT_ID = 'genesis-workpal-native';
const LEGACY_WORKPAL_CLIENT_ID = 'genesis-worker-native';
const DEFAULT_SCOPES = (
  'openid profile offline_access platform.models.invoke '
  + 'platform.skills.read platform.assist.use platform.workpal.audit.write'
);
const DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0;

const PRIVATE_HUB_SOURCE_ID = 'genesis-platform';
const LEGACY_HUB_SOURCE_ID = 'openjiuwen-hub';

const LEGACY_PUBLIC_DOWNLOAD_HOSTS = [
  'openjiuwen-market.obs.*.myhuaweicloud.com',
  'openjiuwen-market-test.obs.*.myhuaweicloud.com',
  '*.obs.*.myhuaweicloud.com',
  '127.0.0.1',
  'localhost',
];
const LOOPBACK_HOSTS = ['127.0.0.1', 'localhost', '::1'];

const EDITABLE_ENV_FIELDS = [
  'base_url',
  'auth_issuer',
  'platform_base_url',
  'assistant_web_url',
  'studio_web_url',
  'admin_web_url',
  'portal_web_url',
  'client_id',
  'scopes',
  'redirect_uri',
];
const LEGACY_V1_ENDPOINT_KEYS = [
  'auth_issuer',
  'platform_base_url',
  'admin_web_url',
  'studio_web_url',
  'assistant_web_url',
  'portal_web_url',
  'redirect_uri',
];
const OPTIONAL_EMPTY_ENDPOINTS = new Set([
  'platform_base_url',
  'admin_web_url',
  'studio_web_url',
  'assistant_web_url',
  'portal_web_url',
  'update_api_base_url',
  'update_portal_url',
  'update_apt_source_uri',
  'browser_home_url',
  'redirect_uri',
]);

const TRUE_VALUES = new Set(['1', 'true', 'yes', 'on', 'enabled']);
const FALSE_VALUES = new Set(['0', 'false', 'no', 'off', 'disabled']);

function parseOptionalBool(value) {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    if (TRUE_VALUES.has(normalized)) return true;
    if (FALSE_VALUES.has(normalized)) return false;
  }
  return null;
}

function hasUnsafeChars(text) {
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code < 32 || code === 127) return true;
  }
  return text.includes('\\');
}

function normalizeClientId(clientId) {
  const cleaned = String(clientId || '').trim();
  return cleaned === LEGACY_WORKPAL_CLIENT_ID ? DEFAULT_CLIENT_ID : cleaned;
}

function tryNormalizeHttpUrl(value, { allowEmpty = false, allowAboutBlank = false } = {}) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed) return allowEmpty ? '' : null;
  if (allowAboutBlank && trimmed === 'about:blank') return 'about:blank';
  if (hasUnsafeChars(trimmed)) return null;
  const cleaned = trimmed.replace(/\/+$/, '');
  let parsed;
  try {
    parsed = new URL(cleaned);
  } catch {
    return null;
  }
  if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.host || parsed.port === '0') {
    return null;
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    return null;
  }
  return cleaned;
}

function normalizeHostRule(raw) {
  let text = String(raw || '').trim().toLowerCase();
  if (!text || hasUnsafeChars(text) || text.includes('/') || text.includes(' ')) return '';
  if (text.includes(':') && !text.startsWith('[')) {
    text = text.split(':', 1)[0].trim();
  }
  return text;
}

function extractHostname(url) {
  if (!url || url === 'about:blank') return '';
  try {
    return (new URL(url).hostname || '').trim().toLowerCase();
  } catch {
    return '';
  }
}

function originOf(url) {
  if (!url || url === 'about:blank') return null;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) {
    return null;
  }
  let host = parsed.hostname.toLowerCase();
  if (host === 'localhost' || host === '::1' || host === '[::1]') {
    host = '127.0.0.1';
  }
  const port = parsed.port ? Number(parsed.port) : (parsed.protocol === 'https:' ? 443 : 80);
  return `${parsed.protocol}//${host}:${port}`;
}

function joinBasePath(baseUrl, relativePath) {
  const base = String(baseUrl || '').replace(/\/+$/, '');
  let rel = String(relativePath || '').trim();
  if (!rel || rel === '/') return base;
  if (!rel.startsWith('/')) rel = `/${rel}`;
  return `${base}${rel}`.replace(/\/+$/, '');
}

function resolveBootstrapEndpoint(rawValue, { baseUrl, allowEmpty = false }) {
  if (rawValue === null || rawValue === undefined || typeof rawValue !== 'string') return null;
  const trimmed = rawValue.trim();
  if (!trimmed) return allowEmpty ? '' : null;
  if (hasUnsafeChars(trimmed)) return null;
  if (trimmed.startsWith('/')) {
    if (trimmed.startsWith('//') || trimmed.includes('?') || trimmed.includes('#')) return null;
    if (!baseUrl) return null;
    return joinBasePath(baseUrl, trimmed);
  }
  const normalized = tryNormalizeHttpUrl(trimmed, { allowEmpty: false });
  if (!normalized || !baseUrl) return null;
  if (originOf(normalized) !== originOf(baseUrl)) return null;
  return normalized;
}

function getWorkspaceDir(envMap) {
  const dataDir = String(envMap.JIUWENSWARM_DATA_DIR || '').trim();
  if (dataDir) return dataDir;
  const homeDir = String(envMap.JIUWENSWARM_HOME || '').trim() || os.homedir();
  return path.join(homeDir, '.jiuwenswarm');
}

function getLocalOverridesPath(envMap) {
  return path.join(getWorkspaceDir(envMap), 'auth', 'genesis_config.json');
}

function getBootstrapCachePath(baseUrl, envMap) {
  const digest = crypto.createHash('sha256').update(String(baseUrl || '').trim().replace(/\/+$/, '')).digest('hex').slice(0, 12);
  return path.join(getWorkspaceDir(envMap), 'runtime', `bootstrap-${digest}.json`);
}

function discoverPackagedEnvPath({
  envMap = process.env,
  isPackaged = false,
  resourcesPath = '',
  electronDir = __dirname,
  fsSync = fs,
} = {}) {
  const explicit = String(envMap[GENESIS_ENV_CONFIG_PATH_ENV] || '').trim();
  if (explicit) {
    if (fsSync.existsSync(explicit)) return { filePath: explicit, explicitMissing: '' };
    return { filePath: '', explicitMissing: explicit };
  }
  const candidates = [
    isPackaged && resourcesPath ? path.join(resourcesPath, GENESIS_ENV_CONFIG_FILENAME) : '',
    electronDir ? path.join(electronDir, GENESIS_ENV_CONFIG_FILENAME) : '',
    electronDir ? path.join(electronDir, '..', '..', '..', 'resources', GENESIS_ENV_CONFIG_FILENAME) : '',
  ].filter(Boolean);
  for (const candidate of candidates) {
    try {
      if (fsSync.existsSync(candidate) && fsSync.statSync(candidate).isFile()) {
        return { filePath: candidate, explicitMissing: '' };
      }
      if (fsSync.existsSync(path.join(path.dirname(candidate), 'genesis-env.required'))) {
        return { filePath: '', explicitMissing: candidate };
      }
    } catch {
      // ignore
    }
  }
  return { filePath: '', explicitMissing: '' };
}

function readJsonDict(filePath, fsSync = fs) {
  if (!filePath) return { data: {}, ok: false, error: '' };
  try {
    const raw = JSON.parse(fsSync.readFileSync(filePath, 'utf8'));
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      return { data: {}, ok: false, error: 'JSON_NOT_OBJECT' };
    }
    return { data: raw, ok: true, error: '' };
  } catch (err) {
    return { data: {}, ok: false, error: `JSON_PARSE_ERROR:${err.message}` };
  }
}

function detectManagedRelease(envMap, packagedPath, electronDir = __dirname, fsSync = fs) {
  const req = String(envMap.WORKPAL_GOVERNANCE_REQUIRED || '').trim().toLowerCase();
  if (TRUE_VALUES.has(req)) return true;
  const explicit = String(envMap.WORKPAL_GOVERNANCE_RELEASE_CONFIG || '').trim();
  const candidates = explicit
    ? [explicit]
    : [
        packagedPath ? path.join(path.dirname(packagedPath), 'workpal-governance.json') : '',
        electronDir ? path.join(electronDir, '..', '..', '..', 'resources', 'workpal-governance.json') : '',
      ].filter(Boolean);
  for (const candidate of candidates) {
    try {
      if (!fsSync.existsSync(candidate)) continue;
      const parsed = JSON.parse(fsSync.readFileSync(candidate, 'utf8'));
      if (parsed && typeof parsed === 'object' && parsed.managed === true) return true;
    } catch {
      if (explicit) return true;
    }
  }
  if (packagedPath && fsSync.existsSync(packagedPath)) {
    try {
      const parsedEnv = JSON.parse(fsSync.readFileSync(packagedPath, 'utf8').replace(/^\uFEFF/, ''));
      if (
        parsedEnv &&
        typeof parsedEnv === 'object' &&
        parsedEnv.governance &&
        typeof parsedEnv.governance === 'object' &&
        parsedEnv.governance.required === true
      ) {
        return true;
      }
    } catch {
      // Ignore malformed env here; primary env loader handles fail-closed.
    }
  }
  return false;
}

function computeEnvironmentFingerprint({ deploymentMode, authIssuer, platformBaseUrl, hubBaseUrl, clientId }) {
  const payload = JSON.stringify([
    deploymentMode,
    authIssuer,
    platformBaseUrl,
    hubBaseUrl,
    clientId,
  ]);
  return crypto.createHash('sha256').update(payload, 'utf8').digest('hex').slice(0, 16);
}

function parseCompatDerivedState(envMap) {
  const raw = String(envMap[GENESIS_COMPAT_ENV_DERIVED_ENV] || '').trim();
  if (!raw) return { allDerived: false, hashes: {} };
  if (TRUE_VALUES.has(raw.toLowerCase())) return { allDerived: true, hashes: {} };
  if (raw.startsWith('v1:')) {
    const hashes = {};
    for (const pair of raw.slice(3).split(',')) {
      const idx = pair.indexOf('=');
      if (idx > 0) {
        const k = pair.slice(0, idx).trim();
        const v = pair.slice(idx + 1).trim();
        if (k && v) hashes[k] = v;
      }
    }
    return { allDerived: false, hashes };
  }
  return { allDerived: false, hashes: {} };
}

function isCompatKeyDerived(envMap, key, state) {
  if (state.allDerived) return true;
  const expected = state.hashes[key];
  if (!expected) return false;
  const current = String(envMap[key] || '');
  const actual = crypto.createHash('sha256').update(current, 'utf8').digest('hex').slice(0, 8);
  return actual === expected;
}

function resolveGenesisEnvironment({
  envMap = process.env,
  packagedRaw = null,
  packagedPath = '',
  localOverrides = null,
  bootstrapPayload = null,
  managedOverride = null,
  isPackaged = false,
  resourcesPath = '',
  electronDir = __dirname,
  fsSync = fs,
} = {}) {
  const compatState = parseCompatDerivedState(envMap);
  const keyIsDerived = key => isCompatKeyDerived(envMap, key, compatState);
  const validationErrors = [];

  let hasPackaged = false;
  let resolvedPackagedPath = packagedPath || '';
  let rawPackaged = {};
  if (packagedRaw !== null && packagedRaw !== undefined) {
    rawPackaged = { ...packagedRaw };
    hasPackaged = true;
  } else {
    const discovered = discoverPackagedEnvPath({
      envMap,
      isPackaged,
      resourcesPath,
      electronDir,
      fsSync,
    });
    resolvedPackagedPath = discovered.filePath;
    if (discovered.explicitMissing) {
      validationErrors.push('GENESIS_ENV_CONFIG_MISSING');
    }
    if (resolvedPackagedPath) {
      const parsed = readJsonDict(resolvedPackagedPath, fsSync);
      rawPackaged = parsed.data;
      hasPackaged = parsed.ok;
      if (parsed.error) validationErrors.push(`GENESIS_ENV_INVALID:${parsed.error}`);
    }
  }

  const managedRelease = managedOverride !== null && managedOverride !== undefined
    ? Boolean(managedOverride)
    : detectManagedRelease(envMap, resolvedPackagedPath, electronDir, fsSync);
  // Lock out Layer 2 env overrides only when a packaged genesis-env.json exists
  // as the authoritative managed source of truth.
  const managedLocked = Boolean(managedRelease && hasPackaged);

  const schemaVersion = rawPackaged.schema_version === 2 ? 2 : 1;

  if (!['', 'standard', 'private'].includes(String(rawPackaged.deployment_mode || '').trim().toLowerCase())) {
    validationErrors.push('INVALID_DEPLOYMENT_MODE');
  }
  let deploymentMode = String(rawPackaged.deployment_mode || '').trim().toLowerCase() === 'private'
    ? 'private'
    : 'standard';
  if (!managedLocked) {
    const envMode = String(envMap.GENESIS_DEPLOYMENT_MODE || '').trim().toLowerCase();
    if (envMode && !['standard', 'private'].includes(envMode)) validationErrors.push('INVALID_DEPLOYMENT_MODE');
    if (envMode === 'standard' || envMode === 'private') {
      deploymentMode = envMode;
    }
  }
  const isPrivate = deploymentMode === 'private';

  const packagedLock = parseOptionalBool(rawPackaged.config_locked);
  let configLocked = packagedLock !== null ? packagedLock : isPrivate;
  if (!managedLocked) {
    const envLock = parseOptionalBool(envMap.GENESIS_AUTH_CONFIG_LOCKED);
    if (envLock !== null) configLocked = envLock;
  }
  if (managedLocked) configLocked = true;

  let rawLocal = {};
  if (!configLocked) {
    const sourceLocal = localOverrides !== null && localOverrides !== undefined
      ? localOverrides
      : (() => {
          const lp = getLocalOverridesPath(envMap);
          if (!fsSync.existsSync(lp)) return {};
          const res = readJsonDict(lp, fsSync);
          return res.ok ? res.data : {};
        })();
    if (sourceLocal && typeof sourceLocal === 'object') {
      for (const key of EDITABLE_ENV_FIELDS) {
        if (typeof sourceLocal[key] === 'string') rawLocal[key] = sourceLocal[key];
      }
    }
  }

  const fieldSources = {};
  for (const key of EDITABLE_ENV_FIELDS) fieldSources[key] = 'default';

  let baseUrl = '';
  if (Object.prototype.hasOwnProperty.call(rawPackaged, 'base_url') && rawPackaged.base_url !== null) {
    const cleaned = tryNormalizeHttpUrl(rawPackaged.base_url, { allowEmpty: true });
    if (cleaned !== null) {
      baseUrl = cleaned;
      if (cleaned) fieldSources.base_url = 'packaged';
    } else {
      validationErrors.push('INVALID_BASE_URL');
    }
  }
  if (!managedLocked) {
    const envBase = String(envMap.GENESIS_BASE_URL || '').trim();
    if (envBase) {
      const cleaned = tryNormalizeHttpUrl(envBase, { allowEmpty: true });
      if (cleaned) {
        baseUrl = cleaned;
        fieldSources.base_url = 'env';
      } else {
        validationErrors.push('INVALID_ENV_BASE_URL');
      }
    }
  }
  if (!configLocked && Object.prototype.hasOwnProperty.call(rawLocal, 'base_url')) {
    const cleaned = tryNormalizeHttpUrl(rawLocal.base_url, { allowEmpty: true });
    if (cleaned !== null) {
      baseUrl = cleaned;
      if (cleaned) fieldSources.base_url = 'override';
    }
  }

  const bootstrapData = bootstrapPayload !== null && bootstrapPayload !== undefined
    ? bootstrapPayload
    : (() => {
        if (!baseUrl) return {};
        const bp = getBootstrapCachePath(baseUrl, envMap);
        if (!fsSync.existsSync(bp)) return {};
        const res = readJsonDict(bp, fsSync);
        return res.ok && res.data.schema_version === 1 ? res.data : {};
      })();
  const bootAuth = bootstrapData && typeof bootstrapData.auth === 'object' && bootstrapData.auth ? bootstrapData.auth : {};
  const bootEp = bootstrapData && typeof bootstrapData.endpoints === 'object' && bootstrapData.endpoints ? bootstrapData.endpoints : {};
  const bootFeat = bootstrapData && typeof bootstrapData.features === 'object' && bootstrapData.features ? bootstrapData.features : {};

  let environmentName = String(bootAuth.environment_name || bootstrapData.environment_name || '').trim();
  if (typeof rawPackaged.environment_name === 'string' && rawPackaged.environment_name.trim()) {
    environmentName = rawPackaged.environment_name.trim();
  }
  if (!managedLocked) {
    const envName = String(envMap.GENESIS_ENV_NAME || '').trim();
    if (envName) environmentName = envName;
  }

  let timeout = DEFAULT_HTTP_TIMEOUT_SECONDS;
  if (Object.prototype.hasOwnProperty.call(rawPackaged, 'http_timeout_seconds')) {
    const parsedTo = Number(rawPackaged.http_timeout_seconds);
    if (Number.isFinite(parsedTo) && parsedTo >= 1.0 && parsedTo <= 60.0) timeout = parsedTo;
  }
  if (!managedLocked) {
    const rawTo = String(envMap.GENESIS_AUTH_HTTP_TIMEOUT || '').trim();
    if (rawTo) {
      const parsedTo = Number(rawTo);
      if (Number.isFinite(parsedTo) && parsedTo >= 1.0 && parsedTo <= 60.0) timeout = parsedTo;
    }
  }

  let clientId = DEFAULT_CLIENT_ID;
  if (typeof bootAuth.client_id === 'string' && bootAuth.client_id.trim()) {
    clientId = normalizeClientId(bootAuth.client_id);
    fieldSources.client_id = 'bootstrap';
  }
  if (typeof rawPackaged.client_id === 'string' && rawPackaged.client_id.trim()) {
    clientId = normalizeClientId(rawPackaged.client_id);
    fieldSources.client_id = 'packaged';
  }
  if (!managedLocked) {
    const envCid = String(envMap.GENESIS_AUTH_CLIENT_ID || '').trim();
    if (envCid) {
      clientId = normalizeClientId(envCid);
      fieldSources.client_id = 'env';
    }
  }
  let hasLocalOverrides = false;
  if (!configLocked && rawLocal.client_id && rawLocal.client_id.trim()) {
    clientId = normalizeClientId(rawLocal.client_id);
    fieldSources.client_id = 'override';
    hasLocalOverrides = true;
  }

  let scopes = DEFAULT_SCOPES;
  const applyScopes = (rawVal, src) => {
    if (typeof rawVal !== 'string') return;
    const cleaned = rawVal.trim().split(/\s+/).filter(Boolean).join(' ');
    if (cleaned && cleaned.split(' ').includes('openid')) {
      scopes = cleaned;
      fieldSources.scopes = src;
      if (src === 'override') hasLocalOverrides = true;
    }
  };
  applyScopes(bootAuth.scopes, 'bootstrap');
  applyScopes(rawPackaged.scopes, 'packaged');
  if (!managedLocked) applyScopes(envMap.GENESIS_AUTH_SCOPES, 'env');
  if (!configLocked) applyScopes(rawLocal.scopes, 'override');

  const packagedEp = {};
  for (const key of LEGACY_V1_ENDPOINT_KEYS) {
    if (Object.prototype.hasOwnProperty.call(rawPackaged, key)) packagedEp[key] = rawPackaged[key];
  }
  if (rawPackaged.endpoints && typeof rawPackaged.endpoints === 'object' && !Array.isArray(rawPackaged.endpoints)) {
    for (const [key, val] of Object.entries(rawPackaged.endpoints)) {
      packagedEp[key] = val;
    }
  }

  const explicitEp = {};
  const epSources = {};

  const bootstrapMap = [
    ['auth_issuer', bootAuth.issuer, false],
    ['hub_base_url', bootEp.hub_gateway_base, false],
    ['admin_web_url', bootEp.admin_web_url, true],
    ['studio_web_url', bootEp.studio_web_url, true],
    ['assistant_web_url', bootEp.assistant_web_url, true],
    ['portal_web_url', bootEp.portal_web_url, true],
    ['update_portal_url', bootEp.update_portal_url, true],
    ['browser_home_url', bootEp.browser_home_url, true],
  ];
  for (const [fieldName, rawVal, allowEmpty] of bootstrapMap) {
    const resolved = resolveBootstrapEndpoint(rawVal, { baseUrl, allowEmpty });
    if (resolved !== null) {
      explicitEp[fieldName] = resolved;
      epSources[fieldName] = 'bootstrap';
    }
  }
  if (typeof bootFeat.apt_source_uri === 'string' && bootFeat.apt_source_uri.trim()) {
    const resolvedApt = resolveBootstrapEndpoint(bootFeat.apt_source_uri, { baseUrl, allowEmpty: true });
    if (resolvedApt) {
      explicitEp.update_apt_source_uri = resolvedApt;
      epSources.update_apt_source_uri = 'bootstrap';
    }
  }

  const allEpKeys = [
    'auth_issuer',
    'platform_base_url',
    'hub_base_url',
    'update_api_base_url',
    'admin_web_url',
    'studio_web_url',
    'assistant_web_url',
    'portal_web_url',
    'update_portal_url',
    'update_apt_source_uri',
    'browser_home_url',
    'redirect_uri',
  ];
  for (const key of allEpKeys) {
    if (!Object.prototype.hasOwnProperty.call(packagedEp, key) || packagedEp[key] === null) continue;
    const cleaned = tryNormalizeHttpUrl(packagedEp[key], {
      allowEmpty: OPTIONAL_EMPTY_ENDPOINTS.has(key),
      allowAboutBlank: key === 'browser_home_url',
    });
    if (cleaned !== null) {
      explicitEp[key] = cleaned;
      epSources[key] = 'packaged';
    } else {
      validationErrors.push(`INVALID_ENDPOINT:${key}`);
    }
  }

  if (!managedLocked) {
    const envEpSpecs = [
      ['GENESIS_AUTH_ISSUER', 'auth_issuer', false],
      ['GENESIS_PLATFORM_BASE_URL', 'platform_base_url', true],
      ['GENESIS_HUB_BASE_URL', 'hub_base_url', false],
      ['GENESIS_ADMIN_WEB_URL', 'admin_web_url', true],
      ['GENESIS_STUDIO_WEB_URL', 'studio_web_url', true],
      ['GENESIS_ASSISTANT_WEB_URL', 'assistant_web_url', true],
      ['GENESIS_PORTAL_WEB_URL', 'portal_web_url', true],
      ['GENESIS_AUTH_REDIRECT_URI', 'redirect_uri', true],
      ['WORKPAL_UPDATE_API_BASE_URL', 'update_api_base_url', true],
      ['WORKPAL_UPDATE_PORTAL_URL', 'update_portal_url', true],
      ['WORKPAL_APT_SOURCE_URI', 'update_apt_source_uri', true],
      ['GENESIS_BROWSER_HOME_URL', 'browser_home_url', true],
    ];
    for (const [envKey, fieldName, allowEmpty] of envEpSpecs) {
      const rawVal = String(envMap[envKey] || '').trim();
      if (!rawVal) continue;
      const cleaned = tryNormalizeHttpUrl(rawVal, {
        allowEmpty,
        allowAboutBlank: fieldName === 'browser_home_url',
      });
      if (cleaned !== null) {
        explicitEp[fieldName] = cleaned;
        epSources[fieldName] = 'env';
      } else if (isPrivate) {
        validationErrors.push('INVALID_ENDPOINT:' + fieldName);
      }
    }
    if (!keyIsDerived('TEAM_SKILLS_HUB_BASE_URL') && epSources.hub_base_url !== 'env') {
      const rawHubEnv = String(envMap.TEAM_SKILLS_HUB_BASE_URL || '').trim();
      if (rawHubEnv) {
        const cleanedHub = tryNormalizeHttpUrl(rawHubEnv, { allowEmpty: false });
        if (cleanedHub !== null) {
          explicitEp.hub_base_url = cleanedHub;
          epSources.hub_base_url = 'env';
        } else if (isPrivate) {
          validationErrors.push('INVALID_ENDPOINT:hub_base_url');
        }
      }
    }
  }

  if (!configLocked) {
    for (const key of [
      'auth_issuer',
      'platform_base_url',
      'assistant_web_url',
      'studio_web_url',
      'admin_web_url',
      'portal_web_url',
      'redirect_uri',
    ]) {
      if (!Object.prototype.hasOwnProperty.call(rawLocal, key)) continue;
      const cleaned = tryNormalizeHttpUrl(rawLocal[key], {
        allowEmpty: OPTIONAL_EMPTY_ENDPOINTS.has(key),
      });
      if (cleaned !== null) {
        explicitEp[key] = cleaned;
        epSources[key] = 'override';
        hasLocalOverrides = true;
      }
    }
    if (rawLocal.base_url && rawLocal.base_url.trim()) {
      hasLocalOverrides = true;
    }
  }

  const derive = (key, derivedFn, standardDefault) => {
    if (Object.prototype.hasOwnProperty.call(explicitEp, key)) {
      if (Object.prototype.hasOwnProperty.call(fieldSources, key)) fieldSources[key] = epSources[key];
      return explicitEp[key];
    }
    if (baseUrl) {
      const val = derivedFn();
      if (Object.prototype.hasOwnProperty.call(fieldSources, key)) {
        fieldSources[key] = val ? 'derived' : 'default';
      }
      return val;
    }
    if (Object.prototype.hasOwnProperty.call(fieldSources, key)) fieldSources[key] = 'default';
    return standardDefault;
  };

  const authIssuer = derive('auth_issuer', () => joinBasePath(baseUrl, '/genesis-auth'), DEFAULT_AUTH_ISSUER);
  const platformBaseUrl = derive('platform_base_url', () => baseUrl, DEFAULT_PLATFORM_BASE_URL);

  let hubBaseUrl;
  if (Object.prototype.hasOwnProperty.call(explicitEp, 'hub_base_url')) {
    hubBaseUrl = explicitEp.hub_base_url;
  } else if (
    platformBaseUrl
    && (baseUrl || isPrivate || ['packaged', 'env', 'override'].includes(epSources.platform_base_url))
  ) {
    hubBaseUrl = joinBasePath(platformBaseUrl, '/api/hub-gateway');
    epSources.hub_base_url = 'derived';
  } else {
    hubBaseUrl = isPrivate ? '' : PUBLIC_HUB_DEFAULT_BASE_URL;
  }

  let updateApiBaseUrl;
  if (Object.prototype.hasOwnProperty.call(explicitEp, 'update_api_base_url')) {
    updateApiBaseUrl = explicitEp.update_api_base_url;
  } else if (
    platformBaseUrl
    && (baseUrl || isPrivate || ['packaged', 'env', 'override'].includes(epSources.platform_base_url))
  ) {
    updateApiBaseUrl = platformBaseUrl;
    epSources.update_api_base_url = 'derived';
  } else {
    updateApiBaseUrl = '';
  }

  const adminWebUrl = derive('admin_web_url', () => joinBasePath(baseUrl, '/genesis-admin'), DEFAULT_ADMIN_WEB_URL);
  const studioWebUrl = derive('studio_web_url', () => joinBasePath(baseUrl, '/genesis-ai-platform'), DEFAULT_STUDIO_WEB_URL);
  const assistantWebUrl = derive('assistant_web_url', () => joinBasePath(baseUrl, '/genesis-assistant'), DEFAULT_ASSISTANT_WEB_URL);
  const portalWebUrl = derive('portal_web_url', () => joinBasePath(baseUrl, '/genesis-portal'), DEFAULT_PORTAL_WEB_URL);

  const updatePortalUrl = Object.prototype.hasOwnProperty.call(explicitEp, 'update_portal_url')
    ? explicitEp.update_portal_url
    : (portalWebUrl ? joinBasePath(portalWebUrl, '/downloads') : '');

  const updateAptSourceUri = Object.prototype.hasOwnProperty.call(explicitEp, 'update_apt_source_uri')
    ? explicitEp.update_apt_source_uri
    : (baseUrl ? joinBasePath(baseUrl, '/apt/workpal') : '');

  const hasExplicitPortal = Boolean(baseUrl)
    || ['bootstrap', 'packaged', 'env', 'override'].includes(epSources.portal_web_url);
  const browserHomeUrl = Object.prototype.hasOwnProperty.call(explicitEp, 'browser_home_url')
    ? explicitEp.browser_home_url
    : (isPrivate
        ? (hasExplicitPortal && portalWebUrl ? portalWebUrl : DEFAULT_BROWSER_HOME_PRIVATE_FALLBACK)
        : DEFAULT_BROWSER_HOME_STANDARD);

  const redirectUri = Object.prototype.hasOwnProperty.call(explicitEp, 'redirect_uri') ? explicitEp.redirect_uri : '';
  if (epSources.redirect_uri) fieldSources.redirect_uri = epSources.redirect_uri;

  const endpoints = {
    auth_issuer: authIssuer,
    platform_base_url: platformBaseUrl,
    hub_base_url: hubBaseUrl,
    update_api_base_url: updateApiBaseUrl,
    admin_web_url: adminWebUrl,
    studio_web_url: studioWebUrl,
    assistant_web_url: assistantWebUrl,
    portal_web_url: portalWebUrl,
    update_portal_url: updatePortalUrl,
    update_apt_source_uri: updateAptSourceUri,
    browser_home_url: browserHomeUrl,
    redirect_uri: redirectUri,
  };

  const rawNet = rawPackaged.network && typeof rawPackaged.network === 'object' && !Array.isArray(rawPackaged.network)
    ? rawPackaged.network
    : {};
  const netBool = (key, defaultVal, envVar = '') => {
    const parsed = parseOptionalBool(rawNet[key]);
    let resolved = parsed !== null ? parsed : defaultVal;
    if (envVar && !managedLocked && !keyIsDerived(envVar)) {
      const envParsed = parseOptionalBool(envMap[envVar]);
      if (envParsed !== null) resolved = envParsed;
    }
    return resolved;
  };

  const allowPublicEgress = netBool('allow_public_egress', !isPrivate, 'GENESIS_ALLOW_PUBLIC_EGRESS');
  const privateHubLock = netBool('private_hub_lock', isPrivate, 'GENESIS_PRIVATE_HUB_LOCK');
  let allowPrivateHttp = netBool('allow_private_http', false, 'GENESIS_ALLOW_PRIVATE_HTTP');
  if (!allowPrivateHttp && !isPrivate && !privateHubLock && !managedLocked && !keyIsDerived('TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP')) {
    if (parseOptionalBool(envMap.TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP) === true) {
      allowPrivateHttp = true;
    }
  }
  const bypassProxyForGenesis = netBool('bypass_proxy_for_genesis', true, 'GENESIS_BYPASS_PROXY');
  const externalDiagramRender = netBool('external_diagram_render', !isPrivate, 'WORKPAL_EXTERNAL_DIAGRAM_RENDER');
  const thirdPartySkillSources = netBool('third_party_skill_sources', !isPrivate, 'WORKPAL_THIRD_PARTY_SKILL_SOURCES');

  let rawCa = String(rawNet.ca_bundle_path || '').trim();
  if (!managedLocked && !keyIsDerived('GENESIS_CA_BUNDLE_PATH')) {
    const envCa = String(envMap.GENESIS_CA_BUNDLE_PATH || '').trim();
    if (envCa) rawCa = envCa;
  }
  let resolvedCaPath = '';
  if (rawCa) {
    resolvedCaPath = !path.isAbsolute(rawCa) && resolvedPackagedPath
      ? path.resolve(path.dirname(resolvedPackagedPath), rawCa)
      : path.resolve(rawCa);
  }
  const caBundleMode = String(rawNet.ca_bundle_mode || '').trim().toLowerCase() === 'replace' ? 'replace' : 'append';

  const extraDownloadHosts = [];
  if (Array.isArray(rawNet.extra_download_hosts)) {
    for (const item of rawNet.extra_download_hosts) {
      const rule = normalizeHostRule(item);
      if (rule && !extraDownloadHosts.includes(rule)) extraDownloadHosts.push(rule);
    }
  }
  if (!managedLocked && !keyIsDerived('TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS')) {
    const rawEnvHosts = String(envMap.TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS || '').trim();
    if (rawEnvHosts) {
      for (const item of rawEnvHosts.split(',')) {
        const rule = normalizeHostRule(item);
        if (rule && !extraDownloadHosts.includes(rule)) extraDownloadHosts.push(rule);
      }
    }
  }

  const network = {
    allow_public_egress: allowPublicEgress,
    private_hub_lock: privateHubLock,
    allow_private_http: allowPrivateHttp,
    ca_bundle_path: resolvedCaPath,
    ca_bundle_mode: caBundleMode,
    bypass_proxy_for_genesis: bypassProxyForGenesis,
    extra_download_hosts: extraDownloadHosts,
    external_diagram_render: externalDiagramRender,
    third_party_skill_sources: thirdPartySkillSources,
  };

  const rawHub = rawPackaged.hub && typeof rawPackaged.hub === 'object' && !Array.isArray(rawPackaged.hub)
    ? rawPackaged.hub
    : {};
  const hubHost = extractHostname(endpoints.hub_base_url);
  const isPrivateHub = Boolean(endpoints.hub_base_url) && !BLOCKED_PUBLIC_HUB_HOSTS.has(hubHost);
  const defaultSourceId = isPrivate || isPrivateHub ? PRIVATE_HUB_SOURCE_ID : LEGACY_HUB_SOURCE_ID;
  let sourceId = String(rawHub.source_id || '').trim() || defaultSourceId;
  if (!managedLocked && !keyIsDerived('GENESIS_HUB_SOURCE_ID')) {
    const envSid = String(envMap.GENESIS_HUB_SOURCE_ID || '').trim();
    if (envSid) sourceId = envSid;
  }
  const rawEdition = String(rawHub.edition || '').trim().toLowerCase();
  let edition = (rawEdition === 'personal' || rawEdition === 'enterprise')
    ? rawEdition
    : (isPrivate ? 'enterprise' : 'personal');
  if (!managedLocked && !keyIsDerived('GENESIS_WORKPAL_EDITION')) {
    const envEd = String(envMap.GENESIS_WORKPAL_EDITION || '').trim().toLowerCase();
    if (envEd === 'personal' || envEd === 'enterprise') edition = envEd;
  }
  const hub = { source_id: sourceId, edition };

  const effectiveDownloadHosts = [];
  for (const urlVal of [endpoints.platform_base_url, endpoints.hub_base_url, endpoints.update_api_base_url]) {
    const host = extractHostname(urlVal);
    if (host && !effectiveDownloadHosts.includes(host)) effectiveDownloadHosts.push(host);
  }
  for (const host of extraDownloadHosts) {
    if (host && !effectiveDownloadHosts.includes(host)) effectiveDownloadHosts.push(host);
  }
  if (!isPrivate && !network.private_hub_lock && extraDownloadHosts.length === 0) {
    for (const legacyHost of LEGACY_PUBLIC_DOWNLOAD_HOSTS) {
      if (!effectiveDownloadHosts.includes(legacyHost)) effectiveDownloadHosts.push(legacyHost);
    }
  } else {
    for (const localHost of ['127.0.0.1', 'localhost']) {
      if (!effectiveDownloadHosts.includes(localHost)) effectiveDownloadHosts.push(localHost);
    }
  }

  if (isPrivate || network.private_hub_lock) {
    if (!endpoints.hub_base_url) {
      validationErrors.push('PRIVATE_HUB_URL_MISSING');
    } else if (BLOCKED_PUBLIC_HUB_HOSTS.has(extractHostname(endpoints.hub_base_url))) {
      validationErrors.push('PRIVATE_HUB_POINTS_TO_PUBLIC');
    }
  }
  if (isPrivate || network.private_hub_lock) {
    const upstream = host => host === '119.8.233.112' || /(^|\.)(openjiuwen\.com|myhuaweicloud\.com|huaweicloud\.com|cloud\.huawei\.com|modelarts-maas\.com)$/i.test(host.replace(/\.$/, ''));
    for (const [name, url] of Object.entries(endpoints)) {
      if (!url || url === 'about:blank') continue;
      const host = extractHostname(url);
      if (upstream(host) && !(name === 'hub_base_url' && BLOCKED_PUBLIC_HUB_HOSTS.has(host))) {
        validationErrors.push('UPSTREAM_ENDPOINT:' + name);
      }
      if (url.toLowerCase().startsWith('http://') && !['localhost', '127.0.0.1', '::1', '[::1]'].includes(host) && !allowPrivateHttp) {
        validationErrors.push('HTTP_NOT_ALLOWED:' + name);
      }
    }
    if (extraDownloadHosts.some(upstream)) validationErrors.push('UPSTREAM_DOWNLOAD_HOST');
  }
  if (isPrivate) {
    if (!endpoints.auth_issuer) validationErrors.push('PRIVATE_AUTH_ISSUER_MISSING');
    if (!endpoints.platform_base_url) validationErrors.push('PRIVATE_PLATFORM_URL_MISSING');
    if (resolvedCaPath) {
      try {
        const content = fsSync.readFileSync(resolvedCaPath, 'utf8');
        validateCaPem(content);
      } catch {
        validationErrors.push('GENESIS_CA_BUNDLE_INVALID');
      }
    }
  }

  const environmentFingerprint = computeEnvironmentFingerprint({
    deploymentMode,
    authIssuer: endpoints.auth_issuer,
    platformBaseUrl: endpoints.platform_base_url,
    hubBaseUrl: endpoints.hub_base_url,
    clientId,
  });

  const uniqueErrors = Array.from(new Set(validationErrors));

  return {
    schema_version: schemaVersion,
    environment_name: environmentName,
    deployment_mode: deploymentMode,
    base_url: baseUrl,
    client_id: clientId,
    scopes,
    config_locked: configLocked,
    http_timeout_seconds: timeout,
    endpoints,
    network,
    hub,
    has_packaged_env: hasPackaged,
    packaged_env_path: resolvedPackagedPath,
    has_local_overrides: hasLocalOverrides,
    managed_locked: managedLocked,
    field_sources: fieldSources,
    effective_download_hosts: effectiveDownloadHosts,
    environment_fingerprint: environmentFingerprint,
    validation_errors: uniqueErrors,
  };
}

function buildNoProxyValue(resolvedEnv, existing = '') {
  const tokens = [];
  const add = item => {
    let cleaned = String(item || '').trim();
    if (!cleaned) return;
    if (cleaned.startsWith('*.')) cleaned = cleaned.slice(1);
    if (!tokens.includes(cleaned)) tokens.push(cleaned);
  };
  for (const item of String(existing || '').split(',')) add(item);
  for (const host of LOOPBACK_HOSTS) add(host);

  const ep = resolvedEnv.endpoints || {};
  for (const rawUrl of [
    resolvedEnv.base_url,
    ep.auth_issuer,
    ep.platform_base_url,
    ep.hub_base_url,
    ep.update_api_base_url,
    ep.admin_web_url,
    ep.studio_web_url,
    ep.assistant_web_url,
    ep.portal_web_url,
    ep.update_portal_url,
    ep.update_apt_source_uri,
  ]) {
    const host = extractHostname(rawUrl);
    if (host && !BLOCKED_PUBLIC_HUB_HOSTS.has(host)) add(host);
  }
  for (const hostRule of (resolvedEnv.network && resolvedEnv.network.extra_download_hosts) || []) {
    const rule = String(hostRule || '').trim().toLowerCase();
    if (!rule || rule.replace(/^\*\./, '').includes('*')) continue;
    add(rule);
  }
  return tokens.join(',');
}

function validateCaPem(pem) {
  try {
    if (!pem.includes('-----BEGIN CERTIFICATE-----')) throw new Error();
    new crypto.X509Certificate(pem);
  } catch {
    throw new Error('GENESIS_CA_BUNDLE_INVALID');
  }
}

function loadCaCertificatesForNode(resolvedEnv, fsSync = fs) {
  const caPath = resolvedEnv && resolvedEnv.network ? String(resolvedEnv.network.ca_bundle_path || '').trim() : '';
  if (!caPath) return null;
  const customPem = fsSync.readFileSync(caPath, 'utf8');
  validateCaPem(customPem);
  if (resolvedEnv.network.ca_bundle_mode === 'replace') {
    return [customPem];
  }
  const defaults = Array.isArray(tls.rootCertificates) ? tls.rootCertificates : [];
  return [...defaults, customPem];
}

function resolveUpdateEndpoints(env, signedSource = {}, variables = process.env) {
  requireValidEnvironment(env);
  const configured = env.deployment_mode === 'private' || Boolean(env.base_url || env.endpoints.update_api_base_url);
  let pinnedTuf = '';
  if (env.managed_locked && configured) {
    // Customer-specific signed pins are constraints, never alternate routes.
    const trim = value => String(value || '').trim().replace(/\/+$/, '');
    const pins = [
      [signedSource.api_base_url, env.endpoints.update_api_base_url],
      [signedSource.portal_url, env.endpoints.update_portal_url],
      [signedSource.apt_source_uri, env.endpoints.update_apt_source_uri],
    ];
    const api = trim(env.endpoints.update_api_base_url);
    pinnedTuf = trim(signedSource.tuf_metadata_base_url);
    if (pins.some(([pin, active]) => pin && trim(pin) !== trim(active)) ||
        (pinnedTuf && (!api || !pinnedTuf.startsWith(api + '/')))) {
      return { apiBaseUrl: '', portalUrl: '', tufBaseUrl: '', pinMismatch: true };
    }
  }
  return {
    apiBaseUrl: configured ? env.endpoints.update_api_base_url : (signedSource.api_base_url || ''),
    portalUrl: configured ? env.endpoints.update_portal_url : (signedSource.portal_url || env.endpoints.update_portal_url),
    tufBaseUrl: env.deployment_mode === 'private' ? pinnedTuf :
      (variables.WORKPAL_UPDATE_TUF_METADATA_BASE_URL || (!configured && signedSource.tuf_metadata_base_url) || ''),
  };
}

function requireValidEnvironment(env) {
  if (env.validation_errors?.length) throw new Error(env.validation_errors.join(', '));
  return env;
}

function deriveCompatEnv(resolvedEnv, { existingEnv = process.env } = {}) {
  requireValidEnvironment(resolvedEnv);
  const privateMode = resolvedEnv.deployment_mode === 'private';
  const compat = {
    [GENESIS_COMPAT_ENV_DERIVED_ENV]: '1',
    GENESIS_HUB_SOURCE_ID: resolvedEnv.hub.source_id,
    GENESIS_WORKPAL_EDITION: resolvedEnv.hub.edition,
  };
  if (resolvedEnv.packaged_env_path) {
    compat[GENESIS_ENV_CONFIG_PATH_ENV] = resolvedEnv.packaged_env_path;
  }
  if (privateMode) compat.GENESIS_DEPLOYMENT_MODE = 'private';
  if (privateMode || !resolvedEnv.network.allow_public_egress) {
    compat.JIUWENSWARM_CONFIG_URL = 'off';
    compat.WORKPAL_UPDATES_ISOLATION = '1';
  }
  if (privateMode || resolvedEnv.network.private_hub_lock) {
    compat.IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS = resolvedEnv.effective_download_hosts.join(',');
    compat.TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP = '0';
    compat.GENESIS_PRIVATE_HUB_LOCK = '1';
  }
  if (resolvedEnv.endpoints.hub_base_url) {
    compat.TEAM_SKILLS_HUB_BASE_URL = resolvedEnv.endpoints.hub_base_url;
  }
  if (Array.isArray(resolvedEnv.effective_download_hosts) && resolvedEnv.effective_download_hosts.length > 0) {
    compat.TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS = resolvedEnv.effective_download_hosts.join(',');
  }
  if (resolvedEnv.network.allow_private_http) {
    compat.TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP = '1';
  }
  if (!resolvedEnv.network.external_diagram_render) {
    compat.WORKPAL_EXTERNAL_DIAGRAM_RENDER = '0';
  }
  if (!resolvedEnv.network.third_party_skill_sources) {
    compat.WORKPAL_THIRD_PARTY_SKILL_SOURCES = '0';
  }
  if (resolvedEnv.network.ca_bundle_path) {
    // Python subprocesses materialize the merged bundle according to ca_bundle_mode;
    // also pass NODE_EXTRA_CA_CERTS for any Node child processes.
    compat.NODE_EXTRA_CA_CERTS = resolvedEnv.network.ca_bundle_path;
  }
  if (resolvedEnv.network.bypass_proxy_for_genesis) {
    const existingNoProxy = existingEnv.NO_PROXY || existingEnv.no_proxy || '';
    const merged = buildNoProxyValue(resolvedEnv, existingNoProxy);
    if (merged) {
      compat.NO_PROXY = merged;
      compat.no_proxy = merged;
    }
  }
  const previous = parseCompatDerivedState(existingEnv);
  const snapshot = Object.keys(compat).sort()
    .filter(key => key !== GENESIS_COMPAT_ENV_DERIVED_ENV)
    .filter(key => !existingEnv[key] || isCompatKeyDerived(existingEnv, key, previous))
    .map(key => key + '=' + crypto.createHash('sha256').update(compat[key], 'utf8').digest('hex').slice(0, 8));
  compat[GENESIS_COMPAT_ENV_DERIVED_ENV] = 'v1:' + snapshot.join(',');
  return compat;
}

module.exports = {
  BLOCKED_PUBLIC_HUB_HOSTS,
  DEFAULT_BROWSER_HOME_STANDARD,
  GENESIS_COMPAT_ENV_DERIVED_ENV,
  GENESIS_ENV_CONFIG_FILENAME,
  GENESIS_ENV_CONFIG_PATH_ENV,
  buildNoProxyValue,
  computeEnvironmentFingerprint,
  deriveCompatEnv,
  discoverPackagedEnvPath,
  loadCaCertificatesForNode,
  resolveGenesisEnvironment,
  requireValidEnvironment,
  resolveUpdateEndpoints,
  tryNormalizeHttpUrl,
};
