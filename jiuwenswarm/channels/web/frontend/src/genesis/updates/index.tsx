import { useEffect, useMemo, useState } from 'react';
import {
  ArrowRight,
  Building2,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  HelpCircle,
  Info,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Terminal,
  WifiOff,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../components/ui/Button/Button';
import { Switch } from '../../components/ui/Switch/Switch';
import { GENESIS_APP_TITLE, GENESIS_LOGO_LG_URL } from '../brandConfig';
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

function formatCheckedAt(
  iso: string | null | undefined,
  t: (key: string, opts?: Record<string, unknown>) => string,
): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return '';
  const diffMs = Math.max(0, Date.now() - ts);
  if (diffMs < 60_000) return t('workpalUpdates.checkedAt.justNow');
  const mins = Math.floor(diffMs / 60_000);
  if (mins < 60) return t('workpalUpdates.checkedAt.minutesAgo', { count: mins });
  const hours = Math.floor(mins / 60);
  if (hours < 24) return t('workpalUpdates.checkedAt.hoursAgo', { count: hours });
  try {
    return t('workpalUpdates.checkedAt.date', {
      date: new Date(ts).toLocaleDateString(),
    });
  } catch {
    return '';
  }
}

function resolveFriendlyRecoveryReason(
  code: string,
  identityVerified: boolean,
  t: (key: string) => string,
): string {
  if (!identityVerified || code.startsWith('INSTALL_DESCRIPTION_') || code === 'INSTALL_SIGNATURE_MISSING' || code === 'TRUST_DOMAIN_MISMATCH') {
    return t('workpalUpdates.recoveryReasons.installInfoIncomplete');
  }
  if (code === 'NATIVE_VERSION_CONFLICT') {
    return t('workpalUpdates.recoveryReasons.versionMismatch');
  }
  if (code === 'UPDATE_SERVICE_NOT_CONFIGURED') {
    return t('workpalUpdates.update.notConfigured');
  }
  return t('workpalUpdates.recoveryReasons.default');
}

function resolveFriendlyActionError(
  code: string,
  t: (key: string) => string,
): string {
  if (code === 'OPEN_PORTAL_FAILED') return t('workpalUpdates.errors.openPortalFailed');
  if (code === 'ENTERPRISE_AUTH_REQUIRED' || code === 'NOT_LOGGED_IN' || code === 'TOKEN_EXPIRED') {
    return t('workpalUpdates.errors.authRequired');
  }
  if (code === 'RECHECK_REQUIRED') return t('workpalUpdates.errors.recheckRequired');
  if (code === 'TASKS_ACTIVE') return t('workpalUpdates.prompts.tasksActiveHint');
  if (code === 'ACTION_FAILED') return t('workpalUpdates.errors.actionFailed');
  return t('workpalUpdates.errors.directActionFailed');
}

function formatFriendlyUpdateMethod(
  method: string,
  t: (key: string) => string,
): string {
  if (method === 'direct') return t('workpalUpdates.methods.direct');
  if (method === 'manual_portal') return t('workpalUpdates.methods.manualPortal');
  if (method === 'package_manager') return t('workpalUpdates.methods.packageManager');
  return method || '-';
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
  const clearActionError = useWorkpalUpdatesStore((s) => s.clearActionError);

  const [detailsExpanded, setDetailsExpanded] = useState(false);
  const [manualGuideExpanded, setManualGuideExpanded] = useState(false);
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
  const update = payload?.update;
  const updateStatus = text(update?.status);
  const recoveryCode = text(update?.reason) || text(payload?.recovery?.code) || text(identity?.reason) || '';
  const edition = text(identity?.edition);
  const editionLabel = edition === 'enterprise'
    ? t('workpalUpdates.editions.enterprise')
    : edition === 'personal'
      ? t('workpalUpdates.editions.personal')
      : edition;
  const offline = payload?.network?.online === false || stateCode === 'offline' || updateStatus === 'offline';
  const updateMethod = text(identity?.update_method);
  const fixture = bool(identity?.fixture);
  const target = update?.target ?? null;
  const hasTarget = Boolean(target) && (updateStatus === 'available' || updateStatus === 'required' || updateStatus === 'deferred');
  const canCheck = bool(payload?.capabilities?.check) && Boolean(window.jiuwenDesktop?.workpalUpdates?.check);
  const portalAvailable = bool(payload?.updateService?.portal_available);
  const manualPortalAvailable = bool(update?.manual_portal_available) && Boolean(window.jiuwenDesktop?.workpalUpdates?.openPortal);
  const canOpenRecovery = portalAvailable && Boolean(window.jiuwenDesktop?.workpalUpdates?.openRecovery);
  const directAvailable = bool(update?.download_available);
  const attempt = payload?.attempt ?? null;
  const attemptId = text(attempt?.attempt_id);
  const attemptStage = text(attempt?.stage);
  const attemptProgress = attempt?.progress ?? null;
  const progressPercent = Math.max(0, Math.min(100, num(attemptProgress?.percent)));
  const progressDownloaded = num(attemptProgress?.downloaded);
  const progressTotal = num(attemptProgress?.total);
  const progressSpeed = num(attemptProgress?.speed_bps);
  const canDownloadDirect = directAvailable && attemptStage !== 'downloading' && attemptStage !== 'verified'
    && bool(payload?.capabilities?.download) && Boolean(window.jiuwenDesktop?.workpalUpdates?.download);
  const canInstallDirect = attemptStage === 'verified' && attemptId
    && bool(payload?.capabilities?.install) && Boolean(window.jiuwenDesktop?.workpalUpdates?.install);
  const canCancelDirect = Boolean(attemptId) && ['downloading', 'verified'].includes(attemptStage)
    && Boolean(window.jiuwenDesktop?.workpalUpdates?.cancel);
  const deferred = bool(update?.deferred);
  const deadline = text(update?.deadline);
  const startupHealth = payload?.startupHealth ?? null;
  const startupHealthStage = text(startupHealth?.stage);

  const needsManualInstall = !offline && !hasTarget && (
    !identityVerified
    || updateStatus === 'recovery'
    || (bool(payload?.recovery?.recommended) && updateStatus !== 'current' && updateStatus !== 'not_configured')
  );

  const canToggleAutoDownload = Boolean(
    payload?.capabilities?.download && window.jiuwenDesktop?.workpalUpdates?.setPreferences,
  );

  const resolvedLoadError = loadError === 'UNAVAILABLE'
    ? t('workpalUpdates.errors.unavailable')
    : loadError === 'LOAD_FAILED'
      ? t('workpalUpdates.errors.loadFailed')
      : loadError;

  const resolvedActionError = actionError ? resolveFriendlyActionError(actionError, t) : null;
  const displayVersionText = text(identity?.display_version) || '-';
  const checkedAtText = formatCheckedAt(update?.checked_at, t);

  // Determine the single unified Hero status presentation
  type HeroStatusKind =
    | 'loading'
    | 'checking'
    | 'offline'
    | 'downloading'
    | 'ready'
    | 'available'
    | 'current'
    | 'contact_it'
    | 'wait_window'
    | 'not_configured'
    | 'manual_install'
    | 'idle';

  let heroKind: HeroStatusKind = 'idle';
  if (loading && !payload) {
    heroKind = 'loading';
  } else if (checking || updateStatus === 'checking') {
    heroKind = 'checking';
  } else if (offline) {
    heroKind = 'offline';
  } else if (hasTarget && attemptStage === 'downloading') {
    heroKind = 'downloading';
  } else if (hasTarget && attemptStage === 'verified') {
    heroKind = 'ready';
  } else if (hasTarget) {
    heroKind = 'available';
  } else if (updateStatus === 'current') {
    heroKind = 'current';
  } else if (updateStatus === 'contact_it') {
    heroKind = 'contact_it';
  } else if (updateStatus === 'wait_window') {
    heroKind = 'wait_window';
  } else if (updateStatus === 'not_configured') {
    heroKind = 'not_configured';
  } else if (needsManualInstall) {
    heroKind = 'manual_install';
  } else {
    heroKind = 'idle';
  }

  let heroHeadline = t('workpalUpdates.hero.idleTitle');
  let heroDescription = t('workpalUpdates.hero.idleDesc');

  switch (heroKind) {
    case 'loading':
      heroHeadline = t('common.loading');
      heroDescription = '';
      break;
    case 'checking':
      heroHeadline = t('workpalUpdates.update.checking');
      heroDescription = t('workpalUpdates.hero.checkingDesc');
      break;
    case 'offline':
      heroHeadline = t('workpalUpdates.hero.offlineTitle');
      heroDescription = t('workpalUpdates.hero.offlineDesc');
      break;
    case 'downloading':
      heroHeadline = t('workpalUpdates.prompts.downloadingVersion', { version: text(target?.display_version) || '-' });
      heroDescription = t('workpalUpdates.hero.downloadingDesc');
      break;
    case 'ready':
      heroHeadline = t('workpalUpdates.prompts.readyTitle', { version: text(target?.display_version) || '-' });
      heroDescription = derived.installOnQuitScheduled
        ? t('workpalUpdates.prompts.installOnQuitScheduledHint')
        : t('workpalUpdates.prompts.readyDesc');
      break;
    case 'available':
      heroHeadline = derived.isRequired
        ? t('workpalUpdates.hero.requiredAvailableTitle', { version: text(target?.display_version) || '-' })
        : t('workpalUpdates.prompts.availableTitle', { version: text(target?.display_version) || '-' });
      heroDescription = deferred
        ? t('workpalUpdates.update.deferred')
        : t('workpalUpdates.hero.availableDesc');
      break;
    case 'current':
      heroHeadline = t('workpalUpdates.hero.currentTitle');
      heroDescription = startupHealthStage === 'healthy'
        ? t('workpalUpdates.update.healthHealthy', { version: displayVersionText })
        : checkedAtText
          ? t('workpalUpdates.hero.currentDescWithTime', { time: checkedAtText })
          : t('workpalUpdates.hero.currentDesc');
      break;
    case 'contact_it':
      heroHeadline = t('workpalUpdates.hero.contactItTitle');
      heroDescription = t('workpalUpdates.update.contactIt');
      break;
    case 'wait_window':
      heroHeadline = t('workpalUpdates.hero.waitWindowTitle');
      heroDescription = t('workpalUpdates.update.waitWindow');
      break;
    case 'not_configured':
      heroHeadline = t('workpalUpdates.hero.notConfiguredTitle');
      heroDescription = t('workpalUpdates.update.notConfigured');
      break;
    case 'manual_install':
      heroHeadline = t('workpalUpdates.hero.manualInstallTitle');
      heroDescription = resolveFriendlyRecoveryReason(recoveryCode, identityVerified, t);
      break;
    default:
      heroHeadline = t('workpalUpdates.hero.idleTitle');
      heroDescription = t('workpalUpdates.hero.idleDesc');
      break;
  }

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
      `package: ${text(identity?.package_type) || '-'} / ${text(identity?.package_arch) || '-'} / ${text(identity?.native_arch_tag) || '-'}`,
      `update_method: ${updateMethod || '-'}`,
      `state: ${stateCode}`,
      `recovery_code: ${recoveryCode || '-'}`,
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

  const renderHeroStatusIcon = () => {
    if (heroKind === 'checking' || heroKind === 'loading') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent/10 text-text-link">
          <RefreshCw className="h-5 w-5 animate-spin" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'current' || heroKind === 'ready') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-ok/10 text-ok">
          <CheckCircle2 className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'offline') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-bg-muted text-text-muted">
          <WifiOff className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'contact_it') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-bg-muted text-text-muted">
          <Building2 className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'wait_window') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-bg-muted text-text-muted">
          <Clock className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'available' && derived.isRequired) {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-warn/10 text-warn">
          <ShieldAlert className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'downloading' || heroKind === 'manual_install') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent/10 text-text-link">
          <Download className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    if (heroKind === 'not_configured') {
      return (
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-bg-muted text-text-muted">
          <Info className="h-5 w-5" aria-hidden="true" />
        </span>
      );
    }
    return (
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent/10 text-text-link">
        <Sparkles className="h-5 w-5" aria-hidden="true" />
      </span>
    );
  };

  return (
    <div
      className="flex-1 min-h-0 overflow-y-auto bg-bg px-6 py-10 sm:px-8"
      data-testid="workpal-updates-panel"
    >
      <div className="mx-auto flex w-full max-w-[640px] flex-col gap-5">
        {/* 顶部页面标题（简洁克制） */}
        <div className="flex items-center justify-between gap-3 px-1">
          <h1
            className="text-lg font-semibold tracking-tight text-text-strong"
            data-testid="workpal-updates-title"
          >
            {t('workpalUpdates.title')}
          </h1>
          {fixture && (
            <span
              className="inline-flex items-center rounded-full border border-border bg-bg-muted px-2.5 py-0.5 text-xs font-medium text-text-muted"
              data-testid="workpal-updates-fixture-notice"
            >
              {t('workpalUpdates.fixtureBadge')}
            </span>
          )}
        </div>

        {/* 核心品牌与更新状态主卡 */}
        <section
          className="overflow-hidden rounded-2xl border border-border bg-card shadow-sm"
          data-testid="workpal-updates-state"
          data-state={stateCode}
          data-identity-status={identityStatus}
        >
          {/* 品牌与当前版本 */}
          <div className="flex items-center gap-4 px-6 py-6">
            <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl border border-border bg-bg p-2 shadow-sm">
              <img
                src={GENESIS_LOGO_LG_URL}
                alt={GENESIS_APP_TITLE}
                className="h-10 w-10 object-contain"
              />
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-xl font-bold tracking-tight text-text-strong">
                  {GENESIS_APP_TITLE}
                </h2>
                {editionLabel && (
                  <span
                    className="rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-medium text-text-link"
                    data-testid="workpal-updates-edition-badge"
                  >
                    {editionLabel}
                  </span>
                )}
              </div>
              <p className="mt-1 text-sm text-text-muted" data-testid="workpal-updates-version-summary">
                {displayVersionText === '-'
                  ? t('workpalUpdates.versionUnknown')
                  : t('workpalUpdates.versionLabel', { version: displayVersionText })}
              </p>
            </div>
          </div>

          {/* 统一状态与主操作区 */}
          <div
            className="border-t border-border bg-bg/50 px-6 py-5"
            data-testid="workpal-updates-result"
            data-status={updateStatus || 'idle'}
          >
            {resolvedLoadError ? (
              <div
                className="flex items-start gap-3 text-sm text-text"
                data-testid="workpal-updates-error"
                role="alert"
              >
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-bg-muted text-text-muted">
                  <Info className="h-4 w-4" aria-hidden="true" />
                </span>
                <div className="pt-1.5 leading-relaxed text-text-muted">{resolvedLoadError}</div>
              </div>
            ) : (
              <div className="flex flex-col gap-4">
                <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex items-start gap-3.5 min-w-0">
                    {renderHeroStatusIcon()}
                    <div className="min-w-0 space-y-1 pt-0.5">
                      <div
                        className="text-[15px] font-semibold leading-snug text-text-strong"
                        data-testid="workpal-updates-result-text"
                      >
                        {heroHeadline}
                      </div>
                      {heroDescription && (
                        <p className="text-sm leading-relaxed text-text-muted">
                          {heroDescription}
                        </p>
                      )}
                    </div>
                  </div>

                  {/* 右侧主操作按钮（仅在无目标卡片展开时展示于此，避免按钮重复） */}
                  {!hasTarget && (
                    <div className="flex shrink-0 flex-wrap items-center gap-2 sm:pl-2">
                      {heroKind === 'manual_install' && canOpenRecovery && (
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />}
                          data-testid="workpal-updates-open-recovery"
                          onClick={() => void openRecovery()}
                        >
                          {t('workpalUpdates.update.downloadOfficialInstaller')}
                        </Button>
                      )}
                      {canCheck && !offline && (
                        <Button
                          variant={heroKind === 'manual_install' && canOpenRecovery ? 'secondary' : heroKind === 'current' ? 'secondary' : 'primary'}
                          size="sm"
                          icon={<RefreshCw className={`h-3.5 w-3.5 ${checking ? 'animate-spin' : ''}`} aria-hidden="true" />}
                          data-testid="workpal-updates-check"
                          disabled={checking || loading}
                          onClick={() => void checkForUpdates()}
                        >
                          {checking ? t('workpalUpdates.update.checking') : t('workpalUpdates.update.check')}
                        </Button>
                      )}
                    </div>
                  )}

                  {/* 当有新版本卡片时，右上角提供克制的“重新检查” */}
                  {hasTarget && canCheck && !offline && attemptStage !== 'downloading' && (
                    <div className="flex shrink-0 items-center sm:pl-2">
                      <Button
                        variant="quiet"
                        size="sm"
                        icon={<RefreshCw className={`h-3.5 w-3.5 ${checking ? 'animate-spin' : ''}`} aria-hidden="true" />}
                        data-testid="workpal-updates-check"
                        disabled={checking || loading}
                        onClick={() => void checkForUpdates()}
                      >
                        {checking ? t('workpalUpdates.update.checking') : t('workpalUpdates.update.recheck')}
                      </Button>
                    </div>
                  )}
                </div>

                {/* 仅当重启后健康状态待核实或刚完成健康自检时记录轻反馈节点 */}
                {startupHealthStage === 'healthy' && (
                  <div
                    className="hidden"
                    data-testid="workpal-updates-health"
                    data-health-stage="healthy"
                  />
                )}
                {startupHealthStage === 'uncertain' && (
                  <div
                    className="flex items-center justify-between gap-3 rounded-xl border border-border bg-card px-4 py-3 text-xs text-text-muted"
                    data-testid="workpal-updates-health"
                    data-health-stage="uncertain"
                  >
                    <span>{t('workpalUpdates.update.healthUncertain')}</span>
                    {canOpenRecovery && (
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => void openRecovery()}
                      >
                        {t('workpalUpdates.update.downloadOfficialInstaller')}
                      </Button>
                    )}
                  </div>
                )}

                {/* 操作出错时的柔和单行提示（可关闭，不展示晦涩英文码） */}
                {resolvedActionError && (
                  <div
                    className="flex items-center justify-between gap-2 rounded-xl border border-danger/25 bg-danger/10 px-3.5 py-2.5 text-xs text-text"
                    data-testid="workpal-updates-action-error"
                    role="alert"
                  >
                    <span>{resolvedActionError}</span>
                    <button
                      type="button"
                      className="rounded-md p-1 text-text-muted hover:bg-panel-hover hover:text-text"
                      aria-label={t('common.close')}
                      onClick={clearActionError}
                    >
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                )}

                {/* 仅在需要手动安装时提供按需展开的简洁步骤，避免大块警告 */}
                {heroKind === 'manual_install' && (
                  <div
                    className="pt-1"
                    data-testid="workpal-updates-recovery"
                    data-recommended="true"
                  >
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 text-xs font-medium text-text-link hover:underline"
                      data-testid="workpal-updates-manual-guide-toggle"
                      aria-expanded={manualGuideExpanded}
                      onClick={() => setManualGuideExpanded((v) => !v)}
                    >
                      <HelpCircle className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t('workpalUpdates.manualGuideToggle')}</span>
                      {manualGuideExpanded ? (
                        <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                      ) : (
                        <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                      )}
                    </button>

                    {manualGuideExpanded && (
                      <ol className="mt-3 list-decimal space-y-1.5 rounded-xl border border-border bg-card px-4 py-3.5 pl-8 text-xs leading-relaxed text-text-muted">
                        <li>{t('workpalUpdates.recoverySteps.officialSource')}</li>
                        <li>{t('workpalUpdates.recoverySteps.keepData')}</li>
                        <li>{t('workpalUpdates.recoverySteps.enterpriseIt')}</li>
                      </ol>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </section>

        {/* 有新版本可用 / 下载中 / 待重启时，展示聚焦的更新说明与操作卡 */}
        {hasTarget && (
          <section
            className="overflow-hidden rounded-2xl border border-border bg-card shadow-sm"
            data-testid="workpal-updates-target"
          >
            {/* 版本跃迁头部 */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-6 py-4">
              <div className="flex flex-wrap items-center gap-2">
                <div className="inline-flex items-center gap-1.5 text-sm font-semibold text-text-strong tabular-nums">
                  <span className="text-text-muted font-normal">v{displayVersionText}</span>
                  <ArrowRight className="h-3.5 w-3.5 text-text-muted" aria-hidden="true" />
                  <span>v{text(target?.display_version) || '-'}</span>
                </div>
                {derived.isRequired ? (
                  <span className="rounded-full bg-warn/10 px-2.5 py-0.5 text-xs font-medium text-warn">
                    {t('workpalUpdates.prompts.requiredBadge')}
                  </span>
                ) : !derived.allowSkip ? (
                  <span className="rounded-full bg-accent/10 px-2.5 py-0.5 text-xs font-medium text-text-link">
                    {t('workpalUpdates.prompts.recommendedBadge')}
                  </span>
                ) : null}
                {derived.isSkipped && (
                  <span className="rounded-full bg-bg-muted px-2.5 py-0.5 text-xs text-text-muted">
                    {t('workpalUpdates.prompts.skippedBadge')}
                  </span>
                )}
              </div>

              {target?.required_free_bytes ? (
                <span
                  className="text-xs text-text-muted tabular-nums"
                  data-testid="workpal-updates-space"
                >
                  {t('workpalUpdates.update.packageSize', { size: formatBytes(target.required_free_bytes) })}
                </span>
              ) : null}
            </div>

            <div className="space-y-4 px-6 py-5">
              {/* 截止时间（仅安全强制更新时显示） */}
              {deadline && (
                <div
                  className="inline-flex items-center gap-2 rounded-lg bg-warn/10 px-3 py-1.5 text-xs font-medium text-text"
                  data-testid="workpal-updates-deadline"
                >
                  <Clock className="h-3.5 w-3.5 shrink-0 text-warn" aria-hidden="true" />
                  <span>{t('workpalUpdates.update.deadline', { deadline })}</span>
                </div>
              )}

              {/* 更新内容（What's New） */}
              <div className="space-y-2" data-testid="workpal-updates-notes">
                <h3 className="text-xs font-medium text-text-muted">
                  {t('workpalUpdates.update.notes')}
                </h3>
                {text(target?.release_notes) ? (
                  <div className="rounded-xl border border-border/80 bg-bg/60 px-4 py-3.5">
                    <SafeMarkdownNotes content={text(target?.release_notes)} />
                  </div>
                ) : (
                  <p className="text-sm text-text-muted">{t('workpalUpdates.prompts.noNotes')}</p>
                )}
              </div>

              {/* 龙芯麒麟系统包管理器一键复制命令 */}
              {derived.isKylinPackageManager && (
                <div className="rounded-xl border border-border bg-bg/60 p-3.5">
                  <div className="flex items-center justify-between gap-2 text-xs font-medium text-text">
                    <span className="inline-flex items-center gap-1.5">
                      <Terminal className="h-3.5 w-3.5 text-text-link" aria-hidden="true" />
                      {t('workpalUpdates.prompts.kylinUpgradeTitle')}
                    </span>
                  </div>
                  <div className="mt-2 flex items-center justify-between gap-2 rounded-lg border border-border bg-card px-3 py-2 font-mono text-xs text-text">
                    <code className="truncate">{KYLIN_APT_UPGRADE_CMD}</code>
                    <button
                      type="button"
                      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border px-2 py-1 text-xs text-text-muted transition-colors hover:bg-bg-hover hover:text-text"
                      onClick={handleCopyApt}
                    >
                      {copiedApt ? <Check className="h-3 w-3 text-ok" /> : <Copy className="h-3 w-3" />}
                      {copiedApt ? t('workpalUpdates.prompts.copied') : t('workpalUpdates.prompts.copyCommand')}
                    </button>
                  </div>
                </div>
              )}

              {/* 实时下载进度 */}
              {attemptStage === 'downloading' && (
                <div className="space-y-2 rounded-xl border border-border bg-bg/60 p-4" data-testid="workpal-updates-progress">
                  <div className="flex items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-text">{t('workpalUpdates.update.downloading')}</span>
                    <span className="font-mono text-text-muted tabular-nums">
                      <strong className="font-semibold text-text-strong">{progressPercent}%</strong>
                      {progressTotal > 0 ? ` · ${formatBytes(progressDownloaded)} / ${formatBytes(progressTotal)}` : ''}
                      {progressSpeed > 0 ? ` · ${t('workpalUpdates.update.downloadSpeed', { speed: formatBytes(progressSpeed) })}` : ''}
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-border">
                    <div
                      className="h-full rounded-full bg-accent transition-[width] duration-200"
                      style={{ width: `${progressPercent}%` }}
                    />
                  </div>
                </div>
              )}

              {/* 下载就绪提示 */}
              {attemptStage === 'verified' && (
                <div
                  className="flex items-center gap-2 rounded-xl bg-ok/10 px-3.5 py-2.5 text-xs font-medium text-text"
                  data-testid="workpal-updates-verified-ready"
                >
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-ok" aria-hidden="true" />
                  <span>
                    {derived.installOnQuitScheduled
                      ? t('workpalUpdates.prompts.installOnQuitScheduledHint')
                      : t('workpalUpdates.update.verifiedReady')}
                  </span>
                </div>
              )}

              {/* 运行中任务提醒 */}
              {tasksActiveNotice && (
                <div className="rounded-xl border border-border bg-bg-muted px-3.5 py-2.5 text-xs text-text">
                  {t('workpalUpdates.prompts.tasksActiveHint')}
                </div>
              )}

              {/* 清晰的操作栏 */}
              <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  {directAvailable && canInstallDirect && (
                    <>
                      <Button
                        variant="primary"
                        size="sm"
                        icon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
                        data-testid="workpal-updates-install"
                        onClick={() => void handleInstallClick()}
                      >
                        {t('workpalUpdates.prompts.restartAndUpdate')}
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => void scheduleInstallOnQuit(!derived.installOnQuitScheduled)}
                      >
                        {derived.installOnQuitScheduled
                          ? t('workpalUpdates.prompts.cancelInstallOnQuit')
                          : t('workpalUpdates.prompts.installOnQuit')}
                      </Button>
                    </>
                  )}
                  {directAvailable && canDownloadDirect && (
                    <Button
                      variant="primary"
                      size="sm"
                      icon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                      data-testid="workpal-updates-download"
                      onClick={() => void startDownload()}
                    >
                      {t('workpalUpdates.update.download')}
                    </Button>
                  )}
                  {manualPortalAvailable && (
                    <Button
                      variant="primary"
                      size="sm"
                      icon={<ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />}
                      data-testid="workpal-updates-open-portal"
                      onClick={() => void openPortal()}
                    >
                      {t('workpalUpdates.update.openPortal')}
                    </Button>
                  )}
                  {directAvailable && canCancelDirect && (
                    <Button
                      variant="secondary"
                      size="sm"
                      data-testid="workpal-updates-cancel"
                      onClick={() => void cancelDownload(attemptId)}
                    >
                      {t('workpalUpdates.update.cancel')}
                    </Button>
                  )}
                </div>

                <div className="flex items-center gap-1">
                  {!derived.isDeadlineExpired && !deferred && attemptStage !== 'downloading' && (
                    <Button
                      variant="quiet"
                      size="sm"
                      data-testid="workpal-updates-defer"
                      onClick={() => void snoozeUpdate()}
                    >
                      {t('workpalUpdates.update.defer')}
                    </Button>
                  )}
                  {derived.allowSkip && !derived.isSkipped && window.jiuwenDesktop?.workpalUpdates?.skipVersion && attemptStage !== 'downloading' && (
                    <Button
                      variant="quiet"
                      size="sm"
                      data-testid="workpal-updates-skip"
                      onClick={() => void skipCurrentVersion()}
                    >
                      {t('workpalUpdates.prompts.skipVersion')}
                    </Button>
                  )}
                </div>
              </div>
            </div>
          </section>
        )}

        {/* 偏好设置与系统信息（macOS / Linear 风格分组列表） */}
        <section
          className="overflow-hidden rounded-2xl border border-border bg-card shadow-sm"
          data-testid="workpal-updates-identity"
        >
          {/* 自动下载偏好开关 */}
          {canToggleAutoDownload && (
            <div className="flex items-center justify-between gap-4 border-b border-border px-6 py-4">
              <div className="min-w-0 space-y-0.5">
                <div className="text-sm font-medium text-text-strong">
                  {t('workpalUpdates.preferences.autoDownloadTitle')}
                </div>
                <p className="text-xs text-text-muted">
                  {t('workpalUpdates.preferences.autoDownloadDesc')}
                </p>
              </div>
              <Switch
                checked={derived.autoDownloadEnabled}
                onChange={(checked) => void setAutoDownload(checked)}
                aria-label={t('workpalUpdates.preferences.autoDownloadTitle')}
                data-testid="workpal-updates-auto-download-switch"
              />
            </div>
          )}

          {/* 版本与设备详情（默认折叠，支持一键复制诊断信息给技术支持） */}
          <div className="flex items-center justify-between gap-2 px-6 py-3.5">
            <button
              type="button"
              className="flex flex-1 items-center gap-2 py-0.5 text-left text-sm font-medium text-text transition-colors hover:text-text-strong"
              data-testid="workpal-updates-details-toggle"
              aria-expanded={detailsExpanded}
              onClick={() => setDetailsExpanded((v) => !v)}
            >
              {detailsExpanded ? (
                <ChevronDown className="h-4 w-4 text-text-muted" aria-hidden="true" />
              ) : (
                <ChevronRight className="h-4 w-4 text-text-muted" aria-hidden="true" />
              )}
              <span>{t('workpalUpdates.details.title')}</span>
            </button>
            <Button
              variant="quiet"
              size="sm"
              icon={copiedDiag ? <Check className="h-3.5 w-3.5 text-ok" aria-hidden="true" /> : <Copy className="h-3.5 w-3.5" aria-hidden="true" />}
              data-testid="workpal-updates-copy-diag"
              onClick={handleCopyDiag}
            >
              {copiedDiag ? t('workpalUpdates.prompts.copied') : t('workpalUpdates.prompts.copyDiag')}
            </Button>
          </div>

          {detailsExpanded && (
            <dl
              className="grid gap-x-8 gap-y-3 border-t border-border bg-bg/40 px-6 py-4 text-xs sm:grid-cols-2"
              data-testid="workpal-updates-details-body"
            >
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="display_version">
                <dt className="text-text-muted">{t('workpalUpdates.fields.displayVersion')}</dt>
                <dd className="font-medium text-text-strong tabular-nums" data-testid="workpal-updates-value" data-field="display_version">
                  {displayVersionText}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="build_no">
                <dt className="text-text-muted">{t('workpalUpdates.fields.buildNo')}</dt>
                <dd className="font-mono text-text tabular-nums" data-testid="workpal-updates-value" data-field="build_no">
                  {buildNoText(identity?.build_no)}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="edition">
                <dt className="text-text-muted">{t('workpalUpdates.fields.edition')}</dt>
                <dd className="text-text" data-testid="workpal-updates-value" data-field="edition">
                  {editionLabel || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="update_method">
                <dt className="text-text-muted">{t('workpalUpdates.fields.updateMethod')}</dt>
                <dd className="text-text" data-testid="workpal-updates-value" data-field="update_method">
                  {formatFriendlyUpdateMethod(updateMethod, t)}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="package">
                <dt className="text-text-muted">{t('workpalUpdates.fields.package')}</dt>
                <dd className="font-mono text-text" data-testid="workpal-updates-value" data-field="package">
                  {text(identity?.package_type) || '-'} · {text(identity?.package_arch) || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="native_version">
                <dt className="text-text-muted">{t('workpalUpdates.fields.nativeVersion')}</dt>
                <dd className="font-mono text-text" data-testid="workpal-updates-value" data-field="native_version">
                  {text(identity?.native_version) || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="source">
                <dt className="text-text-muted">{t('workpalUpdates.fields.source')}</dt>
                <dd className="font-mono text-text" data-testid="workpal-updates-value" data-field="source">
                  {text(identity?.source_id) || '-'}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="target_key">
                <dt className="text-text-muted">{t('workpalUpdates.fields.targetKey')}</dt>
                <dd className="truncate font-mono text-text" title={text(identity?.target_key) || '-'} data-testid="workpal-updates-value" data-field="target_key">
                  {text(identity?.target_key) || '-'}
                </dd>
              </div>
              {recoveryCode && (
                <div className="flex items-baseline justify-between gap-3 border-t border-border/60 pt-2 sm:col-span-2" data-testid="workpal-updates-recovery-code">
                  <dt className="text-text-muted">{t('workpalUpdates.fields.diagnosticCode')}</dt>
                  <dd className="font-mono text-text-muted">{recoveryCode}</dd>
                </div>
              )}
            </dl>
          )}
        </section>

        {/* 克制的底部安心说明 */}
        <p className="px-1 text-center text-xs text-text-meta" data-testid="workpal-updates-phase-note">
          {t('workpalUpdates.phaseNote')}
        </p>
      </div>
    </div>
  );
}

export { WorkpalUpdatePrompts } from './WorkpalUpdatePrompts';
export { useWorkpalUpdatesStore, deriveUpdateUiState } from './useWorkpalUpdatesStore';
export default WorkpalUpdatesPanel;
