import { useMemo, useState } from 'react';
import { BarChart3 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { formatTokensCompact } from './genesisBillingHelpers';
import type { GenesisUsageQueryData } from './genesisModelsApi';
import {
  extractPrimaryMetricValue,
  formatExactInteger,
  formatPrimaryMetric,
  parseDecimalCount,
  type ResolvedUsageDisplayMode,
} from './genesisUsageHelpers';

interface GenesisUsageTrendChartProps {
  data: GenesisUsageQueryData;
  mode: ResolvedUsageDisplayMode;
}

export function GenesisUsageTrendChart({ data, mode }: GenesisUsageTrendChartProps): JSX.Element {
  const { t } = useTranslation();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const series = data.series ?? [];
  const billingMeta = data.meta?.billing ?? null;

  const points = useMemo(
    () =>
      series.map((pt) => {
        const value = pt.coverage_state === 'unavailable' ? 0 : extractPrimaryMetricValue(pt.metrics, mode);
        const calls = parseDecimalCount(pt.metrics?.attempt_counts?.dispatched);
        const inTokens = parseDecimalCount(pt.metrics?.tokens?.input?.confirmed_subtotal);
        const outTokens = parseDecimalCount(pt.metrics?.tokens?.output?.confirmed_subtotal);
        return {
          date: pt.date,
          shortDate: pt.date.slice(5),
          value,
          calls,
          inTokens,
          outTokens,
          unavailable: pt.coverage_state === 'unavailable',
        };
      }),
    [series, mode],
  );

  const hasAnyData = points.some((p) => p.value > 0 || p.calls > 0);
  if (!hasAnyData) {
    return (
      <div className="genesis-usage-empty" data-testid="genesis-usage-trend-empty">
        <BarChart3 size={18} aria-hidden />
        <span>{t('genesis.models.usageModal.trendEmpty')}</span>
      </div>
    );
  }

  const maxVal = Math.max(1, ...points.map((p) => p.value));
  const width = 760;
  const height = 156;
  const padLeft = 10;
  const padRight = 10;
  const padTop = 14;
  const padBottom = 26;
  const chartW = width - padLeft - padRight;
  const chartH = height - padTop - padBottom;
  const colW = chartW / Math.max(1, points.length);
  const barW = Math.max(6, Math.min(26, colW * 0.52));

  const lineCoords = points.map((p, idx) => {
    const x = padLeft + colW * idx + colW / 2;
    const y = padTop + chartH - (p.value / maxVal) * chartH;
    return { x, y };
  });

  const polylinePoints = lineCoords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
  const areaPath =
    lineCoords.length > 0
      ? `M ${lineCoords[0].x.toFixed(1)} ${(padTop + chartH).toFixed(1)} ` +
        lineCoords.map((c) => `L ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ') +
        ` L ${lineCoords[lineCoords.length - 1].x.toFixed(1)} ${(padTop + chartH).toFixed(1)} Z`
      : '';

  const hovered = hoveredIdx != null ? points[hoveredIdx] ?? null : null;
  const labelStep = points.length > 16 ? 5 : points.length > 9 ? 2 : 1;

  return (
    <div
      className="genesis-usage-chart"
      onMouseLeave={() => setHoveredIdx(null)}
      data-testid="genesis-usage-trend-chart"
    >
      {hovered ? (
        <div className="genesis-usage-chart__tooltip" role="status">
          <span className="genesis-usage-chart__tooltip-date">{hovered.date}</span>
          <strong className="genesis-usage-chart__tooltip-val">
            {formatPrimaryMetric(hovered.value, mode, billingMeta)}
          </strong>
          <span className="genesis-usage-chart__tooltip-meta">
            {t('genesis.models.usageModal.trendTooltipCalls', { count: formatExactInteger(hovered.calls) })} ·{' '}
            {t('genesis.models.usageModal.kpiInOut', {
              input: formatTokensCompact(hovered.inTokens),
              output: formatTokensCompact(hovered.outTokens),
            })}
          </span>
        </div>
      ) : null}

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="genesis-usage-chart__svg"
        role="img"
        aria-label={t('genesis.models.usageModal.trendTitle')}
      >
        <defs>
          <linearGradient id="genesisUsageAreaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="currentColor" stopOpacity="0.22" />
            <stop offset="100%" stopColor="currentColor" stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {[0, 0.5, 1].map((ratio) => {
          const y = padTop + chartH * (1 - ratio);
          return (
            <line
              key={ratio}
              x1={padLeft}
              x2={width - padRight}
              y1={y}
              y2={y}
              className="genesis-usage-chart__grid"
            />
          );
        })}

        {areaPath ? <path d={areaPath} className="genesis-usage-chart__area" /> : null}

        {points.map((p, idx) => {
          const cx = padLeft + colW * idx + colW / 2;
          const bh = p.value > 0 ? Math.max(3, (p.value / maxVal) * chartH) : 0;
          const by = padTop + chartH - bh;
          const isHovered = hoveredIdx === idx;
          return (
            <g
              key={p.date}
              onMouseEnter={() => setHoveredIdx(idx)}
              className="genesis-usage-chart__col"
            >
              <rect
                x={padLeft + colW * idx}
                y={padTop}
                width={colW}
                height={chartH}
                fill="transparent"
              />
              {bh > 0 ? (
                <rect
                  x={cx - barW / 2}
                  y={by}
                  width={barW}
                  height={bh}
                  rx={Math.min(4, barW / 2)}
                  className={
                    isHovered
                      ? 'genesis-usage-chart__bar genesis-usage-chart__bar--active'
                      : 'genesis-usage-chart__bar'
                  }
                />
              ) : null}
              {idx % labelStep === 0 || idx === points.length - 1 ? (
                <text
                  x={cx}
                  y={height - 6}
                  textAnchor="middle"
                  className="genesis-usage-chart__xlabel"
                >
                  {p.shortDate}
                </text>
              ) : null}
            </g>
          );
        })}

        {lineCoords.length > 1 ? (
          <polyline
            points={polylinePoints}
            fill="none"
            className="genesis-usage-chart__line"
          />
        ) : null}

        {hoveredIdx != null && lineCoords[hoveredIdx] ? (
          <circle
            cx={lineCoords[hoveredIdx].x}
            cy={lineCoords[hoveredIdx].y}
            r={4.5}
            className="genesis-usage-chart__dot"
          />
        ) : null}
      </svg>
    </div>
  );
}
