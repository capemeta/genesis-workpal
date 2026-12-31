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
const DEFAULT_NEXT_CHECK_SECONDS = 21600;
const MIN_NEXT_CHECK_SECONDS = 300;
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
      skipped_build_no: Number.isInteger(payload.skipped_build_no) && payload.skipped_build_no > 0 ? payload.skipped_build_no : 0,
      snooze_until: typeof payload.snooze_until === 'string' ? payload.snooze_until : '',
      auto_download_enabled: payload.auto_download_enabled === true,
      install_on_quit_attempt_id: typeof payload.install_on_quit_attempt_id === 'string' ? payload.install_on_quit_attempt_id : '',
      last_seen_changelog_build_no: Number.isInteger(payload.last_seen_changelog_build_no) && payload.last_seen_changelog_build_no > 0
        ? payload.last_seen_changelog_build_no
        : 0,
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
    skipped_build_no: 0,
    snooze_until: '',
    auto_download_enabled: false,
    install_on_quit_attempt_id: '',
    last_seen_changelog_build_no: 0,
  };
  const next = {
    last_known_build_no: Number.isInteger(patch.last_known_build_no) ? patch.last_known_build_no : current.last_known_build_no,
    last_attempt_stage: typeof patch.last_attempt_stage === 'string' ? patch.last_attempt_stage : current.last_attempt_stage,
    last_failure_category: typeof patch.last_failure_category === 'string' ? patch.last_failure_category : current.last_failure_category,
    skipped_build_no: Number.isInteger(patch.skipped_build_no) && patch.skipped_build_no >= 0 ? patch.skipped_build_no : current.skipped_build_no,
    snooze_until: typeof patch.snooze_until === 'string' ? patch.snooze_until : current.snooze_until,
    auto_download_enabled: typeof patch.auto_download_enabled === 'boolean' ? patch.auto_download_enabled : current.auto_download_enabled,
    install_on_quit_attempt_id: typeof patch.install_on_quit_attempt_id === 'string' ? patch.install_on_quit_attempt_id : current.install_on_quit_attempt_id,
    last_seen_changelog_build_no: Number.isInteger(patch.last_seen_changelog_build_no) && patch.last_seen_changelog_build_no >= 0
      ? patch.last_seen_changelog_build_no
      : current.last_seen_changelog_build_no,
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

function ensureInstallInstanceId(userDataDir, fs, nodeCrypto) {
  const dir = path.join(String(userDataDir), LOCAL_STATE_DIRNAME);
  const filePath = path.join(dir, 'instance-id.txt');
  try {
    const existing = String(fs.readFileSync(filePath, 'utf8') || '').trim();
    if (existing) return existing;
  } catch {
    // 首次启动按安装实例生成稳定随机 UUID，不采集硬件序列号
  }
  const generated = typeof nodeCrypto.randomUUID === 'function' ? nodeCrypto.randomUUID() : `inst-${Date.now()}`;
  try {
    fs.mkdirSync(dir, { recursive: true });
    const tmpPath = `${filePath}.tmp`;
    fs.writeFileSync(tmpPath, generated);
    fs.renameSync(tmpPath, filePath);
  } catch {
    // ignore
  }
  return generated;
}

function normalizeConfiguredUrl(value, { allowLocalHttp = false, allowPrivateHttp = false } = {}) {
  if (typeof value !== 'string' || !value.trim()) return '';
  let parsed;
  try {
    parsed = new URL(value.trim());
  } catch {
    return '';
  }
  const host = parsed.hostname.toLowerCase();
  const local = host === 'localhost' || host === '127.0.0.1' || host === '::1';
  const httpAllowed = parsed.protocol === 'http:' && (allowPrivateHttp || (allowLocalHttp && local));
  if (parsed.protocol !== 'https:' && !httpAllowed) return '';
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
    manifest_url: typeof raw.manifest_url === 'string' ? raw.manifest_url : '',
    tuf_metadata_base_url: typeof raw.tuf_metadata_base_url === 'string' ? raw.tuf_metadata_base_url : '',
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
  const allowLocalHttp = options.allowLocalHttp === true;
  const allowPrivateHttp = options.allowPrivateHttp === true;
  // 安全关闭自动更新的默认开关：未显式启用时服务端即使返回 download 也不执行，仅保留手工门户。
  const autoUpdateEnabled = options.autoUpdateEnabled === true;
  const apiBaseUrl = normalizeConfiguredUrl(options.apiBaseUrl, { allowLocalHttp, allowPrivateHttp });
  const portalUrl = normalizeConfiguredUrl(options.portalUrl, { allowLocalHttp, allowPrivateHttp });
  const getAuthToken = typeof options.getAuthToken === 'function' ? options.getAuthToken : null;
  const hasActiveTasks = typeof options.hasActiveTasks === 'function' ? options.hasActiveTasks : null;

  let lastCheck = null;
  let checking = false;
  let deferred = false;
  let accountSubject = '';
  let lastAttempt = null;
  let downloadProgress = null;
  let startupHealth = null;
  let pollTimer = null;
  let backoffMultiplier = 1;
  const listeners = new Set();

  const directBridge = options.directBridge && typeof options.directBridge === 'object' ? options.directBridge : null;
  const verificationConfig = options.verificationConfig && typeof options.verificationConfig === 'object'
    ? options.verificationConfig
    : {};
  const packageManagerVerifier = typeof options.packageManagerVerifier === 'function'
    ? options.packageManagerVerifier
    : null;

  function notify() {
    if (listeners.size === 0) return;
    const snapshot = getState();
    for (const listener of listeners) {
      try {
        listener(snapshot);
      } catch {
        // 单个订阅方异常不影响其他监听者
      }
    }
  }

  function subscribe(listener) {
    if (typeof listener !== 'function') return () => {};
    listeners.add(listener);
    return () => listeners.delete(listener);
  }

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
    const stage = persisted && typeof persisted.stage === 'string' ? persisted.stage : lastAttempt.stage || 'failed';
    return {
      attempt_id: lastAttempt.attempt_id,
      stage,
      failure_category: persisted && typeof persisted.failure_category === 'string'
        ? persisted.failure_category
        : lastAttempt.failure_category || '',
      signature_status: persisted && typeof persisted.signature_status === 'string' ? persisted.signature_status : '',
      warnings: persistedWarnings,
      progress: stage === 'downloading' && downloadProgress && downloadProgress.attempt_id === lastAttempt.attempt_id
        ? {
            downloaded: downloadProgress.downloaded,
            total: downloadProgress.total,
            percent: downloadProgress.percent,
            speed_bps: downloadProgress.speed_bps,
          }
        : null,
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
    const allowSkip = (lastCheck.decision === 'optional') && (lastCheck.allow_skip !== false);
    const serverAutoDownload = lastCheck.auto_download === true;
    return {
      status,
      decision: lastCheck.decision,
      action: lastCheck.action,
      reason: lastCheck.reason,
      current: isCurrent,
      checked_at: lastCheck.checked_at,
      deferred: Boolean((isPortal || isDirect) && deferred),
      allow_skip: allowSkip,
      auto_download: serverAutoDownload,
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
      startupHealth,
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
    const snapshot = getState();
    notify();
    return snapshot;
  }

  async function resolveBearerToken(minTtlSeconds = 60) {
    if (!getAuthToken) return { ok: false, token: '', reason: 'AUTH_UNAVAILABLE' };
    try {
      const result = await getAuthToken({ minTtlSeconds });
      if (result && result.ok === true && typeof result.access_token === 'string' && result.access_token.trim()) {
        return { ok: true, token: result.access_token.trim(), reason: '' };
      }
      return { ok: false, token: '', reason: (result && result.reason) || 'ENTERPRISE_AUTH_REQUIRED' };
    } catch {
      return { ok: false, token: '', reason: 'AUTH_UNAVAILABLE' };
    }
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
      const snap = getState();
      notify();
      return snap;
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
    const instanceId = userDataDir ? ensureInstallInstanceId(userDataDir, fs, nodeCrypto) : '';
    const headers = { accept: 'application/json', 'content-type': 'application/json' };
    if (identity.edition === 'enterprise') {
      const auth = await resolveBearerToken(60);
      if (auth.ok && auth.token) {
        headers.authorization = `Bearer ${auth.token}`;
      }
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
      ...(instanceId ? { device_key: instanceId, install_instance_id: instanceId } : {}),
    };
    checking = true;
    notify();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(`${apiBaseUrl}${CHECK_PATH}`, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload),
        signal: controller.signal,
        redirect: 'error',
      });
      if (!response || typeof response.status !== 'number') {
        backoffMultiplier = Math.min(backoffMultiplier * 2, 8);
        return finishWith(recoveryCheck('UPDATE_SERVICE_UNREACHABLE'));
      }
      if (!response.ok) {
        if (response.status === 429 || response.status === 503) {
          backoffMultiplier = Math.min(backoffMultiplier * 2, 8);
        }
        const reason = response.status === 401
          ? 'ENTERPRISE_AUTH_REQUIRED'
          : response.status === 429
            ? 'RATE_LIMITED'
            : response.status === 503
              ? 'SERVICE_UNAVAILABLE'
              : 'UPDATE_REQUEST_REJECTED';
        return finishWith(recoveryCheck(reason));
      }
      backoffMultiplier = 1;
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
      const nextCheckSeconds = Number.isInteger(document.next_check_seconds) && document.next_check_seconds > 0
        ? document.next_check_seconds
        : null;
      const allowSkipFlag = decision === 'optional' ? document.allow_skip !== false : false;
      const autoDownloadFlag = document.auto_download === true;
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
          next_check_seconds: nextCheckSeconds,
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
          next_check_seconds: nextCheckSeconds,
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
          next_check_seconds: nextCheckSeconds,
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
          next_check_seconds: nextCheckSeconds,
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
          next_check_seconds: nextCheckSeconds,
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
          allow_skip: allowSkipFlag,
          auto_download: false,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          next_check_seconds: nextCheckSeconds,
          deadline: typeof document.deadline === 'string' ? document.deadline : null,
          target: pmTarget,
        });
      }
      if (action === 'download') {
        const decisionRef = typeof document.decision_ref === 'string' ? document.decision_ref : '';
        if (!target || !target.metadata_ref || !decisionRef) {
          return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
        }
        const snap = finishWith({
          decision,
          action: 'download',
          reason,
          allow_skip: allowSkipFlag,
          auto_download: autoDownloadFlag,
          guide_ref: '',
          checked_at: nowFn().toISOString(),
          next_check_seconds: nextCheckSeconds,
          deadline: typeof document.deadline === 'string' ? document.deadline : null,
          target,
          decision_ref: decisionRef,
          expires_at: typeof document.expires_at === 'string' ? document.expires_at : '',
        });
        // 仅当用户显式开启空闲自动下载或服务端下发 auto_download=true 且未跳过该构建时，静默后台预下载
        const local = readLocalState(userDataDir);
        const skippedSame = local && allowSkipFlag && local.skipped_build_no === target.build_no;
        const alreadyActive = lastAttempt && ['downloading', 'verified'].includes(lastAttempt.stage);
        const wantBackgroundDownload = Boolean(
          autoUpdateEnabled
          && directBridge && typeof directBridge.download === 'function'
          && !skippedSame
          && !alreadyActive
          && ((local && local.auto_download_enabled) || autoDownloadFlag)
        );
        if (wantBackgroundDownload) {
          setTimeout(() => { void download(); }, 0);
        }
        return snap;
      }
      if (action !== 'open_portal' || !target) {
        return finishWith(recoveryCheck('UPDATE_RESPONSE_INVALID'));
      }
      return finishWith({
        decision,
        action: 'open_portal',
        reason,
        allow_skip: allowSkipFlag,
        auto_download: false,
        guide_ref: '',
        checked_at: nowFn().toISOString(),
        next_check_seconds: nextCheckSeconds,
        deadline: typeof document.deadline === 'string' ? document.deadline : null,
        target,
        handoff_ref: typeof document.handoff_ref === 'string' ? document.handoff_ref : '',
      });
    } catch {
      backoffMultiplier = Math.min(backoffMultiplier * 2, 8);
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
      // 不将本机版本或引用拼接到 URL/浏览器历史，只打开受审门户原始地址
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
    if (lastCheck && (lastCheck.action === 'open_portal' || lastCheck.action === 'download' || lastCheck.action === 'use_package_manager')) {
      deferred = true;
      const isRequired = lastCheck.decision === 'required' || lastCheck.decision === 'restricted';
      const snoozeMs = isRequired ? 4 * 3600 * 1000 : 24 * 3600 * 1000;
      const until = new Date(nowFn().getTime() + snoozeMs).toISOString();
      writeLocalState(userDataDir, fs, {
        last_attempt_stage: 'deferred',
        last_failure_category: '',
        snooze_until: until,
      });
    }
    const snap = getState();
    notify();
    return snap;
  }

  async function skipVersion(buildNo) {
    const parsedBuild = Number(buildNo);
    if (!Number.isInteger(parsedBuild) || parsedBuild <= 0) {
      return { ok: false, reason: 'INVALID_BUILD_NO', state: getState() };
    }
    if (!lastCheck || lastCheck.decision !== 'optional' || lastCheck.allow_skip === false) {
      return { ok: false, reason: 'SKIP_NOT_ALLOWED', state: getState() };
    }
    writeLocalState(userDataDir, fs, { skipped_build_no: parsedBuild, snooze_until: '' });
    const snap = getState();
    notify();
    return { ok: true, reason: '', state: snap };
  }

  async function snooze(durationMs) {
    if (!lastCheck || !lastCheck.target) {
      return { ok: false, reason: 'NO_ACTIVE_UPDATE', state: getState() };
    }
    const isRequired = lastCheck.decision === 'required' || lastCheck.decision === 'restricted';
    const maxMs = isRequired ? 4 * 3600 * 1000 : 7 * 24 * 3600 * 1000;
    const defaultMs = isRequired ? 4 * 3600 * 1000 : 24 * 3600 * 1000;
    const clamped = Number.isFinite(durationMs) && durationMs > 0
      ? Math.min(Math.max(60 * 1000, Math.floor(durationMs)), maxMs)
      : defaultMs;
    const until = new Date(nowFn().getTime() + clamped).toISOString();
    deferred = true;
    writeLocalState(userDataDir, fs, { snooze_until: until, last_attempt_stage: 'deferred' });
    const snap = getState();
    notify();
    return { ok: true, reason: '', state: snap };
  }

  async function setPreferences(prefs = {}) {
    if (!prefs || typeof prefs !== 'object') {
      return { ok: false, reason: 'INVALID_PREFERENCES', state: getState() };
    }
    const patch = {};
    if (typeof prefs.autoDownload === 'boolean') {
      patch.auto_download_enabled = prefs.autoDownload;
    }
    if (typeof prefs.installOnQuitAttemptId === 'string') {
      patch.install_on_quit_attempt_id = prefs.installOnQuitAttemptId.trim().slice(0, 128);
    }
    if (prefs.clearSkipped === true) {
      patch.skipped_build_no = 0;
    }
    if (Object.keys(patch).length > 0) {
      writeLocalState(userDataDir, fs, patch);
    }
    const snap = getState();
    notify();
    return { ok: true, reason: '', state: snap };
  }

  async function markChangelogSeen(buildNo) {
    const parsedBuild = Number(buildNo);
    if (!Number.isInteger(parsedBuild) || parsedBuild <= 0) {
      return { ok: false, reason: 'INVALID_BUILD_NO', state: getState() };
    }
    writeLocalState(userDataDir, fs, { last_seen_changelog_build_no: parsedBuild });
    const snap = getState();
    notify();
    return { ok: true, reason: '', state: snap };
  }

  async function tryInstallOnQuit({ timeoutMs: quitTimeoutMs = 5000 } = {}) {
    const local = readLocalState(userDataDir);
    const pendingAttemptId = local && typeof local.install_on_quit_attempt_id === 'string'
      ? local.install_on_quit_attempt_id.trim()
      : '';
    if (!pendingAttemptId || !autoUpdateEnabled || !directBridge || typeof directBridge.install !== 'function') {
      return { attempted: false, ok: false, reason: 'NO_PENDING_QUIT_INSTALL' };
    }
    const persisted = readAttempt(pendingAttemptId);
    if (!persisted || persisted.stage !== 'verified') {
      writeLocalState(userDataDir, fs, { install_on_quit_attempt_id: '' });
      return { attempted: false, ok: false, reason: 'ATTEMPT_NOT_READY' };
    }
    // 清空退出安装标记，避免反复死循环
    writeLocalState(userDataDir, fs, { install_on_quit_attempt_id: '' });
    if (!lastAttempt || lastAttempt.attempt_id !== pendingAttemptId) {
      lastAttempt = { attempt_id: pendingAttemptId, stage: 'verified', failure_category: '' };
    }
    try {
      const result = await Promise.race([
        install(pendingAttemptId, { onQuit: true }),
        new Promise(resolve => setTimeout(() => resolve({ ok: false, reason: 'QUIT_INSTALL_TIMEOUT' }), quitTimeoutMs)),
      ]);
      return { attempted: true, ok: Boolean(result && result.ok), reason: (result && result.reason) || '' };
    } catch {
      return { attempted: true, ok: false, reason: 'QUIT_INSTALL_FAILED' };
    }
  }

  async function download() {
    if (!directBridge || typeof directBridge.download !== 'function' || !autoUpdateEnabled) {
      return { ok: false, reason: 'UPDATE_PATH_UNSUPPORTED', state: getState() };
    }
    if (!lastCheck || lastCheck.action !== 'download' || !lastCheck.decision_ref || !lastCheck.target) {
      return { ok: false, reason: 'NO_DIRECT_UPDATE', state: getState() };
    }
    if (!userDataDir) return { ok: false, reason: 'ATTEMPT_LOG_UNAVAILABLE', state: getState() };
    const identity = loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto }).identity;
    let authToken = '';
    if (identity.edition === 'enterprise') {
      const auth = await resolveBearerToken(120);
      if (!auth.ok || !auth.token) {
        return { ok: false, reason: 'ENTERPRISE_AUTH_REQUIRED', state: getState() };
      }
      authToken = auth.token;
    }
    const attemptId = crypto.randomUUID();
    const stateDir = directStateDir();
    const tufOptions = verificationConfig.tuf && typeof verificationConfig.tuf === 'object' ? verificationConfig.tuf : {};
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
    const resolvedManifestUrl = lastCheck.target.manifest_url
      ? (lastCheck.target.manifest_url.startsWith('http')
          ? lastCheck.target.manifest_url
          : `${apiBaseUrl}${lastCheck.target.manifest_url}`)
      : '';
    const rawTargetTuf = typeof lastCheck.target.tuf_metadata_base_url === 'string'
      ? lastCheck.target.tuf_metadata_base_url.trim()
      : '';
    let resolvedTufBaseUrl = tufOptions.metadata_base_url || '';
    if (!resolvedTufBaseUrl && rawTargetTuf) {
      resolvedTufBaseUrl = rawTargetTuf.startsWith('http')
        ? rawTargetTuf
        : `${apiBaseUrl}${rawTargetTuf.startsWith('/') ? '' : '/'}${rawTargetTuf}`;
    }
    if (!resolvedTufBaseUrl && apiBaseUrl && lastCheck.target.metadata_ref) {
      resolvedTufBaseUrl = `${apiBaseUrl}/api/v1/client-updates/repositories/${encodeURIComponent(lastCheck.target.metadata_ref)}/metadata`;
    }
    const verificationPayload = {
      tuf: {
        metadata_dir: tufOptions.metadata_dir || path.join(directStateDir(), 'tuf-metadata'),
        metadata_base_url: resolvedTufBaseUrl,
        bootstrap_root_path: tufOptions.bootstrap_root_path || '',
        target_path: tufOptions.target_path || '',
        expected,
      },
      windows: {
        publisher: windowsPolicy.expected_publisher,
        require_signature: windowsPolicy.require_signature,
      },
    };
    if (resolvedManifestUrl) {
      verificationPayload.manifest = {
        manifest_url: resolvedManifestUrl,
        trust_path: path.join(String(installDir), 'trust.json'),
        seq_state_path: path.join(directStateDir(), 'manifest-seq.json'),
        expected,
      };
    }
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
      verification: verificationPayload,
      signature_status: '',
      warnings: [],
      failure_category: '',
      created_at: nowFn().toISOString(),
      updated_at: nowFn().toISOString(),
    };
    if (!writeAttempt(attempt)) return { ok: false, reason: 'ATTEMPT_LOG_UNAVAILABLE', state: getState() };
    lastAttempt = { attempt_id: attemptId, stage: 'downloading', failure_category: '' };
    downloadProgress = { attempt_id: attemptId, downloaded: 0, total: 0, percent: 0, speed_bps: 0 };
    notify();
    try {
      const result = await directBridge.download({
        stateDir,
        attemptId,
        apiBaseUrl,
        authToken,
        onProgress: progress => {
          if (!progress || typeof progress !== 'object') return;
          downloadProgress = {
            attempt_id: attemptId,
            downloaded: Number(progress.downloaded) || 0,
            total: Number(progress.total) || 0,
            percent: Math.max(0, Math.min(100, Number(progress.percent) || 0)),
            speed_bps: Number(progress.speed_bps) || 0,
          };
          notify();
        },
      });
      downloadProgress = null;
      const persisted = readAttempt(attemptId);
      lastAttempt = {
        attempt_id: attemptId,
        stage: persisted && typeof persisted.stage === 'string' ? persisted.stage : 'failed',
        failure_category: persisted && typeof persisted.failure_category === 'string'
          ? persisted.failure_category
          : (result && result.code) || '',
      };
      const snap = getState();
      notify();
      return { ok: Boolean(result && result.ok !== false && lastAttempt.stage === 'verified'), reason: lastAttempt.failure_category || '', state: snap };
    } catch {
      downloadProgress = null;
      lastAttempt = { attempt_id: attemptId, stage: 'failed', failure_category: 'UPDATE_HELPER_FAILED' };
      const snap = getState();
      notify();
      return { ok: false, reason: 'UPDATE_HELPER_FAILED', state: snap };
    }
  }

  async function install(attemptId, options = {}) {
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
    // 活跃任务门禁：运行中任务未安全停靠前禁止强制退出交接
    if (hasActiveTasks) {
      try {
        if (await hasActiveTasks()) {
          return { ok: false, reason: 'TASKS_ACTIVE', state: getState() };
        }
      } catch {
        return { ok: false, reason: 'TASKS_ACTIVE', state: getState() };
      }
    }
    // 企业版交接前 180s Token 寿命门禁：临期必须先静默刷新，失败不关闭应用
    const identity = loadInstallIdentity({ installDir, fsSync: fs, crypto: nodeCrypto }).identity;
    let authToken = '';
    if (identity.edition === 'enterprise') {
      const auth = await resolveBearerToken(180);
      if (!auth.ok || !auth.token) {
        return { ok: false, reason: 'ENTERPRISE_AUTH_REQUIRED', state: getState() };
      }
      authToken = auth.token;
    }
    try {
      const result = await directBridge.install({
        stateDir: directStateDir(),
        attemptId,
        apiBaseUrl,
        installedBuildNo: Number(persisted.from_build_no),
        authToken,
        onQuit: Boolean(options && options.onQuit),
      });
      const updated = readAttempt(attemptId);
      lastAttempt = {
        attempt_id: attemptId,
        stage: updated && typeof updated.stage === 'string' ? updated.stage : 'failed',
        failure_category: updated && typeof updated.failure_category === 'string'
          ? updated.failure_category
          : (result && result.code) || '',
      };
      const snap = getState();
      notify();
      return { ok: Boolean(result && result.ok !== false), reason: lastAttempt.failure_category || '', state: snap };
    } catch {
      lastAttempt = { attempt_id: attemptId, stage: 'failed', failure_category: 'UPDATE_HELPER_FAILED' };
      const snap = getState();
      notify();
      return { ok: false, reason: 'UPDATE_HELPER_FAILED', state: snap };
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
    downloadProgress = null;
    lastAttempt = { attempt_id: attemptId, stage: 'cancelled', failure_category: 'USER_CANCELLED' };
    const snap = getState();
    notify();
    return { ok: true, reason: '', state: snap };
  }

  async function observeStartupHealth(healthFlags = {}) {
    if (!userDataDir || !directBridge || typeof directBridge.observeHealth !== 'function') {
      return null;
    }
    try {
      const result = await directBridge.observeHealth({
        stateDir: directStateDir(),
        installDir,
        servicesHealthy: healthFlags.servicesHealthy !== false,
        migrationComplete: healthFlags.migrationComplete !== false,
        dataReadable: healthFlags.dataReadable !== false,
      });
      if (result && Array.isArray(result.evaluated) && result.evaluated.length > 0) {
        const latest = result.evaluated[result.evaluated.length - 1];
        startupHealth = {
          attempt_id: String(latest.attempt_id || ''),
          stage: String(latest.stage || ''),
          failure_category: String(latest.failure_category || ''),
          health_blockers: Array.isArray(latest.health_blockers) ? latest.health_blockers : [],
          build_no: Number(latest.build_no) || 0,
        };
        writeLocalState(userDataDir, fs, {
          last_known_build_no: startupHealth.stage === 'healthy' ? startupHealth.build_no : undefined,
          last_attempt_stage: startupHealth.stage,
          last_failure_category: startupHealth.failure_category,
        });
        notify();
      }
      return startupHealth;
    } catch {
      return null;
    }
  }

  function scheduleNextPoll(delayMs) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      pollTimer = null;
      await check();
      const baseSec = (lastCheck && Number.isInteger(lastCheck.next_check_seconds) && lastCheck.next_check_seconds > 0)
        ? Math.max(MIN_NEXT_CHECK_SECONDS, lastCheck.next_check_seconds)
        : DEFAULT_NEXT_CHECK_SECONDS;
      const nextMs = Math.min(baseSec * backoffMultiplier, 86400) * 1000;
      scheduleNextPoll(nextMs);
    }, delayMs);
    if (typeof pollTimer.unref === 'function') pollTimer.unref();
  }

  function startBackgroundPolling({ initialDelayMs } = {}) {
    if (!apiBaseUrl) return;
    stopBackgroundPolling();
    const jitterMs = Number.isInteger(initialDelayMs) && initialDelayMs >= 0
      ? initialDelayMs
      : 30000 + Math.floor(Math.random() * 90000);
    scheduleNextPoll(jitterMs);
  }

  function stopBackgroundPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function setAccountContext(subject) {
    const next = typeof subject === 'string' ? subject.trim().slice(0, 128) : '';
    if (!next) return getState();
    if (accountSubject && accountSubject !== next) {
      lastCheck = null;
      deferred = false;
      downloadProgress = null;
      writeLocalState(userDataDir, fs, { last_attempt_stage: '', last_failure_category: '' });
      notify();
    }
    accountSubject = next;
    return getState();
  }

  return Object.freeze({
    getState,
    check,
    openPortal,
    openRecovery,
    defer,
    skipVersion,
    snooze,
    setPreferences,
    markChangelogSeen,
    tryInstallOnQuit,
    download,
    install,
    cancel,
    setAccountContext,
    subscribe,
    observeStartupHealth,
    startBackgroundPolling,
    stopBackgroundPolling,
  });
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
