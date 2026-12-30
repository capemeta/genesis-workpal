import type { ReactNode } from 'react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { BadgeCheck, Building2, Globe, ShieldCheck, UserRound } from 'lucide-react';
import type { EntityHeaderTagItem } from '../../components/ui/EntityHeader/EntityHeader';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import {
  originBadgeI18nKey,
  originDefaultPublisherI18nKey,
  originDescriptionI18nKey,
  resolveAssetProvenance,
  type AssetOriginType,
  type AssetProvenanceInput,
} from './assetProvenance';
import './AssetOriginBadge.css';

export function renderOriginIcon(originType: AssetOriginType, size = 11): ReactNode {
  switch (originType) {
    case 'official':
      return <ShieldCheck size={size} strokeWidth={2.1} aria-hidden="true" />;
    case 'org':
      return <Building2 size={size} strokeWidth={2.1} aria-hidden="true" />;
    case 'community':
      return <UserRound size={size} strokeWidth={2.1} aria-hidden="true" />;
    case 'vendor':
      return <BadgeCheck size={size} strokeWidth={2.1} aria-hidden="true" />;
    case 'synced':
    default:
      return <Globe size={size} strokeWidth={2} aria-hidden="true" />;
  }
}

export function buildOriginTooltip(
  input: AssetProvenanceInput | null | undefined,
  t: TFunction,
): string {
  const prov = resolveAssetProvenance(input);
  const label = prov.originLabel || t(originDescriptionI18nKey(prov.originType));
  const publisher = prov.publisherName || t(originDefaultPublisherI18nKey(prov.originType));
  const parts = [
    `${t('genesis.marketplace.fields.source')}: ${label}`,
    `${t('genesis.marketplace.fields.publisher')}: ${publisher}`,
  ];
  if (prov.upstreamAuthor && prov.upstreamAuthor !== publisher) {
    parts.push(`${t('genesis.marketplace.fields.upstreamAuthor')}: ${prov.upstreamAuthor}`);
  }
  return parts.join(' | ');
}

/**
 * Build a structured EntityHeaderTagItem so PageCard / EntityHeader cards render
 * the provenance badge natively inside the measured single-line tag bar.
 */
export function createOriginHeaderTag(
  input: AssetProvenanceInput | null | undefined,
  t: TFunction,
): EntityHeaderTagItem | null {
  if (!input) return null;
  const prov = resolveAssetProvenance(input);
  if (prov.isLocalOnly) return null;
  return {
    label: t(originBadgeI18nKey(prov.originType)),
    icon: renderOriginIcon(prov.originType, 11),
    variant: `origin-${prov.originType}`,
    testId: 'asset-origin-badge',
    tooltip: buildOriginTooltip(input, t),
  };
}

interface AssetOriginBadgeProps {
  provenance: AssetProvenanceInput | null | undefined;
  size?: 'compact' | 'default';
  showTooltip?: boolean;
  className?: string;
}

export function AssetOriginBadge({
  provenance,
  size = 'compact',
  showTooltip = true,
  className = '',
}: AssetOriginBadgeProps) {
  const { t } = useTranslation();
  const { tooltip: tooltipNode, handlers } = useAdaptiveTooltip({ placement: 'top' });

  if (!provenance) return null;
  const resolved = resolveAssetProvenance(provenance);
  if (resolved.isLocalOnly) return null;

  const tooltipText = showTooltip ? buildOriginTooltip(provenance, t) : undefined;
  const classes = [
    'genesis-origin-badge',
    `genesis-origin-badge--${size}`,
    `genesis-origin-badge--${resolved.originType}`,
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <>
      <span
        className={classes}
        data-testid="asset-origin-badge"
        data-origin-type={resolved.originType}
        data-tooltip={tooltipText}
        {...(tooltipText ? handlers : {})}
      >
        {renderOriginIcon(resolved.originType, size === 'default' ? 12 : 11)}
        <span>{t(originBadgeI18nKey(resolved.originType))}</span>
      </span>
      {tooltipNode}
    </>
  );
}
