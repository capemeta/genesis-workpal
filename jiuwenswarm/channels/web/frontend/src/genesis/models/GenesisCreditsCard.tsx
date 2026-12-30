import { Coins, ExternalLink, Flame, Gift, RefreshCw, Sparkles } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { GenesisQuotaSummary } from './genesisModelsApi';
import {
  computeAllowanceRemainingRatio,
  computeResetCountdown,
  formatAllowanceValue,
  formatCreditsMicros,
  formatCurrencyMicros,
  formatExpiryShort,
  formatTokensCompact,
  resolveQuotaAlertLevel,
} from './genesisBillingHelpers';
import './GenesisCreditsCard.css';

interface GenesisCreditsCardProps {
  quota: GenesisQuotaSummary | null;
  variant?: 'popover' | 'inline';
  refreshing?: boolean;
  onRefresh?: () => void;
  onOpenUsageReport?: () => void;
}

function resolveTopModelPillTone(bps: number | null | undefined): 'emerald' | 'slate' | 'violet' | 'amber' {
  if (typeof bps !== 'number' || bps <= 0 || bps <= 5_000) return 'emerald';
  if (bps > 30_000) return 'amber';
  if (bps > 10_000) return 'violet';
  return 'slate';
}

export function GenesisCreditsCard({
  quota,
  variant = 'popover',
  refreshing = false,
  onRefresh,
  onOpenUsageReport,
}: GenesisCreditsCardProps): JSX.Element | null {
  const { t } = useTranslation();
  if (!quota) return null;

  const billing = quota.billing ?? null;
  const billingEnabled = billing?.billing_enabled !== false;
  const unitName = billing?.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');
  const showCredits = Boolean(billingEnabled && billing?.show_credits && billing.month_credit_micros != null);
  const showCurrency = Boolean(billingEnabled && billing?.show_currency && billing.month_cost_micros != null);
  const allowances = billingEnabled
    ? (billing?.allowances ?? []).filter((item) => item.total_amount > 0)
    : [];
  const topModels = showCredits || showCurrency ? (billing?.top_models ?? []).slice(0, 3) : [];
  const countdown = computeResetCountdown(quota.reset_at);
  const resetLabel =
    countdown == null
      ? null
      : countdown.days > 0
        ? t('genesis.models.billing.resetInDays', { days: countdown.days })
        : countdown.hours > 0
          ? t('genesis.models.billing.resetInHours', { hours: countdown.hours })
          : t('genesis.models.billing.resetSoon');

  const activeLimit = quota.user_limit_tokens ?? quota.tenant_limit_tokens ?? null;
  const activeUsed =
    quota.user_limit_tokens != null
      ? quota.user_used_tokens
      : (quota.tenant_used_tokens ?? quota.user_used_tokens ?? 0);
  const tokenRatio =
    activeLimit != null && activeLimit > 0 ? Math.min(1, Math.max(0, activeUsed / activeLimit)) : null;
  const alertLevel = resolveQuotaAlertLevel(quota);
  const periodLabel = billing?.period_key || quota.period;

  const todayDisplay = showCredits
    ? `${formatCreditsMicros(billing?.today_credit_micros ?? 0)} ${unitName}`
    : showCurrency
      ? formatCurrencyMicros(billing?.today_cost_micros ?? 0, billing?.base_currency)
      : null;

  if (variant === 'inline') {
    return (
      <div
        className={`genesis-credits-inline genesis-credits-inline--${alertLevel}`}
        data-testid="genesis-credits-inline"
      >
        {showCredits || showCurrency ? (
          <div className="genesis-credits-inline__metric">
            <Coins size={13} className="genesis-credits-inline__icon" aria-hidden />
            <span className="genesis-credits-inline__label">
              {t('genesis.models.billing.monthUsedLabel')}
            </span>
            <strong className="genesis-credits-inline__value">
              {showCredits
                ? `${formatCreditsMicros(billing?.month_credit_micros)} ${unitName}`
                : formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency)}
            </strong>
            {todayDisplay ? (
              <span className="genesis-credits-inline__today">
                <Flame size={11} className="genesis-credits-inline__flame" aria-hidden />
                {t('genesis.models.billing.todayCompact', { value: todayDisplay })}
              </span>
            ) : null}
            {showCredits && showCurrency ? (
              <span className="genesis-credits-inline__sub">
                {t('genesis.models.billing.currencyApprox', {
                  amount: formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency),
                })}
              </span>
            ) : null}
          </div>
        ) : null}

        {allowances.slice(0, 2).map((item) => {
          const remRatio = computeAllowanceRemainingRatio(item);
          const low = remRatio <= 0.15;
          return (
            <div key={item.id} className="genesis-credits-inline__allowance">
              <Gift size={12} className="genesis-credits-inline__gift" aria-hidden />
              <span className="genesis-credits-inline__allowance-name">{item.name}</span>
              <span
                className={`genesis-credits-inline__allowance-val${low ? ' genesis-credits-inline__allowance-val--low' : ''}`}
              >
                {formatAllowanceValue(item.remaining_amount, item.unit, unitName, billing?.base_currency)}
              </span>
            </div>
          );
        })}

        <div className="genesis-credits-inline__tokens" data-testid="genesis-model-quota">
          {tokenRatio !== null && activeLimit !== null ? (
            <>
              <span className="genesis-credits-inline__label">
                {t('genesis.models.billing.tokenQuotaLabel')}
              </span>
              <span
                className="genesis-credits-card__track genesis-credits-card__track--compact"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(tokenRatio * 100)}
              >
                <span
                  className={`genesis-credits-card__fill genesis-credits-card__fill--${alertLevel}`}
                  style={{ width: `${Math.round(tokenRatio * 100)}%` }}
                />
              </span>
              <span className="genesis-credits-inline__token-val">
                {formatTokensCompact(activeUsed)} / {formatTokensCompact(activeLimit)}
              </span>
            </>
          ) : (
            <span className="genesis-credits-inline__token-val">
              {t('genesis.models.billing.tokenQuotaUsedOnly', {
                used: formatTokensCompact(quota.user_used_tokens),
              })}
            </span>
          )}
        </div>
      </div>
    );
  }

  return (
    <section
      className={`genesis-credits-card genesis-credits-card--${alertLevel}`}
      data-testid="genesis-credits-card"
      aria-label={
        showCredits
          ? t('genesis.models.billing.cardTitle', { unit: unitName })
          : showCurrency
            ? t('genesis.models.billing.cardTitleCurrency')
            : t('genesis.models.billing.cardTitleUsage')
      }
    >
      <div className="genesis-credits-card__head">
        <span className="genesis-credits-card__title-group">
          <span className="genesis-credits-card__icon-wrap" aria-hidden>
            <Coins size={13} strokeWidth={2.1} />
          </span>
          <span className="genesis-credits-card__title">
            {showCredits
              ? t('genesis.models.billing.cardTitle', { unit: unitName })
              : showCurrency
                ? t('genesis.models.billing.cardTitleCurrency')
                : t('genesis.models.billing.cardTitleUsage')}
          </span>
        </span>

        <span className="genesis-credits-card__head-right">
          {periodLabel ? (
            <span className="genesis-credits-card__period">
              {t('genesis.models.billing.periodTag', { period: periodLabel })}
            </span>
          ) : null}
          {onRefresh ? (
            <button
              type="button"
              className="genesis-credits-card__refresh"
              onClick={onRefresh}
              disabled={refreshing}
              title={t('genesis.models.billing.refreshBilling')}
              aria-label={t('genesis.models.billing.refreshBilling')}
            >
              <RefreshCw size={12} className={refreshing ? 'genesis-auth-spin' : ''} aria-hidden />
            </button>
          ) : null}
        </span>
      </div>

      {/* Primary Hero Metric: Month Total + Today Pill (zero currency leak in credits_only) */}
      {showCredits || showCurrency ? (
        <div className="genesis-credits-card__hero">
          <div className="genesis-credits-card__hero-row">
            <div className="genesis-credits-card__hero-main">
              <span className="genesis-credits-card__hero-num">
                {showCredits
                  ? formatCreditsMicros(billing?.month_credit_micros)
                  : formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency)}
              </span>
              {showCredits ? (
                <span className="genesis-credits-card__hero-unit">{unitName}</span>
              ) : null}
            </div>
            {todayDisplay ? (
              <span
                className="genesis-credits-card__today-chip"
                data-testid="genesis-credits-today"
              >
                <Flame size={10.5} className="genesis-credits-card__today-icon" aria-hidden />
                <span>{t('genesis.models.billing.todayCompact', { value: todayDisplay })}</span>
              </span>
            ) : null}
          </div>
          <div className="genesis-credits-card__hero-meta">
            <span>{t('genesis.models.billing.monthUsedLabel')}</span>
            {showCredits && showCurrency ? (
              <span className="genesis-credits-card__hero-approx">
                {t('genesis.models.billing.currencyApprox', {
                  amount: formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency),
                })}
              </span>
            ) : null}
            {resetLabel ? (
              <span className="genesis-credits-card__reset">{resetLabel}</span>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* Top 3 Models Breakdown */}
      {topModels.length > 0 ? (
        <div className="genesis-credits-card__top-models" data-testid="genesis-credits-top-models">
          <div className="genesis-credits-card__top-label">
            <Sparkles size={11} aria-hidden />
            <span>
              {showCredits
                ? t('genesis.models.billing.topModelsTitle')
                : t('genesis.models.billing.topModelsTitleCurrency')}
            </span>
          </div>
          {topModels.map((item, idx) => {
            const pct = Math.max(0, Math.min(100, Math.round(item.share_pct)));
            const pillTone = resolveTopModelPillTone(item.multiplier_bps);
            return (
              <div
                key={item.tenant_model_id ?? `${item.display_name}-${idx}`}
                className="genesis-credits-card__top-item"
              >
                <div className="genesis-credits-card__top-head">
                  <span className="genesis-credits-card__top-name" title={item.display_name}>
                    {item.display_name}
                  </span>
                  <span className="genesis-credits-card__top-right">
                    {item.multiplier_label ? (
                      <span
                        className={`genesis-credits-card__mult-mini genesis-credits-card__mult-mini--${pillTone}`}
                      >
                        {item.multiplier_label}
                      </span>
                    ) : null}
                    <span className="genesis-credits-card__top-pct">{item.share_pct}%</span>
                  </span>
                </div>
                <div className="genesis-credits-card__top-track">
                  <span
                    className={`genesis-credits-card__top-bar genesis-credits-card__top-bar--${pillTone}`}
                    style={{ width: `${Math.max(pct > 0 ? 4 : 0, pct)}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {/* Free Allowance Packs */}
      {allowances.length > 0 ? (
        <div className="genesis-credits-card__allowances" data-testid="genesis-credits-allowances">
          <div className="genesis-credits-card__section-label">
            <Gift size={11} aria-hidden />
            <span>{t('genesis.models.billing.allowancesTitle')}</span>
          </div>
          {allowances.slice(0, 3).map((item) => {
            const remRatio = computeAllowanceRemainingRatio(item);
            const pct = Math.round(remRatio * 100);
            const expiry = formatExpiryShort(item.expires_at);
            const tone = remRatio <= 0.1 ? 'danger' : remRatio <= 0.25 ? 'warn' : 'emerald';
            return (
              <div key={item.id} className="genesis-credits-card__allowance-item">
                <div className="genesis-credits-card__allowance-head">
                  <span className="genesis-credits-card__allowance-name" title={item.name}>
                    {item.name}
                  </span>
                  <span className="genesis-credits-card__scope-chip">{item.scope_label}</span>
                </div>
                <div
                  className="genesis-credits-card__track"
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={pct}
                >
                  <span
                    className={`genesis-credits-card__fill genesis-credits-card__fill--${tone}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <div className="genesis-credits-card__allowance-foot">
                  <span>
                    {t('genesis.models.billing.allowanceRemaining', {
                      remaining: formatAllowanceValue(
                        item.remaining_amount,
                        item.unit,
                        unitName,
                        billing?.base_currency,
                      ),
                      total: formatAllowanceValue(
                        item.total_amount,
                        item.unit,
                        unitName,
                        billing?.base_currency,
                      ),
                    })}
                  </span>
                  {expiry ? (
                    <span className="genesis-credits-card__expiry">
                      {t('genesis.models.billing.allowanceExpires', { date: expiry })}
                    </span>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      ) : null}

      {/* Monthly Token Quota Progress (unified, no split panels) */}
      <div className="genesis-credits-card__tokens">
        <div className="genesis-credits-card__tokens-head">
          <span className="genesis-credits-card__tokens-label">
            {t('genesis.models.billing.tokenQuotaLabel')}
          </span>
          {alertLevel === 'danger' ? (
            <span className="genesis-credits-card__status-chip genesis-credits-card__status-chip--danger">
              {t('genesis.models.billing.quotaStatusExhausted')}
            </span>
          ) : alertLevel === 'warn' ? (
            <span className="genesis-credits-card__status-chip genesis-credits-card__status-chip--warn">
              {t('genesis.models.billing.quotaStatusWarning')}
            </span>
          ) : null}
        </div>
        {tokenRatio !== null && activeLimit !== null ? (
          <>
            <div
              className="genesis-credits-card__track"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={Math.round(tokenRatio * 100)}
            >
              <span
                className={`genesis-credits-card__fill genesis-credits-card__fill--${alertLevel}`}
                style={{ width: `${Math.round(tokenRatio * 100)}%` }}
              />
            </div>
            <div className="genesis-credits-card__tokens-foot">
              <span>
                {formatTokensCompact(activeUsed)} / {formatTokensCompact(activeLimit)} Tokens
              </span>
              {!showCredits && !showCurrency && resetLabel ? (
                <span>{resetLabel}</span>
              ) : (
                <span>{Math.round(tokenRatio * 100)}%</span>
              )}
            </div>
          </>
        ) : (
          <div className="genesis-credits-card__tokens-foot">
            <span>
              {t('genesis.models.billing.tokenQuotaUsedOnly', {
                used: formatTokensCompact(quota.user_used_tokens),
              })}
            </span>
            {!showCredits && !showCurrency && resetLabel ? <span>{resetLabel}</span> : null}
          </div>
        )}
      </div>

      {/* Deep Link to Full Cloud Usage Report */}
      {onOpenUsageReport ? (
        <button
          type="button"
          className="genesis-credits-card__report-link"
          data-testid="genesis-credits-open-report"
          onClick={onOpenUsageReport}
        >
          <span>{t('genesis.models.billing.openFullReport')}</span>
          <ExternalLink size={11.5} aria-hidden />
        </button>
      ) : null}
    </section>
  );
}
