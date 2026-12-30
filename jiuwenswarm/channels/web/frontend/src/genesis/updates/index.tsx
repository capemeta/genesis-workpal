import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

interface WorkpalIdentityPayload {
  status?: unknown;
  product?: unknown;
  is_workpal?: unknown;
  reason?: unknown;
  edition?: unknown;
  series?: unknown;
  target_key?: unknown;
  app_id?: unknown;
  build_no?: unknown;
  display_version?: unknown;
  native_version?: unknown;
  package_type?: unknown;
  package_arch?: unknown;
  native_arch_tag?: unknown;
  install_scope?: unknown;
  update_method?: unknown;
  source_id?: unknown;
  trust_domain?: unknown;
  fixture?: unknown;
}

interface WorkpalUpdateTargetPayload {
  target_key?: unknown;
  build_no?: unknown;
  display_version?: unknown;
  native_version?: unknown;
  release_notes?: unknown;
  required_free_bytes?: unknown;
}

interface WorkpalUpdatePayload {
  status?: unknown;
  decision?: unknown;
  action?: unknown;
  reason?: unknown;
  current?: unknown;
  checked_at?: unknown;
  deferred?: unknown;
  deadline?: unknown;
  next_check_seconds?: unknown;
  target?: WorkpalUpdateTargetPayload | null;
  manual_portal_available?: unknown;
  download_available?: unknown;
  system_update_available?: unknown;
}

interface WorkpalProgressPayload {
  downloaded?: unknown;
  total?: unknown;
  percent?: unknown;
  speed_bps?: unknown;
}

interface WorkpalStartupHealthPayload {
  attempt_id?: unknown;
  stage?: unknown;
  failure_category?: unknown;
  health_blockers?: unknown;
  build_no?: unknown;
}

interface WorkpalUpdatesStatePayload {
  schemaVersion?: unknown;
  product?: unknown;
  state?: unknown;
  isWorkpal?: unknown;
  identity?: WorkpalIdentityPayload;
  network?: { online?: unknown };
  updateService?: { available?: unknown; reason?: unknown; portal_available?: unknown };
  update?: WorkpalUpdatePayload;
  signing?: { mode?: unknown; require_signature?: unknown; expected_publisher?: unknown } | null;
  attempt?: {
    attempt_id?: unknown;
    stage?: unknown;
    failure_category?: unknown;
    signature_status?: unknown;
    warnings?: unknown;
    progress?: WorkpalProgressPayload | null;
  } | null;
  startupHealth?: WorkpalStartupHealthPayload | null;
  recovery?: { recommended?: unknown; code?: unknown; guideRef?: unknown };
  capabilities?: { check?: unknown; download?: unknown; install?: unknown };
}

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
  const [payload, setPayload] = useState<WorkpalUpdatesStatePayload | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);

  const loadState = useCallback(async () => {
    const api = window.jiuwenDesktop?.workpalUpdates;
    if (!api?.getState) {
      setPayload(null);
      setLoadError(t('workpalUpdates.errors.unavailable'));
      setLoading(false);
      return;
    }
    try {
      const next = await api.getState();
      setPayload(next as WorkpalUpdatesStatePayload);
      setLoadError(null);
    } catch (error) {
      setPayload(null);
      setLoadError(error instanceof Error ? error.message : t('workpalUpdates.errors.loadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    setLoading(true);
    void loadState();
    const api = window.jiuwenDesktop?.workpalUpdates as
      | (typeof window.jiuwenDesktop.workpalUpdates & {
          onStateChanged?: (cb: (state: WorkpalUpdatesStatePayload) => void) => () => void;
        })
      | undefined;
    if (!api?.onStateChanged) return undefined;
    return api.onStateChanged(next => {
      if (next && typeof next === 'object') {
        setPayload(next);
        setLoadError(null);
        setLoading(false);
      }
    });
  }, [loadState]);

  const runStateAction = useCallback(async (action: (() => Promise<WorkpalUpdatesStatePayload>) | undefined) => {
    if (!action) return;
    setActionError(null);
    try {
      const next = await action();
      if (next && typeof next === 'object') setPayload(next);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t('workpalUpdates.errors.actionFailed'));
    }
  }, [t]);

  const runPortalAction = useCallback(async (action: (() => Promise<{ ok?: unknown; reason?: unknown }>) | undefined) => {
    if (!action) return;
    setActionError(null);
    try {
      const result = await action();
      if (result && result.ok !== true) {
        setActionError(t('workpalUpdates.errors.openPortalFailed', { code: text(result.reason) || 'UNKNOWN' }));
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t('workpalUpdates.errors.openPortalFailed', { code: 'UNKNOWN' }));
    }
  }, [t]);

  const handleDirectAction = useCallback(async (
    action: ((...args: string[]) => Promise<{ ok?: unknown; reason?: unknown; state?: WorkpalUpdatesStatePayload }>) | undefined,
    ...args: string[]
  ) => {
    if (!action) return;
    setActionError(null);
    try {
      const result = await action(...args);
      if (result?.state && typeof result.state === 'object') setPayload(result.state);
      if (result && result.ok !== true) {
        setActionError(t('workpalUpdates.errors.directActionFailed', { code: text(result.reason) || 'UNKNOWN' }));
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t('workpalUpdates.errors.directActionFailed', { code: 'UNKNOWN' }));
    }
  }, [t]);

  const handleCheck = useCallback(async () => {
    setChecking(true);
    try {
      await runStateAction(window.jiuwenDesktop?.workpalUpdates?.check as (() => Promise<WorkpalUpdatesStatePayload>) | undefined);
    } finally {
      setChecking(false);
    }
  }, [runStateAction]);

  const identity = payload?.identity ?? {};
  const identityStatus = text(identity.status) || 'missing';
  const identityVerified = identityStatus === 'verified';
  const stateCode = text(payload?.state) || (identityVerified ? 'identity_ready' : 'recovery');
  const recoveryCode = text(payload?.recovery?.code) || text(identity.reason) || 'IDENTITY_UNKNOWN';
  const edition = text(identity.edition);
  const editionLabel = edition
    ? t(`workpalUpdates.editions.${edition}`, { defaultValue: edition })
    : '-';
  const online = payload?.network?.online;
  const offline = online === false;
  const update = payload?.update;
  const updateStatus = text(update?.status);
  const updateMethod = text(identity.update_method);
  const fixture = bool(identity.fixture);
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
  const attemptWarnings = Array.isArray(attempt?.warnings)
    ? attempt.warnings.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [];
  const unsignedAdvisory = text(identity.package_type) === 'exe' && (
    text(payload?.signing?.mode) === 'advisory'
    || attemptWarnings.includes('WINDOWS_SIGNATURE_UNVERIFIED')
  );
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

  const displayVersionText = text(identity.display_version) || '-';

  return (
    <div className="flex-1 min-h-0 overflow-y-auto" data-testid="workpal-updates-panel">
      <div className="card main-panel-card mx-auto flex w-full max-w-4xl flex-col gap-6">
        {/* 页眉：当前版本核心焦点 */}
        <header className="flex flex-col gap-3 border-b border-border pb-5 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 className="text-xl font-semibold tracking-tight text-text" data-testid="workpal-updates-title">
              {t('workpalUpdates.title')}
            </h2>
            <p className="mt-1 text-sm text-text-muted" data-testid="workpal-updates-subtitle">
              {t('workpalUpdates.subtitle')}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="rounded-md border border-border bg-panel-strong px-2.5 py-1 font-mono font-medium text-text">
              {displayVersionText === '-' ? '-' : `v${displayVersionText}`} · #{buildNoText(identity.build_no)}
            </span>
            <span className="rounded-md border border-border bg-panel-strong px-2.5 py-1 font-medium text-text-muted">
              {editionLabel}
            </span>
          </div>
        </header>

        {/* 错误与告警通知区 */}
        {loadError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-error" role="alert">
            {loadError}
          </div>
        )}
        {actionError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-action-error" role="alert">
            {actionError}
          </div>
        )}

        {/* 重启健康自检反馈 */}
        {startupHealthStage === 'healthy' && (
          <div
            className="rounded-xl border border-border bg-panel-strong px-4 py-3 text-sm text-text"
            data-testid="workpal-updates-health"
            data-health-stage="healthy"
          >
            {t('workpalUpdates.update.healthHealthy', { build: buildNoText(startupHealth?.build_no) })}
          </div>
        )}
        {startupHealthStage === 'uncertain' && (
          <div
            className="rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm text-text"
            data-testid="workpal-updates-health"
            data-health-stage="uncertain"
          >
            {t('workpalUpdates.update.healthUncertain', {
              blockers: startupHealthBlockers.join(', ') || text(startupHealth?.failure_category) || 'HEALTH_UNKNOWN',
            })}
          </div>
        )}

        {/* 主状态横条 */}
        <div
          className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3 text-sm text-text"
          data-testid="workpal-updates-state"
          data-state={stateCode}
          data-identity-status={identityStatus}
        >
          {loading ? t('common.loading') : stateBanner}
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
            className="rounded-xl border border-border bg-panel-strong/60 p-5"
            data-testid="workpal-updates-result"
            data-status={updateStatus || 'idle'}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="text-sm font-semibold text-text">{t('workpalUpdates.update.title')}</div>
                <p className="text-sm text-text-muted" data-testid="workpal-updates-result-text">
                  {loading ? t('common.loading') : updateStatusText || t('workpalUpdates.update.notChecked')}
                </p>
                {deadline && (
                  <p className="text-xs text-warn" data-testid="workpal-updates-deadline">
                    {t('workpalUpdates.update.deadline', { deadline })}
                  </p>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                {canCheck && !offline && (
                  <button
                    type="button"
                    className="rounded-lg border border-border bg-panel-strong px-3.5 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/10 disabled:opacity-50"
                    data-testid="workpal-updates-check"
                    disabled={checking || loading}
                    onClick={() => void handleCheck()}
                  >
                    {checking ? t('workpalUpdates.update.checking') : t('workpalUpdates.update.check')}
                  </button>
                )}
              </div>
            </div>

            {hasTarget && (
              <div className="mt-4 rounded-xl border border-border bg-panel-strong p-4" data-testid="workpal-updates-target">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="text-sm font-semibold text-text">
                    {t('workpalUpdates.update.targetTitle')}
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
                  <div className="mt-3 rounded-lg border border-border/70 bg-panel-strong/50 px-3 py-2.5 text-sm text-text" data-testid="workpal-updates-notes">
                    <div className="text-xs font-medium text-text-muted">{t('workpalUpdates.update.notes')}</div>
                    <p className="mt-1 whitespace-pre-wrap">{text(target?.release_notes)}</p>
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
                    {t('workpalUpdates.update.verifiedReady')}
                  </p>
                )}

                <div className="mt-4 flex flex-wrap gap-2">
                  {manualPortalAvailable && (
                    <button
                      type="button"
                      className="rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                      data-testid="workpal-updates-open-portal"
                      onClick={() => void runPortalAction(window.jiuwenDesktop?.workpalUpdates?.openPortal)}
                    >
                      {t('workpalUpdates.update.openPortal')}
                    </button>
                  )}
                  {bool(update?.action === 'open_portal') && !deferred && window.jiuwenDesktop?.workpalUpdates?.defer && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3.5 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-defer"
                      onClick={() => void runStateAction(window.jiuwenDesktop?.workpalUpdates?.defer as (() => Promise<WorkpalUpdatesStatePayload>) | undefined)}
                    >
                      {t('workpalUpdates.update.defer')}
                    </button>
                  )}
                  {directAvailable && canDownloadDirect && (
                    <button
                      type="button"
                      className="rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                      data-testid="workpal-updates-download"
                      onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.download as ((...args: string[]) => Promise<{ ok?: unknown; reason?: unknown; state?: WorkpalUpdatesStatePayload }>) | undefined)}
                    >
                      {t('workpalUpdates.update.download')}
                    </button>
                  )}
                  {directAvailable && canInstallDirect && (
                    <button
                      type="button"
                      className="rounded-lg border border-accent/40 bg-accent/15 px-4 py-1.5 text-sm font-medium text-text transition-colors hover:bg-accent/25"
                      data-testid="workpal-updates-install"
                      onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.install as ((...args: string[]) => Promise<{ ok?: unknown; reason?: unknown; state?: WorkpalUpdatesStatePayload }>) | undefined, attemptId)}
                    >
                      {t('workpalUpdates.update.install')}
                    </button>
                  )}
                  {directAvailable && canCancelDirect && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3.5 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-cancel"
                      onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.cancel as ((...args: string[]) => Promise<{ ok?: unknown; reason?: unknown; state?: WorkpalUpdatesStatePayload }>) | undefined, attemptId)}
                    >
                      {t('workpalUpdates.update.cancel')}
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
                    onClick={() => void runPortalAction(window.jiuwenDesktop?.workpalUpdates?.openRecovery)}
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

        {/* 紧凑结构化安装身份规格表（替代 8 个同质堆砌盒子） */}
        <section className="rounded-xl border border-border bg-panel-strong/50 p-5" data-testid="workpal-updates-identity">
          <h3 className="text-sm font-semibold text-text">{t('workpalUpdates.update.identitySectionTitle')}</h3>
          <dl className="mt-3 grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="display_version">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.displayVersion')}</dt>
              <dd className="font-semibold text-text" data-testid="workpal-updates-value" data-field="display_version">{displayVersionText}</dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="build_no">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.buildNo')}</dt>
              <dd className="font-mono font-semibold text-text" data-testid="workpal-updates-value" data-field="build_no">{buildNoText(identity.build_no)}</dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="edition">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.edition')}</dt>
              <dd className="font-medium text-text" data-testid="workpal-updates-value" data-field="edition">{editionLabel}</dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="native_version">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.nativeVersion')}</dt>
              <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="native_version">{text(identity.native_version) || '-'}</dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="target_key">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.targetKey')}</dt>
              <dd className="break-all font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="target_key">{text(identity.target_key) || '-'}</dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2" data-testid="workpal-updates-field" data-field="package">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.package')}</dt>
              <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="package">
                {text(identity.package_type) || '-'} · {text(identity.package_arch) || '-'} · {text(identity.native_arch_tag) || '-'}
              </dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="update_method">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.updateMethod')}</dt>
              <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="update_method">
                {updateMethod || '-'} · {text(identity.install_scope) || '-'}
              </dd>
            </div>
            <div className="flex items-baseline justify-between gap-3 pb-1" data-testid="workpal-updates-field" data-field="source">
              <dt className="text-xs text-text-muted">{t('workpalUpdates.fields.source')}</dt>
              <dd className="font-mono text-xs text-text" data-testid="workpal-updates-value" data-field="source">{text(identity.source_id) || '-'}</dd>
            </div>
          </dl>
        </section>

        {/* 恢复指引区：异常时强调边框，正常时保持静默参考 */}
        <section
          className={
            recoveryRecommended
              ? 'rounded-xl border border-warn/40 bg-warn/10 p-4'
              : 'rounded-xl border border-border bg-panel-strong/40 p-4'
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

export default WorkpalUpdatesPanel;
