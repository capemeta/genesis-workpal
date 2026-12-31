import { useEffect, useMemo, useState } from 'react';
import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Terminal,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { SafeMarkdownNotes } from './SafeMarkdownNotes';
import { deriveUpdateUiState, useWorkpalUpdatesStore } from './useWorkpalUpdatesStore';

const KYLIN_APT_UPGRADE_CMD = 'sudo apt update && sudo apt install --only-upgrade workpal';

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function bool(value: unknown): boolean {
  return value === true;
}

function num(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

function buildNoText(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? String(value) : '-';
}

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

export function WorkpalUpdatesPanel() {
  const { t } = useTranslation();
  const payload = useWorkpalUpdatesStore((s) => s.payload);
  const loading = useWorkpalUpdatesStore((s) => s.loading);
  const checking = useWorkpalUpdatesStore((s) => s.checking);
  const loadError = useWorkpalUpdatesStore((s) => s.loadError);
  const actionError = useWorkpalUpdatesStore((s) => s.actionError);
  const init = useWorkpalUpdatesStore((s) => s.init);
  const refreshState = useWorkpalUpdatesStore((s) => s.refreshState);
  const checkForUpdates = useWorkpalUpdatesStore((s) => s.checkForUpdates);
  const startDownload = useWorkpalUpdatesStore((s) => s.startDownload);
  const installVerified = useWorkpalUpdatesStore((s) => s.installVerified);
  const cancelDownload = useWorkpalUpdatesStore((s) => s.cancelDownload);
  const openPortal = useWorkpalUpdatesStore((s) => s.openPortal);
  const openRecovery = useWorkpalUpdatesStore((s) => s.openRecovery);
  const skipCurrentVersion = useWorkpalUpdatesStore((s) => s.skipCurrentVersion);
  const snoozeUpdate = useWorkpalUpdatesStore((s) => s.snoozeUpdate);
  const setAutoDownload = useWorkpalUpdatesStore((s) => s.setAutoDownload);
  const scheduleInstallOnQuit = useWorkpalUpdatesStore((s) => s.scheduleInstallOnQuit);

  const [identityExpanded, setIdentityExpanded] = useState(false);
  const [copiedApt, setCopiedApt] = useState(false);
  const [copiedDiag, setCopiedDiag] = useState(false);
  const [tasksActiveNotice, setTasksActiveNotice] = useState(false);

  useEffect(() => {
    init();
    void refreshState();
  }, [init, refreshState]);

  const derived = useMemo(() => deriveUpdateUiState(payload), [payload]);

  const identity = payload?.identity;
  const identityStatus = text(identity?.status) || 'missing';
  const identityVerified = identityStatus === 'verified';
  const stateCode = text(payload?.state) || (identityVerified ? 'identity_ready' : 'recovery');
  const recoveryCode = text(payload?.recovery?.code) || text(identity?.reason) || 'IDENTITY_UNKNOWN';
  const edition = text(identity?.edition);
  const offline = payload?.network?.online === false || stateCode === 'offline';
  const update = payload?.update;
  const updateStatus = text(update?.status);
  const updateMethod = text(identity?.update_method);
  const fixture = bool(identity?.fixture);
  const recoveryRecommended = bool(payload?.recovery?.recommended) || !identityVerified || offline || updateStatus === 'recovery';
  const target = update?.target ?? null;
  const targetBuildNo = target?.build_no;
  const canCheck = bool(payload?.capabilities?.check) && Boolean(window.jiuwenDesktop?.workpalUpdates?.check);
  const portalAvailable = bool(payload?.updateService?.portal_available);
  const showUpdateSection = canCheck || portalAvailable || (updateStatus && updateStatus !== 'not_configured' && updateStatus !== 'unavailable');
  const manualPortalAvailable = bool(update?.manual_portal_available) && Boolean(window.jiuwenDesktop?.workpalUpdates?.openPortal);
  const directAvailable = bool(update?.download_available);
  const attempt = payload?.attempt ?? null;
  const attemptId = text(attempt?.attempt_id);
  const attemptStage = text(attempt?.stage);
  const attemptProgress = attempt?.progress ?? null;
  const progressPercent = Math.max(0, Math.min(100, num(attemptProgress?.percent)));
  const progressDownloaded = num(attemptProgress?.downloaded);
  const progressTotal = num(attemptProgress?.total);
  const progressSpeed = num(attemptProgress?.speed_bps);
  const unsignedAdvisory = derived.isUnsignedAdvisory;
  const canDownloadDirect = directAvailable && attemptStage !== 'downloading' && attemptStage !== 'verified'
    && bool(payload?.capabilities?.download) && Boolean(window.jiuwenDesktop?.workpalUpdates?.download);
  const canInstallDirect = attemptStage === 'verified' && attemptId
    && bool(payload?.capabilities?.install) && Boolean(window.jiuwenDesktop?.workpalUpdates?.install);
  const canCancelDirect = Boolean(attemptId) && ['downloading', 'verified'].includes(attemptStage)
    && Boolean(window.jiuwenDesktop?.workpalUpdates?.cancel);
  const hasTarget = Boolean(target) && (updateStatus === 'available' || updateStatus === 'required' || updateStatus === 'deferred');
  const deferred = bool(update?.deferred);
  const deadline = text(update?.deadline);
  const startupHealth = payload?.startupHealth ?? null;
  const startupHealthStage = text(startupHealth?.stage);
  const startupHealthBlockers = Array.isArray(startupHealth?.health_blockers)
    ? startupHealth.health_blockers.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [];

  const resolvedLoadError = loadError === 'UNAVAILABLE'
    ? t('workpalUpdates.errors.unavailable')
    : loadError === 'LOAD_FAILED'
      ? t('workpalUpdates.errors.loadFailed')
      : loadError;

  const resolvedActionError = actionError
    ? actionError === 'OPEN_PORTAL_FAILED'
      ? t('workpalUpdates.errors.openPortalFailed', { code: actionError })
      : actionError === 'ACTION_FAILED'
        ? t('workpalUpdates.errors.actionFailed')
        : t('workpalUpdates.errors.directActionFailed', { code: actionError })
    : null;

  let updateStatusText = '';
  if (updateStatus === 'checking' || checking) updateStatusText = t('workpalUpdates.update.checking');
  else if (updateStatus === 'current') updateStatusText = t('workpalUpdates.update.current');
  else if (updateStatus === 'offline') updateStatusText = t('workpalUpdates.update.offline');
  else if (updateStatus === 'not_checked') updateStatusText = t('workpalUpdates.update.notChecked');
  else if (updateStatus === 'deferred') updateStatusText = t('workpalUpdates.update.deferred');
  else if (updateStatus === 'wait_window') updateStatusText = t('workpalUpdates.update.waitWindow');
  else if (updateStatus === 'contact_it') updateStatusText = t('workpalUpdates.update.contactIt');
  else if (hasTarget) updateStatusText = t('workpalUpdates.update.available', { version: text(target?.display_version), build: buildNoText(targetBuildNo) });
  else if (updateStatus === 'recovery') updateStatusText = t('workpalUpdates.update.recovery', { code: text(update?.reason) || recoveryCode });
  else if (updateStatus === 'not_configured') updateStatusText = t('workpalUpdates.update.notConfigured');
  else if (updateStatus === 'unavailable') updateStatusText = t('workpalUpdates.update.unavailable');

  const stateBanner = !identityVerified
    ? t('workpalUpdates.states.recovery', { code: recoveryCode })
    : offline
      ? t('workpalUpdates.states.offline')
      : updateStatus === 'current'
        ? t('workpalUpdates.states.current')
        : t('workpalUpdates.states.identityReady');

  const displayVersionText = text(identity?.display_version) || '-';

  const handleInstallClick = async () => {
    setTasksActiveNotice(false);
    const res = await installVerified(attemptId);
    if (!res.ok && res.reason === 'TASKS_ACTIVE') {
      setTasksActiveNotice(true);
    }
  };

  const handleCopyDiag = () => {
    const diag = [
      `display_version: ${displayVersionText}`,
      `build_no: ${buildNoText(identity?.build_no)}`,
      `native_version: ${text(identity?.native_version) || '-'}`,
      `edition: ${edition || '-'}`,
      `target_key: ${text(identity?.target_key) || '-'}`,
      `update_method: ${updateMethod || '-'}`,
      `state: ${stateCode}`,
      `recovery_code: ${recoveryCode}`,
    ].join('\n');
    void navigator.clipboard?.writeText(diag);
    setCopiedDiag(true);
    window.setTimeout(() => setCopiedDiag(false), 1800);
  };

  const handleCopyApt = () => {
    void navigator.clipboard?.writeText(KYLIN_APT_UPGRADE_CMD);
    setCopiedApt(true);
    window.setTimeout(() => setCopiedApt(false), 1800);
  };

  return (
    <div className="flex-1 min-h-0 overflow-y-auto" data-testid="workpal-updates-panel">
      <div className="card main-panel-card mx-auto flex w-full max-w-4xl flex-col gap-5">
        {/* 页眉 Hero：当前版本焦点 + 一键检查 */}
        <header className="flex flex-col gap-4 border-b border-border pb-5 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-xl font-semibold tracking-tight text-text" data-testid="workpal-updates-title">
                {t('workpalUpdates.title')}
              </h2>
              <span className="rounded-full border border-border bg-panel-strong px-2.5 py-0.5 font-mono text-xs font-medium text-text">
                {displayVersionText === '-' ? '-' : `v${displayVersionText}`} · #{buildNoText(identity?.build_no)}
              </span>
            </div>
            <p className="text-sm text-text-muted" data-testid="workpal-updates-subtitle">
              {t('workpalUpdates.subtitle')}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {canCheck && !offline && (
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-xl border border-accent/40 bg-accent/15 px-3.5 py-2 text-sm font-medium text-text transition-colors hover:bg-accent/25 disabled:opacity-50"
                data-testid="workpal-updates-check"
                disabled={checking || loading}
                onClick={() => void checkForUpdates()}
              >
                <RefreshCw className={`h-3.5 w-3.5 ${checking ? 'animate-spin' : ''}`} aria-hidden="true" />
                {checking ? t('workpalUpdates.update.checking') : t('workpalUpdates.update.check')}
              </button>
            )}
          </div>
        </header>

        {/* 错误与告警通知区 */}
        {resolvedLoadError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-error" role="alert">
            {resolvedLoadError}
          </div>
        )}
        {resolvedActionError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-action-error" role="alert">
            {resolvedActionError}
          </div>
        )}

        {/* 重启健康自检反馈 */}
        {startupHealthStage === 'healthy' && (
          <div
            className="flex items-center gap-2.5 rounded-xl border border-accent/30 bg-accent/10 px-4 py-3 text-sm text-text"
            data-testid="workpal-updates-health"
            data-health-stage="healthy"
          >
            <CheckCircle2 className="h-4 w-4 shrink-0 text-text-link" aria-hidden="true" />
            <span>{t('workpalUpdates.update.healthHealthy', { build: buildNoText(startupHealth?.build_no) })}</span>
          </div>
        )}
        {startupHealthStage === 'uncertain' && (
          <div
            className="flex items-center gap-2.5 rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm text-text"
            data-testid="workpal-updates-health"
            data-health-stage="uncertain"
          >
            <ShieldAlert className="h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
            <span>
              {t('workpalUpdates.update.healthUncertain', {
                blockers: startupHealthBlockers.join(', ') || text(startupHealth?.failure_category) || 'HEALTH_UNKNOWN',
              })}
            </span>
          </div>
        )}

        {/* 主状态横条 */}
        <div
          className={
            updateStatus === 'current'
              ? 'flex items-center gap-2.5 rounded-xl border border-accent/25 bg-panel-strong/70 px-4 py-3 text-sm text-text'
              : !identityVerified
                ? 'flex items-center gap-2.5 rounded-xl border border-warn/40 bg-warn/10 px-4 py-3 text-sm text-text'
                : 'rounded-xl border border-border bg-panel-strong/70 px-4 py-3 text-sm text-text'
          }
          data-testid="workpal-updates-state"
          data-state={stateCode}
          data-identity-status={identityStatus}
        >
          {updateStatus === 'current' ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-text-link" aria-hidden="true" />
          ) : !identityVerified ? (
            <ShieldAlert className="h-4 w-4 shrink-0 text-warn" aria-hidden="true" />
          ) : null}
          <span>{loading ? t('common.loading') : stateBanner}</span>
        </div>

        {fixture && (
          <div className="rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-fixture-notice">
            {t('workpalUpdates.fixtureNotice')}
          </div>
        )}
        {unsignedAdvisory && (
          <div className="rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-unsigned-notice">
            {t('workpalUpdates.unsignedNotice')}
          </div>
        )}

        {/* 更新检查与执行主卡 */}
        {showUpdateSection && (
          <section
            className="rounded-2xl border border-border bg-panel-strong/55 p-5"
            data-testid="workpal-updates-result"
            data-status={updateStatus || 'idle'}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2 text-sm font-semibold text-text">
                  <Sparkles className="h-4 w-4 text-text-link" aria-hidden="true" />
                  <span>{t('workpalUpdates.update.title')}</span>
                  {derived.isSkipped && (
                    <span className="rounded-full border border-border bg-panel px-2 py-0.5 text-[11px] font-normal text-text-muted">
                      {t('workpalUpdates.prompts.skippedBadge')}
                    </span>
                  )}
                </div>
                <p className="text-sm text-text-muted" data-testid="workpal-updates-result-text">
                  {loading ? t('common.loading') : updateStatusText || t('workpalUpdates.update.notChecked')}
                </p>
                {deadline && (
                  <p className="text-xs font-medium text-warn" data-testid="workpal-updates-deadline">
                    {t('workpalUpdates.update.deadline', { deadline })}
                  </p>
                )}
              </div>

              {/* Windows 自动下载偏好开关（默认关闭，不偷跑大包流量） */}
              {payload?.capabilities?.download && window.jiuwenDesktop?.workpalUpdates?.setPreferences && (
                <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-border bg-panel px-3 py-1.5 text-xs text-text-muted">
                  <input
                    type="checkbox"
                    className="rounded border-border"
                    checked={derived.autoDownloadEnabled}
                    onChange={(event) => void setAutoDownload(event.target.checked)}
                  />
                  <span>{t('workpalUpdates.prompts.autoDownloadToggle')}</span>
                </label>
              )}
            </div>

            {hasTarget && (
              <div className="mt-4 rounded-xl border border-border bg-panel p-4" data-testid="workpal-updates-target">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-text">
                      {t('workpalUpdates.update.targetTitle')}
                    </span>
                    {derived.isRequired ? (
                      <span className="rounded-full border border-danger/40 bg-danger/15 px-2 py-0.5 text-[11px] font-semibold text-text">
                        {t('workpalUpdates.prompts.requiredBadge')}
                      </span>
                    ) : !derived.allowSkip ? (
                      <span className="rounded-full border border-accent/40 bg-accent/15 px-2 py-0.5 text-[11px] font-semibold text-text">
                        {t('workpalUpdates.prompts.recommendedBadge')}
                      </span>
                    ) : null}
                  </div>
                  <div className="font-mono text-sm font-semibold text-text">
                    v{text(target?.display_version) || '-'} · #{buildNoText(targetBuildNo)}
                  </div>
                </div>
                <dl className="mt-3 grid gap-2 text-xs text-text-muted sm:grid-cols-3">
                  <div>
                    <dt className="inline">{t('workpalUpdates.update.targetVersion')}: </dt>
                    <dd className="inline font-mono text-text">{text(target?.display_version) || '-'} · {buildNoText(targetBuildNo)}</dd>
                  </div>
                  <div>
                    <dt className="inline">{t('workpalUpdates.update.nativeVersion')}: </dt>
                    <dd className="inline font-mono text-text">{text(target?.native_version) || '-'}</dd>
                  </div>
                  <div>
                    <dt className="inline">{t('workpalUpdates.update.space')}: </dt>
                    <dd className="inline text-text" data-testid="workpal-updates-space">{formatBytes(target?.required_free_bytes)}</dd>
                  </div>
                </dl>

                {text(target?.release_notes) && (
                  <div className="mt-3 rounded-xl border border-border/70 bg-panel-strong/50 px-3.5 py-3 text-sm text-text" data-testid="workpal-updates-notes">
                    <div className="mb-1.5 text-xs font-medium text-text-muted">{t('workpalUpdates.update.notes')}</div>
                    <SafeMarkdownNotes content={text(target?.release_notes)} />
                  </div>
                )}

                {/* 龙芯麒麟 APT 一键升级命令 */}
                {derived.isKylinPackageManager && (
                  <div className="mt-3 rounded-xl border border-border bg-panel-strong/50 p-3">
                    <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text">
                      <span className="inline-flex items-center gap-1.5">
                        <Terminal className="h-3.5 w-3.5 text-text-link" aria-hidden="true" />
                        {t('workpalUpdates.prompts.kylinUpgradeTitle')}
                      </span>
                      <span className="font-mono text-[11px] font-normal text-text-muted">
                        {text(identity?.native_arch_tag) || 'loongarch64'}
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

                {/* 实时下载进度条 */}
                {attemptStage === 'downloading' && (
                  <div className="mt-4 space-y-2" data-testid="workpal-updates-progress">
                    <div className="flex items-center justify-between text-xs text-text-muted">
                      <span>{t('workpalUpdates.update.downloading')}</span>
                      <span className="font-mono text-text">
                        {progressPercent}%
                        {progressTotal > 0 ? ` (${formatBytes(progressDownloaded)} / ${formatBytes(progressTotal)})` : ''}
                        {progressSpeed > 0 ? ` · ${t('workpalUpdates.update.downloadSpeed', { speed: formatBytes(progressSpeed) })}` : ''}
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-border">
                      <div
                        className="h-full rounded-full bg-accent transition-[width] duration-200"
                        style={{ width: `${progressPercent}%` }}
                      />
                    </div>
                  </div>
                )}

                {attemptStage === 'verified' && (
                  <p className="mt-3 text-xs font-medium text-text" data-testid="workpal-updates-verified-ready">
                    {derived.installOnQuitScheduled
                      ? t('workpalUpdates.prompts.installOnQuitScheduledHint')
                      : t('workpalUpdates.update.verifiedReady')}
                  </p>
                )}

                {tasksActiveNotice && (
                  <div className="mt-3 rounded-lg border border-warn/35 bg-warn/10 px-3 py-2 text-xs text-text">
                    {t('workpalUpdates.prompts.tasksActiveHint')}
                  </div>
                )}

                <div className="mt-4 flex flex-wrap gap-2">
                  {manualPortalAvailable && (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                      data-testid="workpal-updates-open-portal"
                      onClick={() => void openPortal()}
                    >
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                      {t('workpalUpdates.update.openPortal')}
                    </button>
                  )}
                  {directAvailable && canDownloadDirect && (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                      data-testid="workpal-updates-download"
                      onClick={() => void startDownload()}
                    >
                      <Download className="h-3.5 w-3.5" aria-hidden="true" />
                      {t('workpalUpdates.update.download')}
                    </button>
                  )}
                  {directAvailable && canInstallDirect && (
                    <>
                      <button
                        type="button"
                        className="inline-flex items-center gap-1.5 rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                        data-testid="workpal-updates-install"
                        onClick={() => void handleInstallClick()}
                      >
                        <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                        {t('workpalUpdates.update.install')}
                      </button>
                      <button
                        type="button"
                        className="rounded-lg border border-border px-3.5 py-1.5 text-sm text-text hover:bg-panel-strong"
                        onClick={() => void scheduleInstallOnQuit(!derived.installOnQuitScheduled)}
                      >
                        {derived.installOnQuitScheduled
                          ? t('workpalUpdates.prompts.cancelInstallOnQuit')
                          : t('workpalUpdates.prompts.installOnQuit')}
                      </button>
                    </>
                  )}
                  {directAvailable && canCancelDirect && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3.5 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-cancel"
                      onClick={() => void cancelDownload(attemptId)}
                    >
                      {t('workpalUpdates.update.cancel')}
                    </button>
                  )}
                  {!derived.isDeadlineExpired && !deferred && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3.5 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-defer"
                      onClick={() => void snoozeUpdate()}
                    >
                      {t('workpalUpdates.update.defer')}
                    </button>
                  )}
                  {derived.allowSkip && !derived.isSkipped && window.jiuwenDesktop?.workpalUpdates?.skipVersion && (
                    <button
                      type="button"
                      className="rounded-lg px-3 py-1.5 text-sm text-text-muted hover:bg-panel-strong hover:text-text"
                      data-testid="workpal-updates-skip"
                      onClick={() => void skipCurrentVersion()}
                    >
                      {t('workpalUpdates.prompts.skipVersion')}
                    </button>
                  )}
                </div>

                {directAvailable && (
                  <p className="mt-3 text-xs text-text-muted" data-testid="workpal-updates-direct-note">
                    {t('workpalUpdates.update.directNote')}
                  </p>
                )}
                {bool(update?.action === 'open_portal') && (
                  <p className="mt-3 text-xs text-text-muted" data-testid="workpal-updates-manual-note">
                    {t('workpalUpdates.update.manualNote')}
                  </p>
                )}
                {bool(update?.action === 'use_package_manager') && (
                  <p className="mt-3 text-xs text-text-muted" data-testid="workpal-updates-system-note">
                    {t('workpalUpdates.update.systemNote')}
                  </p>
                )}
              </div>
            )}

            {(updateStatus === 'recovery' || (recoveryRecommended && portalAvailable && updateStatus !== 'current')) && (
              <div className="mt-3 flex flex-wrap items-center gap-2" data-testid="workpal-updates-recovery-actions">
                {portalAvailable && window.jiuwenDesktop?.workpalUpdates?.openRecovery && (
                  <button
                    type="button"
                    className="rounded-lg border border-border px-3.5 py-1.5 text-sm font-medium text-text hover:bg-panel-strong"
                    data-testid="workpal-updates-open-recovery"
                    onClick={() => void openRecovery()}
                  >
                    {t('workpalUpdates.update.openRecovery')}
                  </button>
                )}
              </div>
            )}

            {updateStatus === 'current' && (
              <p className="mt-2 text-xs text-text-muted" data-testid="workpal-updates-current-note">
                {t('workpalUpdates.update.currentNote')}
              </p>
            )}
          </section>
        )}

        {/* 可折叠的本机安装身份与更新通道规格表 */}
        <section className="rounded-2xl border border-border bg-panel-strong/45" data-testid="workpal-updates-identity">
          <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-3.5">
            <button
              type="button"
              className="flex flex-1 items-center gap-2 text-left"
              onClick={() => setIdentityExpanded((v) => !v)}
              aria-expanded={identityExpanded || !identityVerified}
            >
              {identityExpanded || !identityVerified ? (
                <ChevronDown className="h-4 w-4 text-text-muted" aria-hidden="true" />
              ) : (
                <ChevronRight className="h-4 w-4 text-text-muted" aria-hidden="true" />
              )}
              <h3 className="text-sm font-semibold text-text">{t('workpalUpdates.update.identitySectionTitle')}</h3>
              {!identityExpanded && identityVerified && (
                <span className="ml-2 truncate font-mono text-xs text-text-muted">
                  {text(identity?.package_type) || '-'} · {text(identity?.package_arch) || '-'} · {updateMethod || '-'}
                </span>
              )}
            </button>
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-panel px-2.5 py-1 text-xs text-text-muted hover:text-text"
              onClick={handleCopyDiag}
            >
              {copiedDiag ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
              {copiedDiag ? t('workpalUpdates.prompts.copied') : t('workpalUpdates.prompts.copyDiag')}
            </button>
          </div>

          {(identityExpanded || !identityVerified) && (
            <dl className="grid gap-x-6 gap-y-3 border-t border-border/70 px-5 py-4 text-sm sm:grid-cols-2">
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="display_version">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.displayVersion')}</dt>
                <dd className="font-semibold text-text" data-testid="workpal-updates-value" data-field="display_version">{displayVersionText}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="build_no">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.buildNo')}</dt>
                <dd className="font-mono font-semibold text-text" data-testid="workpal-updates-value" data-field="build_no">{buildNoText(identity?.build_no)}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="native_version">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.nativeVersion')}</dt>
                <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="native_version">{text(identity?.native_version) || '-'}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="target_key">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.targetKey')}</dt>
                <dd className="break-all font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="target_key">{text(identity?.target_key) || '-'}</dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="package">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.package')}</dt>
                <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="package">
                  {text(identity?.package_type) || '-'} · {text(identity?.package_arch) || '-'} · {text(identity?.native_arch_tag) || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="update_method">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.updateMethod')}</dt>
                <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="update_method">
                  {updateMethod || '-'} · {text(identity?.install_scope) || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="source">
                <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.source')}</dt>
                <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="source">{text(identity?.source_id) || '-'}</dd>
              </div>
            </dl>
          )}
        </section>

        {/* 恢复指引区：异常时强调边框，正常时保持静默参考 */}
        <section
          className={
            recoveryRecommended
              ? 'rounded-2xl border border-warn/40 bg-warn/10 p-4'
              : 'rounded-2xl border border-border bg-panel-strong/35 p-4'
          }
          data-testid="workpal-updates-recovery"
          data-recommended={recoveryRecommended ? 'true' : 'false'}
        >
          <div className="text-sm font-semibold text-text">{t('workpalUpdates.recoveryTitle')}</div>
          <p className="mt-1.5 text-sm text-text-muted">{t('workpalUpdates.recoveryDescription')}</p>
          <ul className="mt-2.5 list-disc space-y-1 pl-5 text-sm text-text">
            <li>{t('workpalUpdates.recoverySteps.officialSource')}</li>
            <li>{t('workpalUpdates.recoverySteps.enterpriseIt')}</li>
            <li>{t('workpalUpdates.recoverySteps.keepData')}</li>
          </ul>
          <div className="mt-3 text-xs text-text-muted" data-testid="workpal-updates-recovery-code">
            {t('workpalUpdates.recoveryCode', { code: recoveryCode })}
          </div>
        </section>

        <div className="text-xs text-text-muted" data-testid="workpal-updates-phase-note">
          {t('workpalUpdates.phaseNote')}
        </div>
      </div>
    </div>
  );
}

export { WorkpalUpdatePrompts } from './WorkpalUpdatePrompts';
export { useWorkpalUpdatesStore, deriveUpdateUiState } from './useWorkpalUpdatesStore';
export default WorkpalUpdatesPanel;
