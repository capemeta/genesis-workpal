import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  computeAllowanceRemainingRatio,
  computeResetCountdown,
  formatAllowanceValue,
  formatCreditsMicros,
  formatCurrencyMicros,
  getBillingTierVisual,
  isHighMultiplierFlagshipModel,
  pickEconomyFallbackModel,
  resolveQuotaAlertLevel,
  summarizeCreditAllowancesRemaining,
} from '../node_modules/.cache/genesis-billing/genesisBillingHelpers.mjs';

function makeEnterpriseModel(id, alias, badge) {
  return {
    model_id: `genesis_${id}`,
    model_name: id,
    alias,
    source: 'genesis-platform',
    genesis_meta: {
      resource_scope: 'tenant',
      billing_badge: badge,
    },
  };
}

test('formats micro-credits, currency, allowance values, and reset countdown cleanly', () => {
  assert.equal(formatCreditsMicros(0), '0');
  assert.equal(formatCreditsMicros(12_500_000), '12.5');
  assert.equal(formatCreditsMicros(1_280_000_000), '1,280');
  assert.equal(formatCreditsMicros(1_500_000_000_000), '1.5M');

  assert.equal(formatCurrencyMicros(12_800_000, 'CNY'), '¥12.8');
  assert.equal(formatCurrencyMicros(3_500_000, 'USD'), '$3.5');

  assert.equal(formatAllowanceValue(500_000_000, 'credit_micros', '积分'), '500 积分');
  assert.equal(formatAllowanceValue(250_000, 'tokens'), '250K Tokens');

  const now = Date.parse('2026-12-29T00:00:00Z');
  assert.deepEqual(computeResetCountdown('2026-12-31T06:00:00Z', now), { days: 2, hours: 6 });
  assert.deepEqual(computeResetCountdown('2026-12-28T00:00:00Z', now), { days: 0, hours: 0 });
});

test('classifies four-tier billing visuals and free promo overrides accurately', () => {
  const eco = getBillingTierVisual({
    pricing_source: 'tenant_override',
    multiplier_bps: 2500,
    multiplier_label: '0.25x',
    tone: 'emerald',
    is_free: false,
    is_priced: true,
    credit_unit_name: '积分',
  });
  assert.equal(eco.tier, 'economy');
  assert.equal(eco.toneClass, 'emerald');

  const flagship = getBillingTierVisual({
    pricing_source: 'tenant_override',
    multiplier_bps: 50000,
    multiplier_label: '5x',
    promo_label: '闲时免费',
    tone: 'emerald',
    is_free: true,
    is_priced: true,
    credit_unit_name: '积分',
  });
  assert.equal(flagship.tier, 'flagship');
  assert.equal(flagship.toneClass, 'amber');
  assert.equal(flagship.isFreePromo, true);
});

test('detects flagship models, picks lowest-cost economy/free fallback, and resolves quota alerts', () => {
  const opus = makeEnterpriseModel('opus', 'Claude Opus', {
    pricing_source: 'tenant_override',
    multiplier_bps: 200000,
    multiplier_label: '20x',
    tone: 'amber',
    is_free: false,
    is_priced: true,
    credit_unit_name: '积分',
  });
  const sonnetFreePromo = makeEnterpriseModel('sonnet', 'Claude Sonnet', {
    pricing_source: 'tenant_override',
    multiplier_bps: 50000,
    multiplier_label: '5x',
    promo_label: '限时免费',
    tone: 'emerald',
    is_free: true,
    is_priced: true,
    credit_unit_name: '积分',
  });
  const deepseek = makeEnterpriseModel('ds', 'DeepSeek-V3', {
    pricing_source: 'tenant_override',
    multiplier_bps: 2500,
    multiplier_label: '0.25x',
    tone: 'emerald',
    is_free: false,
    is_priced: true,
    credit_unit_name: '积分',
  });
  const flash = makeEnterpriseModel('flash', 'Qwen-Flash', {
    pricing_source: 'tenant_override',
    multiplier_bps: 1000,
    multiplier_label: '0.1x',
    tone: 'emerald',
    is_free: false,
    is_priced: true,
    credit_unit_name: '积分',
  });

  assert.equal(isHighMultiplierFlagshipModel(opus), true);
  assert.equal(isHighMultiplierFlagshipModel(sonnetFreePromo), false);
  assert.equal(isHighMultiplierFlagshipModel(deepseek), false);

  // Free promo model beats paid economy models
  assert.equal(pickEconomyFallbackModel([opus, deepseek, flash, sonnetFreePromo], opus.model_id)?.model_id, 'genesis_sonnet');
  // Without free models, lowest multiplier economy model wins
  assert.equal(pickEconomyFallbackModel([opus, deepseek, flash], opus.model_id)?.model_id, 'genesis_flash');

  assert.equal(
    resolveQuotaAlertLevel({
      period: '2026-12',
      reset_at: '2027-01-01T00:00:00+08:00',
      user_used_tokens: 900,
      user_limit_tokens: 1000,
      user_remaining_tokens: 100,
      tenant_used_tokens: null,
      tenant_limit_tokens: null,
      tenant_remaining_tokens: null,
    }),
    'warn',
  );
  assert.equal(
    resolveQuotaAlertLevel({
      period: '2026-12',
      reset_at: '2027-01-01T00:00:00+08:00',
      user_used_tokens: 100,
      user_limit_tokens: 1000,
      user_remaining_tokens: 900,
      tenant_used_tokens: null,
      tenant_limit_tokens: null,
      tenant_remaining_tokens: null,
      tenant_quota_status: 'exhausted',
    }),
    'danger',
  );

  const allowances = [
    {
      id: 'a1',
      name: '新人积分包',
      scope_label: '个人独享',
      unit: 'credit_micros',
      total_amount: 1_000_000_000,
      used_amount: 200_000_000,
      remaining_amount: 800_000_000,
      reset_window: 'monthly',
    },
    {
      id: 'a2',
      name: 'Token 包',
      scope_label: '企业共享',
      unit: 'tokens',
      total_amount: 1_000_000,
      used_amount: 0,
      remaining_amount: 1_000_000,
      reset_window: 'monthly',
    },
  ];
  assert.equal(computeAllowanceRemainingRatio(allowances[0]), 0.8);
  assert.equal(summarizeCreditAllowancesRemaining(allowances), 800_000_000);
});
