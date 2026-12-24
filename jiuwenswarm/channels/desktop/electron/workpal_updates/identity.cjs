'use strict';

const path = require('node:path');

const TARGET_PROFILES = Object.freeze({
  'win-x64-user-exe': Object.freeze({
    profileId: 'win-x64-user-exe',
    osProfile: 'windows-x64-desktop',
    packageArch: 'x86_64',
    nativeArchTag: 'x64',
    packageType: 'exe',
    installScope: 'user',
    updateMethod: 'direct',
    phase1: true,
  }),
  'kylin10-la1-deb': Object.freeze({
    profileId: 'kylin10-la1-deb',
    osProfile: 'kylin-desktop-v10-sp1-2403-abi1',
    packageArch: 'loongarch64',
    nativeArchTag: 'loongarch64',
    packageType: 'deb',
    installScope: 'machine',
    updateMethod: 'package_manager',
    debArch: 'loongarch64',
    phase1: true,
  }),
  'kylin10-la2-deb': Object.freeze({
    profileId: 'kylin10-la2-deb',
    osProfile: 'kylin-desktop-v10-sp1-2403-abi2',
    packageArch: 'loongarch64',
    nativeArchTag: 'loong64',
    packageType: 'deb',
    installScope: 'machine',
    updateMethod: 'package_manager',
    debArch: 'loong64',
    phase1: false,
  }),
});

const EDITIONS = Object.freeze(['personal', 'enterprise']);
const PRODUCT = 'workpal';
const UPDATE_SOURCE_ID = 'workpal-official';
const INSTALL_DESCRIPTION_FILENAME = 'install-description.json';
const INSTALL_DESCRIPTION_SIGNATURE_FILENAME = 'install-description.sig.json';
const TRUST_FILENAME = 'trust.json';

function profileForTargetKey(targetKey) {
  for (const profileId of Object.keys(TARGET_PROFILES)) {
    for (const edition of EDITIONS) {
      if (targetKey === `wp-${edition}-${profileId}`) return TARGET_PROFILES[profileId];
    }
  }
  return null;
}

function deriveNativeVersion(profile, displayVersion, buildNo) {
  if (!Number.isInteger(buildNo) || buildNo <= 0) throw new Error('BUILD_NO_INVALID');
  if (typeof displayVersion !== 'string' || !displayVersion.trim()) throw new Error('DISPLAY_VERSION_INVALID');
  const display = displayVersion.trim();
  if (profile.packageType === 'exe') {
    if (!/^\d+(?:\.\d+){0,2}$/.test(display)) throw new Error('DISPLAY_VERSION_INVALID');
    if (buildNo > 65535) throw new Error('BUILD_NO_INVALID');
    const parts = display.split('.').map(part => Number(part));
    while (parts.length < 3) parts.push(0);
    parts.push(buildNo);
    if (parts.some(part => !Number.isInteger(part) || part < 0 || part > 65535)) throw new Error('NATIVE_VERSION_INVALID');
    return parts.join('.');
  }
  if (profile.packageType === 'deb') {
    if (!/^[0-9][A-Za-z0-9.+:~-]*$/.test(display)) throw new Error('DISPLAY_VERSION_INVALID');
    return `${display}-${buildNo}`;
  }
  throw new Error('TARGET_UNKNOWN');
}

function baseIdentity(status, reason = '') {
  return {
    status,
    product: PRODUCT,
    is_workpal: true,
    reason,
    edition: '',
    series: '',
    target_key: '',
    app_id: '',
    build_no: 0,
    display_version: '',
    native_version: '',
    package_type: '',
    package_arch: '',
    native_arch_tag: '',
    install_scope: '',
    update_method: '',
    source_id: '',
    trust_domain: '',
    fixture: false,
  };
}

function readJsonFile(fsSync, filePath) {
  try {
    return { ok: true, value: JSON.parse(fsSync.readFileSync(filePath, 'utf8')) };
  } catch (error) {
    if (error && error.code === 'ENOENT') return { ok: false, code: 'MISSING' };
    return { ok: false, code: 'UNREADABLE' };
  }
}

function verifyDetachedSignature(crypto, payloadBytes, signatureDocument, trustMaterial) {
  if (!signatureDocument || typeof signatureDocument !== 'object') return { ok: false, code: 'SIGNATURE_DOCUMENT_INVALID' };
  if (signatureDocument.schema_version !== 1) return { ok: false, code: 'SIGNATURE_SCHEMA_UNSUPPORTED' };
  if (signatureDocument.algorithm !== 'ed25519') return { ok: false, code: 'SIGNATURE_ALGORITHM_UNSUPPORTED' };
  const keyId = typeof signatureDocument.key_id === 'string' ? signatureDocument.key_id : '';
  if (!keyId) return { ok: false, code: 'SIGNATURE_KEY_ID_MISSING' };
  if (!trustMaterial || trustMaterial.product !== PRODUCT) return { ok: false, code: 'TRUST_PRODUCT_MISMATCH' };
  if (Array.isArray(trustMaterial.revoked_key_ids) && trustMaterial.revoked_key_ids.includes(keyId)) {
    return { ok: false, code: 'SIGNATURE_KEY_REVOKED' };
  }
  const keys = Array.isArray(trustMaterial.keys) ? trustMaterial.keys : [];
  const keyEntry = keys.find(candidate => candidate && candidate.key_id === keyId);
  if (!keyEntry) return { ok: false, code: 'SIGNATURE_KEY_UNKNOWN' };
  if (keyEntry.algorithm !== 'ed25519') return { ok: false, code: 'SIGNATURE_ALGORITHM_UNSUPPORTED' };
  if (keyEntry.signer && signatureDocument.signer && keyEntry.signer !== signatureDocument.signer) {
    return { ok: false, code: 'SIGNATURE_SIGNER_MISMATCH' };
  }
  const payloadSha = crypto.createHash('sha256').update(payloadBytes).digest('hex');
  if (signatureDocument.payload_sha256 !== payloadSha) return { ok: false, code: 'SIGNATURE_PAYLOAD_DIGEST_MISMATCH' };
  let signature;
  try {
    signature = Buffer.from(String(signatureDocument.signature || ''), 'base64');
  } catch {
    return { ok: false, code: 'SIGNATURE_INVALID' };
  }
  if (signature.length !== 64) return { ok: false, code: 'SIGNATURE_INVALID' };
  try {
    const publicKey = crypto.createPublicKey(String(keyEntry.public_key_pem || ''));
    if (!crypto.verify(null, payloadBytes, publicKey, signature)) {
      return { ok: false, code: 'SIGNATURE_INVALID' };
    }
  } catch {
    return { ok: false, code: 'TRUST_KEY_INVALID' };
  }
  return { ok: true, code: '', keyId };
}

function validateDescription(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return baseIdentity('invalid', 'INSTALL_DESCRIPTION_INVALID');
  if (data.schema_version !== 1) return baseIdentity('invalid', 'INSTALL_DESCRIPTION_SCHEMA_UNSUPPORTED');
  if (data.product !== PRODUCT) return baseIdentity('invalid', 'PRODUCT_INVALID');
  if (!EDITIONS.includes(data.edition)) return baseIdentity('invalid', 'EDITION_INVALID');
  if (data.series !== 'regular') return baseIdentity('invalid', 'SERIES_INVALID');
  if (typeof data.target_key !== 'string' || !data.target_key) return baseIdentity('invalid', 'TARGET_UNKNOWN');
  const profile = profileForTargetKey(data.target_key);
  if (!profile) return baseIdentity('invalid', 'TARGET_UNKNOWN');
  if (!profile.phase1) return baseIdentity('invalid', 'TARGET_NOT_ALLOWED');
  if (!data.target_key.startsWith(`wp-${data.edition}-`)) return baseIdentity('invalid', 'TARGET_EDITION_MISMATCH');
  let nativeVersion;
  try {
    nativeVersion = deriveNativeVersion(profile, data.display_version, data.build_no);
  } catch (error) {
    return baseIdentity('invalid', error.message || 'IDENTITY_INVALID');
  }
  if (data.native_version !== nativeVersion) return baseIdentity('invalid', 'NATIVE_VERSION_MISMATCH');
  if (data.profile_id !== profile.profileId
    || data.os_profile !== profile.osProfile
    || data.package_arch !== profile.packageArch
    || data.native_arch_tag !== profile.nativeArchTag
    || data.package_type !== profile.packageType
    || data.install_scope !== profile.installScope
    || data.update_method !== profile.updateMethod
    || (profile.debArch && data.deb_arch !== profile.debArch)) {
    return baseIdentity('invalid', 'TARGET_PROFILE_MISMATCH');
  }
  const source = data.update_source;
  if (!source || typeof source !== 'object' || source.source_id !== UPDATE_SOURCE_ID || !source.trust_domain) {
    return baseIdentity('invalid', 'UPDATE_SOURCE_INVALID');
  }
  if (typeof data.app_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._-]{2,95}$/.test(data.app_id)) {
    return baseIdentity('invalid', 'APP_ID_INVALID');
  }
  const identity = baseIdentity('verified');
  identity.edition = data.edition;
  identity.series = data.series;
  identity.target_key = data.target_key;
  identity.app_id = data.app_id;
  identity.build_no = data.build_no;
  identity.display_version = data.display_version.trim();
  identity.native_version = nativeVersion;
  identity.package_type = profile.packageType;
  identity.package_arch = profile.packageArch;
  identity.native_arch_tag = profile.nativeArchTag;
  identity.install_scope = profile.installScope;
  identity.update_method = profile.updateMethod;
  identity.source_id = UPDATE_SOURCE_ID;
  identity.trust_domain = source.trust_domain;
  identity.fixture = source.trust_domain.endsWith('-test') || String(source.trust_domain).includes('test');
  return identity;
}

function extractSignedSourceConfig(descriptionValue) {
  const source = descriptionValue && typeof descriptionValue === 'object' ? descriptionValue.update_source : null;
  if (!source || typeof source !== 'object') return {};
  const config = {};
  for (const key of ['api_base_url', 'portal_url', 'tuf_metadata_base_url', 'expected_publisher', 'apt_source_uri']) {
    if (typeof source[key] === 'string' && source[key].trim()) {
      config[key] = source[key].trim();
    }
  }
  if (typeof source.code_signing_mode === 'string') {
    const mode = source.code_signing_mode.trim().toLowerCase();
    if (mode === 'strict' || mode === 'advisory') {
      config.code_signing_mode = mode;
    }
  }
  if (typeof source.auto_update_enabled === 'boolean') {
    config.auto_update_enabled = source.auto_update_enabled;
  }
  return config;
}

function loadInstallIdentity({ installDir, fsSync, crypto }) {
  const descriptionPath = path.join(String(installDir), INSTALL_DESCRIPTION_FILENAME);
  const descriptionFile = readJsonFile(fsSync, descriptionPath);
  if (!descriptionFile.ok) {
    if (descriptionFile.code === 'MISSING') {
      return {
        identity: baseIdentity('missing', 'INSTALL_DESCRIPTION_MISSING'),
        isWorkpal: true,
      };
    }
    return {
      identity: baseIdentity('invalid', 'INSTALL_DESCRIPTION_UNREADABLE'),
      isWorkpal: true,
    };
  }
  const parsed = validateDescription(descriptionFile.value);
  if (parsed.status !== 'verified') return { identity: parsed, isWorkpal: true };
  const trustFile = readJsonFile(fsSync, path.join(String(installDir), TRUST_FILENAME));
  if (!trustFile.ok || !trustFile.value || typeof trustFile.value !== 'object') {
    return { identity: baseIdentity('invalid', 'TRUST_MATERIAL_MISSING'), isWorkpal: true };
  }
  if (trustFile.value.product !== PRODUCT) {
    return { identity: baseIdentity('invalid', 'TRUST_PRODUCT_MISMATCH'), isWorkpal: true };
  }
  let payloadBytes;
  try {
    payloadBytes = fsSync.readFileSync(descriptionPath);
  } catch {
    return { identity: baseIdentity('invalid', 'INSTALL_DESCRIPTION_UNREADABLE'), isWorkpal: true };
  }
  const sigFile = readJsonFile(fsSync, path.join(String(installDir), INSTALL_DESCRIPTION_SIGNATURE_FILENAME));
  if (!sigFile.ok) {
    return { identity: baseIdentity('invalid', 'SIGNATURE_FILE_UNREADABLE'), isWorkpal: true };
  }
  if (trustFile.value.trust_domain && trustFile.value.trust_domain !== parsed.trust_domain) {
    return { identity: baseIdentity('invalid', 'TRUST_DOMAIN_MISMATCH'), isWorkpal: true };
  }
  const verification = verifyDetachedSignature(crypto, payloadBytes, sigFile.value, trustFile.value);
  if (!verification.ok) {
    return { identity: baseIdentity('invalid', verification.code), isWorkpal: true };
  }
  if (trustFile.value.test_only === true) {
    parsed.fixture = true;
  }
  const sourceConfig = extractSignedSourceConfig(descriptionFile.value);
  return { identity: parsed, isWorkpal: true, keyId: verification.keyId, sourceConfig };
}

module.exports = {
  INSTALL_DESCRIPTION_FILENAME,
  INSTALL_DESCRIPTION_SIGNATURE_FILENAME,
  TRUST_FILENAME,
  TARGET_PROFILES,
  baseIdentity,
  deriveNativeVersion,
  loadInstallIdentity,
  profileForTargetKey,
  validateDescription,
  verifyDetachedSignature,
};
