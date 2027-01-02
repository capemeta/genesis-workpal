import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Activity,
  AlertTriangle,
  ExternalLink,
  Globe,
  LogOut,
  RefreshCw,
  ServerCog,
  Shield,
  UserRound,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useDeveloperModeEnabled } from '../developerMode';
import { GenesisDockHoverCard, useGenesisDockHoverCard } from '../GenesisDockHoverCard';
import {
  notifyGovernanceRefreshNeeded,
  openGovernanceInfoModal,
  useGovernanceStatus,
} from '../governance/governanceStatus';
import { deriveEffectiveAccountState } from './effectiveAuthState';
import { webClient } from '../../services/webClient';
import { GenesisCreditsCard } from '../models/GenesisCreditsCard';
import {
  formatCreditsMicros,
  formatCurrencyMicros,
  formatQuotaWindowValue,
  selectPrimaryQuotaWindow,
  summarizeCreditAllowancesRemaining,
} from '../models/genesisBillingHelpers';
import { useGenesisModelsStore } from '../models/useGenesisModelsStore';
import { useGenesisAuthStore } from './useGenesisAuthStore';
import './GenesisAccountDock.css';

interface PopoverCoords {
  left: number;
  bottom: number;
}

function getUserInitial(name: string): string {
  const trimmed = name.trim();
  if (!trimmed) return 'G';
  return trimmed.slice(0, 1).toUpperCase();
}

export function GenesisAccountDock() {
  const { t } = useTranslation();
  const developerModeEnabled = useDeveloperModeEnabled();
  const governanceStatus = useGovernanceStatus();
  const initialized = useGenesisAuthStore((s) => s.initialized);
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const status = useGenesisAuthStore((s) => s.status);
  const session = useGenesisAuthStore((s) => s.session);
  const config = useGenesisAuthStore((s) => s.config);
  const error = useGenesisAuthStore((s) => s.error);
  const refreshing = useGenesisAuthStore((s) => s.refreshing);
  const loggingOut = useGenesisAuthStore((s) => s.loggingOut);
  const initialize = useGenesisAuthStore((s) => s.initialize);
  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const refreshSession = useGenesisAuthStore((s) => s.refreshSession);
  const logout = useGenesisAuthStore((s) => s.logout);
  const openEcosystemApp = useGenesisAuthStore((s) => s.openEcosystemApp);
  const modelsInitialized = useGenesisModelsStore((s) => s.initialized);
  const quota = useGenesisModelsStore((s) => s.quota);
  const modelsSyncing = useGenesisModelsStore((s) => s.syncing);
  const quotaRefreshing = useGenesisModelsStore((s) => s.quotaRefreshing);
  const fetchCatalog = useGenesisModelsStore((s) => s.fetchCatalog);
  const refreshQuota = useGenesisModelsStore((s) => s.refreshQuota);
  const reportQuotaExceeded = useGenesisModelsStore((s) => s.reportQuotaExceeded);
  const openUsageDialog = useGenesisModelsStore((s) => s.openUsageDialog);

  const [menuOpen, setMenuOpen] = useState(false);
  const [coords, setCoords] = useState<PopoverCoords>({ left: 74, bottom: 16 });
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const hoverCardId = useId();
  const {
    open: hoverCardOpen,
    triggerProps: hoverTriggerProps,
    hideNow: hideHoverCard,
  } = useGenesisDockHoverCard({
    disabled: menuOpen,
    triggerRef,
  });

  useEffect(() => {
    if (!initialized) {
      void initialize();
    }
  }, [initialized, initialize]);

  useEffect(() => {
    if (authenticated && !modelsInitialized) {
      void fetchCatalog();
    }
  }, [authenticated, modelsInitialized, fetchCatalog]);

  // Real-time lightweight quota refresh after chat turns, 429 quota errors, tab focus & popover open
  useEffect(() => {
    if (!authenticated) return undefined;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const scheduleRefresh = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        void refreshQuota({ minIntervalMs: 3_000 });
      }, 1_000);
    };
    const unsubFinal = webClient.on('chat.final', () => {
      scheduleRefresh();
    });
    const unsubError = webClient.on('chat.error', ({ payload }) => {
      const text =
        typeof payload === 'string'
          ? payload
          : payload && typeof payload === 'object'
            ? String(
                (payload as Record<string, unknown>).error ||
                  (payload as Record<string, unknown>).message ||
                  '',
              )
            : '';
      if (/model_quota_exceeded|额度已达上限|额度已用完|配额已达上限|配额已用完|quota.?exceeded/i.test(text)) {
        reportQuotaExceeded(text);
        void refreshQuota({ force: true });
      }
    });
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        void refreshQuota({ minIntervalMs: 30_000 });
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      if (timer) clearTimeout(timer);
      unsubFinal();
      unsubError();
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [authenticated, refreshQuota, reportQuotaExceeded]);

  useEffect(() => {
    if (authenticated && menuOpen) {
      void refreshQuota({ minIntervalMs: 5_000 });
    }
  }, [authenticated, menuOpen, refreshQuota]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const handleOutside = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (
        popoverRef.current?.contains(target) ||
        triggerRef.current?.contains(target)
      ) {
        return;
      }
      setMenuOpen(false);
    };
    const handleEsc = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    window.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      window.removeEventListener('keydown', handleEsc);
    };
  }, [menuOpen]);

  const handleClick = () => {
    hideHoverCard();
    if (!authenticated || !session) {
      openLoginDialog('login');
      return;
    }
    if (!menuOpen && triggerRef.current) {
      const rect = triggerRef.current.getBoundingClientRect();
      setCoords({
        left: Math.round(rect.right + 10),
        bottom: Math.max(14, Math.round(window.innerHeight - rect.bottom)),
      });
    }
    setMenuOpen((prev) => !prev);
  };

  const portalUrl = config?.portal_web_url?.trim() || '';
  const hasEcosystemEntries = Boolean(portalUrl);
  const showOverrideTag = developerModeEnabled && Boolean(config?.has_local_overrides) && !config?.config_locked;

  const displayName = session?.user.display_name || t('genesis.auth.defaultUser');
  const subtitle = session?.user.email || session?.user.username || session?.user.tenant_name || '';

  const effectiveAuth = deriveEffectiveAccountState({ authenticated, status, session }, governanceStatus);
  const authDegraded = effectiveAuth.authDegraded;
  const sessionExpired = effectiveAuth.sessionExpired;
  const statusTone = effectiveAuth.tone;

  const healthMessage = effectiveAuth.governanceReauthRequired
    ? t('genesis.auth.governanceReauthRequiredDesc')
    : effectiveAuth.governanceNoticeRequired
      ? t('genesis.auth.governanceNoticeRequiredDesc')
      : effectiveAuth.governanceBlocked
        ? t('genesis.auth.governanceBlockedDesc')
        : authDegraded
          ? session?.platform_auth_message || session?.platform_status_message || t('genesis.auth.platformDegraded')
          : session?.platform_status_message ||
            (session?.platform_connected
              ? t('genesis.auth.platformOnline')
              : t('genesis.auth.platformDegraded'));

  const buttonLabel = effectiveAuth.reauthRequired
    ? t('genesis.auth.reSignIn')
    : authenticated
      ? displayName
      : t('genesis.auth.signInShort');
  const buttonTitle = authenticated
    ? `${displayName}${healthMessage ? ` · ${healthMessage}` : ''}`
    : sessionExpired
      ? t('genesis.auth.sessionExpiredHint')
      : t('genesis.auth.signInTooltip');
  const statusBadgeLabel = effectiveAuth.governanceReauthRequired
    ? t('genesis.auth.statusReauthRequired')
    : statusTone === 'error'
      ? t('genesis.auth.statusExpired')
      : effectiveAuth.governanceNoticeRequired
        ? t('genesis.auth.statusNoticeRequired')
        : effectiveAuth.governanceBlocked
          ? t('genesis.auth.statusGovernanceBlocked')
          : statusTone === 'online'
            ? t('genesis.auth.statusConnected')
            : authDegraded
              ? t('genesis.auth.statusAuthDegraded')
              : t('genesis.auth.statusPlatformPending');
  const signedInDetailParts = [
    session?.user.email || session?.user.username || '',
    session?.user.tenant_name || '',
  ].filter((part, idx, arr) => Boolean(part) && arr.indexOf(part) === idx);
  const signedInHoverDesc =
    effectiveAuth.governanceReauthRequired ||
    effectiveAuth.governanceNoticeRequired ||
    effectiveAuth.governanceBlocked ||
    authDegraded
      ? healthMessage
      : signedInDetailParts.join(' · ') || healthMessage;

  const hoverBilling = quota?.billing ?? null;
  const hoverBillingEnabled = hoverBilling?.billing_enabled !== false;
  const hoverCreditUnit =
    hoverBilling?.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');
  const hoverPrimaryWindow = selectPrimaryQuotaWindow(quota);
  const hoverCreditsParts: string[] = [];
  if (hoverPrimaryWindow) {
    hoverCreditsParts.push(
      t('genesis.models.billing.hoverWindowRemaining', {
        remaining: formatQuotaWindowValue(
          hoverPrimaryWindow.remaining_tokens,
          hoverPrimaryWindow.metric_type,
          hoverCreditUnit,
          hoverBilling?.base_currency,
        ),
      }),
    );
  }
  if (hoverBillingEnabled && hoverBilling?.show_credits) {
    if (hoverBilling.today_credit_micros != null && hoverBilling.today_credit_micros > 0) {
      hoverCreditsParts.push(
        t('genesis.models.billing.todayCompact', {
          value: `${formatCreditsMicros(hoverBilling.today_credit_micros)} ${hoverCreditUnit}`,
        }),
      );
    }
    if (!hoverPrimaryWindow && hoverBilling.month_credit_micros != null) {
      hoverCreditsParts.push(
        t('genesis.models.billing.hoverCreditsSummary', {
          used: formatCreditsMicros(hoverBilling.month_credit_micros),
          unit: hoverCreditUnit,
        }),
      );
    }
    const hoverFreeCreditsRemaining = summarizeCreditAllowancesRemaining(hoverBilling.allowances);
    if (hoverFreeCreditsRemaining > 0) {
      hoverCreditsParts.push(
        t('genesis.models.billing.hoverAllowancesRemaining', {
          remaining: formatCreditsMicros(hoverFreeCreditsRemaining),
          unit: hoverCreditUnit,
        }),
      );
    }
  } else if (hoverBillingEnabled && hoverBilling?.show_currency) {
    if (hoverBilling.today_cost_micros != null && hoverBilling.today_cost_micros > 0) {
      hoverCreditsParts.push(
        t('genesis.models.billing.todayCompact', {
          value: formatCurrencyMicros(hoverBilling.today_cost_micros, hoverBilling.base_currency),
        }),
      );
    }
    if (!hoverPrimaryWindow && hoverBilling.month_cost_micros != null) {
      hoverCreditsParts.push(
        t('genesis.models.billing.hoverCurrencySummary', {
          amount: formatCurrencyMicros(hoverBilling.month_cost_micros, hoverBilling.base_currency),
        }),
      );
    }
  }
  const hoverCreditsLine = hoverCreditsParts.join(' · ');

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`genesis-account-dock${authenticated ? ' genesis-account-dock--signed-in' : ''}${effectiveAuth.reauthRequired ? ' genesis-account-dock--expired' : ''}`}
        onClick={handleClick}
        aria-label={buttonTitle}
        aria-expanded={authenticated ? menuOpen : undefined}
        aria-describedby={hoverCardOpen ? hoverCardId : undefined}
        data-testid="genesis-account-dock"
        data-state={statusTone}
        {...hoverTriggerProps}
      >
        <span className="genesis-account-dock__avatar">
          {authenticated ? (
            session?.user.avatar_url ? (
              <img src={session.user.avatar_url} alt="" className="genesis-account-dock__avatar-img" />
            ) : (
              <span className="genesis-account-dock__initial">{getUserInitial(displayName)}</span>
            )
          ) : (
            <UserRound size={16} strokeWidth={1.85} aria-hidden />
          )}
          {authenticated || sessionExpired ? (
            <span className={`genesis-account-dock__status-dot genesis-account-dock__status-dot--${statusTone}`} />
          ) : null}
        </span>
        <span className="genesis-account-dock__label">{buttonLabel}</span>
      </button>

      <GenesisDockHoverCard
        open={hoverCardOpen}
        triggerRef={triggerRef}
        id={hoverCardId}
        testId="genesis-account-hover-card"
      >
        {sessionExpired ? (
          <>
            <div className="genesis-dock-hover-card__head">
              <span className="genesis-dock-hover-card__title">{t('genesis.auth.statusExpired')}</span>
              <span className="genesis-dock-hover-card__tag">
                <span className="genesis-dock-hover-card__dot genesis-dock-hover-card__dot--error" aria-hidden />
                <span>{t('genesis.auth.reSignIn')}</span>
              </span>
            </div>
            <div className="genesis-dock-hover-card__desc">{t('genesis.auth.sessionExpiredHint')}</div>
          </>
        ) : authenticated && session ? (
          <>
            <div className="genesis-dock-hover-card__head">
              <span className="genesis-dock-hover-card__title">{displayName}</span>
              <span className="genesis-dock-hover-card__tag">
                <span className={`genesis-dock-hover-card__dot genesis-dock-hover-card__dot--${statusTone}`} aria-hidden />
                <span>{statusBadgeLabel}</span>
              </span>
            </div>
            <div className="genesis-dock-hover-card__desc">{signedInHoverDesc}</div>
            {hoverCreditsLine ? (
              <div className="genesis-dock-hover-card__credits" data-testid="genesis-account-hover-credits">
                {hoverCreditsLine}
              </div>
            ) : null}
          </>
        ) : (
          <>
            <div className="genesis-dock-hover-card__head">
              <span className="genesis-dock-hover-card__title">{t('genesis.auth.signInTooltip')}</span>
              <span className="genesis-dock-hover-card__tag">{t('genesis.auth.hoverSignedOutBadge')}</span>
            </div>
            <div className="genesis-dock-hover-card__desc">{t('genesis.auth.hoverSignedOutDesc')}</div>
          </>
        )}
      </GenesisDockHoverCard>

      {menuOpen && authenticated && session && typeof document !== 'undefined'
        ? createPortal(
            <div
              ref={popoverRef}
              className="genesis-account-popover"
              style={{ left: `${coords.left}px`, bottom: `${coords.bottom}px` }}
              role="dialog"
              aria-label={t('genesis.auth.accountMenuLabel')}
              data-testid="genesis-account-popover"
            >
              <div className="genesis-account-popover__header">
                <div
                  className={`genesis-account-popover__avatar${effectiveAuth.reauthRequired ? ' genesis-account-popover__avatar--expired' : ''}`}
                >
                  {session.user.avatar_url ? (
                    <img src={session.user.avatar_url} alt="" />
                  ) : (
                    <span>{getUserInitial(displayName)}</span>
                  )}
                </div>
                <div className="genesis-account-popover__identity">
                  <div className="genesis-account-popover__name-row">
                    <div
                      className={`genesis-account-popover__name${effectiveAuth.reauthRequired ? ' genesis-account-popover__name--expired' : ''}`}
                    >
                      {displayName}
                    </div>
                    {effectiveAuth.reauthRequired ? (
                      <span className="genesis-account-popover__expired-pill" data-testid="genesis-account-expired-pill">
                        {effectiveAuth.governanceReauthRequired
                          ? t('genesis.auth.statusReauthRequired')
                          : t('genesis.auth.statusExpired')}
                      </span>
                    ) : null}
                  </div>
                  {subtitle ? <div className="genesis-account-popover__meta">{subtitle}</div> : null}
                  {session.user.tenant_name ? (
                    <span className="genesis-account-popover__org">{session.user.tenant_name}</span>
                  ) : null}
                </div>
              </div>

              <div className={`genesis-account-popover__health genesis-account-popover__health--${statusTone}`}>
                <span className={`genesis-account-dock__status-dot genesis-account-dock__status-dot--${statusTone}`} />
                <span className="genesis-account-popover__health-text">
                  {healthMessage}
                </span>
                <button
                  type="button"
                  className="genesis-account-popover__refresh"
                  onClick={() => {
                    notifyGovernanceRefreshNeeded();
                    void refreshSession(true);
                  }}
                  disabled={refreshing}
                  title={t('genesis.auth.refreshSession')}
                  aria-label={t('genesis.auth.refreshSession')}
                >
                  <RefreshCw size={13} className={refreshing ? 'genesis-auth-spin' : ''} aria-hidden />
                </button>
              </div>

              {error ? (
                <div className="genesis-account-popover__error">
                  <AlertTriangle size={14} aria-hidden />
                  <span>{error.message}</span>
                </div>
              ) : null}

              <GenesisCreditsCard
                quota={quota}
                variant="popover"
                refreshing={quotaRefreshing || modelsSyncing}
                onRefresh={() => void refreshQuota({ force: true })}
                onOpenUsageReport={() => {
                  setMenuOpen(false);
                  openUsageDialog('overview');
                }}
              />

              <div className="genesis-account-popover__actions">
                {authDegraded || statusTone === 'error' ? (
                  <>
                    <button
                      type="button"
                      className="genesis-account-popover__cta-btn"
                      data-testid="genesis-account-reauth-btn"
                      onClick={() => {
                        setMenuOpen(false);
                        openLoginDialog('login');
                      }}
                    >
                      <ExternalLink size={15} aria-hidden />
                      <span>
                        {effectiveAuth.governanceReauthRequired
                          ? t('genesis.auth.reSignIn')
                          : t('genesis.auth.switchAccount')}
                      </span>
                    </button>
                    <div className="genesis-account-popover__divider" />
                  </>
                ) : effectiveAuth.governanceNoticeRequired ? (
                  <>
                    <button
                      type="button"
                      className="genesis-account-popover__cta-btn"
                      data-testid="genesis-account-review-notice"
                      onClick={() => {
                        setMenuOpen(false);
                        notifyGovernanceRefreshNeeded();
                      }}
                    >
                      <Shield size={15} aria-hidden />
                      <span>{t('genesis.models.reviewGovernanceNotice')}</span>
                    </button>
                    <div className="genesis-account-popover__divider" />
                  </>
                ) : null}

                {hasEcosystemEntries ? (
                  <div className="genesis-account-popover__section-label">
                    {t('genesis.auth.ecosystemSection')}
                  </div>
                ) : null}

                {portalUrl ? (
                  <button
                    type="button"
                    className="genesis-account-popover__item genesis-account-popover__item--ecosystem"
                    data-testid="genesis-ecosystem-portal"
                    onClick={() => {
                      setMenuOpen(false);
                      void openEcosystemApp('genesis-portal', portalUrl);
                    }}
                  >
                    <span className="genesis-account-popover__eco-icon genesis-account-popover__eco-icon--portal" aria-hidden>
                      <Globe size={14} strokeWidth={1.9} />
                    </span>
                    <div className="genesis-account-popover__item-copy">
                      <span className="genesis-account-popover__item-title">{t('genesis.auth.openPortal')}</span>
                      <span className="genesis-account-popover__item-sub">{t('genesis.auth.openPortalDesc')}</span>
                    </div>
                    <ExternalLink size={13} className="genesis-account-popover__ext-icon" aria-hidden />
                  </button>
                ) : null}

                {hasEcosystemEntries ? <div className="genesis-account-popover__divider" /> : null}

                {governanceStatus.managed && governanceStatus.hasManagedNotice ? (
                  <button
                    type="button"
                    className="genesis-account-popover__item genesis-account-popover__item--with-badge"
                    data-testid="genesis-account-governance-info"
                    onClick={() => {
                      setMenuOpen(false);
                      openGovernanceInfoModal();
                    }}
                  >
                    <span className="genesis-account-popover__item-leading">
                      <Shield size={15} aria-hidden />
                      <span>{t('genesisGovernance.managedByOrg')}</span>
                    </span>
                    <span className="genesis-account-popover__item-badge">
                      {t('genesisGovernance.viewNotice')}
                    </span>
                  </button>
                ) : null}

                <button
                  type="button"
                  className="genesis-account-popover__item genesis-account-popover__item--with-badge"
                  data-testid="genesis-account-config-entry"
                  onClick={() => {
                    setMenuOpen(false);
                    openLoginDialog('config');
                  }}
                >
                  <span className="genesis-account-popover__item-leading">
                    {developerModeEnabled ? <ServerCog size={15} aria-hidden /> : <Activity size={15} aria-hidden />}
                    <span>
                      {developerModeEnabled
                        ? t('genesis.auth.serverConfigEntry')
                        : t('genesis.auth.diagnosticsEntry')}
                    </span>
                  </span>
                  {showOverrideTag ? (
                    <span className="genesis-account-popover__item-badge">
                      {t('genesis.auth.sourceOverrideShort')}
                    </span>
                  ) : null}
                </button>

                <div className="genesis-account-popover__divider" />

                <button
                  type="button"
                  className="genesis-account-popover__item genesis-account-popover__item--danger"
                  disabled={loggingOut}
                  onClick={() => {
                    setMenuOpen(false);
                    void logout(false);
                  }}
                >
                  <LogOut size={15} aria-hidden />
                  <span>{t('genesis.auth.signOutLocal')}</span>
                </button>

                <button
                  type="button"
                  className="genesis-account-popover__item genesis-account-popover__item--subtle"
                  disabled={loggingOut}
                  onClick={() => {
                    setMenuOpen(false);
                    void logout(true);
                  }}
                >
                  <ExternalLink size={14} aria-hidden />
                  <span>{t('genesis.auth.signOutUnified')}</span>
                </button>
              </div>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
