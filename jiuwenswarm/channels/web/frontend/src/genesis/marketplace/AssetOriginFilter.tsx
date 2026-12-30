import { useTranslation } from 'react-i18next';
import { renderOriginIcon } from './AssetOriginBadge';
import {
  ASSET_ORIGIN_TYPES,
  originBadgeI18nKey,
  type AssetOriginFilterValue,
  type AssetOriginType,
} from './assetProvenance';
import './AssetOriginBadge.css';

interface AssetOriginFilterProps {
  value: AssetOriginFilterValue;
  onChange: (next: AssetOriginFilterValue) => void;
  /** Optional counts per origin type; when supplied, zero-count inactive origins can be hidden when compact=true. */
  counts?: Partial<Record<AssetOriginType, number>>;
  /** When true, only render origins that have count > 0 (plus the active filter). */
  hideEmpty?: boolean;
  className?: string;
  testId?: string;
}

export function AssetOriginFilter({
  value,
  onChange,
  counts,
  hideEmpty = false,
  className = '',
  testId = 'asset-origin-filter',
}: AssetOriginFilterProps) {
  const { t } = useTranslation();

  const visibleOrigins = ASSET_ORIGIN_TYPES.filter((origin) => {
    if (!hideEmpty || !counts) return true;
    return value === origin || (counts[origin] ?? 0) > 0;
  });

  // If hiding empty and at most 1 origin exists (and filter is 'all'), avoid visual noise.
  if (hideEmpty && value === 'all' && visibleOrigins.length <= 1) {
    return null;
  }

  return (
    <div
      className={`genesis-origin-filter ${className}`.trim()}
      role="group"
      aria-label={t('genesis.marketplace.filter.ariaLabel')}
      data-testid={testId}
    >
      <button
        type="button"
        onClick={() => onChange('all')}
        className={`genesis-origin-filter__pill${value === 'all' ? ' genesis-origin-filter__pill--active' : ''}`}
        aria-pressed={value === 'all'}
        data-testid={`${testId}-all`}
      >
        <span>{t('genesis.marketplace.filter.all')}</span>
      </button>
      {visibleOrigins.map((origin) => {
        const active = value === origin;
        const count = counts?.[origin];
        return (
          <button
            key={origin}
            type="button"
            onClick={() => onChange(active ? 'all' : origin)}
            className={`genesis-origin-filter__pill${active ? ' genesis-origin-filter__pill--active' : ''}`}
            aria-pressed={active}
            data-testid={`${testId}-${origin}`}
          >
            {renderOriginIcon(origin, 11)}
            <span>{t(originBadgeI18nKey(origin))}</span>
            {typeof count === 'number' && count > 0 ? (
              <span className="genesis-origin-filter__count">{count}</span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
