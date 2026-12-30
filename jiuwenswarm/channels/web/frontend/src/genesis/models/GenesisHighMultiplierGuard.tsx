import { ExternalLink, Sparkles, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { ModelEntry } from '../../types';
import { getModelDisplayName } from '../../features/settings/modules/models/modelPresentation';
import type { GenesisQuotaSummary } from './genesisModelsApi';
import {
  computeResetCountdown,
  isHighMultiplierFlagshipModel,
  pickEconomyFallbackModel,
  resolveQuotaAlertLevel,
} from './genesisBillingHelpers';
import './GenesisHighMultiplierGuard.css';

interface GenesisHighMultiplierGuardProps {
  currentModel: ModelEntry | null | undefined;
  models: ModelEntry[];
  quota: GenesisQuotaSummary | null;
  quotaErrorMessage?: string | null;
  dismissed: boolean;
  disabled?: boolean;
  onSwitchModel: (target: ModelEntry) => void;
  onRequestQuota?: () => void;
  onDismiss: () => void;
}

/**
 * Gentle, non-blocking cost-guard & 429 quota-recovery strip shown when the user selects
 * a flagship (>=5x) enterprise model, approaches org quota, or hits a 429 quota block.
 */
export function GenesisHighMultiplierGuard({
  currentModel,
  models,
  quota,
  quotaErrorMessage,
  dismissed,
  disabled = false,
  onSwitchModel,
  onRequestQuota,
  onDismiss,
}: GenesisHighMultiplierGuardProps): JSX.Element | null {
  const { t } = useTranslation();
  if (disabled) return null;

  const hasExplicit429 = Boolean(quotaErrorMessage);
  if (dismissed && !hasExplicit429) return null;
  if (!currentModel && !hasExplicit429) return null;

  const alertLevel = hasExplicit429 ? 'danger' : resolveQuotaAlertLevel(quota);
  const isFlagship = currentModel ? isHighMultiplierFlagshipModel(currentModel) : false;
  const currentBadge = currentModel?.genesis_meta?.billing_badge;
  const currentIsFree = Boolean(
    currentBadge?.is_free ||
      currentBadge?.multiplier_bps === 0 ||
      currentBadge?.promo_label === '限时免费' ||
      currentBadge?.promo_label === '闲时免费',
  );

  const shouldWarnQuota = hasExplicit429 || ((alertLevel === 'warn' || alertLevel === 'danger') && !currentIsFree);
  if (!isFlagship && !shouldWarnQuota) return null;

  const fallback = pickEconomyFallbackModel(models, currentModel?.model_id, !shouldWarnQuota);
  if (!fallback && !hasExplicit429 && !(alertLevel === 'danger' && onRequestQuota)) return null;

  const fallbackBadge = fallback?.genesis_meta?.billing_badge;
  const fallbackBadgeText =
    fallbackBadge?.promo_label === '限时免费' || fallbackBadge?.promo_label === '闲时免费'
      ? fallbackBadge.promo_label
      : fallbackBadge?.multiplier_label || t('genesis.models.billing.tiers.free');
  const fallbackName = fallback ? getModelDisplayName(fallback) : '';
  const unitName = currentBadge?.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');

  const countdown = computeResetCountdown(quota?.reset_at);
  const resetSuffix =
    countdown == null
      ? ''
      : countdown.days > 0
        ? ` · ${t('genesis.models.billing.resetInDays', { days: countdown.days })}`
        : countdown.hours > 0
          ? ` · ${t('genesis.models.billing.resetInHours', { hours: countdown.hours })}`
          : ` · ${t('genesis.models.billing.resetSoon')}`;

  const tone = alertLevel === 'danger' ? 'danger' : 'amber';
  const hintText =
    alertLevel === 'danger'
      ? `${t('genesis.models.billing.guardQuotaDangerHint')}${resetSuffix}`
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
      <span className="genesis-multiplier-guard__text" title={quotaErrorMessage || hintText}>
        {hintText}
      </span>
      {fallback ? (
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
      ) : null}
      {(alertLevel === 'danger' || alertLevel === 'warn') && onRequestQuota ? (
        <button
          type="button"
          className="genesis-multiplier-guard__action genesis-multiplier-guard__action--secondary"
          data-testid="genesis-high-multiplier-guard-request"
          onClick={onRequestQuota}
        >
          <span>{t('genesis.models.billing.guardRequestQuota')}</span>
          <ExternalLink size={10.5} aria-hidden />
        </button>
      ) : null}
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
