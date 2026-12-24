'use strict';

const path = require('node:path');
const fsSync = require('node:fs');
const zlib = require('node:zlib');

const { verifyDetachedSignature } = require('./identity.cjs');

const MANIFEST_FILENAME = 'release-manifest.json';
const MANIFEST_SIGNATURE_FILENAME = 'release-manifest.sig.json';

function sha256Bytes(crypto, bytes) {
  return crypto.createHash('sha256').update(bytes).digest('hex');
}

function verifyReleaseManifest({ bundleDir, artifactPath, fs = fsSync, crypto }) {
  const root = String(bundleDir || '');
  const artifact = artifactPath || (() => {
    // 调用方通常传入 bundleDir 内的成品路径；找不到时返回明确错误而不是猜测。
    return '';
  })();
  if (!artifact) return { ok: false, code: 'ARTIFACT_PATH_REQUIRED', manifest: null };
  let manifestBytes;
  let signature;
  let trust;
  try {
    manifestBytes = fs.readFileSync(path.join(root, MANIFEST_FILENAME));
    signature = JSON.parse(fs.readFileSync(path.join(root, MANIFEST_SIGNATURE_FILENAME), 'utf8'));
    trust = JSON.parse(fs.readFileSync(path.join(root, 'trust.json'), 'utf8'));
  } catch {
    return { ok: false, code: 'RELEASE_MANIFEST_UNREADABLE', manifest: null };
  }
  const verified = verifyDetachedSignature(crypto, manifestBytes, signature, trust);
  if (!verified.ok) return { ok: false, code: verified.code, manifest: null };
  let manifest;
  try {
    manifest = JSON.parse(manifestBytes.toString('utf8'));
  } catch {
    return { ok: false, code: 'RELEASE_MANIFEST_INVALID', manifest: null };
  }
  if (!manifest || manifest.schema_version !== 1 || manifest.product !== 'workpal') {
    return { ok: false, code: 'RELEASE_MANIFEST_INVALID', manifest: null };
  }
  if (manifest.trust && manifest.trust.sha256) {
    let trustDigest = '';
    try {
      trustDigest = sha256Bytes(crypto, fs.readFileSync(path.join(root, manifest.trust.filename || 'trust.json')));
    } catch {
      return { ok: false, code: 'TRUST_MATERIAL_MISSING', manifest: null };
    }
    if (trustDigest !== manifest.trust.sha256) return { ok: false, code: 'TRUST_DIGEST_MISMATCH', manifest: null };
  }
  let artifactBytes;
  try {
    artifactBytes = fs.readFileSync(artifact);
  } catch {
    return { ok: false, code: 'ARTIFACT_UNREADABLE', manifest: null };
  }
  if (!manifest.artifact || artifactBytes.length !== manifest.artifact.bytes) {
    return { ok: false, code: 'ARTIFACT_SIZE_MISMATCH', manifest };
  }
  if (sha256Bytes(crypto, artifactBytes) !== manifest.artifact.sha256) {
    return { ok: false, code: 'ARTIFACT_DIGEST_MISMATCH', manifest };
  }
  return { ok: true, code: '', manifest };
}

function readTarEntry(tarBuffer, wantedName) {
  let offset = 0;
  while (offset + 512 <= tarBuffer.length) {
    const header = tarBuffer.subarray(offset, offset + 512);
    const rawName = header.subarray(0, 100).toString('utf8').replace(/\0.*$/, '');
    if (!rawName) break;
    const name = rawName.replace(/^\.\//, '');
    const sizeText = header.subarray(124, 136).toString('ascii').replace(/\0.*$/, '').trim();
    const size = parseInt(sizeText || '0', 8);
    if (!Number.isInteger(size) || size < 0) break;
    const start = offset + 512;
    if (name === wantedName || name.endsWith(`/${wantedName}`)) {
      return tarBuffer.subarray(start, start + size);
    }
    offset = start + Math.ceil(size / 512) * 512;
  }
  return null;
}

function readDebControl(fs, filePath) {
  let buffer;
  try {
    buffer = fs.readFileSync(filePath);
  } catch {
    return { ok: false, code: 'DEB_UNREADABLE', fields: null };
  }
  if (buffer.length < 8 || buffer.subarray(0, 8).toString('ascii') !== '!<arch>\n') {
    return { ok: false, code: 'DEB_FORMAT_INVALID', fields: null };
  }
  let offset = 8;
  let controlGz = null;
  while (offset + 60 <= buffer.length) {
    const header = buffer.subarray(offset, offset + 60);
    const name = header.subarray(0, 16).toString('ascii').trim().replace(/\/$/, '');
    const sizeText = header.subarray(48, 58).toString('ascii').trim();
    const size = Number(sizeText);
    if (!Number.isInteger(size) || size < 0) return { ok: false, code: 'DEB_FORMAT_INVALID', fields: null };
    const dataStart = offset + 60;
    if (dataStart + size > buffer.length) return { ok: false, code: 'DEB_FORMAT_INVALID', fields: null };
    if (name === 'control.tar.gz') {
      controlGz = buffer.subarray(dataStart, dataStart + size);
      break;
    }
    if (name.startsWith('control.tar')) return { ok: false, code: 'DEB_CONTROL_COMPRESSION_UNSUPPORTED', fields: null };
    offset = dataStart + size + (size % 2);
  }
  if (!controlGz) return { ok: false, code: 'DEB_CONTROL_MISSING', fields: null };
  let control;
  try {
    control = readTarEntry(zlib.gunzipSync(controlGz), 'control');
  } catch {
    return { ok: false, code: 'DEB_CONTROL_INVALID', fields: null };
  }
  if (!control) return { ok: false, code: 'DEB_CONTROL_MISSING', fields: null };
  const fields = {};
  for (const line of control.toString('utf8').split(/\r?\n/)) {
    if (!line.trim()) break;
    const index = line.indexOf(':');
    if (index <= 0) continue;
    fields[line.slice(0, index).trim()] = line.slice(index + 1).trim();
  }
  return { ok: true, code: '', fields };
}

function verifyLoongsonDeb({ bundleDir, artifactPath, identity, fs = fsSync, crypto }) {
  const manifestCheck = verifyReleaseManifest({ bundleDir, artifactPath, fs, crypto });
  if (!manifestCheck.ok) return { ok: false, code: manifestCheck.code, fields: null, manifest: null };
  const manifest = manifestCheck.manifest;
  if (!manifest.artifact || manifest.artifact.package_type !== 'deb') {
    return { ok: false, code: 'PACKAGE_TYPE_MISMATCH', fields: null, manifest };
  }
  if (identity) {
    if (identity.target_key !== manifest.target_key || identity.edition !== manifest.edition
      || identity.build_no !== manifest.build_no || identity.native_version !== manifest.native_version) {
      return { ok: false, code: 'RELEASE_IDENTITY_MISMATCH', fields: null, manifest };
    }
  }
  const controlCheck = readDebControl(fs, artifactPath);
  if (!controlCheck.ok) return { ok: false, code: controlCheck.code, fields: null, manifest };
  const fields = controlCheck.fields;
  const expectedArch = (manifest.target && manifest.target.deb_arch) || (identity && identity.native_arch_tag) || '';
  if (!fields.Architecture || fields.Architecture !== expectedArch) {
    return { ok: false, code: 'DEB_ARCHITECTURE_MISMATCH', fields, manifest };
  }
  if (!fields.Version || fields.Version !== manifest.native_version) {
    return { ok: false, code: 'DEB_VERSION_MISMATCH', fields, manifest };
  }
  return { ok: true, code: '', fields, manifest };
}

function verifyWindowsInstaller({
  filePath, expectedNativeVersion, expectedPublisher, allowUnsigned = false, verifyAuthenticode, readPeVersion, fs = fsSync,
}) {
  try {
    if (!fs.statSync(filePath).isFile()) return { ok: false, code: 'INSTALLER_INVALID' };
  } catch {
    return { ok: false, code: 'INSTALLER_INVALID' };
  }
  if (typeof verifyAuthenticode !== 'function' || typeof readPeVersion !== 'function') {
    return { ok: false, code: 'SIGNATURE_VERIFIER_UNAVAILABLE' };
  }
  let signatureResult;
  try {
    signatureResult = verifyAuthenticode(filePath);
  } catch {
    signatureResult = null;
  }
  const statusLower = String((signatureResult && signatureResult.status) || '').trim().toLowerCase();
  if (statusLower === 'hashmismatch') return { ok: false, code: 'SIGNATURE_TAMPERED' };
  const sigValid = Boolean(signatureResult && signatureResult.valid === true);
  let warning = '';
  if (!sigValid) {
    if (!allowUnsigned) return { ok: false, code: 'SIGNATURE_INVALID' };
    warning = 'WINDOWS_SIGNATURE_UNVERIFIED';
  } else if (expectedPublisher) {
    if (typeof signatureResult.publisher !== 'string' || signatureResult.publisher !== expectedPublisher) {
      return { ok: false, code: 'PUBLISHER_MISMATCH' };
    }
  } else if (!allowUnsigned) {
    return { ok: false, code: 'PUBLISHER_MISMATCH' };
  }
  let peVersion = '';
  try {
    peVersion = String(readPeVersion(filePath) || '').trim();
  } catch {
    return { ok: false, code: 'PE_VERSION_UNREADABLE' };
  }
  if (!peVersion || peVersion !== expectedNativeVersion) return { ok: false, code: 'NATIVE_VERSION_MISMATCH' };
  return {
    ok: true,
    code: '',
    warning,
    signed: sigValid,
    publisher: sigValid && typeof signatureResult.publisher === 'string' ? signatureResult.publisher : '',
    nativeVersion: peVersion,
  };
}

function assessManualInstall({ currentIdentity, candidateIdentity, activeTaskCount, userSavedWork, dataCompatible }) {
  const blockers = [];
  if (!currentIdentity || currentIdentity.status !== 'verified') blockers.push('CURRENT_IDENTITY_UNVERIFIED');
  if (!candidateIdentity || candidateIdentity.status !== 'verified') blockers.push('CANDIDATE_IDENTITY_UNVERIFIED');
  if (currentIdentity && candidateIdentity && currentIdentity.status === 'verified' && candidateIdentity.status === 'verified') {
    if (candidateIdentity.target_key !== currentIdentity.target_key) blockers.push('TARGET_CHANGED');
    if (candidateIdentity.edition !== currentIdentity.edition) blockers.push('EDITION_CHANGED');
    if (candidateIdentity.app_id !== currentIdentity.app_id) blockers.push('APP_ID_CHANGED');
    if (candidateIdentity.package_type !== currentIdentity.package_type || candidateIdentity.package_arch !== currentIdentity.package_arch) {
      blockers.push('PACKAGE_CHANGED');
    }
    if (!Number.isInteger(candidateIdentity.build_no) || candidateIdentity.build_no <= currentIdentity.build_no) {
      blockers.push('DOWNGRADE_NOT_ALLOWED');
    }
    if (candidateIdentity.native_version === currentIdentity.native_version) blockers.push('NATIVE_VERSION_UNCHANGED');
  }
  if (!Number.isInteger(activeTaskCount) || activeTaskCount > 0) blockers.push('TASKS_ACTIVE');
  if (userSavedWork !== true) blockers.push('USER_CONFIRM_REQUIRED');
  if (dataCompatible === false) blockers.push('DATA_INCOMPATIBLE');
  return { ok: blockers.length === 0, blockers };
}

module.exports = {
  MANIFEST_FILENAME,
  MANIFEST_SIGNATURE_FILENAME,
  assessManualInstall,
  readDebControl,
  verifyLoongsonDeb,
  verifyReleaseManifest,
  verifyWindowsInstaller,
};
