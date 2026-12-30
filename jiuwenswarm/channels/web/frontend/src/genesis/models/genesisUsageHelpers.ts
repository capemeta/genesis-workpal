/**
 * Pure formatting and date-window helpers for WorkPal's in-app My Usage modal.
 */

import {
  formatCreditsMicros,
  formatCurrencyMicros,
  formatTokensCompact,
} from './genesisBillingHelpers';
import type {
  GenesisUsageBillingMeta,
  GenesisUsageMetrics,
  GenesisUsageQueryData,
} from './genesisModelsApi';

export const USAGE_TIMEZONE = 'Asia/Shanghai';

const beijingDateFormatter = new Intl.DateTimeFormat('sv-SE', {
  timeZone: USAGE_TIMEZONE,
  dateStyle: 'short',
});

/**
 * Compute [start_date, end_date) in Asia/Shanghai calendar for recent N days (inclusive of today).
 */
export function buildBeijingDateRange(
  days: number,
  now: Date = new Date(),
): { start_date: string; end_date: string; timezone: string } {
  const safeDays = Math.max(1, Math.min(90, Math.trunc(days)));
  const todayIso = beijingDateFormatter.format(now);
  const todayUtc = new Date(`${todayIso}T00:00:00Z`);
  const startUtc = new Date(todayUtc);
  startUtc.setUTCDate(startUtc.getUTCDate() - (safeDays - 1));
  const endExclusiveUtc = new Date(todayUtc);
  endExclusiveUtc.setUTCDate(endExclusiveUtc.getUTCDate() + 1);
  return {
    start_date: startUtc.toISOString().slice(0, 10),
    end_date: endExclusiveUtc.toISOString().slice(0, 10),
    timezone: USAGE_TIMEZONE,
  };
}

export function parseDecimalCount(raw: string | null | undefined): number {
  if (typeof raw !== 'string') return 0;
  const trimmed = raw.trim();
  if (!/^-?(0|[1-9][0-9]*)$/.test(trimmed)) return 0;
  const num = Number(trimmed);
  return Number.isFinite(num) ? num : 0;
}

export function formatExactInteger(raw: string | number | null | undefined): string {
  const num = typeof raw === 'number' ? raw : parseDecimalCount(raw);
  if (!Number.isFinite(num)) return '0';
  return Math.max(0, Math.round(num)).toLocaleString('en-US');
}

export type ResolvedUsageDisplayMode = 'credits' | 'currency' | 'tokens';

export function resolveUsageDisplayMode(
  billingMeta: GenesisUsageBillingMeta | null | undefined,
): ResolvedUsageDisplayMode {
  if (!billingMeta || !billingMeta.enabled) return 'tokens';
  if (billingMeta.show_credits) return 'credits';
  if (billingMeta.show_currency) return 'currency';
  return 'tokens';
}

export function extractPrimaryMetricValue(
  metrics: GenesisUsageMetrics | null | undefined,
  mode: ResolvedUsageDisplayMode,
): number {
  if (!metrics) return 0;
  if (mode === 'credits') {
    return Math.max(0, parseDecimalCount(metrics.billing?.credit_micros));
  }
  if (mode === 'currency') {
    return Math.max(0, parseDecimalCount(metrics.billing?.cost_micros));
  }
  return Math.max(0, parseDecimalCount(metrics.tokens?.total?.confirmed_subtotal));
}

export function formatPrimaryMetric(
  value: number,
  mode: ResolvedUsageDisplayMode,
  billingMeta?: GenesisUsageBillingMeta | null,
): string {
  if (mode === 'credits') {
    const unit = billingMeta?.credit_unit_name || '积分';
    return `${formatCreditsMicros(value)} ${unit}`;
  }
  if (mode === 'currency') {
    return formatCurrencyMicros(value, billingMeta?.base_currency ?? 'CNY');
  }
  return `${formatTokensCompact(value)} Tokens`;
}

export function computeUsageSummaryNumbers(
  data: GenesisUsageQueryData | null | undefined,
): {
  mode: ResolvedUsageDisplayMode;
  primaryRaw: number;
  primaryFormatted: string;
  secondaryCurrencyFormatted: string | null;
  callsCount: number;
  totalTokens: number;
  inputTokens: number;
  outputTokens: number;
} {
  const billingMeta = data?.meta?.billing ?? null;
  const mode = resolveUsageDisplayMode(billingMeta);
  const summary = data?.summary ?? null;
  const primaryRaw = extractPrimaryMetricValue(summary, mode);
  const primaryFormatted = formatPrimaryMetric(primaryRaw, mode, billingMeta);
  const showDualCurrency = Boolean(
    billingMeta?.enabled &&
      billingMeta.show_credits &&
      billingMeta.show_currency &&
      summary?.billing?.cost_micros != null,
  );
  const secondaryCurrencyFormatted = showDualCurrency
    ? formatCurrencyMicros(parseDecimalCount(summary?.billing?.cost_micros), billingMeta?.base_currency)
    : null;
  return {
    mode,
    primaryRaw,
    primaryFormatted,
    secondaryCurrencyFormatted,
    callsCount: Math.max(0, parseDecimalCount(summary?.attempt_counts?.dispatched)),
    totalTokens: Math.max(0, parseDecimalCount(summary?.tokens?.total?.confirmed_subtotal)),
    inputTokens: Math.max(0, parseDecimalCount(summary?.tokens?.input?.confirmed_subtotal)),
    outputTokens: Math.max(0, parseDecimalCount(summary?.tokens?.output?.confirmed_subtotal)),
  };
}
