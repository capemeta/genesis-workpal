import { useTranslation } from 'react-i18next';
import { BadgeCheck, Info } from 'lucide-react';
import { AssetOriginBadge } from './AssetOriginBadge';
import {
  originDefaultPublisherI18nKey,
  originDescriptionI18nKey,
  resolveAssetProvenance,
  type AssetProvenanceInput,
} from './assetProvenance';
import './AssetOriginBadge.css';

interface AssetProvenanceBarProps {
  provenance: AssetProvenanceInput | null | undefined;
  /** Optional explicit version string override (e.g. from detail response). */
  version?: string | null;
  /** Optional formatted update time string (or pass updateTime inside provenance). */
  updatedAtLabel?: string | null;
  className?: string;
  testId?: string;
}

function formatDateFromMs(timestampMs: number, language: string): string {
  if (!timestampMs || !Number.isFinite(timestampMs)) return '';
  try {
    return new Intl.DateTimeFormat(language.startsWith('en') ? 'en-US' : 'zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).format(new Date(timestampMs));
  } catch {
    return '';
  }
}

export function AssetProvenanceBar({
  provenance,
  version,
  updatedAtLabel,
  className = '',
  testId = 'asset-provenance-bar',
}: AssetProvenanceBarProps) {
  const { t, i18n } = useTranslation();
  if (!provenance) return null;

  const resolved = resolveAssetProvenance(provenance);
  if (resolved.isLocalOnly) return null;

  const publisherDisplay =
    resolved.publisherName || t(originDefaultPublisherI18nKey(resolved.originType));
  const originDetailText =
    resolved.originLabel || t(originDescriptionI18nKey(resolved.originType));
  const showUpstreamAuthor =
    Boolean(resolved.upstreamAuthor) && resolved.upstreamAuthor !== publisherDisplay;
  const effectiveVersion = (version ?? resolved.version ?? '').trim();
  const effectiveUpdated =
    (updatedAtLabel ?? '').trim() || formatDateFromMs(resolved.updateTime, i18n.language || 'zh');

  const trustNoticeKey =
    resolved.originType === 'community'
      ? 'genesis.marketplace.trustNotice.community'
      : resolved.originType === 'synced'
        ? 'genesis.marketplace.trustNotice.synced'
        : null;

  return (
    <section
      className={`genesis-provenance-bar ${className}`.trim()}
      data-testid={testId}
      data-origin-type={resolved.originType}
      aria-label={t('genesis.marketplace.provenanceAriaLabel')}
    >
      <div className="genesis-provenance-bar__grid">
        <div className="genesis-provenance-bar__item" data-testid={`${testId}-origin`}>
          <span className="genesis-provenance-bar__key">
            {t('genesis.marketplace.fields.source')}
          </span>
          <span className="genesis-provenance-bar__value">
            <AssetOriginBadge provenance={provenance} size="default" showTooltip={false} />
            <span className="genesis-provenance-bar__sub">{originDetailText}</span>
          </span>
        </div>

        <span className="genesis-provenance-bar__divider" aria-hidden="true" />

        <div className="genesis-provenance-bar__item" data-testid={`${testId}-publisher`}>
          <span className="genesis-provenance-bar__key">
            {t('genesis.marketplace.fields.publisher')}
          </span>
          <span className="genesis-provenance-bar__value">
            <span>{publisherDisplay}</span>
            {resolved.publisherVerified ? (
              <BadgeCheck
                size={14}
                strokeWidth={2.2}
                className="genesis-provenance-bar__verified"
                aria-label={t('genesis.marketplace.verifiedPublisher')}
              />
            ) : null}
            {showUpstreamAuthor ? (
              <span className="genesis-provenance-bar__sub">
                ({t('genesis.marketplace.fields.upstreamAuthor')}: {resolved.upstreamAuthor})
              </span>
            ) : null}
          </span>
        </div>

        {effectiveVersion ? (
          <>
            <span className="genesis-provenance-bar__divider" aria-hidden="true" />
            <div className="genesis-provenance-bar__item" data-testid={`${testId}-version`}>
              <span className="genesis-provenance-bar__key">
                {t('genesis.marketplace.fields.version')}
              </span>
              <span className="genesis-provenance-bar__value genesis-provenance-bar__value--tabular">
                {effectiveVersion.startsWith('v') ? effectiveVersion : `v${effectiveVersion}`}
              </span>
            </div>
          </>
        ) : null}

        {effectiveUpdated ? (
          <>
            <span className="genesis-provenance-bar__divider" aria-hidden="true" />
            <div className="genesis-provenance-bar__item" data-testid={`${testId}-updated`}>
              <span className="genesis-provenance-bar__key">
                {t('genesis.marketplace.fields.updatedAt')}
              </span>
              <span className="genesis-provenance-bar__value genesis-provenance-bar__value--tabular">
                {effectiveUpdated}
              </span>
            </div>
          </>
        ) : null}
      </div>

      {trustNoticeKey ? (
        <div
          className={`genesis-provenance-bar__notice genesis-provenance-bar__notice--${resolved.originType}`}
          data-testid={`${testId}-notice`}
        >
          <Info size={13} className="genesis-provenance-bar__notice-icon" aria-hidden="true" />
          <span>{t(trustNoticeKey)}</span>
        </div>
      ) : null}
    </section>
  );
}
