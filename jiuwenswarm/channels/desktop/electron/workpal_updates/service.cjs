'use strict';

const path = require('node:path');
const fsSync = require('node:fs');
const crypto = require('node:crypto');

const { loadInstallIdentity } = require('./identity.cjs');
const { detectPlatform } = require('./platform.cjs');

const LOCAL_STATE_DIRNAME = 'workpal-updates';
const LOCAL_STATE_FILENAME = 'state.json';
const RECOVERY_GUIDE_REF = 'workpal-update-recovery';
const CHECK_PATH = '/api/v1/client-updates/check';
const ALLOWED_ACTIONS = new Set(['none', 'open_portal', 'show_recovery']);
const ALLOWED_DIRECT_ACTIONS = new Set([
  'none', 'open_portal', 'show_recovery', 'download', 'use_package_manager', 'wait_window', 'contact_it',
]);
const ALLOWED_DECISIONS = new Set(['current', 'optional', 'required', 'recovery', 'restricted']);

function readLocalState(userDataDir) {
  if (!userDataDir) return null;
  const filePath = path.join(String(userDataDir), LOCAL_STATE_DIRNAME, LOCAL_STATE_FILENAME);
  try {
    const payload = JSON.parse(fsSync.readFileSync(filePath, 'utf8'));
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return null;
    return {
      last_known_build_no: Number.isInteger(payload.last_known_build_no) ? payload.last_known_build_no : 0,
      last_attempt_stage: typeof payload.last_attempt_stage === 'string' ? payload.last_attempt_stage : '',
      last_failure_category: typeof payload.last_failure_category === 'string' ? payload.last_failure_category : '',
    };
  } catch {
    return null;
  }
}

function writeLocalState(userDataDir, fs, patch) {
  if (!userDataDir) return null;
  const current = readLocalState(userDataDir) || {
    last_known_build_no: 0,
    last_attempt_stage: '',
    last_failure_category: '',
  };
  const next = {
    last_known_build_no: Number.isInteger(patch.last_known_build_no) ? patch.last_known_build_no : current.last_known_build_no,
    last_attempt_stage: typeof patch.last_attempt_stage === 'string' ? patch.last_attempt_stage : current.last_attempt_stage,
    last_failure_category: typeof patch.last_failure_category === 'string' ? patch.last_failure_category : current.last_failure_category,
  };
  try {
    const dir = path.join(String(userDataDir), LOCAL_STATE_DIRNAME);
    fs.mkdirSync(dir, { recursive: true });
    const filePath = path.join(dir, LOCAL_STATE_FILENAME);
    const tmpPath = `${filePath}.tmp`;
    fs.writeFileSync(tmpPath, JSON.stringify(next));
    fs.renameSync(tmpPath, filePath);
  } catch {
    return null;
  }
  return next;
}

function normalizeConfiguredUrl(value, { allowLocalHttp = false } = {}) {
  if (typeof value !== 'string' || !value.trim()) return '';
  let parsed;
  try {
    parsed = new URL(value.trim());
  } catch {
    return '';
  }
  const host = parsed.hostname.toLowerCase();
  const local = host === 'localhost' || host === '127.0.0.1' || host === '::1';
  if (parsed.protocol !== 'https:' && !(allowLocalHttp && parsed.protocol === 'http:' && local)) return '';
  if (parsed.username || parsed.password || parsed.search || parsed.hash) return '';
  return parsed.toString().replace(/\/+$/, '');
}

function sanitizeTarget(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const buildNo = raw.build_no;
  if (!Number.isInteger(buildNo) || buildNo <= 0) return null;
  const targetKey = typeof raw.target_key === 'string' ? raw.target_key : '';
  const displayVersion = typeof raw.display_version === 'string' ? raw.display_version : '';
  const nativeVersion = typeof raw.native_version === 'string' ? raw.native_version : '';
  if (!targetKey || !displayVersion || !nativeVersion) return null;
  return {
    target_key: targetKey,
    artifact_id: typeof raw.artifact_id === 'string' ? raw.artifact_id : '',
    build_no: buildNo,
    display_version: displayVersion,
    native_version: nativeVersion,
    destination_ref: typeof raw.destination_ref === 'string' ? raw.destination_ref : '',
    release_notes: typeof raw.release_notes === 'string' ? raw.release_notes.slice(0, 2000) : '',
    required_free_bytes: Number.isInteger(raw.required_free_bytes) && raw.required_free_bytes > 0
      ? raw.required_free_bytes
      : null,
    metadata_ref: typeof raw.metadata_ref === 'string' ? raw.metadata_ref : '',
    publisher_ref: typeof raw.publisher_ref === 'string' ? raw.publisher_ref : '',
  };
}

function createWorkpalUpdates(options = {}) {
  const installDir = options.installDir || path.join(__dirname, '..', 'workpal-update');
  const userDataDir = options.userDataDir || '';
  const fs = options.fs || fsSync;
  const nodeCrypto = options.crypto || crypto;
  const isOnline = typeof options.isOnline === 'function' ? options.isOnline : () => null;
  const platformDetector = typeof options.platformDetector === 'function' ? options.platformDetector : detectPlatform;
  const fetchImpl = options.fetchImpl || (typeof globalThis.fetch === 'function' ? globalThis.fetch.bind(globalThis) : null);
  const openExternal = typeof options.openExternal === 'function' ? options.openExternal : null;
  const nowFn = typeof options.now === 'function' ? options.now : () => new Date();
  const timeoutMs = Number.isInteger(options.timeoutMs) && options.timeoutMs > 0 ? options.timeoutMs : 10000;
  // 安全关闭自动更新的默认开关：未显式启用时服务端即使返回 download 也不执行，仅保留手工门户。
  const autoUpdateEnabled = options.autoUpdateEnabled === true;
  const apiBaseUrl = normalizeConfiguredUrl(options.apiBaseUrl);
  const portalUrl = normalizeConfiguredUrl(options.portalUrl);

  let lastCheck = null;
  let checking = false;
  let deferred = false;
  let accountSubject = '';
  let lastAttempt = null;
  const directBridge = options.directBridge && typeof options.directBridge === 'object' ? options.directBridge : null;
  const verificationConfig = options.verificationConfig && typeof options.verificationConfig === 'object'
    ? options.verificationConfig
    : {};
  const packageManagerVerifier = typeof options.packageManagerVerifier === 'function'
    ? options.packageManagerVerifier
    : null;

  function directStateDir() {
    if (!userDataDir) return '';
    return path.join(String(userDataDir), LOCAL_STATE_DIRNAME, 'direct');
  }

  function attemptFilePath(attemptId) {
    return path.join(directStateDir(), 'attempts', `${attemptId}.json`);
  }

  function readAttempt(attemptId) {
    if (!userDataDir) return null;
    try {
      const payload = JSON.parse(fs.readFileSync(attemptFilePath(attemptId), 'utf8'));
      return payload && typeof payload === 'object' ? payload : null;
    } catch {
      return null;
    }
  }

  function writeAttempt(payload) {
    if (!userDataDir) return false;
    try {
      const dir = path.join(directStateDir(), 'attempts');
      fs.mkdirSync(dir, { recursive: true });
      const filePath = path.join(dir, `${payload.attempt_id}.json`);
      fs.writeFileSync(`${filePath}.tmp`, JSON.stringify(payload));
      fs.renameSync(`${filePath}.tmp`, filePath);
      return true;
    } catch {
      return false;
    }
  }

  function signingPolicy() {
    const win = verificationConfig.windows && typeof verificationConfig.windows === 'object'
      ? verificationConfig.windows
      : {};
    const expectedPublisher = typeof win.publisher === 'string' ? win.publisher.trim() : '';
    const requireSignature = typeof win.require_signature === 'boolean'
      ? win.require_signature
      : Boolean(expectedPublisher);
    return {
      mode: requireSignature ? 'strict' : 'advisory',
      require_signature: requireSignature,
      expected_publisher: expectedPublisher,
    };
  }

  function attemptView() {
    if (!lastAttempt) return null;
    const persisted = readAttempt(lastAttempt.attempt_id);
    const persistedWarnings = persisted && Array.isArray(persisted.warnings)
      ? persisted.warnings.filter(item => typeof item === 'string' && item)
      : [];
    return {
      attempt_id: lastAttempt.attempt_id,
      stage: persisted && typeof persisted.stage === 'string' ? persisted.stage : lastAttempt.stage || 'failed',
      failure_category: persisted && typeof persisted.failure_category === 'string'
        ? persisted.failure_category
        : lastAttempt.failure_category || '',
      signature_status: persisted && typeof persisted.signature_status === 'string' ? persisted.signature_status : '',
      warnings: persistedWarnings,
    };
  }

  function onlineStatus() {
    try {
      const value = isOnline();
      return value === true || value === false ? value : null;
    } catch {
      return null;
    }
  }

  function recoveryCheck(reason) {
    return {
      decision: 'recovery',
      action: 'show_recovery',
      reason,
      guide_ref: RECOVERY_GUIDE_REF,
      checked_at: nowFn().toISOString(),
      target: null,
    };
  }

  function publicUpdate(identityReady, online) {
    const offline = online === false;
    if (!identityReady) {
      return {
        status: 'unavailable',
        decision: 'recovery',
        action: 'show_recovery',
        reason: lastCheck ? lastCheck.reason : 'IDENTITY_UNKNOWN',
        current: false,
        checked_at: null,
        deferred: false,
        target: null,
        manual_portal_available: false,
        recovery_guide_ref: RECOVERY_GUIDE_REF,
      };
    }
    if (offline) {
      return {
        status: 'offline',
        decision: 'recovery',
        action: 'show_recovery',
        reason: 'OFFLINE',
        current: false,
        checked_at: lastCheck ? lastCheck.checked_at : null,
        deferred: false,
        target: null,
        manual_portal_available: false,
        recovery_guide_ref: RECOVERY_GUIDE_REF,
      };
    }
    if (!apiBaseUrl) {
      return {
        status: 'not_configured',
        decision: 'recovery',
        action: 'show_recovery',
        reason: 'UPDATE_SERVICE_NOT_CONFIGURED',
        current: false,
        checked_at: null,
        deferred: false,
        target: null,
        manual_portal_available: false,
        recovery_guide_ref: RECOVERY_GUIDE_REF,
      };
    }
    if (checking) {
      return {
        status: 'checking',
        decision: lastCheck ? lastCheck.decision : '',
        action: '',
        reason: '',
        current: false,
        checked_at: lastCheck ? lastCheck.checked_at : null,
        deferred: false,
        target: lastCheck ? lastCheck.target : null,
        manual_portal_available: false,
        recovery_guide_ref: RECOVERY_GUIDE_REF,
      };
    }
    if (!lastCheck) {
      return {
        status: 'not_checked',
        decision: '',
        action: '',
        reason: '',
        current: false,
        checked_at: null,
        deferred: false,
        target: null,
        manual_portal_available: false,
        recovery_guide_ref: RECOVERY_GUIDE_REF,
      };
    }
    const isPortal = lastCheck.action === 'open_portal';
    const isDirect = lastCheck.action === 'download';
    const isPackageManager = lastCheck.action === 'use_package_manager';
    const isWaitWindow = lastCheck.action === 'wait_window';
    const isContactIt = lastCheck.action === 'contact_it';
    const isRecovery = lastCheck.action === 'show_recovery' || lastCheck.decision === 'recovery';
    const isCurrent = lastCheck.decision === 'current' && lastCheck.action === 'none';
    let status = 'recovery';
    if (isRecovery) status = 'recovery';
    else if (isCurrent) status = 'current';
    else if (isWaitWindow) status = 'wait_window';
    else if (isContactIt) status = 'contact_it';
    else if (isPortal && deferred) status = 'deferred';
    else if (isPortal) status = (lastCheck.decision === 'required' || lastCheck.decision === 'restricted') ? 'required' : 'available';
    else if (isDirect) status = (lastCheck.decision === 'required' || lastCheck.decision === 'restricted') ? 'required' : 'available';
    else if (isPackageManager) status = (lastCheck.decision === 'required' || lastCheck.decision === 'restricted') ? 'required' : 'available';
    return {
      status,
      decision: lastCheck.decision,
      action: lastCheck.action,
      reason: lastCheck.reason,
      current: isCurrent,
      checked_at: lastCheck.checked_at,
      deferred: Boolean(isPortal && deferred),
      target: isRecovery || isWaitWindow || isContactIt ? null : lastCheck.target,
      next_check_seconds: Number.isInteger(lastCheck.next_check_seconds) ? lastCheck.next_check_seconds : null,
      deadline: typeof lastCheck.deadline === 'string' ? lastCheck.deadline : null,
      manual_portal_available: Boolean(isPortal && portalUrl),
      download_available: Boolean(isDirect && autoUpdateEnabled && apiBaseUrl),
      system_update_available: Boolean(isPackageManager && packageManagerVerifier),
      recovery_guide_ref: isRecovery || isContactIt ? (lastCheck.guide_ref || RECOVERY_GUIDE_REF) : RECOVERY_GUIDE_REF,
    };
  }

  function getState() {
    const { identity, isWorkpal } = loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto });
    const online = onlineStatus();
    const offline = online === false;
    const identityReady = identity.status === 'verified';
    let state = 'identity_ready';
    let recoveryCode = 'UPDATE_SERVICE_NOT_CONFIGURED';
    if (!identityReady) {
      state = 'recovery';
      recoveryCode = identity.reason || 'IDENTITY_UNKNOWN';
    } else if (offline) {
      state = 'offline';
      recoveryCode = 'OFFLINE';
    } else if (lastCheck && (lastCheck.decision === 'recovery' || lastCheck.action === 'show_recovery')) {
      state = 'recovery';
      recoveryCode = lastCheck.reason || RECOVERY_GUIDE_REF;
    }
    const update = publicUpdate(identityReady, online);
    if (identityReady && !offline && lastCheck && lastCheck.decision === 'recovery') {
      recoveryCode = lastCheck.reason || recoveryCode;
    }
    const recoveryRecommended = !identityReady || offline || update.status === 'recovery';
    return {
      schemaVersion: 1,
      product: 'workpal',
      surface: 'workpal-desktop',
      isWorkpal,
      state,
      identity,
      network: { online },
      updateService: {
        available: Boolean(apiBaseUrl),
        reason: apiBaseUrl ? '' : 'UPDATE_SERVICE_NOT_CONFIGURED',
        portal_available: Boolean(portalUrl),
      },
      update,
      recovery: {
        recommended: recoveryRecommended,
        code: recoveryCode,
        guideRef: RECOVERY_GUIDE_REF,
      },
      localState: readLocalState(userDataDir),
      signing: signingPolicy(),
      attempt: attemptView(),
      capabilities: {
        check: Boolean(apiBaseUrl),
        download: Boolean(apiBaseUrl && autoUpdateEnabled && directBridge && typeof directBridge.download === 'function'),
        install: Boolean(apiBaseUrl && autoUpdateEnabled && directBridge && typeof directBridge.install === 'function'),
      },
    };
  }

  function applyCheck(check) {
    lastCheck = check;
    deferred = false;
  }

  function finishWith(check) {
    checking = false;
    applyCheck(check);
    return getState();
  }

  async function check() {
    if (checking) return getState();
    const { identity } = loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto });
    if (identity.status !== 'verified') {
      return finishWith(recoveryCheck(identity.reason || 'IDENTITY_UNKNOWN'));
    }
    const online = onlineStatus();
    if (online === false) {
      lastCheck = null;
      deferred = false;
      return getState();
    }
    if (!apiBaseUrl || !fetchImpl) {
      return finishWith(recoveryCheck('UPDATE_SERVICE_NOT_CONFIGURED'));
    }
    let platform;
    try {
      platform = platformDetector();
    } catch {
      platform = null;
    }
    if (!platform || typeof platform !== 'object') {
      return finishWith(recoveryCheck('PLATFORM_UNVERIFIED'));
    }
    const payload = {
      schema_version: 1,
      product: 'workpal',
      edition: identity.edition,
      series: identity.series,
      target_key: identity.target_key,
      channel: 'stable',
      build_no: identity.build_no,
      native_version: identity.native_version,
      app_id: identity.app_id,
      package_arch: identity.package_arch,
      native_arch_tag: identity.native_arch_tag,
      package_type: identity.package_type,
      install_scope: identity.install_scope,
      update_method: identity.update_method,
      platform,
    };
    checking = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(`${apiBaseUrl}${CHECK_PATH}`, {
        method: 'POST',
        headers: { accept: 'application/json', 'content-type': 'application/json' },
        body: JSON.stringify(payload),
        signal: controller.signal,
        redirect: 'error',
      });
      if (!response || typeof response.status !== 'number') {
        return finishWith(recoveryCheck('UPDATE_SERVICE_UNREACHABLE'));
      }
      if (!response.ok) {
        const reason = response.status === 429
          ? 'RATE_LIMITED'
          : response.status === 503
            ? 'SERVICE_UNAVAILABLE'
            : 'UPDATE_REQUEST_REJECTED';
        return finishWith(recoveryCheck(reason));
      }
      let document;
      try {
        document = await response.json();
      } catch {
        return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
      }
      if (!document || typeof document !== 'object' || Array.isArray(document)) {
        return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
      }
      const decision = typeof document.decision === 'string' ? document.decision : '';
      const action = typeof document.action === 'string' ? document.action : '';
      const reason = typeof document.reason === 'string' ? document.reason : '';
      if (!ALLOWED_DECISIONS.has(decision) || !ALLOWED_DIRECT_ACTIONS.has(action) || !reason) {
        if (ALLOWED_DECISIONS.has(decision) && !ALLOWED_DIRECT_ACTIONS.has(action)) {
          return finishWith(recoveryCheck('UPDATE_PATH_UNSUPPORTED'));
        }
        return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
      }
      if (action === 'download' && !autoUpdateEnabled) {
        return finishWith(recoveryCheck('UPDATE_PATH_UNSUPPORTED'));
      }
      if (decision === 'current') {
        if (action !== 'none') {
          return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
        }
        return finishWith({
          decision: 'current',
          action: 'none',
          reason,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          target: null,
        });
      }
      if (action === 'show_recovery' || decision === 'recovery') {
        return finishWith({
          decision: decision === 'current' ? 'recovery' : decision,
          action: 'show_recovery',
          reason,
          guide_ref: typeof document.guide_ref === 'string' ? document.guide_ref : RECOVERY_GUIDE_REF,
          checked_at: nowFn().toISOString(),
          target: null,
        });
      }
      if (action === 'wait_window') {
        return finishWith({
          decision,
          action: 'wait_window',
          reason,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          next_check_seconds: Number.isInteger(document.next_check_seconds) ? document.next_check_seconds : null,
          deadline: typeof document.deadline === 'string' ? document.deadline : null,
          target: null,
        });
      }
      if (action === 'contact_it') {
        return finishWith({
          decision,
          action: 'contact_it',
          reason,
          guide_ref: typeof document.guide_ref === 'string' ? document.guide_ref : RECOVERY_GUIDE_REF,
          checked_at: nowFn().toISOString(),
          deadline: typeof document.deadline === 'string' ? document.deadline : null,
          target: null,
        });
      }
      const target = sanitizeTarget(document.target);
      if (decision === 'restricted' && !target) {
        return finishWith({
          decision: 'restricted',
          action: 'show_recovery',
          reason,
          guide_ref: typeof document.guide_ref === 'string' ? document.guide_ref : RECOVERY_GUIDE_REF,
          checked_at: nowFn().toISOString(),
          target: null,
        });
      }
      if (action === 'use_package_manager') {
        if (!packageManagerVerifier) {
          return finishWith(recoveryCheck('PACKAGE_MANAGER_UNAVAILABLE'));
        }
        const pmTarget = sanitizeTarget(document.target);
        if (!pmTarget || !pmTarget.destination_ref) {
          return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
        }
        let verdict;
        try {
          verdict = await packageManagerVerifier({
            destinationRef: pmTarget.destination_ref,
            identity: loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto }).identity,
            target: pmTarget,
          });
        } catch {
          return finishWith(recoveryCheck('PACKAGE_MANAGER_VERIFY_FAILED'));
        }
        if (!verdict || verdict.ok !== true) {
          return finishWith(recoveryCheck((verdict && verdict.reason) || 'PACKAGE_MANAGER_UNAVAILABLE'));
        }
        if (verdict.action === 'none' || verdict.reason === 'UP_TO_DATE') {
          return finishWith({
            decision: 'current', action: 'none', reason: 'UP_TO_DATE',
            guide_ref: '', checked_at: nowFn().toISOString(), target: null,
          });
        }
        if (verdict.action !== 'use_package_manager') {
          return finishWith(recoveryCheck('PACKAGE_MANAGER_VERIFY_FAILED'));
        }
        return finishWith({
          decision,
          action: 'use_package_manager',
          reason,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          target: pmTarget,
        });
      }
      if (action === 'download') {
        const decisionRef = typeof document.decision_ref === 'string' ? document.decision_ref : '';
        if (!target || !target.metadata_ref || !decisionRef) {
          return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
        }
        return finishWith({
          decision,
          action: 'download',
          reason,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          target,
          decision_ref: decisionRef,
          expires_at: typeof document.expires_at === 'string' ? document.expires_at : '',
        });
      }
      if (action !== 'open_portal' || !target) {
        return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
      }
      // handoff_ref 只保存在主进程内部，不暴露给渲染层或 URL。
      return finishWith({
        decision,
        action: 'open_portal',
        reason,
        guide_ref: '',
        checked_at: nowFn().toISOString(),
        target,
        handoff_ref: typeof document.handoff_ref === 'string' ? document.handoff_ref : '',
      });
    } catch {
      return finishWith(recoveryCheck(online === false ? 'OFFLINE' : 'UPDATE_SERVICE_UNREACHABLE'));
    } finally {
      clearTimeout(timer);
      checking = false;
    }
  }

  async function openPortal() {
    if (!openExternal || !portalUrl) return { ok: false, reason: 'PORTAL_NOT_CONFIGURED' };
    if (!lastCheck || lastCheck.action !== 'open_portal' || !lastCheck.target) {
      return { ok: false, reason: 'NO_MANUAL_UPGRADE' };
    }
    try {
      await openExternal(portalUrl);
      return { ok: true, reason: '' };
    } catch {
      return { ok: false, reason: 'OPEN_PORTAL_FAILED' };
    }
  }

  async function openRecovery() {
    if (!openExternal || !portalUrl) return { ok: false, reason: 'PORTAL_NOT_CONFIGURED' };
    try {
      await openExternal(portalUrl);
      return { ok: true, reason: '' };
    } catch {
      return { ok: false, reason: 'OPEN_PORTAL_FAILED' };
    }
  }

  async function defer() {
    if (lastCheck && lastCheck.action === 'open_portal') {
      deferred = true;
      writeLocalState(userDataDir, fs, { last_attempt_stage: 'deferred', last_failure_category: '' });
    }
    return getState();
  }

  async function download() {
    if (!directBridge || typeof directBridge.download !== 'function' || !autoUpdateEnabled) {
      return { ok: false, reason: 'UPDATE_PATH_UNSUPPORTED', state: getState() };
    }
    if (!lastCheck || lastCheck.action !== 'download' || !lastCheck.decision_ref || !lastCheck.target) {
      return { ok: false, reason: 'NO_DIRECT_UPDATE', state: getState() };
    }
    if (!userDataDir) return { ok: false, reason: 'ATTEMPT_LOG_UNAVAILABLE', state: getState() };
    const attemptId = crypto.randomUUID();
    const stateDir = directStateDir();
    const identity = loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto }).identity;
    const tufOptions = verificationConfig.tuf && typeof verificationConfig.tuf === 'object' ? verificationConfig.tuf : {};
    const windowsOptions = verificationConfig.windows && typeof verificationConfig.windows === 'object'
      ? verificationConfig.windows
      : {};
    const expected = {
      installed_build_no: identity.build_no,
      target_key: lastCheck.target.target_key,
      app_id: identity.app_id,
      edition: identity.edition,
      series: identity.series,
      package_type: identity.package_type,
      package_arch: identity.package_arch,
      native_arch_tag: identity.native_arch_tag,
      install_scope: identity.install_scope,
      update_method: identity.update_method,
      trust_domain: identity.trust_domain,
      publisher_ref: lastCheck.target.publisher_ref || '',
      metadata_ref: lastCheck.target.metadata_ref || '',
      build_no: lastCheck.target.build_no,
      display_version: lastCheck.target.display_version,
      native_version: lastCheck.target.native_version,
    };
    const windowsPolicy = signingPolicy();
    const attempt = {
      schema_version: 1,
      attempt_id: attemptId,
      stage: 'downloading',
      target_key: lastCheck.target.target_key,
      package_type: identity.package_type,
      build_no: lastCheck.target.build_no,
      native_version: lastCheck.target.native_version,
      from_build_no: identity.build_no,
      artifact_id: lastCheck.target.artifact_id,
      decision_ref: lastCheck.decision_ref,
      verification: {
        tuf: {
          metadata_dir: tufOptions.metadata_dir || path.join(directStateDir(), 'tuf-metadata'),
          metadata_base_url: tufOptions.metadata_base_url || '',
          bootstrap_root_path: tufOptions.bootstrap_root_path || '',
          target_path: tufOptions.target_path || '',
          expected,
        },
        windows: {
          publisher: windowsPolicy.expected_publisher,
          require_signature: windowsPolicy.require_signature,
        },
      },
      signature_status: '',
      warnings: [],
      failure_category: '',
      created_at: nowFn().toISOString(),
      updated_at: nowFn().toISOString(),
    };
    if (!writeAttempt(attempt)) return { ok: false, reason: 'ATTEMPT_LOG_UNAVAILABLE', state: getState() };
    lastAttempt = { attempt_id: attemptId, stage: 'downloading', failure_category: '' };
    try {
      const result = await directBridge.download({ stateDir, attemptId, apiBaseUrl });
      const persisted = readAttempt(attemptId);
      lastAttempt = {
        attempt_id: attemptId,
        stage: persisted && typeof persisted.stage === 'string' ? persisted.stage : 'failed',
        failure_category: persisted && typeof persisted.failure_category === 'string'
          ? persisted.failure_category
          : (result && result.code) || '',
      };
      return { ok: Boolean(result && result.ok !== false && lastAttempt.stage === 'verified'), reason: lastAttempt.failure_category || '', state: getState() };
    } catch {
      lastAttempt = { attempt_id: attemptId, stage: 'failed', failure_category: 'UPDATE_HELPER_FAILED' };
      return { ok: false, reason: 'UPDATE_HELPER_FAILED', state: getState() };
    }
  }

  async function install(attemptId) {
    if (!directBridge || typeof directBridge.install !== 'function' || !autoUpdateEnabled) {
      return { ok: false, reason: 'UPDATE_PATH_UNSUPPORTED', state: getState() };
    }
    if (!lastAttempt || attemptId !== lastAttempt.attempt_id) {
      return { ok: false, reason: 'ATTEMPT_ID_INVALID', state: getState() };
    }
    const persisted = readAttempt(attemptId);
    if (!persisted || persisted.stage !== 'verified') {
      return { ok: false, reason: 'ATTEMPT_NOT_READY', state: getState() };
    }
    try {
      const result = await directBridge.install({
        stateDir: directStateDir(), attemptId, apiBaseUrl,
        installedBuildNo: Number(persisted.from_build_no),
      });
      const updated = readAttempt(attemptId);
      lastAttempt = {
        attempt_id: attemptId,
        stage: updated && typeof updated.stage === 'string' ? updated.stage : 'failed',
        failure_category: updated && typeof updated.failure_category === 'string'
          ? updated.failure_category
          : (result && result.code) || '',
      };
      return { ok: Boolean(result && result.ok !== false), reason: lastAttempt.failure_category || '', state: getState() };
    } catch {
      lastAttempt = { attempt_id: attemptId, stage: 'failed', failure_category: 'UPDATE_HELPER_FAILED' };
      return { ok: false, reason: 'UPDATE_HELPER_FAILED', state: getState() };
    }
  }

  async function cancel(attemptId) {
    if (!lastAttempt || attemptId !== lastAttempt.attempt_id) {
      return { ok: false, reason: 'ATTEMPT_ID_INVALID', state: getState() };
    }
    const persisted = readAttempt(attemptId);
    if (!persisted) return { ok: false, reason: 'ATTEMPT_NOT_FOUND', state: getState() };
    if (persisted.stage === 'handed_off' || persisted.stage === 'checking_health' || persisted.stage === 'healthy' || persisted.stage === 'uncertain') {
      return { ok: false, reason: 'ATTEMPT_HANDED_OFF', state: getState() };
    }
    writeAttempt({ ...persisted, stage: 'cancelled', failure_category: 'USER_CANCELLED', updated_at: nowFn().toISOString() });
    lastAttempt = { attempt_id: attemptId, stage: 'cancelled', failure_category: 'USER_CANCELLED' };
    return { ok: true, reason: '', state: getState() };
  }

  function setAccountContext(subject) {
    const next = typeof subject === 'string' ? subject.trim().slice(0, 128) : '';
    if (!next) return getState();
    if (accountSubject && accountSubject !== next) {
      lastCheck = null;
      deferred = false;
      writeLocalState(userDataDir, fs, { last_attempt_stage: '', last_failure_category: '' });
    }
    accountSubject = next;
    return getState();
  }

  return Object.freeze({ getState, check, openPortal, openRecovery, defer, download, install, cancel, setAccountContext });
}

module.exports = {
  LOCAL_STATE_DIRNAME,
  LOCAL_STATE_FILENAME,
  RECOVERY_GUIDE_REF,
  ALLOWED_ACTIONS,
  ALLOWED_DIRECT_ACTIONS,
  createWorkpalUpdates,
  readLocalState,
  writeLocalState,
  normalizeConfiguredUrl,
};
