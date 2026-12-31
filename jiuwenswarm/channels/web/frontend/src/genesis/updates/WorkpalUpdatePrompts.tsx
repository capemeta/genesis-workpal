import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  ExternalLink,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Terminal,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useWorkbenchStore } from '../workbench/useWorkbenchStore';
import { SafeMarkdownNotes, extractNotesSummary } from './SafeMarkdownNotes';
import { deriveUpdateUiState, useWorkpalUpdatesStore } from './useWorkpalUpdatesStore';

const KYLIN_APT_UPGRADE_CMD = 'sudo apt update && sudo apt install --only-upgrade workpal';

function formatBytes(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return '-';
  const units = ['B', 'KB', 'MB', 'GB'];
  let size = value;
  let unit = 0;
  while (unit < units.length - 1 && size >= 1024) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
}

function formatRemainingDeadline(iso: string, t: (key: string, opts?: Record<string, unknown>) => string): string {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  const diffMs = ts - Date.now();
  if (diffMs <= 0) return t('workpalUpdates.prompts.deadlineExpired');
  const totalHours = Math.floor(diffMs / 3_600_000);
  const days = Math.floor(totalHours / 24);
  const hours = totalHours % 24;
  if (days > 0) {
    return t('workpalUpdates.prompts.deadlineDaysHours', { days, hours });
  }
  const mins = Math.max(1, Math.floor((diffMs % 3_600_000) / 60_000));
  if (hours > 0) {
    return t('workpalUpdates.prompts.deadlineHoursMins', { hours, mins });
  }
  return t('workpalUpdates.prompts.deadlineMins', { mins });
}

interface WorkpalUpdatePromptsProps {
  onOpenUpdatesPage: () => void;
}

export function WorkpalUpdatePrompts({ onOpenUpdatesPage }: WorkpalUpdatePromptsProps) {
  const { t } = useTranslation();
  const payload = useWorkpalUpdatesStore((s) => s.payload);
  const detailsModalOpen = useWorkpalUpdatesStore((s) => s.detailsModalOpen);
  const floatingDismissedForBuild = useWorkpalUpdatesStore((s) => s.floatingDismissedForBuild);
  const downloadMinimized = useWorkpalUpdatesStore((s) => s.downloadMinimized);
  const actionError = useWorkpalUpdatesStore((s) => s.actionError);
  const init = useWorkpalUpdatesStore((s) => s.init);
  const startDownload = useWorkpalUpdatesStore((s) => s.startDownload);
  const installVerified = useWorkpalUpdatesStore((s) => s.installVerified);
  const cancelDownload = useWorkpalUpdatesStore((s) => s.cancelDownload);
  const openPortal = useWorkpalUpdatesStore((s) => s.openPortal);
  const openRecovery = useWorkpalUpdatesStore((s) => s.openRecovery);
  const skipCurrentVersion = useWorkpalUpdatesStore((s) => s.skipCurrentVersion);
  const snoozeUpdate = useWorkpalUpdatesStore((s) => s.snoozeUpdate);
  const scheduleInstallOnQuit = useWorkpalUpdatesStore((s) => s.scheduleInstallOnQuit);
  const markChangelogSeen = useWorkpalUpdatesStore((s) => s.markChangelogSeen);
  const openDetailsModal = useWorkpalUpdatesStore((s) => s.openDetailsModal);
  const closeDetailsModal = useWorkpalUpdatesStore((s) => s.closeDetailsModal);
  const dismissFloatingCard = useWorkpalUpdatesStore((s) => s.dismissFloatingCard);
  const setDownloadMinimized = useWorkpalUpdatesStore((s) => s.setDownloadMinimized);

  const [copiedApt, setCopiedApt] = useState(false);
  const [tasksActiveNotice, setTasksActiveNotice] = useState(false);
  const overlayPushedRef = useRef(false);

  useEffect(() => {
    if (window.jiuwenDesktop?.workpalUpdates) {
      init();
    }
  }, [init]);

  const derived = useMemo(() => deriveUpdateUiState(payload), [payload]);
  const update = payload?.update;
  const target = update?.target ?? null;
  const identity = payload?.identity;
  const attempt = payload?.attempt ?? null;
  const attemptStage = attempt?.stage ?? '';
  const progress = attempt?.progress ?? null;
  const progressPercent = Math.max(0, Math.min(100, Number(progress?.percent) || 0));

  const isBlockingModal = derived.tier === 'required_blocking';
  const modalVisible = isBlockingModal || (detailsModalOpen && Boolean(target || derived.tier === 'ready'));

  // 模态弹窗可见时自动避让应用中心原生 WebContentsView，防止被原生视图遮挡
  useEffect(() => {
    if (modalVisible && !overlayPushedRef.current) {
      overlayPushedRef.current = true;
      void useWorkbenchStore.getState().pushOverlay({ skipThumbnail: true });
    } else if (!modalVisible && overlayPushedRef.current) {
      overlayPushedRef.current = false;
      useWorkbenchStore.getState().popOverlay();
    }
    return () => {
      if (overlayPushedRef.current) {
        overlayPushedRef.current = false;
        useWorkbenchStore.getState().popOverlay();
      }
    };
  }, [modalVisible]);

  // Esc 关闭非阻断详情窗
  useEffect(() => {
    if (!detailsModalOpen || isBlockingModal) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeDetailsModal();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [closeDetailsModal, detailsModalOpen, isBlockingModal]);

  if (!window.jiuwenDesktop?.workpalUpdates || !payload) return null;

  const targetBuildNo = target?.build_no ?? 0;
  const targetVersion = target?.display_version || '-';
  const currentVersion = identity?.display_version || '-';
  const notesText = target?.release_notes || '';
  const notesSummary = notesText ? extractNotesSummary(notesText, 2) : '';
  const directDownloadAvailable = Boolean(update?.download_available && payload.capabilities?.download);
  const portalAvailable = Boolean(update?.manual_portal_available || payload.updateService?.portal_available);
  const canInstallNow = Boolean(attemptStage === 'verified' && attempt?.attempt_id && payload.capabilities?.install);

  const handlePrimaryUpdateAction = async () => {
    setTasksActiveNotice(false);
    if (canInstallNow) {
      const res = await installVerified(attempt?.attempt_id);
      if (!res.ok && res.reason === 'TASKS_ACTIVE') {
        setTasksActiveNotice(true);
      }
      return;
    }
    if (directDownloadAvailable) {
      setDownloadMinimized(false);
      closeDetailsModal();
      void startDownload();
      return;
    }
    if (derived.isKylinPackageManager) {
      openDetailsModal();
      return;
    }
    if (portalAvailable) {
      void (update?.manual_portal_available ? openPortal() : openRecovery());
    } else {
      closeDetailsModal();
      onOpenUpdatesPage();
    }
  };

  const handleCopyApt = () => {
    void navigator.clipboard?.writeText(KYLIN_APT_UPGRADE_CMD);
    setCopiedApt(true);
    window.setTimeout(() => setCopiedApt(false), 1800);
  };

  // L3 限时强制顶部常驻横幅
  const showTopRequiredBanner =
    derived.tier === 'required_grace' && !modalVisible;

  // 右下角浮层卡片判定
  const showDownloadFloating = derived.tier === 'downloading' && !modalVisible;
  const showReadyFloating =
    derived.tier === 'ready' && !modalVisible && !derived.isSnoozed && floatingDismissedForBuild !== targetBuildNo;
  const showOptionalFloating =
    (derived.tier === 'optional' || derived.tier === 'recommended')
    && !modalVisible
    && !derived.isSnoozed
    && floatingDismissedForBuild !== targetBuildNo;
  const showPostUpgradeFloating = derived.tier === 'post_upgrade' && !modalVisible;

  return (
    <>
      {/* L3: 限时强制顶部紧凑横幅 */}
      {showTopRequiredBanner && (
        <div
          className="fixed left-1/2 top-3 z-40 flex max-w-2xl -translate-x-1/2 items-center gap-3 rounded-xl border border-warn/40 bg-panel/95 px-4 py-2.5 text-xs text-text shadow-lg backdrop-blur"
          role="status"
          data-testid="workpal-update-required-banner"
        >
          <ShieldAlert className="h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <span className="font-semibold">
              {t('workpalUpdates.prompts.requiredBannerTitle', { version: targetVersion })}
            </span>
            {derived.deadlineText ? (
              <span className="ml-2 text-text-muted">
                {formatRemainingDeadline(derived.deadlineText, t)}
              </span>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              className="rounded-lg border border-border bg-panel-strong px-2.5 py-1 text-xs font-medium text-text hover:bg-accent/10"
              onClick={openDetailsModal}
            >
              {t('workpalUpdates.prompts.viewDetails')}
            </button>
            <button
              type="button"
              className="rounded-lg border border-warn/50 bg-warn/20 px-2.5 py-1 text-xs font-semibold text-text hover:bg-warn/30"
              onClick={() => void handlePrimaryUpdateAction()}
            >
              {t('workpalUpdates.prompts.updateNow')}
            </button>
          </div>
        </div>
      )}

      {/* 右下角：下载中迷你进度胶囊 / 完整卡片 */}
      {showDownloadFloating && (
        <aside
          className="fixed bottom-5 right-5 z-40 w-80 rounded-2xl border border-border bg-panel/95 p-4 shadow-xl backdrop-blur"
          role="status"
          data-testid="workpal-update-download-toast"
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-semibold text-text">
              <Download className="h-3.5 w-3.5 text-text-link" aria-hidden="true" />
              <span>{t('workpalUpdates.prompts.downloadingVersion', { version: targetVersion })}</span>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                className="rounded-md px-1.5 py-0.5 text-[11px] text-text-muted hover:bg-panel-strong hover:text-text"
                onClick={() => setDownloadMinimized(!downloadMinimized)}
              >
                {downloadMinimized ? t('workpalUpdates.prompts.expand') : t('workpalUpdates.prompts.minimize')}
              </button>
              <button
                type="button"
                className="rounded-md p-1 text-text-muted hover:bg-panel-strong hover:text-text"
                aria-label={t('workpalUpdates.update.cancel')}
                onClick={() => void cancelDownload(attempt?.attempt_id)}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-border">
            <div
              className="h-full rounded-full bg-accent transition-[width] duration-200"
              style={{ width: `${progressPercent}%` }}
            />
          </div>

          {!downloadMinimized && (
            <div className="mt-2 flex items-center justify-between text-[11px] text-text-muted">
              <span className="font-mono text-text">{progressPercent}%</span>
              <span>
                {progress?.total ? `${formatBytes(progress.downloaded)} / ${formatBytes(progress.total)}` : ''}
                {progress?.speed_bps ? ` · ${formatBytes(progress.speed_bps)}/s` : ''}
              </span>
            </div>
          )}
        </aside>
      )}

      {/* 右下角：已校验就绪，提示重启生效 */}
      {showReadyFloating && (
        <aside
          className="fixed bottom-5 right-5 z-40 w-[340px] rounded-2xl border border-accent/35 bg-panel/95 p-4 shadow-xl backdrop-blur"
          role="status"
          data-testid="workpal-update-ready-toast"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-text-link" aria-hidden="true" />
              <div className="text-sm font-semibold text-text">
                {t('workpalUpdates.prompts.readyTitle', { version: targetVersion })}
              </div>
            </div>
            <button
              type="button"
              className="rounded-md p-1 text-text-muted hover:bg-panel-strong hover:text-text"
              aria-label={t('common.close')}
              onClick={dismissFloatingCard}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <p className="mt-1.5 text-xs leading-relaxed text-text-muted">
            {derived.installOnQuitScheduled
              ? t('workpalUpdates.prompts.installOnQuitScheduledHint')
              : t('workpalUpdates.prompts.readyDesc')}
          </p>
          {tasksActiveNotice && (
            <div className="mt-2 rounded-lg border border-warn/35 bg-warn/10 px-2.5 py-1.5 text-[11px] text-text">
              {t('workpalUpdates.prompts.tasksActiveHint')}
            </div>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="inline-flex items-center gap-1.5 rounded-lg border border-accent/50 bg-accent/15 px-3 py-1.5 text-xs font-semibold text-text hover:bg-accent/25"
              data-testid="workpal-update-ready-install"
              onClick={() => void handlePrimaryUpdateAction()}
            >
              <RefreshCw className="h-3.5 w-3.5" />
              {t('workpalUpdates.prompts.restartAndUpdate')}
            </button>
            <button
              type="button"
              className="rounded-lg border border-border px-2.5 py-1.5 text-xs text-text hover:bg-panel-strong"
              onClick={() => void scheduleInstallOnQuit(!derived.installOnQuitScheduled)}
            >
              {derived.installOnQuitScheduled
                ? t('workpalUpdates.prompts.cancelInstallOnQuit')
                : t('workpalUpdates.prompts.installOnQuit')}
            </button>
          </div>
        </aside>
      )}

      {/* 右下角：L1 可选 / L2 推荐更新浮层卡片 */}
      {showOptionalFloating && (
        <aside
          className="fixed bottom-5 right-5 z-40 w-[356px] rounded-2xl border border-border bg-panel/95 p-4 shadow-xl backdrop-blur"
          role="dialog"
          aria-label={t('workpalUpdates.prompts.availableTitle', { version: targetVersion })}
          data-testid="workpal-update-floating-card"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-accent/30 bg-accent/10 text-text-link">
                <Sparkles className="h-4 w-4" aria-hidden="true" />
              </span>
              <div>
                <div className="flex items-center gap-1.5">
                  <span className="text-sm font-semibold text-text">
                    {t('workpalUpdates.prompts.availableTitle', { version: targetVersion })}
                  </span>
                  {derived.tier === 'recommended' && (
                    <span className="rounded-full border border-accent/40 bg-accent/15 px-1.5 py-0.5 text-[10px] font-medium text-text">
                      {t('workpalUpdates.prompts.recommendedBadge')}
                    </span>
                  )}
                </div>
                <div className="font-mono text-[11px] text-text-muted">
                  v{currentVersion} → v{targetVersion} · #{targetBuildNo}
                </div>
              </div>
            </div>
            <button
              type="button"
              className="rounded-md p-1 text-text-muted hover:bg-panel-strong hover:text-text"
              aria-label={t('common.close')}
              onClick={dismissFloatingCard}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          {notesSummary && (
            <p className="mt-2.5 line-clamp-2 text-xs leading-relaxed text-text-muted">
              {notesSummary}
            </p>
          )}

          <div className="mt-3.5 flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="rounded-lg border border-accent/50 bg-accent/15 px-3 py-1.5 text-xs font-semibold text-text hover:bg-accent/25"
              data-testid="workpal-update-floating-action"
              onClick={() => void handlePrimaryUpdateAction()}
            >
              {directDownloadAvailable
                ? t('workpalUpdates.prompts.updateNow')
                : t('workpalUpdates.prompts.viewDetails')}
            </button>
            <button
              type="button"
              className="rounded-lg border border-border px-2.5 py-1.5 text-xs text-text hover:bg-panel-strong"
              onClick={openDetailsModal}
            >
              {t('workpalUpdates.prompts.whatsNew')}
            </button>
            <button
              type="button"
              className="rounded-lg px-2 py-1.5 text-xs text-text-muted hover:bg-panel-strong hover:text-text"
              data-testid="workpal-update-floating-snooze"
              onClick={() => void snoozeUpdate()}
            >
              {t('workpalUpdates.prompts.remindLater')}
            </button>
            {derived.allowSkip && (
              <button
                type="button"
                className="ml-auto rounded-lg px-1.5 py-1 text-[11px] text-text-muted hover:text-text"
                data-testid="workpal-update-floating-skip"
                onClick={() => void skipCurrentVersion()}
              >
                {t('workpalUpdates.prompts.skipVersion')}
              </button>
            )}
          </div>
        </aside>
      )}

      {/* 右下角：升级完成首启欢迎提示 */}
      {showPostUpgradeFloating && (
        <aside
          className="fixed bottom-5 right-5 z-40 w-80 rounded-2xl border border-border bg-panel/95 p-4 shadow-xl backdrop-blur"
          role="status"
          data-testid="workpal-update-post-upgrade-toast"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-text-link" aria-hidden="true" />
              <span className="text-sm font-semibold text-text">
                {t('workpalUpdates.prompts.upgradedTitle', { version: currentVersion })}
              </span>
            </div>
            <button
              type="button"
              className="rounded-md p-1 text-text-muted hover:bg-panel-strong hover:text-text"
              aria-label={t('common.close')}
              onClick={() => void markChangelogSeen()}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <p className="mt-1.5 text-xs text-text-muted">
            {t('workpalUpdates.prompts.upgradedDesc', {
              build: payload.startupHealth?.build_no || identity?.build_no || '-',
            })}
          </p>
          <div className="mt-3 flex items-center gap-2">
            <button
              type="button"
              className="rounded-lg border border-border bg-panel-strong px-2.5 py-1 text-xs font-medium text-text hover:bg-accent/10"
              onClick={() => {
                void markChangelogSeen();
                onOpenUpdatesPage();
              }}
            >
              {t('workpalUpdates.prompts.openAboutUpdates')}
            </button>
            <button
              type="button"
              className="rounded-lg px-2 py-1 text-xs text-text-muted hover:text-text"
              onClick={() => void markChangelogSeen()}
            >
              {t('workpalUpdates.prompts.gotIt')}
            </button>
          </div>
        </aside>
      )}

      {/* 更新详情模态窗 / L4 不可关闭阻断模态窗 */}
      {modalVisible && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 backdrop-blur-xs"
          style={{ background: 'var(--color-backdrop)' }}
          role="dialog"
          aria-modal="true"
          aria-labelledby="workpal-update-modal-title"
          data-testid={isBlockingModal ? 'workpal-update-blocking-modal' : 'workpal-update-details-modal'}
          onClick={(event) => {
            if (!isBlockingModal && event.target === event.currentTarget) {
              closeDetailsModal();
            }
          }}
        >
          <div className="flex max-h-[82vh] w-full max-w-lg flex-col overflow-hidden rounded-2xl border border-border bg-panel shadow-2xl">
            {/* 头部 */}
            <header className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 id="workpal-update-modal-title" className="text-base font-semibold text-text">
                    {isBlockingModal
                      ? t('workpalUpdates.prompts.blockingTitle')
                      : t('workpalUpdates.prompts.detailsTitle')}
                  </h3>
                  {derived.isRequired ? (
                    <span className="rounded-full border border-danger/40 bg-danger/15 px-2 py-0.5 text-[11px] font-semibold text-text">
                      {t('workpalUpdates.prompts.requiredBadge')}
                    </span>
                  ) : derived.tier === 'recommended' ? (
                    <span className="rounded-full border border-accent/40 bg-accent/15 px-2 py-0.5 text-[11px] font-semibold text-text">
                      {t('workpalUpdates.prompts.recommendedBadge')}
                    </span>
                  ) : (
                    <span className="rounded-full border border-border bg-panel-strong px-2 py-0.5 text-[11px] text-text-muted">
                      {t('workpalUpdates.prompts.optionalBadge')}
                    </span>
                  )}
                </div>
                {target && (
                  <div className="flex items-center gap-1.5 font-mono text-xs text-text-muted">
                    <span>v{currentVersion}</span>
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                    <span className="font-semibold text-text">v{targetVersion}</span>
                    <span>· #{targetBuildNo}</span>
                    {target.required_free_bytes ? (
                      <span>· {formatBytes(target.required_free_bytes)}</span>
                    ) : null}
                  </div>
                )}
              </div>
              {!isBlockingModal && (
                <button
                  type="button"
                  className="rounded-lg p-1.5 text-text-muted hover:bg-panel-strong hover:text-text"
                  aria-label={t('common.close')}
                  onClick={closeDetailsModal}
                >
                  <X className="h-4 w-4" />
                </button>
              )}
            </header>

            {/* 内容区 */}
            <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
              {isBlockingModal && (
                <div className="flex items-start gap-2.5 rounded-xl border border-danger/35 bg-danger/10 px-3.5 py-3 text-xs leading-relaxed text-text">
                  <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
                  <span>{t('workpalUpdates.prompts.blockingDescription')}</span>
                </div>
              )}

              {!isBlockingModal && derived.deadlineText && (
                <div className="flex items-center gap-2 rounded-xl border border-warn/35 bg-warn/10 px-3.5 py-2.5 text-xs text-text">
                  <Clock className="h-3.5 w-3.5 shrink-0 text-warn" aria-hidden="true" />
                  <span>
                    {t('workpalUpdates.update.deadline', { deadline: derived.deadlineText })}
                    {' · '}
                    {formatRemainingDeadline(derived.deadlineText, t)}
                  </span>
                </div>
              )}

              {actionError && (
                <div className="rounded-xl border border-danger/30 bg-danger/10 px-3.5 py-2.5 text-xs text-text" role="alert">
                  {t('workpalUpdates.errors.directActionFailed', { code: actionError })}
                </div>
              )}

              {tasksActiveNotice && (
                <div className="rounded-xl border border-warn/35 bg-warn/10 px-3.5 py-2.5 text-xs text-text">
                  {t('workpalUpdates.prompts.tasksActiveHint')}
                </div>
              )}

              {/* 安全 Markdown 更新说明 */}
              <div className="rounded-xl border border-border/80 bg-panel-strong/50 p-4">
                <div className="mb-2 text-xs font-semibold text-text-muted">
                  {t('workpalUpdates.update.notes')}
                </div>
                {notesText ? (
                  <SafeMarkdownNotes content={notesText} />
                ) : (
                  <p className="text-sm text-text-muted">{t('workpalUpdates.prompts.noNotes')}</p>
                )}
              </div>

              {/* 龙芯麒麟 APT 一键复制升级卡 */}
              {derived.isKylinPackageManager && (
                <div className="rounded-xl border border-border bg-panel-strong/60 p-3.5">
                  <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text">
                    <span className="inline-flex items-center gap-1.5">
                      <Terminal className="h-3.5 w-3.5 text-text-link" aria-hidden="true" />
                      {t('workpalUpdates.prompts.kylinUpgradeTitle')}
                    </span>
                    <span className="font-mono text-[11px] font-normal text-text-muted">
                      {identity?.native_arch_tag || 'loongarch64'}
                    </span>
                  </div>
                  <div className="mt-2 flex items-center justify-between gap-2 rounded-lg border border-border bg-panel px-3 py-2 font-mono text-xs text-text">
                    <code className="truncate">{KYLIN_APT_UPGRADE_CMD}</code>
                    <button
                      type="button"
                      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-[11px] hover:bg-panel-strong"
                      onClick={handleCopyApt}
                    >
                      {copiedApt ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                      {copiedApt ? t('workpalUpdates.prompts.copied') : t('workpalUpdates.prompts.copyCommand')}
                    </button>
                  </div>
                </div>
              )}

              {derived.isUnsignedAdvisory && (
                <p className="rounded-xl border border-warn/30 bg-warn/10 px-3.5 py-2.5 text-xs leading-relaxed text-text">
                  {t('workpalUpdates.unsignedNotice')}
                </p>
              )}
            </div>

            {/* 底部按钮栏 */}
            <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border bg-panel-strong/40 px-5 py-3.5">
              <div className="flex items-center gap-2">
                {!isBlockingModal && derived.allowSkip && (
                  <button
                    type="button"
                    className="rounded-lg px-2.5 py-1.5 text-xs text-text-muted hover:bg-panel-strong hover:text-text"
                    data-testid="workpal-update-modal-skip"
                    onClick={() => void skipCurrentVersion()}
                  >
                    {t('workpalUpdates.prompts.skipVersion')}
                  </button>
                )}
                {!isBlockingModal && (
                  <button
                    type="button"
                    className="rounded-lg border border-border px-3 py-1.5 text-xs text-text hover:bg-panel-strong"
                    data-testid="workpal-update-modal-snooze"
                    onClick={() => void snoozeUpdate()}
                  >
                    {derived.isRequired
                      ? t('workpalUpdates.prompts.remindLaterShort')
                      : t('workpalUpdates.prompts.remindLater')}
                  </button>
                )}
                {isBlockingModal && (
                  <button
                    type="button"
                    className="rounded-lg border border-border px-3 py-1.5 text-xs text-text hover:bg-panel-strong"
                    onClick={() => {
                      if (window.jiuwenDesktop?.closeWindow) {
                        void window.jiuwenDesktop.closeWindow();
                      }
                    }}
                  >
                    {t('workpalUpdates.prompts.quitApp')}
                  </button>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {canInstallNow && !isBlockingModal && (
                  <button
                    type="button"
                    className="rounded-lg border border-border px-3 py-1.5 text-xs text-text hover:bg-panel-strong"
                    onClick={() => void scheduleInstallOnQuit(!derived.installOnQuitScheduled)}
                  >
                    {derived.installOnQuitScheduled
                      ? t('workpalUpdates.prompts.cancelInstallOnQuit')
                      : t('workpalUpdates.prompts.installOnQuit')}
                  </button>
                )}
                {portalAvailable && (derived.isKylinPackageManager || !directDownloadAvailable) && (
                  <button
                    type="button"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-accent/50 bg-accent/15 px-3.5 py-1.5 text-xs font-semibold text-text hover:bg-accent/25"
                    onClick={() => void (update?.manual_portal_available ? openPortal() : openRecovery())}
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                    {t('workpalUpdates.update.openPortal')}
                  </button>
                )}
                {(canInstallNow || directDownloadAvailable) && (
                  <button
                    type="button"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-accent/50 bg-accent/15 px-4 py-1.5 text-xs font-semibold text-text hover:bg-accent/25"
                    data-testid="workpal-update-modal-primary"
                    onClick={() => void handlePrimaryUpdateAction()}
                  >
                    {canInstallNow ? (
                      <>
                        <RefreshCw className="h-3.5 w-3.5" />
                        {t('workpalUpdates.prompts.restartAndUpdate')}
                      </>
                    ) : (
                      <>
                        <Download className="h-3.5 w-3.5" />
                        {t('workpalUpdates.prompts.downloadAndUpdate')}
                      </>
                    )}
                  </button>
                )}
              </div>
            </footer>
          </div>
        </div>
      )}
    </>
  );
}
