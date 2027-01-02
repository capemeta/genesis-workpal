import { useEffect } from 'react';
import {
  AlertCircle,
  Cpu,
  ExternalLink,
  Loader2,
  RefreshCw,
  ServerCog,
  Wrench,
  Zap,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { getGenesisProviderIconUrl } from '../../components/ModelProviderIcon';
import { GENESIS_LOGO_URL } from '../brandConfig';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import { notifyGovernanceRefreshNeeded, useGovernanceStatus } from '../governance/governanceStatus';
import { isGenesisPersonalModel, type GenesisEnterpriseModel } from './genesisModelsApi';
import { useGenesisModelsStore } from './useGenesisModelsStore';
import './GenesisOrgModelsSection.css';

function formatContextWindow(tokens: number | null): string | null {
  if (!tokens || tokens <= 0) return null;
  if (tokens >= 1_000_000) {
    const val = tokens / 1_000_000;
    return `${Number.isInteger(val) ? val : val.toFixed(1)}M`;
  }
  if (tokens >= 1000) {
    return `${Math.round(tokens / 1000)}K`;
  }
  return String(tokens);
}

export function GenesisOrgModelsSection({
  onSynced,
  defaultModelId,
  onSetDefault,
  settingDefaultId,
  actionsDisabled = false,
}: {
  onSynced?: () => void;
  defaultModelId?: string;
  onSetDefault?: (modelId: string) => void;
  settingDefaultId?: string;
  actionsDisabled?: boolean;
}) {
  const { t } = useTranslation();
  const governanceStatus = useGovernanceStatus();
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const session = useGenesisAuthStore((s) => s.session);
  const studioWebUrl = useGenesisAuthStore((s) => s.config?.studio_web_url ?? '');
  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const openEcosystemApp = useGenesisAuthStore((s) => s.openEcosystemApp);

  const initialized = useGenesisModelsStore((s) => s.initialized);
  const loading = useGenesisModelsStore((s) => s.loading);
  const syncing = useGenesisModelsStore((s) => s.syncing);
  const models = useGenesisModelsStore((s) => s.models);
  const tenantName = useGenesisModelsStore((s) => s.tenantName);
  const error = useGenesisModelsStore((s) => s.error);
  const fetchCatalog = useGenesisModelsStore((s) => s.fetchCatalog);
  const syncCatalog = useGenesisModelsStore((s) => s.syncCatalog);
  const clear = useGenesisModelsStore((s) => s.clear);

  useEffect(() => {
    if (!authenticated) {
      clear();
      return;
    }
    if (!initialized) {
      void fetchCatalog();
    }
  }, [authenticated, initialized, fetchCatalog, clear]);

  if (!authenticated) return null;

  const orgLabel = tenantName || session?.user.tenant_name || t('genesis.models.defaultOrgName');
  // Main Models tab only lists chat models so non-chat media models cannot be set as chat global default.
  const chatModels = models.filter((model) => !model.model_type || model.model_type === 'chat');
  const orgModels = chatModels.filter((model) => !isGenesisPersonalModel(model));
  const personalModels = chatModels.filter((model) => isGenesisPersonalModel(model));
  const showOrgSection = orgModels.length > 0 || personalModels.length === 0;

  const handleSync = async () => {
    notifyGovernanceRefreshNeeded();
    await syncCatalog();
    onSynced?.();
  };

  const renderModelCard = (model: GenesisEnterpriseModel, scope: 'tenant' | 'user') => {
    const ctxLabel = formatContextWindow(model.context_window);
    const providerLabel = model.provider_name?.trim() || '';
    const providerIconUrl = getGenesisProviderIconUrl(model.provider_code, model.provider_name);
    const isPersonal = scope === 'user';
    const runtimeModelId = `genesis_${model.id}`;
    const isGlobalDefault = Boolean(defaultModelId && defaultModelId === runtimeModelId);
    const isSettingThis = settingDefaultId === runtimeModelId;
    return (
      <article
        key={model.id}
        className={`genesis-org-model-card${isPersonal ? ' genesis-org-model-card--personal' : ''}${
          isGlobalDefault ? ' genesis-org-model-card--global-default' : ''
        }`}
        data-testid={isPersonal ? 'genesis-personal-model-card' : 'genesis-org-model-card'}
      >
        <div className="genesis-org-model-card__badge-icon" aria-hidden>
          <img
            src={providerIconUrl}
            alt=""
            className="genesis-org-model-card__provider-img"
          />
        </div>
        <div className="genesis-org-model-card__body">
          <div className="genesis-org-model-card__title-row">
            <strong className="genesis-org-model-card__name">{model.display_name}</strong>
            {isGlobalDefault ? (
              <span
                className="genesis-org-model-card__tag genesis-org-model-card__tag--global-default"
                data-testid="genesis-model-global-default-tag"
              >
                {t('genesis.models.globalDefaultBadge')}
              </span>
            ) : null}
            {providerLabel ? (
              <span className="genesis-org-model-card__tag genesis-org-model-card__tag--provider">
                {providerLabel}
              </span>
            ) : null}
            <span
              className={`genesis-org-model-card__tag ${
                isPersonal ? 'genesis-org-model-card__tag--personal' : 'genesis-org-model-card__tag--org'
              }`}
            >
              <img
                src={GENESIS_LOGO_URL}
                alt=""
                className="genesis-org-model-card__tag-logo"
                aria-hidden="true"
              />
              {isPersonal ? t('genesis.models.badgePersonal') : t('genesis.models.badgeOrg')}
            </span>
            {model.is_default ? (
              <span className="genesis-org-model-card__tag genesis-org-model-card__tag--default">
                {isPersonal ? t('genesis.models.badgePersonalDefault') : t('genesis.models.badgeOrgDefault')}
              </span>
            ) : null}
          </div>
          <div className="genesis-org-model-card__meta">
            {model.supports_vision_input ? (
              <span className="genesis-org-model-card__cap">
                <span>{t('genesis.models.capVision')}</span>
              </span>
            ) : null}
            {model.supports_audio_input ? (
              <span className="genesis-org-model-card__cap">
                <span>{t('genesis.models.capAudio')}</span>
              </span>
            ) : null}
            {model.supports_video_input ? (
              <span className="genesis-org-model-card__cap">
                <span>{t('genesis.models.capVideo')}</span>
              </span>
            ) : null}
            {model.supports_tools ? (
              <span className="genesis-org-model-card__cap">
                <Wrench size={11.5} aria-hidden />
                <span>{t('genesis.models.capTools')}</span>
              </span>
            ) : null}
            {model.supports_stream ? (
              <span className="genesis-org-model-card__cap">
                <Zap size={11.5} aria-hidden />
                <span>{t('genesis.models.capStream')}</span>
              </span>
            ) : null}
            {ctxLabel ? (
              <span className="genesis-org-model-card__cap">
                <Cpu size={11.5} aria-hidden />
                <span>{t('genesis.models.capContext', { size: ctxLabel })}</span>
              </span>
            ) : null}
          </div>
        </div>
        <div className="genesis-org-model-card__status">
          {onSetDefault && !isGlobalDefault ? (
            <button
              type="button"
              className="genesis-org-model-card__set-default-btn"
              disabled={actionsDisabled || isSettingThis}
              onClick={() => onSetDefault(runtimeModelId)}
              data-testid="genesis-model-set-default-btn"
              data-variant={runtimeModelId}
            >
              {isSettingThis ? <Loader2 size={12} className="genesis-auth-spin" aria-hidden /> : null}
              <span>{t('genesis.models.setGlobalDefault')}</span>
            </button>
          ) : (
            <span
              className={`genesis-org-model-card__ready-pill${
                isPersonal ? ' genesis-org-model-card__ready-pill--personal' : ''
              }`}
            >
              {isGlobalDefault ? t('genesis.models.globalDefaultBadge') : t('genesis.models.readyInPicker')}
            </span>
          )}
        </div>
      </article>
    );
  };

  const renderSyncButton = () => (
    <button
      type="button"
      className="genesis-org-models__sync-btn"
      onClick={() => void handleSync()}
      disabled={syncing || loading}
      data-testid="genesis-org-models-sync-btn"
    >
      <RefreshCw size={13} className={syncing || loading ? 'genesis-auth-spin' : ''} aria-hidden />
      <span>{t('genesis.models.syncNow')}</span>
    </button>
  );

  return (
    <div className="genesis-platform-models-stack" data-testid="genesis-org-models-section">
      {showOrgSection ? (
        <section className="genesis-org-models" aria-label={t('genesis.models.sectionTitle')}>
          <header className="genesis-org-models__header">
            <div className="genesis-org-models__heading">
              <span className="genesis-org-models__icon" aria-hidden>
                <img src={GENESIS_LOGO_URL} alt="" className="genesis-org-models__brand-logo" />
              </span>
              <h3>{t('genesis.models.sectionTitle')}</h3>
              <span className="genesis-org-models__org-pill">{orgLabel}</span>
              {orgModels.length > 0 ? (
                <span className="genesis-org-models__count">{orgModels.length}</span>
              ) : null}
            </div>
            <div className="genesis-org-models__header-right">
              <span className="genesis-org-models__managed-note">{t('genesis.models.managedNote')}</span>
              {renderSyncButton()}
            </div>
          </header>

          {error &&
          error.code === 'GOVERNANCE_HANDSHAKING' &&
          models.length === 0 &&
          !governanceStatus.actionRequired ? (
            <div className="genesis-org-models__empty" role="status" data-testid="genesis-org-models-handshaking">
              <Loader2 size={16} className="genesis-auth-spin" aria-hidden />
              <span>{error.message}</span>
            </div>
          ) : null}

          {error &&
          !(
            error.code === 'GOVERNANCE_HANDSHAKING' &&
            models.length === 0 &&
            !governanceStatus.actionRequired
          ) ? (
            <div className="genesis-org-models__alert" role="alert" data-testid="genesis-org-models-error">
              <AlertCircle size={16} className="genesis-org-models__alert-icon" aria-hidden />
              <div className="genesis-org-models__alert-copy">
                <strong>{error.message}</strong>
                {error.hint ? <p>{error.hint}</p> : null}
              </div>
              <div className="genesis-org-models__alert-actions">
                {error.code === 'GATEWAY_UNAUTHORIZED' ||
                error.code === 'GOVERNANCE_REAUTH_REQUIRED' ||
                error.code === 'SESSION_EXPIRED' ||
                governanceStatus.actionRequired === 'reauth_required' ? (
                  <button
                    type="button"
                    className="genesis-org-models__chip-btn genesis-org-models__chip-btn--primary"
                    onClick={() => openLoginDialog('login')}
                    data-testid="genesis-org-models-relogin-btn"
                  >
                    {t('genesis.models.relogin')}
                  </button>
                ) : null}
                {error.code === 'GOVERNANCE_NOTICE_REQUIRED' ||
                governanceStatus.actionRequired === 'notice_required' ? (
                  <button
                    type="button"
                    className="genesis-org-models__chip-btn genesis-org-models__chip-btn--primary"
                    onClick={() => notifyGovernanceRefreshNeeded()}
                    data-testid="genesis-org-models-notice-btn"
                  >
                    {t('genesis.models.reviewGovernanceNotice')}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="genesis-org-models__chip-btn"
                  onClick={() => openLoginDialog('config')}
                >
                  <ServerCog size={12} aria-hidden />
                  <span>{t('genesis.auth.serverConfigShort')}</span>
                </button>
                {error.code !== 'GOVERNANCE_REAUTH_REQUIRED' ? (
                  <button
                    type="button"
                    className="genesis-org-models__chip-btn"
                    onClick={() => void handleSync()}
                    disabled={syncing}
                  >
                    {t('genesis.auth.retry')}
                  </button>
                ) : null}
              </div>
            </div>
          ) : null}

          {loading && models.length === 0 ? (
            <div className="genesis-org-models__empty">
              <Loader2 size={16} className="genesis-auth-spin" aria-hidden />
              <span>{t('genesis.models.loading')}</span>
            </div>
          ) : null}

          {!loading && !error && orgModels.length === 0 && personalModels.length === 0 ? (
            <div className="genesis-org-models__empty" data-testid="genesis-org-models-empty">
              <span>{t('genesis.models.empty')}</span>
            </div>
          ) : null}

          {orgModels.length > 0 ? (
            <div className="genesis-org-models__list" data-testid="genesis-org-models-list">
              {orgModels.map((model) => renderModelCard(model, 'tenant'))}
            </div>
          ) : null}
        </section>
      ) : null}

      {personalModels.length > 0 ? (
        <section
          className="genesis-org-models genesis-org-models--personal"
          aria-label={t('genesis.models.personalSectionTitle')}
          data-testid="genesis-personal-models-section"
        >
          <header className="genesis-org-models__header">
            <div className="genesis-org-models__heading">
              <span className="genesis-org-models__icon genesis-org-models__icon--personal" aria-hidden>
                <img src={GENESIS_LOGO_URL} alt="" className="genesis-org-models__brand-logo" />
              </span>
              <h3>{t('genesis.models.personalSectionTitle')}</h3>
              <span className="genesis-org-models__count">{personalModels.length}</span>
            </div>
            <div className="genesis-org-models__header-right">
              <span className="genesis-org-models__managed-note">
                {t('genesis.models.personalManagedNote')}
              </span>
              {studioWebUrl ? (
                <a
                  className="genesis-org-models__sync-btn genesis-org-models__studio-link"
                  href={studioWebUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={(event) => {
                    event.preventDefault();
                    void openEcosystemApp('genesis-studio', studioWebUrl);
                  }}
                >
                  <span>{t('genesis.models.manageInStudio')}</span>
                  <ExternalLink size={12.5} aria-hidden />
                </a>
              ) : null}
              {!showOrgSection ? renderSyncButton() : null}
            </div>
          </header>
          <div className="genesis-org-models__list" data-testid="genesis-personal-models-list">
            {personalModels.map((model) => renderModelCard(model, 'user'))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
