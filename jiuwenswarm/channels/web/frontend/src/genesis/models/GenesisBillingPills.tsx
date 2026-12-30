import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import type { GenesisModelBillingBadge } from './genesisModelsApi';
import { getBillingTierVisual } from './genesisBillingHelpers';
import './GenesisBillingPills.css';

export function formatBillingBadgeTooltip(
  badge: GenesisModelBillingBadge | null | undefined,
  t: TFunction,
): string | null {
  if (!badge || !badge.is_priced) return null;
  const multLabel = badge.multiplier_label;
  const baseMultLabel = badge.base_multiplier_label;
  const promoLabel = badge.promo_label;
  if (!multLabel && !promoLabel) return null;

  const visual = getBillingTierVisual(badge);
  const unitName = badge.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');
  const lines: string[] = [];

  if (visual.isFreePromo) {
    const label = promoLabel || t('genesis.models.billing.tiers.free');
    const origForFree = baseMultLabel && baseMultLabel !== '免费' ? baseMultLabel : (!visual.isBaseFree && multLabel && multLabel !== '免费' ? multLabel : null);
    lines.push(
      origForFree
        ? t('genesis.models.billing.tooltipFreePromoWithBase', {
            promo: label,
            unit: unitName,
            multiplier: origForFree,
          })
        : t('genesis.models.billing.tooltipFreePromo', {
            promo: label,
            unit: unitName,
          }),
    );
    if (badge.promo_detail) lines.push(badge.promo_detail);
    return lines.join('\n');
  }

  if (visual.isBaseFree) {
    return t('genesis.models.billing.tooltipFreeModel', { unit: unitName });
  }

  const tierLabel = t(`genesis.models.billing.tiers.${visual.tier}`);
  if (badge.price_status === 'discounted' && multLabel) {
    lines.push(
      t('genesis.models.billing.tooltipDiscounted', {
        promo: promoLabel || t('genesis.models.billing.discountFallback'),
        multiplier: multLabel,
        base: baseMultLabel && baseMultLabel !== multLabel ? baseMultLabel : multLabel,
      }),
    );
  } else if (badge.price_status === 'peak' && multLabel) {
    lines.push(
      t('genesis.models.billing.tooltipPeak', {
        promo: promoLabel || t('genesis.models.billing.peakFallback'),
        multiplier: multLabel,
        base: baseMultLabel && baseMultLabel !== multLabel ? baseMultLabel : multLabel,
      }),
    );
  } else if (multLabel) {
    lines.push(
      t('genesis.models.billing.tooltipMultiplier', {
        multiplier: multLabel,
        tier: tierLabel,
        unit: unitName,
      }),
    );
  }

  if (badge.promo_detail) {
    lines.push(badge.promo_detail);
  } else if (promoLabel && badge.price_status === 'normal') {
    lines.push(t('genesis.models.billing.tooltipPromoOverlay', { promo: promoLabel }));
  }

  if (badge.schedule_hint) {
    lines.push(t('genesis.models.billing.tooltipScheduleHint', { hint: badge.schedule_hint }));
  }

  return lines.join('\n');
}

interface GenesisBillingPillsProps {
  badge?: GenesisModelBillingBadge | null;
  compact?: boolean;
  className?: string;
}

export function GenesisBillingPills({
  badge,
  compact = false,
  className,
}: GenesisBillingPillsProps): JSX.Element | null {
  const { t } = useTranslation();
  if (!badge || !badge.is_priced) return null;
  const multLabel = badge.multiplier_label;
  const baseMultLabel = badge.base_multiplier_label;
  const promoLabel = badge.promo_label;
  if (!multLabel && !promoLabel) return null;

  const visual = getBillingTierVisual(badge);
  const title = formatBillingBadgeTooltip(badge, t) ?? undefined;
  const isPeak = badge.price_status === 'peak';
  const isDiscounted = badge.price_status === 'discounted';
  const strikeLabel =
    !compact &&
    baseMultLabel &&
    baseMultLabel !== '免费' &&
    (visual.isFreePromo || ((isDiscounted || isPeak) && baseMultLabel !== multLabel))
      ? baseMultLabel
      : !compact && visual.isFreePromo && multLabel && multLabel !== '免费' && !visual.isBaseFree
        ? multLabel
        : null;

  return (
    <span
      className={`genesis-billing-pills${compact ? ' genesis-billing-pills--compact' : ''}${className ? ` ${className}` : ''}`}
      title={title}
      data-testid={compact ? 'genesis-billing-pills-compact' : 'genesis-billing-pills'}
    >
      {strikeLabel ? (
        <span className="genesis-billing-pill genesis-billing-pill--struck">{strikeLabel}</span>
      ) : null}
      {visual.isFreePromo ? (
        <span className="genesis-billing-pill genesis-billing-pill--emerald genesis-billing-pill--promo-free">
          {promoLabel || t('genesis.models.billing.tiers.free')}
        </span>
      ) : (
        <>
          {multLabel ? (
            <span className={`genesis-billing-pill genesis-billing-pill--${visual.toneClass}`}>
              {multLabel}
            </span>
          ) : null}
          {!compact && promoLabel ? (
            <span
              className={`genesis-billing-pill ${isPeak ? 'genesis-billing-pill--amber' : 'genesis-billing-pill--sky'}`}
            >
              {promoLabel}
            </span>
          ) : null}
        </>
      )}
    </span>
  );
}
