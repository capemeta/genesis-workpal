import { create } from 'zustand';
import type { WorkpalUpdatesApi, WorkpalUpdatesState } from '../../types/electron';

export type UpdatePromptTier =
  | 'none'
  | 'optional'
  | 'recommended'
  | 'required_grace'
  | 'required_blocking'
  | 'downloading'
  | 'ready'
  | 'post_upgrade';

export type UpdateBadgeVariant = 'none' | 'accent' | 'success' | 'warn' | 'danger';

export interface DerivedUpdateUiState {
  tier: UpdatePromptTier;
  badgeVariant: UpdateBadgeVariant;
  badgePulsing: boolean;
  hasAvailableTarget: boolean;
  isSkipped: boolean;
  isSnoozed: boolean;
  allowSkip: boolean;
  isRequired: boolean;
  isDeadlineExpired: boolean;
  deadlineText: string;
  isKylinPackageManager: boolean;
  isUnsignedAdvisory: boolean;
  autoDownloadEnabled: boolean;
  installOnQuitScheduled: boolean;
}

export function extractNotesSummary(raw: string, maxLines = 2): string {
  const lines = raw
    .split(/\r?\n/)
    .map((line) =>
      line
        .trim()
        .replace(/^#{1,6}\s+/, '')
        .replace(/^[-*+]\s+/, '')
        .replace(/^\d+\.\s+/, '')
        .replace(/\*\*([^*]+)\*\*/g, '$1')
        .replace(/`([^`]+)`/g, '$1')
        .trim(),
    )
    .filter((line) => line.length > 0 && !/^---+$/.test(line));
  return lines.slice(0, maxLines).join(' · ');
}

export function deriveUpdateUiState(
  payload: WorkpalUpdatesState | null,
  nowMs: number = Date.now(),
): DerivedUpdateUiState {
  const empty: DerivedUpdateUiState = {
    tier: 'none',
    badgeVariant: 'none',
    badgePulsing: false,
    hasAvailableTarget: false,
    isSkipped: false,
    isSnoozed: false,
    allowSkip: false,
    isRequired: false,
    isDeadlineExpired: false,
    deadlineText: '',
    isKylinPackageManager: false,
    isUnsignedAdvisory: false,
    autoDownloadEnabled: false,
    installOnQuitScheduled: false,
  };
  if (!payload) return empty;

  const identity = payload.identity;
  const update = payload.update;
  const attempt = payload.attempt;
  const local = payload.localState;
  const startupHealth = payload.startupHealth;

  const updateStatus = update?.status ?? '';
  const decision = update?.decision ?? '';
  const action = update?.action ?? '';
  const target = update?.target ?? null;
  const targetBuildNo = target?.build_no ?? 0;
  const hasAvailableTarget = Boolean(
    target && ['available', 'required', 'deferred'].includes(updateStatus),
  );
  const isRequired = decision === 'required' || decision === 'restricted' || updateStatus === 'required';
  const allowSkip = !isRequired && decision === 'optional' && update?.allow_skip !== false;

  const deadlineRaw = typeof update?.deadline === 'string' ? update.deadline.trim() : '';
  const deadlineMs = deadlineRaw ? Date.parse(deadlineRaw) : Number.NaN;
  const isDeadlineExpired = Boolean(
    decision === 'restricted' || (isRequired && Number.isFinite(deadlineMs) && nowMs >= deadlineMs),
  );

  const skippedBuildNo = local?.skipped_build_no ?? 0;
  const isSkipped = Boolean(allowSkip && targetBuildNo > 0 && skippedBuildNo === targetBuildNo);

  const snoozeRaw = typeof local?.snooze_until === 'string' ? local.snooze_until.trim() : '';
  const snoozeMs = snoozeRaw ? Date.parse(snoozeRaw) : Number.NaN;
  const isSnoozed = Boolean(!isDeadlineExpired && Number.isFinite(snoozeMs) && nowMs < snoozeMs);

  const attemptStage = attempt?.stage ?? '';
  const attemptWarnings = Array.isArray(attempt?.warnings) ? attempt.warnings : [];
  const isUnsignedAdvisory = Boolean(
    identity?.package_type === 'exe'
      && (payload.signing?.mode === 'advisory' || attemptWarnings.includes('WINDOWS_SIGNATURE_UNVERIFIED')),
  );
  const isKylinPackageManager = Boolean(
    action === 'use_package_manager' || identity?.update_method === 'package_manager',
  );
  const autoDownloadEnabled = Boolean(local?.auto_download_enabled);
  const installOnQuitScheduled = Boolean(
    attempt?.attempt_id && local?.install_on_quit_attempt_id === attempt.attempt_id,
  );

  // 1. 强制超期或受限封禁优先
  if (isDeadlineExpired && (hasAvailableTarget || decision === 'restricted')) {
    return {
      tier: 'required_blocking',
      badgeVariant: 'danger',
      badgePulsing: false,
      hasAvailableTarget,
      isSkipped: false,
      isSnoozed: false,
      allowSkip: false,
      isRequired: true,
      isDeadlineExpired: true,
      deadlineText: deadlineRaw,
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  // 2. 正在下载
  if (attemptStage === 'downloading') {
    return {
      tier: 'downloading',
      badgeVariant: isRequired ? 'warn' : 'accent',
      badgePulsing: true,
      hasAvailableTarget,
      isSkipped: false,
      isSnoozed: false,
      allowSkip,
      isRequired,
      isDeadlineExpired: false,
      deadlineText: deadlineRaw,
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  // 3. 已下载并通过校验，等待重启安装
  if (attemptStage === 'verified' && attempt?.attempt_id) {
    return {
      tier: 'ready',
      badgeVariant: isRequired ? 'warn' : 'success',
      badgePulsing: true,
      hasAvailableTarget,
      isSkipped: false,
      isSnoozed,
      allowSkip,
      isRequired,
      isDeadlineExpired: false,
      deadlineText: deadlineRaw,
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  // 4. 限时强制（未到期或未设具体截止时间）
  if (isRequired && hasAvailableTarget) {
    return {
      tier: 'required_grace',
      badgeVariant: 'warn',
      badgePulsing: false,
      hasAvailableTarget,
      isSkipped: false,
      isSnoozed,
      allowSkip: false,
      isRequired: true,
      isDeadlineExpired: false,
      deadlineText: deadlineRaw,
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  // 5. 可选 / 推荐更新
  if (hasAvailableTarget && !isSkipped) {
    return {
      tier: allowSkip ? 'optional' : 'recommended',
      badgeVariant: 'accent',
      badgePulsing: false,
      hasAvailableTarget,
      isSkipped: false,
      isSnoozed,
      allowSkip,
      isRequired: false,
      isDeadlineExpired: false,
      deadlineText: deadlineRaw,
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  // 6. 升级完成后首次健康启动的庆祝提示
  const healthyBuild = startupHealth?.stage === 'healthy' ? startupHealth.build_no : 0;
  const lastSeenChangelog = local?.last_seen_changelog_build_no ?? 0;
  if (healthyBuild > 0 && healthyBuild > lastSeenChangelog) {
    return {
      tier: 'post_upgrade',
      badgeVariant: 'none',
      badgePulsing: false,
      hasAvailableTarget,
      isSkipped,
      isSnoozed,
      allowSkip,
      isRequired: false,
      isDeadlineExpired: false,
      deadlineText: '',
      isKylinPackageManager,
      isUnsignedAdvisory,
      autoDownloadEnabled,
      installOnQuitScheduled,
    };
  }

  return {
    ...empty,
    hasAvailableTarget,
    isSkipped,
    isSnoozed,
    allowSkip,
    isKylinPackageManager,
    isUnsignedAdvisory,
    autoDownloadEnabled,
    installOnQuitScheduled,
  };
}

interface WorkpalUpdatesStoreState {
  payload: WorkpalUpdatesState | null;
  loading: boolean;
  checking: boolean;
  loadError: string | null;
  actionError: string | null;
  detailsModalOpen: boolean;
  floatingDismissedForBuild: number;
  downloadMinimized: boolean;
  initialized: boolean;
  init: () => void;
  refreshState: () => Promise<void>;
  checkForUpdates: () => Promise<void>;
  startDownload: () => Promise<boolean>;
  installVerified: (attemptId?: string) => Promise<{ ok: boolean; reason: string }>;
  cancelDownload: (attemptId?: string) => Promise<void>;
  openPortal: () => Promise<void>;
  openRecovery: () => Promise<void>;
  skipCurrentVersion: () => Promise<void>;
  snoozeUpdate: (durationMs?: number) => Promise<void>;
  setAutoDownload: (enabled: boolean) => Promise<void>;
  scheduleInstallOnQuit: (enabled: boolean) => Promise<void>;
  markChangelogSeen: () => Promise<void>;
  openDetailsModal: () => void;
  closeDetailsModal: () => void;
  dismissFloatingCard: () => void;
  setDownloadMinimized: (minimized: boolean) => void;
  clearActionError: () => void;
}

let unsubscribeListener: (() => void) | null = null;
let subscribedApi: WorkpalUpdatesApi | null = null;

export const useWorkpalUpdatesStore = create<WorkpalUpdatesStoreState>((set, get) => ({
  payload: null,
  loading: true,
  checking: false,
  loadError: null,
  actionError: null,
  detailsModalOpen: false,
  floatingDismissedForBuild: 0,
  downloadMinimized: false,
  initialized: false,

  init: () => {
    const api = window.jiuwenDesktop?.workpalUpdates ?? null;
    if (!api?.getState) {
      if (unsubscribeListener) {
        unsubscribeListener();
        unsubscribeListener = null;
      }
      subscribedApi = null;
      set({ initialized: true, loading: false, payload: null, loadError: 'UNAVAILABLE' });
      return;
    }
    if (get().initialized && subscribedApi === api) return;
    if (unsubscribeListener) {
      unsubscribeListener();
      unsubscribeListener = null;
    }
    subscribedApi = api;
    set({ initialized: true });
    void get().refreshState();
    if (api.onStateChanged) {
      unsubscribeListener = api.onStateChanged((next) => {
        if (next && typeof next === 'object') {
          set({ payload: next, loadError: null, loading: false });
        }
      });
    }
  },

  refreshState: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.getState) {
      set({ payload: null, loadError: 'UNAVAILABLE', loading: false });
      return;
    }
    try {
      const next = await api.getState();
      set({ payload: next, loadError: null, loading: false });
    } catch (error) {
      set({
        payload: null,
        loadError: error instanceof Error ? error.message : 'LOAD_FAILED',
        loading: false,
      });
    }
  },

  checkForUpdates: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.check) return;
    set({ checking: true, actionError: null });
    try {
      const next = await api.check();
      if (next && typeof next === 'object') {
        set({ payload: next, loadError: null });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'ACTION_FAILED' });
    } finally {
      set({ checking: false });
    }
  },

  startDownload: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.download) return false;
    set({ actionError: null });
    try {
      const result = await api.download();
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state });
      }
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'UNKNOWN' });
        return false;
      }
      return true;
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'UNKNOWN' });
      return false;
    }
  },

  installVerified: async (attemptId) => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const id = attemptId || get().payload?.attempt?.attempt_id || '';
    if (!api?.install || !id) return { ok: false, reason: 'ATTEMPT_ID_INVALID' };
    set({ actionError: null });
    try {
      const result = await api.install(id);
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state });
      }
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'UNKNOWN' });
        return { ok: false, reason: result.reason || 'UNKNOWN' };
      }
      return { ok: true, reason: '' };
    } catch (error) {
      const reason = error instanceof Error ? error.message : 'UNKNOWN';
      set({ actionError: reason });
      return { ok: false, reason };
    }
  },

  cancelDownload: async (attemptId) => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const id = attemptId || get().payload?.attempt?.attempt_id || '';
    if (!api?.cancel || !id) return;
    set({ actionError: null });
    try {
      const result = await api.cancel(id);
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state });
      }
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'UNKNOWN' });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'UNKNOWN' });
    }
  },

  openPortal: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.openPortal) return;
    set({ actionError: null });
    try {
      const result = await api.openPortal();
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'OPEN_PORTAL_FAILED' });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'OPEN_PORTAL_FAILED' });
    }
  },

  openRecovery: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.openRecovery) return;
    set({ actionError: null });
    try {
      const result = await api.openRecovery();
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'OPEN_PORTAL_FAILED' });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'OPEN_PORTAL_FAILED' });
    }
  },

  skipCurrentVersion: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const buildNo = get().payload?.update?.target?.build_no ?? 0;
    if (!api?.skipVersion || buildNo <= 0) return;
    set({ actionError: null });
    try {
      const result = await api.skipVersion(buildNo);
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state, detailsModalOpen: false, floatingDismissedForBuild: buildNo });
      }
      if (result && result.ok !== true) {
        set({ actionError: result.reason || 'SKIP_NOT_ALLOWED' });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'ACTION_FAILED' });
    }
  },

  snoozeUpdate: async (durationMs) => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const buildNo = get().payload?.update?.target?.build_no ?? 0;
    set({ actionError: null });
    try {
      if (api?.snooze) {
        const result = await api.snooze(durationMs);
        if (result?.state && typeof result.state === 'object') {
          set({ payload: result.state, detailsModalOpen: false, floatingDismissedForBuild: buildNo });
        }
      } else if (api?.defer) {
        const next = await api.defer();
        if (next && typeof next === 'object') {
          set({ payload: next, detailsModalOpen: false, floatingDismissedForBuild: buildNo });
        }
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'ACTION_FAILED' });
    }
  },

  setAutoDownload: async (enabled) => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.setPreferences) return;
    try {
      const result = await api.setPreferences({ autoDownload: enabled });
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'ACTION_FAILED' });
    }
  },

  scheduleInstallOnQuit: async (enabled) => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const attemptId = enabled ? (get().payload?.attempt?.attempt_id || '') : '';
    if (!api?.setPreferences) return;
    try {
      const result = await api.setPreferences({ installOnQuitAttemptId: attemptId });
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state, detailsModalOpen: false });
      }
    } catch (error) {
      set({ actionError: error instanceof Error ? error.message : 'ACTION_FAILED' });
    }
  },

  markChangelogSeen: async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    const buildNo = get().payload?.startupHealth?.build_no || get().payload?.identity?.build_no || 0;
    if (!api?.markChangelogSeen || buildNo <= 0) return;
    try {
      const result = await api.markChangelogSeen(buildNo);
      if (result?.state && typeof result.state === 'object') {
        set({ payload: result.state });
      }
    } catch {
      // ignore non-fatal dismiss error
    }
  },

  openDetailsModal: () => set({ detailsModalOpen: true }),
  closeDetailsModal: () => set({ detailsModalOpen: false }),
  dismissFloatingCard: () => {
    const buildNo = get().payload?.update?.target?.build_no ?? 0;
    set({ floatingDismissedForBuild: buildNo });
  },
  setDownloadMinimized: (minimized) => set({ downloadMinimized: minimized }),
  clearActionError: () => set({ actionError: null }),
}));
