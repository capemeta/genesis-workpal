import { useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchChartCategory, WorkbenchChartView, WorkbenchPageTrend } from './pageTrend';
import { DEFAULT_PERCENT_DECIMALS, allocateExactPercents, isPercentDecimals } from './percentMath';

const SERIES_COLORS = [
  '#3d4ec8', '#167377', '#a74c14', '#a13970', '#487228', '#793fb3',
  '#2b67a3', '#9e4b45', '#617923', '#806320', '#5a5977', '#474b39',
];

function formatChartNumber(value: number): string {
  if (!Number.isFinite(value)) return '—';
  return value.toLocaleString(undefined, { maximumSignificantDigits: 15 });
}

function resolvePercentDecimals(chart: WorkbenchPageTrend): number {
  return isPercentDecimals(chart.percentDecimals) ? chart.percentDecimals : DEFAULT_PERCENT_DECIMALS;
}

function formatChartPercent(value: number, decimals: number): string {
  if (!Number.isFinite(value)) return '—';
  const normalized = Object.is(value, -0) || Math.abs(value) < (0.5 * (10 ** -decimals)) && value < 0 ? 0 : value;
  return `${normalized.toFixed(decimals)}%`;
}

function truncateLabel(text: string, maxLen: number): string {
  return text.length > maxLen ? `${text.slice(0, maxLen - 1)}…` : text;
}

function resolveDefaultView(chart: WorkbenchPageTrend): WorkbenchChartView {
  if (chart.chartType) {
    return chart.chartType === 'pie' ? 'donut' : chart.chartType;
  }
  if (chart.points && chart.points.length > 0) return 'line';
  return 'horizontal_bar';
}

function resolveSupportedViews(chart: WorkbenchPageTrend, defaultView: WorkbenchChartView): WorkbenchChartView[] {
  if (Array.isArray(chart.supportedViews) && chart.supportedViews.length > 0) {
    const normalized = chart.supportedViews.map((v) => (v === 'pie' ? 'donut' : v));
    return Array.from(new Set(normalized));
  }
  if (chart.points && chart.points.length > 0) {
    return [defaultView, chart.grouping ? 'stacked_bar' : 'bar', 'table'].filter(
      (v, idx, arr) => arr.indexOf(v) === idx,
    ) as WorkbenchChartView[];
  }
  return ['donut', 'horizontal_bar', 'bar', 'table'];
}

export function WorkbenchPageTrendCard({
  chart,
  headerAction,
}: {
  chart: WorkbenchPageTrend;
  headerAction?: ReactNode;
}) {
  const { t } = useTranslation();
  const isTimeSeries = Boolean(chart.points && chart.points.length > 0 && chart.unit);
  const categories: WorkbenchChartCategory[] = useMemo(
    () => (Array.isArray(chart.categories) ? chart.categories : []),
    [chart.categories],
  );
  const defaultView = resolveDefaultView(chart);
  const supportedViews = useMemo(
    () => resolveSupportedViews(chart, defaultView),
    [chart, defaultView],
  );
  const [selectedView, setSelectedView] = useState<WorkbenchChartView | null>(null);
  const effectiveView = selectedView && supportedViews.includes(selectedView) ? selectedView : defaultView;
  const percentDecimals = resolvePercentDecimals(chart);

  const title = chart.title || t('workbenchPageTrend.title');
  const groupLabel = (value: string | null) => value ?? t('workbenchPageTrend.emptyGroup');
  const metricLabel = chart.metric && chart.metric !== 'count'
    ? `${chart.valueColumn || ''}${t(`workbenchChart.metric.${chart.metric}`)}`
    : t('workbenchPageTrend.count');

  const subtitle = isTimeSeries
    ? t('workbenchPageTrend.chartLabel', {
        unit: t(`workbenchPageTrend.${chart.unit}`),
        column: chart.dateColumn || '',
      })
    : t('workbenchChart.categoryLabel', {
        column: chart.groupColumn || '',
        metric: metricLabel,
      });

  const coverageText = useMemo(() => {
    const cov = chart.coverage;
    if (!cov) return '';
    const channelKey = `workbenchChart.channel.${cov.channel}`;
    const channelLabel = t(channelKey, { defaultValue: cov.channel });
    if (cov.status === 'complete') {
      return t('workbenchChart.coverageComplete', {
        rows: cov.capturedRows,
        pages: cov.capturedPages,
        channel: channelLabel,
      });
    }
    if (cov.status === 'partial') {
      return cov.expectedRows != null
        ? t('workbenchChart.coveragePartialTotal', {
            rows: cov.capturedRows,
            expected: cov.expectedRows,
            channel: channelLabel,
          })
        : t('workbenchChart.coveragePartial', {
            rows: cov.capturedRows,
            pages: cov.capturedPages,
            channel: channelLabel,
          });
    }
    return t('workbenchChart.coverageUnknown', {
      rows: cov.capturedRows,
      channel: channelLabel,
    });
  }, [chart.coverage, t]);

  const renderDonut = () => {
    const total = categories.reduce((acc, item) => acc + Math.max(0, item.value), 0);
    if (total <= 0) return null;
    const fallbackPercents = categories.some((item) => item.percent == null)
      ? allocateExactPercents(
          categories.map((item) => Math.max(0, item.value)),
          percentDecimals,
          categories.map((item) => item.label ?? ''),
        )
      : null;
    const cx = 74;
    const cy = 74;
    const radius = 50;
    const strokeWidth = 22;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;

    return (
      <div className="gwb-chart-donut" data-testid="workbench-chart-donut">
        <svg viewBox="0 0 148 148" role="img" aria-label={`${title} · ${subtitle}`}>
          <circle
            cx={cx}
            cy={cy}
            r={radius}
            fill="none"
            className="gwb-chart-donut__track"
            strokeWidth={strokeWidth}
          />
          {categories.map((item, idx) => {
            const val = Math.max(0, item.value);
            const ratio = val / total;
            const dash = ratio * circumference;
            const currentOffset = offset;
            offset += dash;
            const pct = item.percent != null
              ? formatChartPercent(item.percent, percentDecimals)
              : (fallbackPercents?.[idx] ?? formatChartPercent(ratio * 100, percentDecimals));
            return (
              <circle
                key={`${item.label ?? '__empty__'}-${idx}`}
                cx={cx}
                cy={cy}
                r={radius}
                fill="none"
                stroke={SERIES_COLORS[idx % SERIES_COLORS.length]}
                strokeWidth={strokeWidth}
                strokeDasharray={`${dash} ${circumference}`}
                strokeDashoffset={-currentOffset}
                transform={`rotate(-90 ${cx} ${cy})`}
              >
                <title>{`${groupLabel(item.label)}: ${formatChartNumber(item.value)} (${pct})`}</title>
              </circle>
            );
          })}
          <text x={cx} y={cy - 3} textAnchor="middle" className="gwb-chart-donut__total-val">
            {formatChartNumber(chart.total ?? total)}
          </text>
          <text x={cx} y={cy + 12} textAnchor="middle" className="gwb-chart-donut__total-lbl">
            {t('workbenchChart.totalLabel')}
          </text>
        </svg>
        <ul className="gwb-chart-donut__legend" aria-label={chart.groupColumn || title}>
          {categories.map((item, idx) => {
            const pct = item.percent != null
              ? formatChartPercent(item.percent, percentDecimals)
              : (fallbackPercents?.[idx] ?? formatChartPercent((Math.max(0, item.value) / total) * 100, percentDecimals));
            return (
              <li key={`${item.label ?? '__empty__'}-${idx}`}>
                <span
                  className="gwb-chart-donut__swatch"
                  aria-hidden="true"
                  style={{ background: SERIES_COLORS[idx % SERIES_COLORS.length] }}
                />
                <span className="gwb-chart-donut__name" title={groupLabel(item.label)}>
                  {groupLabel(item.label)}
                </span>
                <span className="gwb-chart-donut__num">
                  {formatChartNumber(item.value)}
                  <small> ({pct})</small>
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    );
  };

  const renderHorizontalBar = () => {
    const minVal = Math.min(0, ...categories.map((item) => item.value));
    const range = Math.max(0, ...categories.map((item) => item.value)) - minVal || 1;
    return (
      <div className="gwb-chart-hbar" data-testid="workbench-chart-hbar" role="img" aria-label={`${title} · ${subtitle}`}>
        {categories.map((item, idx) => {
          const widthPct = (Math.abs(item.value) / range) * 100;
          const offset = ((Math.min(0, item.value) - minVal) / range) * 100;
          const pctText = item.percent != null ? ` (${formatChartPercent(item.percent, percentDecimals)})` : '';
          return (
            <div key={`${item.label ?? '__empty__'}-${idx}`} className="gwb-chart-hbar__row">
              <div className="gwb-chart-hbar__meta">
                <span className="gwb-chart-hbar__label" title={groupLabel(item.label)}>
                  {groupLabel(item.label)}
                </span>
                <span className="gwb-chart-hbar__val">
                  {formatChartNumber(item.value)}
                  {pctText}
                </span>
              </div>
              <div className="gwb-chart-hbar__track">
                <div
                  className="gwb-chart-hbar__fill"
                  style={{
                    width: `${widthPct}%`,
                    marginLeft: `${offset}%`,
                    background: SERIES_COLORS[idx % SERIES_COLORS.length],
                  }}
                />
              </div>
            </div>
          );
        })}
      </div>
    );
  };

  const renderVerticalBar = () => {
    const items = isTimeSeries
      ? (chart.points || []).map((p) => ({ label: p.period, value: p.count, percent: undefined }))
      : categories.map((c) => ({ label: groupLabel(c.label), value: c.value, percent: c.percent }));
    if (!items.length) return null;
    const minVal = Math.min(0, ...items.map((item) => item.value));
    const maxVal = Math.max(0, ...items.map((item) => item.value));
    const left = 34;
    const right = 278;
    const top = 18;
    const bottom = 108;
    const scale = (bottom - top) / (maxVal - minVal || 1);
    const baseline = top + maxVal * scale;
    const usableW = right - left;
    const step = usableW / items.length;
    const barW = Math.min(28, step * 0.62);

    return (
      <svg viewBox="0 0 288 138" role="img" aria-label={`${title} · ${subtitle}`} data-testid="workbench-chart-bar">
        <path className="gwb-page-trend__axis" d={`M ${left} ${top} V ${bottom} H ${right}`} />
        <path className="gwb-page-trend__grid" d={`M ${left} ${top} H ${right}`} />
        <text x={left - 5} y={top + 3} textAnchor="end">{formatChartNumber(maxVal)}</text>
        <text x={left - 5} y={bottom + 3} textAnchor="end">{formatChartNumber(minVal)}</text>
        <path className="gwb-page-trend__axis" d={`M ${left} ${baseline} H ${right}`} />
        {items.map((item, idx) => {
          const barH = Math.abs(item.value) * scale;
          const x = left + idx * step + (step - barW) / 2;
          const y = item.value < 0 ? baseline : baseline - barH;
          const color = isTimeSeries ? SERIES_COLORS[0] : SERIES_COLORS[idx % SERIES_COLORS.length];
          return (
            <g key={`${item.label}-${idx}`}>
              <rect x={x} y={y} width={barW} height={barH} rx={2} fill={color}>
                <title>{`${item.label}: ${formatChartNumber(item.value)}${item.percent != null ? ` (${formatChartPercent(item.percent, percentDecimals)})` : ''}`}</title>
              </rect>
              {items.length <= 10 ? (
                <text x={x + barW / 2} y={Math.max(11, y - 3)} textAnchor="middle">
                  {formatChartNumber(item.value)}
                </text>
              ) : null}
              {items.length <= 10 || idx === 0 || idx === items.length - 1 ? (
                <text x={x + barW / 2} y={124} textAnchor="middle">
                  {truncateLabel(item.label, items.length > 6 ? 5 : 8)}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    );
  };

  const renderTimeSeriesLineOrStacked = () => {
    const points = chart.points || [];
    if (!points.length) return null;
    const series = chart.grouping?.series || [{ label: null, counts: points.map(({ count }) => count) }];
    const values = effectiveView === 'stacked_bar'
      ? points.map(({ count }) => count)
      : series.flatMap(({ counts }) => counts.filter((value): value is number => value != null));
    const minCount = Math.min(...values, 0);
    const maxCount = Math.max(...values, 0) || (minCount === 0 ? 1 : 0);
    const toTimestamp = (period: string) => {
      if (chart.unit === 'quarter') {
        const m = /^(\d{4})-Q([1-4])$/.exec(period);
        if (m) return Date.parse(`${m[1]}-${String((Number(m[2]) - 1) * 3 + 1).padStart(2, '0')}-01`);
      }
      return Date.parse(chart.unit === 'month' ? `${period}-01` : period);
    };
    const timestamps = points.map((p) => toTimestamp(p.period));
    const start = timestamps[0];
    const end = timestamps[timestamps.length - 1];
    const useTimeScale = timestamps.length > 1 && timestamps.every(Number.isFinite) && start !== end;
    const left = 33;
    const right = 274;
    const top = 16;
    const bottom = 110;
    const periods = points.map(({ period }, idx) => ({
      period,
      x: !useTimeScale
        ? (points.length === 1 ? (left + right) / 2 : left + ((right - left) * idx) / (points.length - 1))
        : left + (right - left) * ((timestamps[idx] - start) / (end - start)),
    }));
    const y = (count: number) => bottom - (bottom - top) * ((count - minCount) / (maxCount - minCount));
    const first = periods[0];
    const last = periods[periods.length - 1];

    if (effectiveView === 'stacked_bar') {
      const step = (right - left) / points.length;
      const barW = Math.min(24, step * 0.65);
      return (
        <svg viewBox="0 0 286 133" role="img" aria-label={`${title} · ${subtitle}`}>
          <path className="gwb-page-trend__axis" d={`M ${left} ${top} V ${bottom} H ${right}`} />
          <path className="gwb-page-trend__grid" d={`M ${left} ${top} H ${right}`} />
          <text x={left - 5} y={top + 3} textAnchor="end">{formatChartNumber(maxCount)}</text>
          <text x={left - 5} y={bottom + 3} textAnchor="end">0</text>
          <text x={left} y={126} textAnchor="start">{first.period}</text>
          {first !== last ? <text x={right} y={126} textAnchor="end">{last.period}</text> : null}
          {points.map(({ period }, pIdx) => {
            let stackBottom = bottom;
            const x = left + pIdx * step + (step - barW) / 2;
            return (
              <g key={period}>
                {series.map(({ label: group, counts }, sIdx) => {
                  const val = counts[pIdx] || 0;
                  if (val <= 0) return null;
                  const h = ((bottom - top) * val) / maxCount;
                  stackBottom -= h;
                  return (
                    <rect
                      key={`${period}-${sIdx}`}
                      x={x}
                      y={stackBottom}
                      width={barW}
                      height={h}
                      fill={SERIES_COLORS[sIdx % SERIES_COLORS.length]}
                    >
                      <title>{`${period} · ${groupLabel(group)} · ${formatChartNumber(val)}`}</title>
                    </rect>
                  );
                })}
              </g>
            );
          })}
        </svg>
      );
    }

    return (
      <svg viewBox="0 0 286 133" role="img" aria-label={`${title} · ${subtitle}`}>
        <path className="gwb-page-trend__axis" d={`M ${left} ${top} V ${bottom} H ${right}`} />
        <path className="gwb-page-trend__grid" d={`M ${left} ${top} H ${right}`} />
        <text x={left - 5} y={top + 3} textAnchor="end">{formatChartNumber(maxCount)}</text>
        <text x={left - 5} y={bottom + 3} textAnchor="end">{formatChartNumber(minCount)}</text>
        <text x={first.x} y={126} textAnchor={first === last ? 'middle' : 'start'}>{first.period}</text>
        {first !== last ? <text x={last.x} y={126} textAnchor="end">{last.period}</text> : null}
        {series.map(({ label: group, counts }, index) => (
          <g key={index} style={{ color: SERIES_COLORS[index % SERIES_COLORS.length] }}>
            <path className="gwb-page-trend__line" d={periods.map(({ x }, i) => {
              const value = counts[i];
              return value == null ? '' : `${counts[i - 1] == null ? 'M' : 'L'}${x},${y(value)}`;
            }).join(' ')} />
            {periods.map(({ period, x }, i) => {
              const value = counts[i];
              if (value == null || (periods.length > 80 && (counts[i - 1] != null || counts[i + 1] != null))) return null;
              return (
                <circle className="gwb-page-trend__point" key={period} cx={x} cy={y(value)} r={2.8}>
                  <title>{`${period} · ${chart.grouping ? `${groupLabel(group)} · ` : ''}${formatChartNumber(value)}`}</title>
                </circle>
              );
            })}
          </g>
        ))}
      </svg>
    );
  };

  const renderDataTable = () => {
    if (isTimeSeries && chart.points) {
      const series = chart.grouping?.series || [{ label: null, counts: chart.points.map(({ count }) => count) }];
      return (
        <div className="gwb-page-trend__table">
          <table>
            <thead>
              <tr>
                <th scope="col">{t('workbenchPageTrend.period')}</th>
                {chart.grouping ? <th scope="col">{chart.grouping.column}</th> : null}
                <th scope="col">{metricLabel}</th>
              </tr>
            </thead>
            <tbody>
              {chart.points.map(({ period }, i) => series.map(({ label: group, counts }, seriesIndex) => (
                <tr key={`${period}-${seriesIndex}`}>
                  <td>{period}</td>
                  {chart.grouping ? <td>{groupLabel(group)}</td> : null}
                  <td>{counts[i] == null ? '—' : formatChartNumber(counts[i])}</td>
                </tr>
              )))}
            </tbody>
          </table>
        </div>
      );
    }
    const hasPercent = categories.some((c) => c.percent != null);
    return (
      <div className="gwb-page-trend__table">
        <table>
          <thead>
            <tr>
              <th scope="col">{chart.groupColumn || t('workbenchChart.categoryCol')}</th>
              <th scope="col">{metricLabel}</th>
              {hasPercent ? <th scope="col">{t('workbenchChart.percentCol')}</th> : null}
            </tr>
          </thead>
          <tbody>
            {categories.map((item, idx) => (
              <tr key={`${item.label ?? '__empty__'}-${idx}`}>
                <td>{groupLabel(item.label)}</td>
                <td>{formatChartNumber(item.value)}</td>
                {hasPercent ? <td>{item.percent != null ? formatChartPercent(item.percent, percentDecimals) : '-'}</td> : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  };

  const showLegend = isTimeSeries && chart.grouping && effectiveView !== 'table';
  const detailCount = isTimeSeries ? (chart.points?.length || 0) : categories.length;

  return (
    <figure className="gwb-page-trend" data-testid="workbench-page-trend" data-chart-type={effectiveView}>
      <figcaption className="gwb-page-trend__header">
        <div className="gwb-page-trend__title-block">
          <strong>{title}</strong>
          <span>{subtitle}</span>
        </div>
        {(supportedViews.length > 1 || headerAction) ? (
          <div className="gwb-page-trend__header-actions">
            {supportedViews.length > 1 ? (
              <div className="gwb-chart-switcher" role="tablist" aria-label={t('workbenchChart.switchView')}>
                {supportedViews.map((view) => (
                  <button
                    key={view}
                    type="button"
                    role="tab"
                    aria-selected={effectiveView === view}
                    className={`gwb-chart-switcher__btn${effectiveView === view ? ' gwb-chart-switcher__btn--active' : ''}`}
                    onClick={() => setSelectedView(view)}
                  >
                    {t(`workbenchChart.view.${view}`)}
                  </button>
                ))}
              </div>
            ) : null}
            {headerAction ? headerAction : null}
          </div>
        ) : null}
      </figcaption>

      {effectiveView === 'table' ? renderDataTable() : null}
      {effectiveView === 'donut' ? renderDonut() : null}
      {effectiveView === 'horizontal_bar' ? renderHorizontalBar() : null}
      {effectiveView === 'bar' ? renderVerticalBar() : null}
      {effectiveView === 'line' || effectiveView === 'stacked_bar' ? renderTimeSeriesLineOrStacked() : null}

      {showLegend && chart.grouping ? (
        <ul className="gwb-page-trend__legend" aria-label={chart.grouping.column}>
          {chart.grouping.series.map(({ label: group }, index) => (
            <li key={index}>
              <span aria-hidden="true" style={{ background: SERIES_COLORS[index % SERIES_COLORS.length] }} />
              {groupLabel(group)}
            </li>
          ))}
        </ul>
      ) : null}

      {coverageText ? (
        <div
          className={`gwb-chart-coverage gwb-chart-coverage--${chart.coverage?.status || 'unknown'}`}
          data-testid="workbench-chart-coverage"
        >
          {coverageText}
        </div>
      ) : null}

      {effectiveView !== 'table' ? (
        <details>
          <summary data-testid="workbench-page-trend-data-toggle">
            {isTimeSeries
              ? t('workbenchPageTrend.pointDetails', { count: detailCount })
              : t('workbenchChart.categoryDetails', { count: detailCount })}
          </summary>
          {renderDataTable()}
        </details>
      ) : null}
    </figure>
  );
}

export const WorkbenchChartCard = WorkbenchPageTrendCard;
