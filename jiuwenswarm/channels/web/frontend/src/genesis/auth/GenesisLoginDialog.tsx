import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  ExternalLink,
  Info,
  Loader2,
  Lock,
  Pencil,
  RefreshCw,
  RotateCcw,
  ServerCog,
  ShieldCheck,
  WifiOff,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { GENESIS_LOGO_URL } from '../brandConfig';
import { useDeveloperModeEnabled } from '../developerMode';
import { useGovernanceStatus } from '../governance/governanceStatus';
import { deriveEffectiveAccountState } from './effectiveAuthState';
import type {
  GenesisAuthConfigEditableKey,
  GenesisAuthConfigFieldSource,
  GenesisAuthErrorInfo,
} from './genesisAuthApi';
import {
  buildDiagnosticSnapshotText,
  computeDirtyConfigUpdates,
  extractEndpointDisplay,
  isLoopbackEndpoint,
  type GenesisAuthConfigDraft,
} from './genesisAuthConfigModel';
import { useGenesisAuthStore } from './useGenesisAuthStore';
import './GenesisLoginDialog.css';

const CORE_ENDPOINT_KEYS: readonly GenesisAuthConfigEditableKey[] = [
  'base_url',
  'auth_issuer',
  'platform_base_url',
];

function getErrorTone(code: string): 'info' | 'warning' | 'danger' {
  if (code === 'USER_CANCELLED') return 'info';
  if (
    code === 'AUTH_UNREACHABLE' ||
    code === 'AUTH_TIMEOUT' ||
    code === 'AUTH_SERVER_ERROR' ||
    code === 'LOCAL_NETWORK_ERROR' ||
    code === 'LOCAL_SERVICE_UNAVAILABLE' ||
    code === 'AUTH_BRIDGE_UNAVAILABLE'
  ) {
    return 'warning';
  }
  return 'danger';
}

function renderErrorIcon(code: string) {
  if (code === 'USER_CANCELLED') {
    return <Info size={18} strokeWidth={1.9} aria-hidden />;
  }
  if (
    code === 'AUTH_UNREACHABLE' ||
    code === 'AUTH_TIMEOUT' ||
    code === 'LOCAL_NETWORK_ERROR' ||
    code === 'LOCAL_SERVICE_UNAVAILABLE' ||
    code === 'AUTH_BRIDGE_UNAVAILABLE'
  ) {
    return <WifiOff size={18} strokeWidth={1.9} aria-hidden />;
  }
  return <AlertCircle size={18} strokeWidth={1.9} aria-hidden />;
}

export function GenesisLoginDialog() {
  const { t } = useTranslation();
  const developerModeEnabled = useDeveloperModeEnabled();
  const governanceStatus = useGovernanceStatus();
  const open = useGenesisAuthStore((s) => s.loginDialogOpen);
  const tab = useGenesisAuthStore((s) => s.loginDialogTab);
  const setTab = useGenesisAuthStore((s) => s.setLoginDialogTab);
  const close = useGenesisAuthStore((s) => s.closeLoginDialog);
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const status = useGenesisAuthStore((s) => s.status);
  const session = useGenesisAuthStore((s) => s.session);
  const config = useGenesisAuthStore((s) => s.config);
  const error = useGenesisAuthStore((s) => s.error);
  const loginPhase = useGenesisAuthStore((s) => s.loginPhase);
  const activeAuthorizeUrl = useGenesisAuthStore((s) => s.activeAuthorizeUrl);
  const popupBlocked = useGenesisAuthStore((s) => s.popupBlocked);
  const probeLoading = useGenesisAuthStore((s) => s.probeLoading);
  const probeResult = useGenesisAuthStore((s) => s.probeResult);
  const configSaving = useGenesisAuthStore((s) => s.configSaving);
  const startLogin = useGenesisAuthStore((s) => s.startLogin);
  const reopenAuthorizeUrl = useGenesisAuthStore((s) => s.reopenAuthorizeUrl);
  const cancelLogin = useGenesisAuthStore((s) => s.cancelLogin);
  const saveConfig = useGenesisAuthStore((s) => s.saveConfig);
  const resetConfig = useGenesisAuthStore((s) => s.resetConfig);
  const probeConnectivity = useGenesisAuthStore((s) => s.probeConnectivity);

  const [baseUrl, setBaseUrl] = useState('');
  const [authIssuer, setAuthIssuer] = useState('');
  const [platformBaseUrl, setPlatformBaseUrl] = useState('');
  const [assistantWebUrl, setAssistantWebUrl] = useState('');
  const [studioWebUrl, setStudioWebUrl] = useState('');
  const [adminWebUrl, setAdminWebUrl] = useState('');
  const [portalWebUrl, setPortalWebUrl] = useState('');
  const [clientId, setClientId] = useState('');
  const [scopes, setScopes] = useState('');
  const [redirectUri, setRedirectUri] = useState('');
  const [copiedRedirect, setCopiedRedirect] = useState(false);
  const [copiedDiagnostics, setCopiedDiagnostics] = useState(false);
  const [savedNotice, setSavedNotice] = useState<'saved' | 'reset' | null>(null);
  const [detailExpanded, setDetailExpanded] = useState(false);
  const [advancedOidcOpen, setAdvancedOidcOpen] = useState(false);
  const [protocolFieldsUnlocked, setProtocolFieldsUnlocked] = useState(false);
  const [standardEndpointOpen, setStandardEndpointOpen] = useState(false);

  const configLocked = Boolean(config?.config_locked);
  const hasLocalOverrides = Boolean(config?.has_local_overrides);
  const hasPackagedEnv = Boolean(config?.has_packaged_env);

  useEffect(() => {
    if (!config) return;
    setBaseUrl(config.base_url ?? '');
    setAuthIssuer(config.auth_issuer);
    setPlatformBaseUrl(config.platform_base_url);
    setAssistantWebUrl(config.assistant_web_url);
    setStudioWebUrl(config.studio_web_url);
    setAdminWebUrl(config.admin_web_url ?? '');
    setPortalWebUrl(config.portal_web_url ?? '');
    setClientId(config.client_id);
    setScopes(config.scopes);
    setRedirectUri(config.redirect_uri);
  }, [config, open]);

  useEffect(() => {
    if (!open) {
      setSavedNotice(null);
      setCopiedDiagnostics(false);
      setCopiedRedirect(false);
      setProtocolFieldsUnlocked(false);
      setStandardEndpointOpen(false);
      setAdvancedOidcOpen(false);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const isConnErr =
      error?.code === 'AUTH_UNREACHABLE' ||
      error?.code === 'AUTH_TIMEOUT' ||
      error?.code === 'DISCOVERY_FAILED';
    const isOidcErr = error?.code === 'INVALID_CLIENT_OR_REDIRECT';
    if (isConnErr) {
      setStandardEndpointOpen(true);
    }
    if (isOidcErr) {
      setAdvancedOidcOpen(true);
    }
  }, [open, error?.code]);

  useEffect(() => {
    setDetailExpanded(false);
  }, [error]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, close]);

  const draft: GenesisAuthConfigDraft = useMemo(
    () => ({
      base_url: baseUrl,
      auth_issuer: authIssuer,
      platform_base_url: platformBaseUrl,
      assistant_web_url: assistantWebUrl,
      studio_web_url: studioWebUrl,
      admin_web_url: adminWebUrl,
      portal_web_url: portalWebUrl,
      client_id: clientId,
      scopes,
      redirect_uri: redirectUri,
    }),
    [
      baseUrl,
      authIssuer,
      platformBaseUrl,
      assistantWebUrl,
      studioWebUrl,
      adminWebUrl,
      portalWebUrl,
      clientId,
      scopes,
      redirectUri,
    ],
  );

  const dirtyUpdates = useMemo(
    () =>
      computeDirtyConfigUpdates(
        draft,
        config,
        developerModeEnabled ? undefined : CORE_ENDPOINT_KEYS,
      ),
    [draft, config, developerModeEnabled],
  );
  const hasDirtyChanges = Object.keys(dirtyUpdates).length > 0;

  if (!open || typeof document === 'undefined') return null;

  const effectiveRedirect =
    redirectUri.trim() || config?.effective_redirect_uri || `${window.location.origin}/api/genesis/auth/callback`;

  const environmentLabel =
    config?.environment_name?.trim() ||
    (isLoopbackEndpoint(config?.auth_issuer)
      ? t('genesis.auth.envLocalDev')
      : hasPackagedEnv
        ? t('genesis.auth.envEnterprise')
        : t('genesis.auth.envCustom'));

  const fieldSourceLabel = (key: GenesisAuthConfigEditableKey): string | null => {
    const src: GenesisAuthConfigFieldSource | undefined = config?.field_sources?.[key];
    if (!src) return null;
    if (src === 'override') return t('genesis.auth.sourceOverride');
    if (src === 'env') return t('genesis.auth.sourceEnv');
    if (src === 'packaged') return t('genesis.auth.sourcePackaged');
    if (src === 'bootstrap') return t('genesis.auth.sourceBootstrap');
    if (src === 'derived') return t('genesis.auth.sourceDerived');
    return t('genesis.auth.sourceDefault');
  };

  const renderFieldHeader = (label: string, key: GenesisAuthConfigEditableKey) => {
    const src = config?.field_sources?.[key];
    const badge = fieldSourceLabel(key);
    return (
      <span className="genesis-auth-field__head">
        <span>{label}</span>
        {badge ? (
          <span className={`genesis-auth-source-pill genesis-auth-source-pill--${src ?? 'default'}`}>
            {badge}
          </span>
        ) : null}
      </span>
    );
  };

  const handleCopyRedirect = async () => {
    try {
      await navigator.clipboard.writeText(effectiveRedirect);
      setCopiedRedirect(true);
      window.setTimeout(() => setCopiedRedirect(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  const handleCopyDiagnostics = async () => {
    try {
      const snapshot = buildDiagnosticSnapshotText({
        environmentLabel,
        authenticated,
        config,
        effectiveRedirectUri: effectiveRedirect,
        probeResult,
        error,
      });
      await navigator.clipboard.writeText(snapshot);
      setCopiedDiagnostics(true);
      window.setTimeout(() => setCopiedDiagnostics(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  const handleSaveConfig = async (event: React.FormEvent) => {
    event.preventDefault();
    if (configLocked || !hasDirtyChanges) return;
    setSavedNotice(null);
    const ok = await saveConfig(dirtyUpdates);
    if (ok) {
      setSavedNotice('saved');
      setProtocolFieldsUnlocked(false);
      window.setTimeout(() => setSavedNotice(null), 2200);
    }
  };

  const handleResetConfig = async () => {
    if (configLocked || configSaving) return;
    setSavedNotice(null);
    const ok = await resetConfig();
    if (ok) {
      setSavedNotice('reset');
      setProtocolFieldsUnlocked(false);
      window.setTimeout(() => setSavedNotice(null), 2200);
    }
  };

  const handleProbe = () => {
    const trimmedBase = baseUrl.trim();
    const baseChanged = trimmedBase !== (config?.base_url ?? '').trim();
    void probeConnectivity({
      base_url: trimmedBase || undefined,
      auth_issuer: baseChanged ? undefined : authIssuer || config?.auth_issuer,
      platform_base_url: baseChanged ? undefined : platformBaseUrl || config?.platform_base_url,
      client_id: clientId || config?.client_id,
    });
  };

  const effectiveAuth = deriveEffectiveAccountState({ authenticated, status, session }, governanceStatus);

  const authStatusDot = probeResult
    ? probeResult.auth.ok
      ? 'ok'
      : 'err'
    : authenticated
      ? 'ok'
      : 'muted';
  const authStatusText = probeResult
    ? probeResult.auth.ok
      ? `${t('genesis.auth.probeOk')} · ${probeResult.auth.latency_ms ?? 0}ms`
      : t('genesis.auth.probeFailed')
    : authenticated
      ? t('genesis.auth.statusConnected')
      : t('genesis.auth.probePending');
  const authProbeNote =
    probeResult && !probeResult.auth.ok ? probeResult.auth.error?.message || '' : '';

  const platformStatusDot = probeResult
    ? probeResult.platform.ok
      ? 'ok'
      : probeResult.platform.skipped
        ? 'muted'
        : 'warn'
    : !config?.platform_base_url
      ? 'muted'
      : effectiveAuth.governanceReauthRequired
        ? 'err'
        : effectiveAuth.governanceNoticeRequired || effectiveAuth.governanceBlocked
          ? 'warn'
          : session?.platform_connected && !session?.platform_auth_degraded
            ? 'ok'
            : authenticated
              ? 'warn'
              : 'muted';
  const platformStatusText = probeResult
    ? probeResult.platform.ok
      ? `${t('genesis.auth.probeOk')} · ${probeResult.platform.latency_ms ?? 0}ms`
      : probeResult.platform.skipped
        ? t('genesis.auth.notConfigured')
        : t('genesis.auth.probeFailed')
    : !config?.platform_base_url
      ? t('genesis.auth.notConfigured')
      : effectiveAuth.governanceReauthRequired
        ? t('genesis.auth.statusReauthRequired')
        : effectiveAuth.governanceNoticeRequired
          ? t('genesis.auth.statusNoticeRequired')
          : effectiveAuth.governanceBlocked
            ? t('genesis.auth.statusGovernanceBlocked')
            : session?.platform_connected && !session?.platform_auth_degraded
              ? t('genesis.auth.statusConnected')
              : authenticated
                ? t('genesis.auth.statusPlatformPending')
                : t('genesis.auth.probePending');
  const platformProbeNote =
    probeResult && !probeResult.platform.ok && !probeResult.platform.skipped
      ? probeResult.platform.message || ''
      : '';

  const ecosystemBadges = [
    { key: 'portal', label: t('genesis.auth.openPortalShort'), ready: Boolean(config?.portal_web_url?.trim()) },
    { key: 'assistant', label: t('genesis.auth.openAssistantShort'), ready: Boolean(config?.assistant_web_url?.trim()) },
    { key: 'studio', label: t('genesis.auth.openStudioShort'), ready: Boolean(config?.studio_web_url?.trim()) },
    { key: 'admin', label: t('genesis.auth.openAdminShort'), ready: Boolean(config?.admin_web_url?.trim()) },
  ];

  const renderErrorCard = (err: GenesisAuthErrorInfo) => {
    const tone = getErrorTone(err.code);
    const isRedirectIssue = err.code === 'INVALID_CLIENT_OR_REDIRECT';
    const isUnreachable =
      err.code === 'AUTH_UNREACHABLE' ||
      err.code === 'AUTH_TIMEOUT' ||
      err.code === 'DISCOVERY_FAILED' ||
      err.code === 'AUTH_SERVER_ERROR';

    return (
      <div
        className={`genesis-auth-error genesis-auth-error--${tone}`}
        role="alert"
        data-testid="genesis-auth-error"
        data-error-code={err.code}
      >
        <div className="genesis-auth-error__head">
          <span className="genesis-auth-error__icon">{renderErrorIcon(err.code)}</span>
          <div className="genesis-auth-error__copy">
            <div className="genesis-auth-error__title">{err.message}</div>
            {err.hint ? <p className="genesis-auth-error__hint">{err.hint}</p> : null}
          </div>
        </div>

        <div className="genesis-auth-error__actions">
          {tab === 'login' ? (
            <button
              type="button"
              className="genesis-auth-chip-btn genesis-auth-chip-btn--primary"
              onClick={() => void startLogin()}
            >
              <RefreshCw size={13} aria-hidden />
              <span>{t('genesis.auth.retry')}</span>
            </button>
          ) : null}
          {isRedirectIssue ? (
            <button type="button" className="genesis-auth-chip-btn" onClick={() => void handleCopyRedirect()}>
              {copiedRedirect ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
              <span>{copiedRedirect ? t('genesis.auth.copied') : t('genesis.auth.copyCallback')}</span>
            </button>
          ) : null}
          {(isUnreachable || isRedirectIssue) && tab === 'login' ? (
            <button type="button" className="genesis-auth-chip-btn" onClick={() => setTab('config')}>
              <Activity size={13} aria-hidden />
              <span>{developerModeEnabled ? t('genesis.auth.checkConfig') : t('genesis.auth.openDiagnostics')}</span>
            </button>
          ) : null}
          {isUnreachable ? (
            <button
              type="button"
              className="genesis-auth-chip-btn"
              onClick={handleProbe}
              disabled={probeLoading}
            >
              {probeLoading ? <Loader2 size={13} className="genesis-auth-spin" aria-hidden /> : <Activity size={13} aria-hidden />}
              <span>{t('genesis.auth.probeNow')}</span>
            </button>
          ) : null}
        </div>

        {err.detail ? (
          <div className="genesis-auth-error__detail-wrap">
            <button
              type="button"
              className="genesis-auth-error__detail-toggle"
              onClick={() => setDetailExpanded((prev) => !prev)}
            >
              <span>{t('genesis.auth.diagnosticDetail')}</span>
              <ChevronDown
                size={13}
                className={detailExpanded ? 'genesis-auth-chevron--open' : ''}
                aria-hidden
              />
            </button>
            {detailExpanded ? <code className="genesis-auth-error__detail">{err.detail}</code> : null}
          </div>
        ) : null}
      </div>
    );
  };

  return createPortal(
    <div
      className="genesis-auth-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) close();
      }}
    >
      <section
        className="genesis-auth-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="genesis-auth-dialog-title"
        data-testid="genesis-login-dialog"
      >
        <header className="genesis-auth-dialog__header">
          <div className="genesis-auth-dialog__brand">
            <img src={GENESIS_LOGO_URL} alt="" width={36} height={36} className="genesis-auth-dialog__logo" />
            <div>
              <h2 id="genesis-auth-dialog-title" className="genesis-auth-dialog__title">
                {effectiveAuth.governanceReauthRequired
                  ? t('genesis.auth.reauthDialogTitle')
                  : authenticated
                    ? t('genesis.auth.accountTitle')
                    : t('genesis.auth.dialogTitle')}
              </h2>
              <p className="genesis-auth-dialog__subtitle">
                {effectiveAuth.governanceReauthRequired
                  ? t('genesis.auth.reauthDialogSubtitle')
                  : t('genesis.auth.dialogSubtitle')}
              </p>
            </div>
          </div>
          <button
            type="button"
            className="genesis-auth-dialog__close"
            onClick={close}
            aria-label={t('common.close')}
          >
            <X size={18} aria-hidden />
          </button>
        </header>

        <div className="genesis-auth-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'login'}
            className={`genesis-auth-tab${tab === 'login' ? ' genesis-auth-tab--active' : ''}`}
            onClick={() => setTab('login')}
          >
            <ShieldCheck size={15} aria-hidden />
            <span>{t('genesis.auth.tabAccount')}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'config'}
            className={`genesis-auth-tab${tab === 'config' ? ' genesis-auth-tab--active' : ''}`}
            onClick={() => setTab('config')}
          >
            {developerModeEnabled ? <ServerCog size={15} aria-hidden /> : <Activity size={15} aria-hidden />}
            <span>
              {developerModeEnabled
                ? t('genesis.auth.tabServerConfig')
                : t('genesis.auth.tabDiagnostics')}
            </span>
          </button>
        </div>

        <div className="genesis-auth-dialog__body">
          {error ? renderErrorCard(error) : null}

          {tab === 'login' ? (
            <div className="genesis-auth-login-pane">
              {probeResult ? (
                <div className="genesis-auth-probe-box" data-testid="genesis-auth-login-probe-result">
                  <div className="genesis-auth-probe-row">
                    <span className={`genesis-auth-dot genesis-auth-dot--${authStatusDot}`} aria-hidden />
                    <span className="genesis-auth-probe-label">{t('genesis.auth.probeAuthLabel')}</span>
                    <span className="genesis-auth-probe-msg">
                      {probeResult.auth.ok
                        ? `${probeResult.auth.message ?? t('genesis.auth.probeOk')} (${probeResult.auth.latency_ms ?? 0}ms)`
                        : probeResult.auth.error?.message ?? t('genesis.auth.probeFailed')}
                    </span>
                  </div>
                  <div className="genesis-auth-probe-row">
                    <span className={`genesis-auth-dot genesis-auth-dot--${platformStatusDot}`} aria-hidden />
                    <span className="genesis-auth-probe-label">{t('genesis.auth.probePlatformLabel')}</span>
                    <span className="genesis-auth-probe-msg">
                      {probeResult.platform.message}
                      {probeResult.platform.latency_ms !== undefined ? ` (${probeResult.platform.latency_ms}ms)` : ''}
                    </span>
                  </div>
                </div>
              ) : null}

              {authenticated && session && effectiveAuth.governanceReauthRequired ? (
                <div
                  className="genesis-auth-error genesis-auth-error--danger"
                  role="alert"
                  data-testid="genesis-auth-governance-reauth-banner"
                >
                  <div className="genesis-auth-error__head">
                    <span className="genesis-auth-error__icon">
                      <AlertCircle size={18} strokeWidth={1.9} aria-hidden />
                    </span>
                    <div className="genesis-auth-error__copy">
                      <div className="genesis-auth-error__title">
                        {session.user.display_name} · {t('genesis.auth.statusReauthRequired')}
                      </div>
                      <p className="genesis-auth-error__hint">{t('genesis.auth.governanceReauthRequiredDesc')}</p>
                    </div>
                  </div>
                </div>
              ) : authenticated && session ? (
                <div className="genesis-auth-signed-in-box">
                  <CheckCircle2 size={20} className="genesis-auth-signed-in-icon" aria-hidden />
                  <div>
                    <div className="genesis-auth-signed-in-name">{session.user.display_name}</div>
                    <div className="genesis-auth-signed-in-meta">
                      {session.user.email || session.user.username || extractEndpointDisplay(session.issuer)}
                    </div>
                  </div>
                </div>
              ) : null}

              {loginPhase === 'waiting' ? (
                <div className="genesis-auth-waiting-card" data-testid="genesis-auth-waiting">
                  <div className="genesis-auth-waiting-card__head">
                    <Loader2 size={20} className="genesis-auth-spin genesis-auth-waiting-card__spinner" aria-hidden />
                    <div>
                      <div className="genesis-auth-waiting-card__title">{t('genesis.auth.waitingTitle')}</div>
                      <p className="genesis-auth-waiting-card__desc">
                        {popupBlocked ? t('genesis.auth.popupBlockedHint') : t('genesis.auth.waitingDesc')}
                      </p>
                    </div>
                  </div>
                  <div className="genesis-auth-waiting-card__actions">
                    {activeAuthorizeUrl ? (
                      <button
                        type="button"
                        className="genesis-auth-btn genesis-auth-btn--primary"
                        onClick={reopenAuthorizeUrl}
                      >
                        <ExternalLink size={15} aria-hidden />
                        <span>{t('genesis.auth.reopenBrowser')}</span>
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="genesis-auth-btn genesis-auth-btn--ghost"
                      onClick={() => void cancelLogin()}
                    >
                      {t('genesis.auth.cancelLogin')}
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  {!authenticated ? (
                    <ul className="genesis-auth-benefits">
                      <li>{t('genesis.auth.benefitModels')}</li>
                      <li>{t('genesis.auth.benefitSkills')}</li>
                      <li>{t('genesis.auth.benefitAssistant')}</li>
                    </ul>
                  ) : null}

                  <div className="genesis-auth-primary-actions">
                    <button
                      type="button"
                      className="genesis-auth-btn genesis-auth-btn--primary genesis-auth-btn--full"
                      disabled={loginPhase === 'starting'}
                      onClick={() => void startLogin()}
                      data-testid="genesis-auth-start-btn"
                    >
                      {loginPhase === 'starting' ? (
                        <Loader2 size={16} className="genesis-auth-spin" aria-hidden />
                      ) : (
                        <ExternalLink size={16} aria-hidden />
                      )}
                      <span>
                        {loginPhase === 'starting'
                          ? t('genesis.auth.connectingAuth')
                          : effectiveAuth.governanceReauthRequired
                            ? t('genesis.auth.reSignIn')
                            : authenticated
                              ? t('genesis.auth.switchAccount')
                              : t('genesis.auth.loginWithBrowser')}
                      </span>
                    </button>
                  </div>
                </>
              )}

              <div className="genesis-auth-footer-note">
                <span>
                  {effectiveAuth.governanceReauthRequired
                    ? t('genesis.auth.reauthFooterNote')
                    : t('genesis.auth.offlineSafeNote')}
                </span>
                <button type="button" className="genesis-auth-link-btn" onClick={() => setTab('config')}>
                  {developerModeEnabled && !configLocked
                    ? t('genesis.auth.configureEndpoint')
                    : t('genesis.auth.openDiagnostics')}
                </button>
              </div>
            </div>
          ) : (
            <div className="genesis-auth-config-pane">
              <div className="genesis-auth-env-card" data-testid="genesis-auth-env-summary">
                <div className="genesis-auth-env-card__head">
                  <div className="genesis-auth-env-card__title-group">
                    <span className="genesis-auth-env-card__name">{environmentLabel}</span>
                    <div className="genesis-auth-env-card__pills">
                      {configLocked ? (
                        <span className="genesis-auth-env-pill genesis-auth-env-pill--locked">
                          <Lock size={11} aria-hidden />
                          <span>{t('genesis.auth.policyLockedBadge')}</span>
                        </span>
                      ) : hasLocalOverrides ? (
                        <span className="genesis-auth-env-pill genesis-auth-env-pill--override">
                          {t('genesis.auth.localOverrideBadge')}
                        </span>
                      ) : hasPackagedEnv ? (
                        <span className="genesis-auth-env-pill genesis-auth-env-pill--packaged">
                          {t('genesis.auth.packagedEnvBadge')}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="genesis-auth-chip-btn"
                    onClick={handleProbe}
                    disabled={probeLoading}
                    data-testid="genesis-auth-probe-btn"
                  >
                    {probeLoading ? (
                      <Loader2 size={13} className="genesis-auth-spin" aria-hidden />
                    ) : (
                      <Activity size={13} aria-hidden />
                    )}
                    <span>{t('genesis.auth.probeNow')}</span>
                  </button>
                </div>

                <div className="genesis-auth-env-card__rows" data-testid="genesis-auth-probe-result">
                  <div className="genesis-auth-env-row-group">
                    <div className="genesis-auth-env-row">
                      <span className={`genesis-auth-dot genesis-auth-dot--${authStatusDot}`} aria-hidden />
                      <span className="genesis-auth-env-row__label">{t('genesis.auth.probeAuthLabel')}</span>
                      <span className="genesis-auth-env-row__host" title={config?.auth_issuer || ''}>
                        {extractEndpointDisplay(config?.auth_issuer) || t('genesis.auth.notConfigured')}
                      </span>
                      <span className={`genesis-auth-env-row__status genesis-auth-env-row__status--${authStatusDot}`}>
                        {authStatusText}
                      </span>
                    </div>
                    {authProbeNote ? <div className="genesis-auth-env-row__note">{authProbeNote}</div> : null}
                  </div>
                  <div className="genesis-auth-env-row-group">
                    <div className="genesis-auth-env-row">
                      <span className={`genesis-auth-dot genesis-auth-dot--${platformStatusDot}`} aria-hidden />
                      <span className="genesis-auth-env-row__label">{t('genesis.auth.probePlatformLabel')}</span>
                      <span className="genesis-auth-env-row__host" title={config?.platform_base_url || ''}>
                        {extractEndpointDisplay(config?.platform_base_url) || t('genesis.auth.notConfigured')}
                      </span>
                      <span className={`genesis-auth-env-row__status genesis-auth-env-row__status--${platformStatusDot}`}>
                        {platformStatusText}
                      </span>
                    </div>
                    {platformProbeNote ? <div className="genesis-auth-env-row__note">{platformProbeNote}</div> : null}
                  </div>
                </div>

                <div className="genesis-auth-env-card__foot">
                  <div className="genesis-auth-eco-pills" aria-label={t('genesis.auth.ecosystemSection')}>
                    {ecosystemBadges.map((item) => (
                      <span
                        key={item.key}
                        className={`genesis-auth-eco-pill${item.ready ? ' genesis-auth-eco-pill--ready' : ''}`}
                      >
                        <span className="genesis-auth-eco-pill__dot" aria-hidden />
                        <span>{item.label}</span>
                      </span>
                    ))}
                  </div>
                  <button
                    type="button"
                    className="genesis-auth-inline-copy"
                    onClick={() => void handleCopyDiagnostics()}
                    data-testid="genesis-auth-copy-diagnostics"
                  >
                    {copiedDiagnostics ? <Check size={12} aria-hidden /> : <Copy size={12} aria-hidden />}
                    <span>
                      {copiedDiagnostics
                        ? t('genesis.auth.diagnosticsCopied')
                        : t('genesis.auth.copyDiagnostics')}
                    </span>
                  </button>
                </div>
              </div>

              {configLocked ? (
                <div className="genesis-auth-policy-banner" data-testid="genesis-auth-locked-banner">
                  <Lock size={15} className="genesis-auth-policy-banner__icon" aria-hidden />
                  <span>{t('genesis.auth.policyLockedNotice')}</span>
                </div>
              ) : null}

              {!developerModeEnabled ? (
                <>
                  {!configLocked ? (
                    <div className="genesis-auth-disclosure">
                      <button
                        type="button"
                        className="genesis-auth-disclosure__trigger"
                        aria-expanded={standardEndpointOpen}
                        onClick={() => setStandardEndpointOpen((prev) => !prev)}
                        data-testid="genesis-auth-standard-endpoint-toggle"
                      >
                        <span>{t('genesis.auth.switchEnterpriseServer')}</span>
                        <ChevronDown
                          size={15}
                          className={standardEndpointOpen ? 'genesis-auth-chevron--open' : ''}
                          aria-hidden
                        />
                      </button>

                      {standardEndpointOpen ? (
                        <form className="genesis-auth-disclosure__body" onSubmit={handleSaveConfig}>
                          <label className="genesis-auth-field">
                            {renderFieldHeader(t('genesis.auth.fieldBaseUrl'), 'base_url')}
                            <input
                              type="url"
                              value={baseUrl}
                              onChange={(e) => setBaseUrl(e.target.value)}
                              placeholder="https://ai.example.com"
                            />
                            <span className="genesis-auth-field__hint">{t('genesis.auth.fieldBaseUrlHint')}</span>
                          </label>
                          <label className="genesis-auth-field">
                            {renderFieldHeader(t('genesis.auth.fieldAuthIssuer'), 'auth_issuer')}
                            <input
                              type="url"
                              value={authIssuer}
                              onChange={(e) => setAuthIssuer(e.target.value)}
                              placeholder="https://auth.example.com/genesis-auth"
                              required={!baseUrl.trim()}
                            />
                          </label>
                          <label className="genesis-auth-field">
                            {renderFieldHeader(t('genesis.auth.fieldPlatformUrl'), 'platform_base_url')}
                            <input
                              type="url"
                              value={platformBaseUrl}
                              onChange={(e) => setPlatformBaseUrl(e.target.value)}
                              placeholder="https://platform.example.com"
                            />
                          </label>
                          <div className="genesis-auth-config-actions">
                            {hasLocalOverrides ? (
                              <button
                                type="button"
                                className="genesis-auth-btn genesis-auth-btn--subtle"
                                onClick={() => void handleResetConfig()}
                                disabled={configSaving}
                              >
                                <RotateCcw size={13} aria-hidden />
                                <span>
                                  {savedNotice === 'reset'
                                    ? t('genesis.auth.configResetDone')
                                    : t('genesis.auth.resetToDefaults')}
                                </span>
                              </button>
                            ) : (
                              <span />
                            )}
                            <button
                              type="submit"
                              className="genesis-auth-btn genesis-auth-btn--primary"
                              disabled={configSaving || !hasDirtyChanges}
                            >
                              {configSaving ? <Loader2 size={14} className="genesis-auth-spin" aria-hidden /> : null}
                              <span>
                                {savedNotice === 'saved'
                                  ? t('genesis.auth.configSaved')
                                  : t('genesis.auth.saveConfig')}
                              </span>
                            </button>
                          </div>
                        </form>
                      ) : null}
                    </div>
                  ) : null}

                  <p className="genesis-auth-dev-hint">{t('genesis.auth.developerModeConfigHint')}</p>
                </>
              ) : (
                <form className="genesis-auth-config-form" onSubmit={handleSaveConfig} data-testid="genesis-auth-dev-form">
                  <div className="genesis-auth-form-section">
                    <div className="genesis-auth-form-section__title">{t('genesis.auth.sectionCoreEndpoints')}</div>
                    <label className="genesis-auth-field">
                      {renderFieldHeader(t('genesis.auth.fieldBaseUrl'), 'base_url')}
                      <input
                        type="url"
                        value={baseUrl}
                        onChange={(e) => setBaseUrl(e.target.value)}
                        placeholder="https://ai.example.com"
                        disabled={configLocked}
                      />
                      <span className="genesis-auth-field__hint">{t('genesis.auth.fieldBaseUrlHint')}</span>
                    </label>
                    <label className="genesis-auth-field">
                      {renderFieldHeader(t('genesis.auth.fieldAuthIssuer'), 'auth_issuer')}
                      <input
                        type="url"
                        value={authIssuer}
                        onChange={(e) => setAuthIssuer(e.target.value)}
                        placeholder="http://127.0.0.1:9100/genesis-auth"
                        disabled={configLocked}
                        required={!baseUrl.trim()}
                      />
                    </label>
                    <label className="genesis-auth-field">
                      {renderFieldHeader(t('genesis.auth.fieldPlatformUrl'), 'platform_base_url')}
                      <input
                        type="url"
                        value={platformBaseUrl}
                        onChange={(e) => setPlatformBaseUrl(e.target.value)}
                        placeholder="http://127.0.0.1:8200"
                        disabled={configLocked}
                      />
                    </label>
                  </div>

                  <div className="genesis-auth-form-section">
                    <div className="genesis-auth-form-section__title">{t('genesis.auth.sectionEcosystemUrls')}</div>
                    <div className="genesis-auth-field-grid">
                      <label className="genesis-auth-field">
                        {renderFieldHeader(t('genesis.auth.fieldAssistantUrl'), 'assistant_web_url')}
                        <input
                          type="url"
                          value={assistantWebUrl}
                          onChange={(e) => setAssistantWebUrl(e.target.value)}
                          placeholder="http://127.0.0.1:8101/genesis-assistant"
                          disabled={configLocked}
                        />
                      </label>
                      <label className="genesis-auth-field">
                        {renderFieldHeader(t('genesis.auth.fieldStudioUrl'), 'studio_web_url')}
                        <input
                          type="url"
                          value={studioWebUrl}
                          onChange={(e) => setStudioWebUrl(e.target.value)}
                          placeholder="http://127.0.0.1:8100/genesis-studio"
                          disabled={configLocked}
                        />
                      </label>
                    </div>
                    <div className="genesis-auth-field-grid">
                      <label className="genesis-auth-field">
                        {renderFieldHeader(t('genesis.auth.fieldAdminUrl'), 'admin_web_url')}
                        <input
                          type="url"
                          value={adminWebUrl}
                          onChange={(e) => setAdminWebUrl(e.target.value)}
                          placeholder="http://127.0.0.1:8103/genesis-admin"
                          disabled={configLocked}
                        />
                      </label>
                      <label className="genesis-auth-field">
                        {renderFieldHeader(t('genesis.auth.fieldPortalUrl'), 'portal_web_url')}
                        <input
                          type="url"
                          value={portalWebUrl}
                          onChange={(e) => setPortalWebUrl(e.target.value)}
                          placeholder="https://ai.example.com"
                          disabled={configLocked}
                        />
                      </label>
                    </div>
                  </div>

                  <div className="genesis-auth-disclosure">
                    <button
                      type="button"
                      className="genesis-auth-disclosure__trigger"
                      aria-expanded={advancedOidcOpen}
                      onClick={() => setAdvancedOidcOpen((prev) => !prev)}
                      data-testid="genesis-auth-advanced-oidc-toggle"
                    >
                      <span>{t('genesis.auth.sectionAdvancedOidc')}</span>
                      <ChevronDown
                        size={15}
                        className={advancedOidcOpen ? 'genesis-auth-chevron--open' : ''}
                        aria-hidden
                      />
                    </button>

                    {advancedOidcOpen ? (
                      <div className="genesis-auth-disclosure__body">
                        <div className="genesis-auth-caution-bar">
                          <AlertTriangle size={14} className="genesis-auth-caution-bar__icon" aria-hidden />
                          <span>{t('genesis.auth.advancedOidcCaution')}</span>
                          {!configLocked && !protocolFieldsUnlocked ? (
                            <button
                              type="button"
                              className="genesis-auth-unlock-btn"
                              onClick={() => setProtocolFieldsUnlocked(true)}
                            >
                              <Pencil size={12} aria-hidden />
                              <span>{t('genesis.auth.unlockProtocolFields')}</span>
                            </button>
                          ) : null}
                        </div>

                        <div className="genesis-auth-field-grid">
                          <label className="genesis-auth-field">
                            {renderFieldHeader(t('genesis.auth.fieldClientId'), 'client_id')}
                            <input
                              type="text"
                              value={clientId}
                              onChange={(e) => setClientId(e.target.value)}
                              placeholder="genesis-workpal-native"
                              disabled={configLocked || !protocolFieldsUnlocked}
                              required
                            />
                          </label>
                          <label className="genesis-auth-field">
                            {renderFieldHeader(t('genesis.auth.fieldScopes'), 'scopes')}
                            <input
                              type="text"
                              value={scopes}
                              onChange={(e) => setScopes(e.target.value)}
                              placeholder="openid profile offline_access"
                              disabled={configLocked || !protocolFieldsUnlocked}
                              required
                            />
                          </label>
                        </div>

                        <label className="genesis-auth-field">
                          {renderFieldHeader(t('genesis.auth.fieldCustomRedirect'), 'redirect_uri')}
                          <input
                            type="url"
                            value={redirectUri}
                            onChange={(e) => setRedirectUri(e.target.value)}
                            placeholder={t('genesis.auth.fieldCustomRedirectPlaceholder')}
                            disabled={configLocked}
                          />
                        </label>

                        <div className="genesis-auth-callback-box">
                          <div className="genesis-auth-callback-box__label">
                            {t('genesis.auth.effectiveCallbackLabel')}
                          </div>
                          <div className="genesis-auth-callback-box__row">
                            <code>{effectiveRedirect}</code>
                            <button
                              type="button"
                              className="genesis-auth-chip-btn"
                              onClick={() => void handleCopyRedirect()}
                            >
                              {copiedRedirect ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
                              <span>{copiedRedirect ? t('genesis.auth.copied') : t('genesis.auth.copy')}</span>
                            </button>
                          </div>
                        </div>
                      </div>
                    ) : null}
                  </div>

                  {!configLocked ? (
                    <div className="genesis-auth-config-actions">
                      {hasLocalOverrides ? (
                        <button
                          type="button"
                          className="genesis-auth-btn genesis-auth-btn--subtle"
                          onClick={() => void handleResetConfig()}
                          disabled={configSaving}
                          data-testid="genesis-auth-reset-btn"
                        >
                          <RotateCcw size={13} aria-hidden />
                          <span>
                            {savedNotice === 'reset'
                              ? t('genesis.auth.configResetDone')
                              : t('genesis.auth.resetToDefaults')}
                          </span>
                        </button>
                      ) : (
                        <span />
                      )}

                      <div className="genesis-auth-config-actions__right">
                        <button
                          type="submit"
                          className="genesis-auth-btn genesis-auth-btn--primary"
                          disabled={configSaving || !hasDirtyChanges}
                          data-testid="genesis-auth-save-btn"
                        >
                          {configSaving ? <Loader2 size={14} className="genesis-auth-spin" aria-hidden /> : null}
                          <span>
                            {savedNotice === 'saved'
                              ? t('genesis.auth.configSaved')
                              : t('genesis.auth.saveConfig')}
                          </span>
                        </button>
                      </div>
                    </div>
                  ) : null}
                </form>
              )}
            </div>
          )}
        </div>
      </section>
    </div>,
    document.body,
  );
}
