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
  target?: WorkpalUpdateTargetPayload | null;
  manual_portal_available?: unknown;
  download_available?: unknown;
  system_update_available?: unknown;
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
  } | null;
  recovery?: { recommended?: unknown; code?: unknown; guideRef?: unknown };
  capabilities?: { check?: unknown; download?: unknown; install?: unknown };
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function bool(value: unknown): boolean {
  return value === true;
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
      setPayload(next);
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
      await runStateAction(window.jiuwenDesktop?.workpalUpdates?.check);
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
  const attemptWarnings = Array.isArray(attempt?.warnings)
    ? attempt.warnings.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : [];
  const unsignedAdvisory = text(identity.package_type) === 'exe' && (
    text(payload?.signing?.mode) === 'advisory'
    || attemptWarnings.includes('WINDOWS_SIGNATURE_UNVERIFIED')
  );
  const canDownloadDirect = directAvailable && bool(payload?.capabilities?.download) && Boolean(window.jiuwenDesktop?.workpalUpdates?.download);
  const canInstallDirect = attemptStage === 'verified' && attemptId && bool(payload?.capabilities?.install) && Boolean(window.jiuwenDesktop?.workpalUpdates?.install);
  const canCancelDirect = Boolean(attemptId) && ['downloading', 'verified'].includes(attemptStage) && Boolean(window.jiuwenDesktop?.workpalUpdates?.cancel);
  const hasTarget = Boolean(target) && (updateStatus === 'available' || updateStatus === 'required' || updateStatus === 'deferred');
  const deferred = bool(update?.deferred);

  let updateStatusText = '';
  if (updateStatus === 'checking' || checking) updateStatusText = t('workpalUpdates.update.checking');
  else if (updateStatus === 'current') updateStatusText = t('workpalUpdates.update.current');
  else if (updateStatus === 'offline') updateStatusText = t('workpalUpdates.update.offline');
  else if (updateStatus === 'not_checked') updateStatusText = t('workpalUpdates.update.notChecked');
  else if (updateStatus === 'deferred') updateStatusText = t('workpalUpdates.update.deferred');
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

  return (
    <div className="flex-1 min-h-0" data-testid="workpal-updates-panel">
      <div className="card main-panel-card w-full h-full flex flex-col gap-5">
        <div>
          <h2 className="text-lg font-semibold" data-testid="workpal-updates-title">{t('workpalUpdates.title')}</h2>
          <p className="text-sm text-text-muted mt-1" data-testid="workpal-updates-subtitle">{t('workpalUpdates.subtitle')}</p>
        </div>

        {loadError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-error">
            {loadError}
          </div>
        )}
        {actionError && (
          <div className="rounded-xl border border-danger/30 bg-danger/10 px-4 py-3 text-sm text-text" data-testid="workpal-updates-action-error">
            {actionError}
          </div>
        )}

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

        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4" data-testid="workpal-updates-identity">
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="display_version">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.displayVersion')}</div>
            <div className="mt-2 break-all font-semibold text-text" data-testid="workpal-updates-value" data-field="display_version">
              {text(identity.display_version) || '-'}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="build_no">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.buildNo')}</div>
            <div className="mt-2 break-all font-semibold text-text" data-testid="workpal-updates-value" data-field="build_no">
              {buildNoText(identity.build_no)}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="edition">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.edition')}</div>
            <div className="mt-2 break-all font-semibold text-text" data-testid="workpal-updates-value" data-field="edition">
              {editionLabel}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="native_version">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.nativeVersion')}</div>
            <div className="mt-2 break-all font-semibold text-text" data-testid="workpal-updates-value" data-field="native_version">
              {text(identity.native_version) || '-'}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="target_key">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.targetKey')}</div>
            <div className="mt-2 break-all font-mono text-sm text-text" data-testid="workpal-updates-value" data-field="target_key">
              {text(identity.target_key) || '-'}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="package">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.package')}</div>
            <div className="mt-2 break-all font-mono text-sm text-text" data-testid="workpal-updates-value" data-field="package">
              {text(identity.package_type) || '-'} · {text(identity.package_arch) || '-'} · {text(identity.native_arch_tag) || '-'}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="update_method">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.updateMethod')}</div>
            <div className="mt-2 break-all font-mono text-sm text-text" data-testid="workpal-updates-value" data-field="update_method">
              {updateMethod || '-'} · {text(identity.install_scope) || '-'}
            </div>
          </div>
          <div className="rounded-xl border border-border bg-panel-strong/70 px-4 py-3" data-testid="workpal-updates-field" data-field="source">
            <div className="text-xs uppercase tracking-wide text-text-muted">{t('workpalUpdates.fields.source')}</div>
            <div className="mt-2 break-all font-mono text-sm text-text" data-testid="workpal-updates-value" data-field="source">
              {text(identity.source_id) || '-'}
            </div>
          </div>
        </div>

        {showUpdateSection && (
          <div className="rounded-xl border border-border bg-panel-strong/60 p-4" data-testid="workpal-updates-result" data-status={updateStatus || 'idle'}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-sm font-semibold text-text">{t('workpalUpdates.update.title')}</div>
                <p className="mt-1 text-sm text-text-muted" data-testid="workpal-updates-result-text">
                  {loading ? t('common.loading') : updateStatusText || t('workpalUpdates.update.notChecked')}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {canCheck && !offline && (
                  <button
                    type="button"
                    className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong disabled:opacity-50"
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
              <div className="mt-4 rounded-lg border border-border bg-panel-strong/70 p-3" data-testid="workpal-updates-target">
                <div className="text-sm font-medium text-text">
                  {t('workpalUpdates.update.targetTitle')}
                </div>
                <dl className="mt-2 grid gap-2 text-sm sm:grid-cols-2">
                  <div>
                    <dt className="inline text-text-muted">{t('workpalUpdates.update.targetVersion')}: </dt>
                    <dd className="inline font-mono">{text(target?.display_version) || '-'} · {buildNoText(targetBuildNo)}</dd>
                  </div>
                  <div>
                    <dt className="inline text-text-muted">{t('workpalUpdates.update.nativeVersion')}: </dt>
                    <dd className="inline font-mono">{text(target?.native_version) || '-'}</dd>
                  </div>
                  <div>
                    <dt className="inline text-text-muted">{t('workpalUpdates.update.space')}: </dt>
                    <dd className="inline" data-testid="workpal-updates-space">{formatBytes(target?.required_free_bytes)}</dd>
                  </div>
                </dl>
                {text(target?.release_notes) && (
                  <p className="mt-2 whitespace-pre-wrap text-sm text-text" data-testid="workpal-updates-notes">
                    {t('workpalUpdates.update.notes')}: {text(target?.release_notes)}
                  </p>
                )}
                <div className="mt-3 flex flex-wrap gap-2">
                  {manualPortalAvailable && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-open-portal"
                      onClick={() => void runPortalAction(window.jiuwenDesktop?.workpalUpdates?.openPortal)}
                    >
                      {t('workpalUpdates.update.openPortal')}
                    </button>
                  )}
                  {bool(update?.action === 'open_portal') && !deferred && window.jiuwenDesktop?.workpalUpdates?.defer && (
                    <button
                      type="button"
                      className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
                      data-testid="workpal-updates-defer"
                      onClick={() => void runStateAction(window.jiuwenDesktop?.workpalUpdates?.defer)}
                    >
                      {t('workpalUpdates.update.defer')}
                    </button>
                  )}
                </div>
                  {directAvailable && (
                    <>
                      {canDownloadDirect && (
                        <button
                          type="button"
                          className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
                          data-testid="workpal-updates-download"
                          onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.download)}
                        >
                          {t('workpalUpdates.update.download')}
                        </button>
                      )}
                      {canInstallDirect && (
                        <button
                          type="button"
                          className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
                          data-testid="workpal-updates-install"
                          onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.install, attemptId)}
                        >
                          {t('workpalUpdates.update.install')}
                        </button>
                      )}
                      {canCancelDirect && (
                        <button
                          type="button"
                          className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
                          data-testid="workpal-updates-cancel"
                          onClick={() => void handleDirectAction(window.jiuwenDesktop?.workpalUpdates?.cancel, attemptId)}
                        >
                          {t('workpalUpdates.update.cancel')}
                        </button>
                      )}
                    </>
                  )}
                  {directAvailable && (
                    <p className="mt-2 text-xs text-text-muted" data-testid="workpal-updates-direct-note">
                      {t('workpalUpdates.update.directNote')}
                    </p>
                  )}
                {bool(update?.action === 'open_portal') && (
                  <p className="mt-2 text-xs text-text-muted" data-testid="workpal-updates-manual-note">
                    {t('workpalUpdates.update.manualNote')}
                  </p>
                )}
                {bool(update?.action === 'use_package_manager') && (
                  <p className="mt-2 text-xs text-text-muted" data-testid="workpal-updates-system-note">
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
                    className="rounded-lg border border-border px-3 py-1.5 text-sm text-text hover:bg-panel-strong"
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
          </div>
        )}

        <div className="rounded-xl border border-border bg-panel-strong/60 p-4" data-testid="workpal-updates-recovery" data-recommended={recoveryRecommended ? 'true' : 'false'}>
          <div className="text-sm font-semibold text-text">{t('workpalUpdates.recoveryTitle')}</div>
          <p className="mt-2 text-sm text-text-muted">{t('workpalUpdates.recoveryDescription')}</p>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-text">
            <li>{t('workpalUpdates.recoverySteps.officialSource')}</li>
            <li>{t('workpalUpdates.recoverySteps.enterpriseIt')}</li>
            <li>{t('workpalUpdates.recoverySteps.keepData')}</li>
          </ul>
          <div className="mt-3 text-xs text-text-muted" data-testid="workpal-updates-recovery-code">
            {t('workpalUpdates.recoveryCode', { code: recoveryCode })}
          </div>
        </div>

        <div className="rounded-xl border border-border bg-panel-strong/60 px-4 py-3 text-xs text-text-muted" data-testid="workpal-updates-phase-note">
          {t('workpalUpdates.phaseNote')}
        </div>
      </div>
    </div>
  );
}

export default WorkpalUpdatesPanel;
