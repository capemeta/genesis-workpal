import { useEffect, useMemo } from 'react';
import { RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { getGenesisProviderIconUrl } from '../../components/ModelProviderIcon';
import { GENESIS_LOGO_URL } from '../brandConfig';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import type { MultimodalCapability, MultimodalSnapshot } from '../../features/settings/services/multimodalSettings';
import { isGenesisPersonalModel, type GenesisEnterpriseModel } from './genesisModelsApi';
import { useGenesisModelsStore } from './useGenesisModelsStore';
import './GenesisOrgModelsSection.css';

function isMultimodalCapable(model: GenesisEnterpriseModel): boolean {
  const mtype = model.model_type ?? 'chat';
  if (mtype === 'vision' || mtype === 'image' || mtype === 'video') return true;
  return Boolean(
    model.supports_multimodal ||
      model.supports_vision_input ||
      model.supports_audio_input ||
      model.supports_video_input,
  );
}

function modelCapabilityLabels(model: GenesisEnterpriseModel, t: (key: string) => string): string[] {
  const labels: string[] = [];
  const mtype = model.model_type ?? 'chat';
  if (mtype === 'image') {
    labels.push(t('settingsPanel.multimodal.tools.visual_gen'));
    return labels;
  }
  if (mtype === 'video') {
    labels.push(t('settingsPanel.multimodal.tools.video_gen'));
    return labels;
  }
  if (model.supports_vision_input || mtype === 'vision') {
    labels.push(t('settingsPanel.multimodal.tools.vision'));
  }
  if (model.supports_audio_input) {
    labels.push(t('settingsPanel.multimodal.tools.audio'));
  }
  if (model.supports_video_input) {
    labels.push(t('settingsPanel.multimodal.tools.video'));
  }
  return labels;
}

export function GenesisMultimodalModelsSection({ snapshot }: { snapshot: MultimodalSnapshot | null }) {
  const { t } = useTranslation();
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const initialized = useGenesisModelsStore((s) => s.initialized);
  const loading = useGenesisModelsStore((s) => s.loading);
  const syncing = useGenesisModelsStore((s) => s.syncing);
  const models = useGenesisModelsStore((s) => s.models);
  const tenantName = useGenesisModelsStore((s) => s.tenantName);
  const fetchCatalog = useGenesisModelsStore((s) => s.fetchCatalog);
  const syncCatalog = useGenesisModelsStore((s) => s.syncCatalog);

  useEffect(() => {
    if (authenticated && !initialized) {
      void fetchCatalog();
    }
  }, [authenticated, initialized, fetchCatalog]);

  const multimodalModels = useMemo(() => models.filter(isMultimodalCapable), [models]);

  const boundToolsByGenesisId = useMemo(() => {
    const map = new Map<string, MultimodalCapability[]>();
    if (!snapshot) return map;
    for (const model of snapshot.models) {
      const sourceId = model.source_model_id;
      if (!sourceId || !sourceId.startsWith('genesis_')) continue;
      if (!model.references.length) continue;
      const prev = map.get(sourceId) ?? [];
      map.set(sourceId, Array.from(new Set([...prev, ...model.references])));
    }
    return map;
  }, [snapshot]);

  if (!authenticated || multimodalModels.length === 0) return null;

  return (
    <section
      className="genesis-org-models"
      style={{ marginBottom: 20 }}
      aria-label={t('genesis.models.multimodalSectionTitle')}
      data-testid="genesis-multimodal-models-section"
    >
      <header className="genesis-org-models__header">
        <div className="genesis-org-models__heading">
          <span className="genesis-org-models__icon" aria-hidden>
            <img src={GENESIS_LOGO_URL} alt="" className="genesis-org-models__brand-logo" />
          </span>
          <h3>{t('genesis.models.multimodalSectionTitle')}</h3>
          {tenantName ? <span className="genesis-org-models__org-pill">{tenantName}</span> : null}
          <span className="genesis-org-models__count">{multimodalModels.length}</span>
        </div>
        <div className="genesis-org-models__header-right">
          <span className="genesis-org-models__managed-note">{t('genesis.models.multimodalManagedNote')}</span>
          <button
            type="button"
            className="genesis-org-models__sync-btn"
            onClick={() => void syncCatalog()}
            disabled={syncing || loading}
            data-testid="genesis-multimodal-sync-btn"
          >
            <RefreshCw size={13} className={syncing || loading ? 'genesis-auth-spin' : ''} aria-hidden />
            <span>{t('genesis.models.syncNow')}</span>
          </button>
        </div>
      </header>
      <div className="genesis-org-models__list">
        {multimodalModels.map((model) => {
          const isPersonal = isGenesisPersonalModel(model);
          const providerIconUrl = getGenesisProviderIconUrl(model.provider_code, model.provider_name);
          const capLabels = modelCapabilityLabels(model, t);
          const runtimeId = `genesis_${model.id}`;
          const boundTools = boundToolsByGenesisId.get(runtimeId) ?? [];
          const purposeKey =
            model.model_type === 'image' || model.model_type === 'video'
              ? 'settingsPanel.multimodal.generation'
              : 'settingsPanel.multimodal.understanding';
          return (
            <article
              key={model.id}
              className={`genesis-org-model-card${isPersonal ? ' genesis-org-model-card--personal' : ''}`}
              data-testid="genesis-multimodal-model-card"
            >
              <div className="genesis-org-model-card__badge-icon" aria-hidden>
                <img src={providerIconUrl} alt="" className="genesis-org-model-card__provider-img" />
              </div>
              <div className="genesis-org-model-card__body">
                <div className="genesis-org-model-card__title-row">
                  <strong className="genesis-org-model-card__name">{model.display_name}</strong>
                  <span className="genesis-org-model-card__tag genesis-org-model-card__tag--provider">
                    {t(purposeKey)}
                  </span>
                  {model.provider_name ? (
                    <span className="genesis-org-model-card__tag genesis-org-model-card__tag--provider">
                      {model.provider_name}
                    </span>
                  ) : null}
                  <span
                    className={`genesis-org-model-card__tag ${
                      isPersonal ? 'genesis-org-model-card__tag--personal' : 'genesis-org-model-card__tag--org'
                    }`}
                  >
                    <img src={GENESIS_LOGO_URL} alt="" className="genesis-org-model-card__tag-logo" aria-hidden="true" />
                    {isPersonal ? t('genesis.models.badgePersonal') : t('genesis.models.badgeOrg')}
                  </span>
                </div>
                <div className="genesis-org-model-card__meta">
                  {capLabels.map((label) => (
                    <span key={label} className="genesis-org-model-card__cap">
                      <span>{label}</span>
                    </span>
                  ))}
                  {boundTools.length > 0 ? (
                    <span className="genesis-org-model-card__cap" style={{ color: '#047857', fontWeight: 500 }}>
                      <span>
                        {t('genesis.models.boundToTools', {
                          tools: boundTools
                            .map((tool) => t(`settingsPanel.multimodal.tools.${tool}`))
                            .join(t('settingsPanel.multimodal.separator')),
                        })}
                      </span>
                    </span>
                  ) : null}
                </div>
              </div>
              <div className="genesis-org-model-card__status">
                <span
                  className={`genesis-org-model-card__ready-pill${
                    isPersonal ? ' genesis-org-model-card__ready-pill--personal' : ''
                  }`}
                >
                  {t('genesis.models.readyInPicker')}
                </span>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
