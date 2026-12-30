import { useEffect } from 'react';
import {
  AlertCircle,
  ArrowRight,
  BarChart3,
  CheckCircle2,
  RefreshCw,
  ServerCog,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { GENESIS_LOGO_URL } from '../brandConfig';
import { GenesisCreditsCard } from '../models/GenesisCreditsCard';
import { useGenesisModelsStore } from '../models/useGenesisModelsStore';
import { useGenesisAuthStore } from './useGenesisAuthStore';
import './GenesisAccountModelCard.css';

export function GenesisAccountModelCard({ onSynced }: { onSynced?: () => void }) {
  const { t } = useTranslation();
  const initialized = useGenesisAuthStore((s) => s.initialized);
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const status = useGenesisAuthStore((s) => s.status);
  const session = useGenesisAuthStore((s) => s.session);
  const error = useGenesisAuthStore((s) => s.error);
  const refreshing = useGenesisAuthStore((s) => s.refreshing);
  const initialize = useGenesisAuthStore((s) => s.initialize);
  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const refreshSession = useGenesisAuthStore((s) => s.refreshSession);

  const modelsCount = useGenesisModelsStore((s) => s.models.length);
  const gatewayReady = useGenesisModelsStore((s) => s.gatewayReady);
  const quota = useGenesisModelsStore((s) => s.quota);
  const syncing = useGenesisModelsStore((s) => s.syncing);
  const syncCatalog = useGenesisModelsStore((s) => s.syncCatalog);
  const openUsageDialog = useGenesisModelsStore((s) => s.openUsageDialog);

  useEffect(() => {
    if (!initialized) {
      void initialize();
    }
  }, [initialized, initialize]);

  const handleRefreshAll = async () => {
    await refreshSession(true);
    await syncCatalog();
    onSynced?.();
  };

  if (authenticated && session) {
    const authDegraded = Boolean(session.platform_auth_degraded);
    const isOnline = session.platform_connected && !authDegraded;

    return (
      <article
        className="genesis-model-account-card genesis-model-account-card--signed-in"
        data-testid="genesis-model-account-card"
        data-state="signed-in"
      >
        <img className="genesis-model-account-card__logo" src={GENESIS_LOGO_URL} alt="" aria-hidden />
        <div className="genesis-model-account-card__copy">
          <div className="genesis-model-account-card__title-row">
            <strong>{t('genesis.auth.modelCardSignedInTitle')}</strong>
            <span
              className={`genesis-model-account-card__badge ${
                isOnline ? 'genesis-model-account-card__badge--ok' : 'genesis-model-account-card__badge--warn'
              }`}
            >
              {isOnline ? <CheckCircle2 size={12} aria-hidden /> : <AlertCircle size={12} aria-hidden />}
              <span>
                {isOnline
                  ? t('genesis.auth.statusConnected')
                  : authDegraded
                    ? t('genesis.auth.statusAuthDegraded')
                    : t('genesis.auth.statusPlatformPending')}
              </span>
            </span>
            {gatewayReady && modelsCount > 0 ? (
              <span className="genesis-model-account-card__count-pill">
                {t('genesis.models.availableCount', { count: modelsCount })}
              </span>
            ) : null}
          </div>
          <p className="genesis-model-account-card__desc">
            {session.user.display_name}
            {session.user.tenant_name ? ` · ${session.user.tenant_name}` : ''}
            {authDegraded && session.platform_auth_message
              ? ` · ${session.platform_auth_message}`
              : session.platform_status_message
                ? ` · ${session.platform_status_message}`
                : ''}
          </p>
          <GenesisCreditsCard quota={quota} variant="inline" />
        </div>
        <div className="genesis-model-account-card__actions">
          <button
            type="button"
            className="genesis-model-account-card__btn genesis-model-account-card__btn--ghost"
            onClick={() => openUsageDialog('overview')}
            data-testid="genesis-model-account-usage-btn"
          >
            <BarChart3 size={14} aria-hidden />
            <span>{t('genesis.models.usageModal.openUsageBtn')}</span>
          </button>
          <button
            type="button"
            className="genesis-model-account-card__icon-btn"
            onClick={() => void handleRefreshAll()}
            disabled={refreshing || syncing}
            title={t('genesis.auth.refreshSession')}
            aria-label={t('genesis.auth.refreshSession')}
          >
            <RefreshCw size={15} className={refreshing || syncing ? 'genesis-auth-spin' : ''} aria-hidden />
          </button>
          <button
            type="button"
            className="genesis-model-account-card__icon-btn"
            onClick={() => openLoginDialog('config')}
            title={t('genesis.auth.serverConfigEntry')}
            aria-label={t('genesis.auth.serverConfigEntry')}
          >
            <ServerCog size={15} aria-hidden />
          </button>
        </div>
      </article>
    );
  }

  return (
    <section
      className="genesis-model-account-card"
      data-testid="genesis-model-account-card"
      data-state={status}
    >
      <img className="genesis-model-account-card__logo" src={GENESIS_LOGO_URL} alt="" aria-hidden />
      <div className="genesis-model-account-card__copy">
        <div className="genesis-model-account-card__title-row">
          <strong>{t('genesis.auth.modelCardTitle')}</strong>
          {error ? (
            <span className="genesis-model-account-card__badge genesis-model-account-card__badge--warn">
              <AlertCircle size={12} aria-hidden />
              <span>{error.message}</span>
            </span>
          ) : null}
        </div>
        <p className="genesis-model-account-card__desc">{t('genesis.auth.modelCardDescription')}</p>
      </div>
      <div className="genesis-model-account-card__actions">
        <button
          type="button"
          className="genesis-model-account-card__btn genesis-model-account-card__btn--ghost"
          onClick={() => openLoginDialog('config')}
        >
          <ServerCog size={14} aria-hidden />
          <span>{t('genesis.auth.serverConfigShort')}</span>
        </button>
        <button
          type="button"
          className="genesis-model-account-card__btn genesis-model-account-card__btn--primary"
          onClick={() => openLoginDialog('login')}
          data-testid="genesis-model-account-login-btn"
        >
          <span>{t('genesis.auth.signInNow')}</span>
          <ArrowRight size={14} aria-hidden />
        </button>
      </div>
    </section>
  );
}
