import type { ModelEntry } from '../../../../types';
import { GENESIS_PLATFORM_MODEL_SOURCE } from '../../../../genesis/models/genesisModelsApi';
import { stripLoginModelSuffix } from '../../../free-models/loginModelName';
import { displayModelProtocol } from './modelAdapters';
import type { ModelTranslate } from './modelTranslation';
import { getVendorLabel } from './modelVendorLabels';

/** Primary label shown in pickers and cards. */
export function getModelDisplayName(model: ModelEntry): string {
  return model.alias?.trim() || model.model_name;
}

/** Compact vendor display label shown alongside model names in pickers. */
export function getModelVendorLabel(model: ModelEntry, t: ModelTranslate): string | null {
  if (model.source === GENESIS_PLATFORM_MODEL_SOURCE) {
    const providerName = model.genesis_meta?.provider_name?.trim();
    return providerName || null;
  }
  if (model.model_provider === 'OpenAIAccount') {
    return t('settingsPanel.models.openaiAccount');
  }
  const vendorKey = model.vendor_key?.trim();
  if (!vendorKey) return null;
  return getVendorLabel(vendorKey, t)
    .replace(/[（(][^）)]*[）)]/g, '')
    .trim() || null;
}

/**
 * Secondary identity line: provider · protocol · model id
 * e.g. "自定义 · OpenAI · GLM-5.2"
 */
export function formatModelMetadata(model: ModelEntry, t: ModelTranslate): string {
  if (model.source === GENESIS_PLATFORM_MODEL_SOURCE) {
    const providerName = model.genesis_meta?.provider_name?.trim();
    const scopeLabel =
      model.genesis_meta?.resource_scope === 'user'
        ? t('genesis.models.personalMetadataLabel')
        : t('genesis.models.metadataLabel');
    return providerName ? `${providerName} · ${scopeLabel}` : scopeLabel;
  }
  const protocolLabel = t(`settingsPanel.models.protocols.${displayModelProtocol(model)}`);
  if (model.model_provider === 'OpenAIAccount') {
    return [t('settingsPanel.models.openaiAccount'), protocolLabel, model.model_name].join(' · ');
  }
  const vendorKey = model.vendor_key?.trim();
  const providerLabel = vendorKey ? getVendorLabel(vendorKey, t) : t('settingsPanel.models.customVendor');
  return [providerLabel, protocolLabel, stripLoginModelSuffix(model.model_name)].join(' · ');
}
