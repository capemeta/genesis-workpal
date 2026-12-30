/**
 * Pure formatting, visual-tier classification, and smart model-routing helpers
 * for WorkPal enterprise credits & model multiplier badges.
 */

import type { ModelEntry } from '../../types';
import {
  GENESIS_PLATFORM_MODEL_SOURCE,
  type GenesisBillingAllowance,
  type GenesisModelBillingBadge,
  type GenesisQuotaSummary,
} from './genesisModelsApi';

export type BillingTierKey = 'free' | 'economy' | 'standard' | 'advanced' | 'flagship';

export interface BillingTierVisual {
  tier: BillingTierKey;
  isFreePromo: boolean;
  isBaseFree: boolean;
  toneClass: 'emerald' | 'slate' | 'violet' | 'amber';
}

export function isFreePromoLabel(promoLabel?: string | null): boolean {
  return promoLabel === '限时免费' || promoLabel === '闲时免费' || promoLabel === '节假日免费';
}

export function getBillingTierVisual(badge: GenesisModelBillingBadge): BillingTierVisual {
  const isFreePromo = badge.price_status === 'free_promo' || isFreePromoLabel(badge.promo_label);
  const isBaseFree =
    !isFreePromo &&
    (badge.multiplier_label === '免费' ||
      (typeof badge.multiplier_bps === 'number' && badge.multiplier_bps <= 0));

  if (isBaseFree) {
    return { tier: 'free', isFreePromo, isBaseFree: true, toneClass: 'emerald' };
  }
  if (badge.price_status === 'peak') {
    return { tier: 'flagship', isFreePromo: false, isBaseFree: false, toneClass: 'amber' };
  }
  const bps = badge.multiplier_bps;
  if (typeof bps === 'number' && bps <= 5_000) {
    return { tier: 'economy', isFreePromo, isBaseFree: false, toneClass: 'emerald' };
  }
  if (typeof bps === 'number' && bps > 30_000) {
    return { tier: 'flagship', isFreePromo, isBaseFree: false, toneClass: 'amber' };
  }
  if (typeof bps === 'number' && bps > 10_000) {
    return { tier: 'advanced', isFreePromo, isBaseFree: false, toneClass: 'violet' };
  }
  return { tier: 'standard', isFreePromo, isBaseFree: false, toneClass: 'slate' };
}

/** Format micro-credits (1 credit = 1_000_000 micro-credits) into a crisp human number. */
export function formatCreditsMicros(micros: number | null | undefined): string {
  if (typeof micros !== 'number' || !Number.isFinite(micros) || micros <= 0) return '0';
  const val = micros / 1_000_000;
  if (val >= 1_000_000) return `${Number((val / 1_000_000).toFixed(2))}M`;
  if (val >= 100_000) return `${Number((val / 1_000).toFixed(1))}K`;
  if (val >= 100) return Math.round(val).toLocaleString('en-US');
  if (val >= 1) return Number(val.toFixed(1)).toLocaleString('en-US');
  return Number(val.toFixed(2)).toString();
}

export function formatCurrencyMicros(
  micros: number | null | undefined,
  currency?: string | null,
): string {
  const sym = currency === 'USD' ? '$' : '¥';
  if (typeof micros !== 'number' || !Number.isFinite(micros) || micros <= 0) return `${sym}0`;
  const val = micros / 1_000_000;
  if (val >= 100) return `${sym}${val.toFixed(2)}`;
  if (val >= 1) return `${sym}${Number(val.toFixed(2))}`;
  return `${sym}${Number(val.toFixed(4))}`;
}

export function formatTokensCompact(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return '0';
  if (value >= 1_000_000) return `${Number((value / 1_000_000).toFixed(2))}M`;
  if (value >= 1_000) return `${Number((value / 1_000).toFixed(1))}K`;
  return String(Math.round(value));
}

export function formatAllowanceValue(
  amount: number,
  unit: string,
  creditUnitName = '积分',
  baseCurrency?: string | null,
): string {
  if (unit === 'credit_micros') {
    return `${formatCreditsMicros(amount)} ${creditUnitName}`;
  }
  if (unit === 'cost_micros') {
    return formatCurrencyMicros(amount, baseCurrency);
  }
  if (unit === 'tokens') {
    return `${formatTokensCompact(amount)} Tokens`;
  }
  return `${Math.round(amount).toLocaleString('en-US')}`;
}

export function computeAllowanceRemainingRatio(allowance: GenesisBillingAllowance): number {
  if (!Number.isFinite(allowance.total_amount) || allowance.total_amount <= 0) return 0;
  const rem = Math.max(0, Math.min(allowance.total_amount, allowance.remaining_amount));
  return rem / allowance.total_amount;
}

export function computeResetCountdown(
  resetAt: string | null | undefined,
  nowMs: number = Date.now(),
): { days: number; hours: number } | null {
  if (!resetAt) return null;
  const target = Date.parse(resetAt);
  if (!Number.isFinite(target)) return null;
  const diffMs = target - nowMs;
  if (diffMs <= 0) return { days: 0, hours: 0 };
  const totalHours = Math.ceil(diffMs / 3_600_000);
  const days = Math.floor(totalHours / 24);
  const hours = totalHours % 24;
  return { days, hours };
}

export function formatExpiryShort(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  const dt = new Date(ms);
  const month = dt.getMonth() + 1;
  const day = dt.getDate();
  return `${month}/${day}`;
}

export function resolveQuotaAlertLevel(
  quota: GenesisQuotaSummary | null | undefined,
): 'normal' | 'warn' | 'danger' {
  if (!quota) return 'normal';
  if (quota.tenant_quota_status === 'exhausted') return 'danger';
  const windows = quota.windows ?? [];
  if (windows.some((w) => w.status === 'exceeded')) return 'danger';
  const activeLimit = quota.user_limit_tokens ?? quota.tenant_limit_tokens ?? null;
  const activeUsed =
    quota.user_limit_tokens != null
      ? quota.user_used_tokens
      : (quota.tenant_used_tokens ?? quota.user_used_tokens ?? 0);
  if (activeLimit != null && activeLimit > 0) {
    const ratio = activeUsed / activeLimit;
    if (ratio >= 1) return 'danger';
    if (ratio >= 0.85) return 'warn';
  }
  if (quota.tenant_quota_status === 'warning' || windows.some((w) => w.status === 'warning')) {
    return 'warn';
  }
  return 'normal';
}

export function isHighMultiplierFlagshipModel(model: ModelEntry | null | undefined): boolean {
  if (!model || model.source !== GENESIS_PLATFORM_MODEL_SOURCE) return false;
  if (model.genesis_meta?.resource_scope === 'user') return false;
  const badge = model.genesis_meta?.billing_badge;
  if (!badge || !badge.is_priced) return false;
  if (badge.is_free || isFreePromoLabel(badge.promo_label)) return false;
  return typeof badge.multiplier_bps === 'number' && badge.multiplier_bps > 30_000;
}

/**
 * Pick the lowest-cost enterprise economy/free model as a gentle one-click switch target
 * when the user is on a flagship (>=5x) model or approaching quota exhaustion.
 */
export function pickEconomyFallbackModel(
  models: ModelEntry[],
  currentModelId?: string | null,
  requireLowerThanCurrent = true,
): ModelEntry | null {
  const current = currentModelId ? models.find((m) => m.model_id === currentModelId) : undefined;
  const currentBps = current?.genesis_meta?.billing_badge?.multiplier_bps ?? Number.POSITIVE_INFINITY;

  const candidates = models.filter((model) => {
    if (model.source !== GENESIS_PLATFORM_MODEL_SOURCE) return false;
    if (model.genesis_meta?.resource_scope === 'user') return false;
    if (currentModelId && model.model_id === currentModelId) return false;
    const badge = model.genesis_meta?.billing_badge;
    if (!badge || !badge.is_priced) return false;
    const isFreeNow = badge.is_free || isFreePromoLabel(badge.promo_label) || badge.multiplier_bps === 0;
    if (isFreeNow) return true;
    if (typeof badge.multiplier_bps === 'number' && badge.multiplier_bps <= 5_000) {
      return !requireLowerThanCurrent || badge.multiplier_bps < currentBps;
    }
    return false;
  });

  if (candidates.length === 0) return null;

  const rank = (model: ModelEntry): number => {
    const badge = model.genesis_meta?.billing_badge;
    if (!badge) return 999_999;
    if (badge.is_free || isFreePromoLabel(badge.promo_label) || badge.multiplier_bps === 0) return 0;
    return badge.multiplier_bps ?? 999_999;
  };

  return [...candidates].sort((a, b) => rank(a) - rank(b))[0] ?? null;
}

/** Summarize remaining free credit pool across credit_micros allowances (for compact hover card). */
export function summarizeCreditAllowancesRemaining(
  allowances: GenesisBillingAllowance[] | null | undefined,
): number {
  if (!Array.isArray(allowances) || allowances.length === 0) return 0;
  return allowances
    .filter((item) => item.unit === 'credit_micros' && item.remaining_amount > 0)
    .reduce((acc, item) => acc + item.remaining_amount, 0);
}
