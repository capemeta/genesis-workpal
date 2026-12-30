import { Sparkles, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { ModelEntry } from '../../types';
import { getModelDisplayName } from '../../features/settings/modules/models/modelPresentation';
import type { GenesisQuotaSummary } from './genesisModelsApi';
import {
  isHighMultiplierFlagshipModel,
  pickEconomyFallbackModel,
  resolveQuotaAlertLevel,
} from './genesisBillingHelpers';
import './GenesisHighMultiplierGuard.css';

interface GenesisHighMultiplierGuardProps {
  currentModel: ModelEntry | null | undefined;
  models: ModelEntry[];
  quota: GenesisQuotaSummary | null;
  dismissed: boolean;
  disabled?: boolean;
  onSwitchModel: (target: ModelEntry) => void;
  onDismiss: () => void;
}

/**
 * Gentle, non-blocking cost-guard strip shown when the user selects a flagship (>=5x)
 * enterprise model or when org quota approaches/hits its limit, offering a one-click
 * switch to an economy/free enterprise model.
 */
export function GenesisHighMultiplierGuard({
  currentModel,
  models,
  quota,
  dismissed,
  disabled = false,
  onSwitchModel,
  onDismiss,
}: GenesisHighMultiplierGuardProps): JSX.Element | null {
  const { t } = useTranslation();
  if (dismissed || disabled || !currentModel) return null;

  const alertLevel = resolveQuotaAlertLevel(quota);
  const isFlagship = isHighMultiplierFlagshipModel(currentModel);
  const currentBadge = currentModel.genesis_meta?.billing_badge;
  const currentIsFree = Boolean(
    currentBadge?.is_free ||
      currentBadge?.multiplier_bps === 0 ||
      currentBadge?.promo_label === '限时免费' ||
      currentBadge?.promo_label === '闲时免费',
  );

  const shouldWarnQuota = (alertLevel === 'warn' || alertLevel === 'danger') && !currentIsFree;
  if (!isFlagship && !shouldWarnQuota) return null;

  const fallback = pickEconomyFallbackModel(models, currentModel.model_id, !shouldWarnQuota);
  if (!fallback) return null;

  const fallbackBadge = fallback.genesis_meta?.billing_badge;
  const fallbackBadgeText =
    fallbackBadge?.promo_label === '限时免费' || fallbackBadge?.promo_label === '闲时免费'
      ? fallbackBadge.promo_label
      : fallbackBadge?.multiplier_label || t('genesis.models.billing.tiers.free');
  const fallbackName = getModelDisplayName(fallback);
  const unitName = currentBadge?.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');

  const tone = alertLevel === 'danger' ? 'danger' : 'amber';
  const hintText =
    alertLevel === 'danger'
      ? t('genesis.models.billing.guardQuotaDangerHint')
      : shouldWarnQuota
        ? t('genesis.models.billing.guardQuotaWarnHint')
        : t('genesis.models.billing.guardFlagshipHint', {
            multiplier: currentBadge?.multiplier_label || '5x+',
            unit: unitName,
          });

  return (
    <div
      className={`genesis-multiplier-guard genesis-multiplier-guard--${tone}`}
      role="status"
      data-testid="genesis-high-multiplier-guard"
    >
      <Sparkles size={13} className="genesis-multiplier-guard__icon" aria-hidden />
      <span className="genesis-multiplier-guard__text">{hintText}</span>
      <button
        type="button"
        className="genesis-multiplier-guard__action"
        data-testid="genesis-high-multiplier-guard-switch"
        onClick={() => onSwitchModel(fallback)}
      >
        {t('genesis.models.billing.guardSwitchAction', {
          model: fallbackName,
          badge: fallbackBadgeText,
        })}
      </button>
      <button
        type="button"
        className="genesis-multiplier-guard__close"
        onClick={onDismiss}
        title={t('genesis.models.billing.guardDismiss')}
        aria-label={t('genesis.models.billing.guardDismiss')}
      >
        <X size={12} aria-hidden />
      </button>
    </div>
  );
}
