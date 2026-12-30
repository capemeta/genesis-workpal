import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Coins,
  ExternalLink,
  Flame,
  Gift,
  Info,
  Loader2,
  PlusCircle,
  RefreshCw,
  Send,
  Sparkles,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import {
  computeAllowanceRemainingRatio,
  computeResetCountdown,
  formatAllowanceValue,
  formatCreditsMicros,
  formatCurrencyMicros,
  formatExpiryShort,
  formatQuotaWindowValue,
  formatTokensCompact,
  getVisibleQuotaWindows,
  resolveQuotaAlertLevel,
} from './genesisBillingHelpers';
import {
  cancelGenesisQuotaRequest,
  listGenesisQuotaRequests,
  queryGenesisMyUsage,
  submitGenesisQuotaRequest,
  type GenesisQuotaRequestItem,
  type GenesisQuotaWindow,
  type GenesisUsageDimension,
  type GenesisUsagePool,
  type GenesisUsageQueryData,
} from './genesisModelsApi';
import {
  buildBeijingDateRange,
  computeUsageSummaryNumbers,
  extractPrimaryMetricValue,
  formatExactInteger,
  formatPrimaryMetric,
  parseDecimalCount,
} from './genesisUsageHelpers';
import { GenesisUsageTrendChart } from './GenesisUsageTrendChart';
import { useGenesisModelsStore } from './useGenesisModelsStore';
import './GenesisMyUsageDialog.css';

type RangeDays = 7 | 14 | 30;

function resolveRankPillTone(bps: number | null | undefined): 'emerald' | 'slate' | 'violet' | 'amber' {
  if (typeof bps !== 'number' || bps <= 0 || bps <= 5_000) return 'emerald';
  if (bps > 30_000) return 'amber';
  if (bps > 10_000) return 'violet';
  return 'slate';
}

function windowKeyId(w: GenesisQuotaWindow): string {
  return `${w.model_scope_type ?? 'all_enterprise'}:${w.model_scope_id ?? 'all'}:${w.window_type}:${w.metric_type ?? 'tokens'}`;
}

function suggestRequestAmountInput(w: GenesisQuotaWindow): string {
  const metric = w.metric_type ?? 'tokens';
  if (metric === 'credit_micros') {
    const base = w.effective_limit_tokens / 1_000_000;
    return String(Math.max(100, Math.round(base * 0.5)));
  }
  if (metric === 'cost_micros') {
    const base = w.effective_limit_tokens / 1_000_000;
    return String(Math.max(10, Math.round(base * 0.5)));
  }
  if (metric === 'requests') {
    return String(Math.max(10, Math.round(w.effective_limit_tokens * 0.5)));
  }
  return String(Math.max(200_000, Math.round(w.effective_limit_tokens * 0.5)));
}

function formatDateTimeShort(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
      .format(d)
      .replace(/\//g, '-');
  } catch {
    return iso.slice(0, 16).replace('T', ' ');
  }
}

export function GenesisMyUsageDialog(): JSX.Element | null {
  const { t } = useTranslation();
  const open = useGenesisModelsStore((s) => s.usageDialogOpen);
  const activeTab = useGenesisModelsStore((s) => s.usageDialogTab);
  const setActiveTab = useGenesisModelsStore((s) => s.setUsageDialogTab);
  const closeDialog = useGenesisModelsStore((s) => s.closeUsageDialog);
  const quota = useGenesisModelsStore((s) => s.quota);
  const quotaRefreshing = useGenesisModelsStore((s) => s.quotaRefreshing);
  const refreshQuota = useGenesisModelsStore((s) => s.refreshQuota);

  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const session = useGenesisAuthStore((s) => s.session);
  const config = useGenesisAuthStore((s) => s.config);
  const openEcosystemApp = useGenesisAuthStore((s) => s.openEcosystemApp);

  const [pool, setPool] = useState<GenesisUsagePool>('enterprise');
  const [rangeDays, setRangeDays] = useState<RangeDays>(7);
  const [dimension, setDimension] = useState<GenesisUsageDimension>('model');
  const [usageData, setUsageData] = useState<GenesisUsageQueryData | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState<{ code: string; message: string } | null>(null);
  const [availablePools, setAvailablePools] = useState<GenesisUsagePool[]>(['enterprise']);

  const [requests, setRequests] = useState<GenesisQuotaRequestItem[]>([]);
  const [requestsLoading, setRequestsLoading] = useState(false);
  const [requestsError, setRequestsError] = useState<string | null>(null);
  const [selectedWinKey, setSelectedWinKey] = useState<string>('');
  const [reqAmountInput, setReqAmountInput] = useState<string>('');
  const [reqReason, setReqReason] = useState<string>('');
  const [reqSubmitting, setReqSubmitting] = useState(false);
  const [reqFeedback, setReqFeedback] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const usageReqSeqRef = useRef(0);
  const usageAbortRef = useRef<AbortController | null>(null);

  const visibleWindows = useMemo(() => getVisibleQuotaWindows(quota), [quota]);
  const primaryWindow = visibleWindows[0] ?? null;
  const secondaryWindows = visibleWindows.slice(1);

  const billing = quota?.billing ?? null;
  const billingEnabled = billing?.billing_enabled !== false;
  const unitName = billing?.credit_unit_name || t('genesis.models.billing.defaultCreditUnit');
  const showCredits = Boolean(billingEnabled && billing?.show_credits && billing.month_credit_micros != null);
  const showCurrency = Boolean(billingEnabled && billing?.show_currency && billing.month_cost_micros != null);
  const allowances = useMemo(
    () => (billingEnabled ? (billing?.allowances ?? []).filter((a) => a.total_amount > 0) : []),
    [billing, billingEnabled],
  );

  // Sync default selected window in request tab
  useEffect(() => {
    if (visibleWindows.length === 0) {
      setSelectedWinKey('');
      return;
    }
    const existing = visibleWindows.find((w) => windowKeyId(w) === selectedWinKey);
    if (!existing) {
      const preferred =
        visibleWindows.find((w) => w.status === 'exceeded' || w.status === 'warning') ??
        visibleWindows[0];
      setSelectedWinKey(windowKeyId(preferred));
      setReqAmountInput(suggestRequestAmountInput(preferred));
    }
  }, [visibleWindows, selectedWinKey]);

  const fetchUsage = useCallback(async () => {
    if (!open || !authenticated) return;
    usageAbortRef.current?.abort();
    const controller = new AbortController();
    usageAbortRef.current = controller;
    const seq = ++usageReqSeqRef.current;

    setUsageLoading(true);
    setUsageError(null);
    const range = buildBeijingDateRange(rangeDays);
    const sortBy =
      pool === 'enterprise' && showCredits
        ? 'credit_micros'
        : pool === 'enterprise' && showCurrency
          ? 'cost_micros'
          : 'total_tokens';
    let res = await queryGenesisMyUsage(
      {
        start_date: range.start_date,
        end_date: range.end_date,
        timezone: range.timezone,
        group_by: dimension,
        pool,
        sort_by: sortBy,
        page_size: 20,
      },
      controller.signal,
    );
    if (controller.signal.aborted || seq !== usageReqSeqRef.current) return;

    // 若租户刚关闭计费/积分导致本地缓存口径短暂过期，自动降级为 total_tokens 重试一次并静默刷新 quota
    if (!res.ok && res.status === 403 && sortBy !== 'total_tokens') {
      void refreshQuota({ force: true });
      res = await queryGenesisMyUsage(
        {
          start_date: range.start_date,
          end_date: range.end_date,
          timezone: range.timezone,
          group_by: dimension,
          pool,
          sort_by: 'total_tokens',
          page_size: 20,
        },
        controller.signal,
      );
      if (controller.signal.aborted || seq !== usageReqSeqRef.current) return;
    }

    setUsageLoading(false);
    if (!res.ok || !res.data) {
      if (res.errorCode === 'metering_personal_disabled' && pool === 'personal') {
        setPool('enterprise');
        setAvailablePools(['enterprise']);
        return;
      }
      setUsageData(null);
      setUsageError({
        code: res.errorCode || 'LOAD_FAILED',
        message: res.errorMessage || t('genesis.models.usageModal.loadFailed'),
      });
      return;
    }
    setUsageData(res.data);
    if (Array.isArray(res.data.meta?.available_pools) && res.data.meta.available_pools.length > 0) {
      setAvailablePools(res.data.meta.available_pools);
    }
  }, [open, authenticated, rangeDays, dimension, pool, showCredits, showCurrency, refreshQuota, t]);

  useEffect(() => {
    if (!open) {
      usageAbortRef.current?.abort();
      usageAbortRef.current = null;
    }
    return () => {
      usageAbortRef.current?.abort();
    };
  }, [open]);

  const fetchRequests = useCallback(async () => {
    if (!open || !authenticated) return;
    setRequestsLoading(true);
    setRequestsError(null);
    const res = await listGenesisQuotaRequests(1, 20);
    setRequestsLoading(false);
    if (!res.ok || !res.data) {
      setRequestsError(res.errorMessage || t('genesis.models.usageModal.loadFailed'));
      return;
    }
    setRequests(res.data.items ?? []);
  }, [open, authenticated, t]);

  // Refresh quota on open
  useEffect(() => {
    if (!open || !authenticated) return;
    void refreshQuota({ minIntervalMs: 3_000 });
  }, [open, authenticated, refreshQuota]);

  // Load overview data when open or filters change
  useEffect(() => {
    if (!open || !authenticated || activeTab !== 'overview') return;
    void fetchUsage();
  }, [open, authenticated, activeTab, fetchUsage]);

  // Load requests list on open (so badge count is ready) and whenever switching to requests tab
  useEffect(() => {
    if (!open || !authenticated) return;
    void fetchRequests();
  }, [open, authenticated, activeTab, fetchRequests]);

  // Escape key closes modal cleanly
  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeDialog();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, closeDialog]);

  if (!open || !authenticated || typeof document === 'undefined') return null;

  const alertLevel = resolveQuotaAlertLevel(quota);
  const summaryStats = computeUsageSummaryNumbers(usageData);
  const pendingReqCount = requests.filter((r) => r.status === 'pending').length;
  const studioUrl = config?.studio_web_url?.trim() || '';

  const windowPeriodLabel = (wType: 'daily' | 'monthly' | 'total') =>
    wType === 'daily'
      ? t('genesis.models.billing.windowDaily')
      : wType === 'monthly'
        ? t('genesis.models.billing.windowMonthly')
        : t('genesis.models.billing.windowTotal');

  const todayDisplay = showCredits
    ? `${formatCreditsMicros(billing?.today_credit_micros ?? 0)} ${unitName}`
    : showCurrency
      ? formatCurrencyMicros(billing?.today_cost_micros ?? 0, billing?.base_currency)
      : null;

  const countdown = computeResetCountdown(primaryWindow?.reset_at ?? quota?.reset_at);
  const resetLabel =
    countdown == null
      ? null
      : countdown.days > 0
        ? t('genesis.models.billing.resetInDays', { days: countdown.days })
        : countdown.hours > 0
          ? t('genesis.models.billing.resetInHours', { hours: countdown.hours })
          : t('genesis.models.billing.resetSoon');

  const selectedRequestWindow =
    visibleWindows.find((w) => windowKeyId(w) === selectedWinKey) ?? visibleWindows[0] ?? null;

  const requestUnitLabel = (metric?: string) => {
    if (metric === 'credit_micros') return unitName;
    if (metric === 'cost_micros') return billing?.base_currency === 'USD' ? 'USD ($)' : 'CNY (¥)';
    if (metric === 'requests') return t('genesis.models.billing.requestsUnit');
    return 'Token';
  };

  const handleRefreshAll = () => {
    void refreshQuota({ force: true });
    if (activeTab === 'overview') {
      void fetchUsage();
    }
    void fetchRequests();
  };

  const handleSubmitRequest = async () => {
    if (!selectedRequestWindow) return;
    const rawNum = Number(reqAmountInput);
    if (!Number.isFinite(rawNum) || rawNum <= 0) {
      setReqFeedback({ kind: 'err', text: t('genesis.models.usageModal.reqAmountInvalid') });
      return;
    }
    if (reqReason.trim().length < 2) {
      setReqFeedback({ kind: 'err', text: t('genesis.models.usageModal.reqReasonTooShort') });
      return;
    }
    const metric = (selectedRequestWindow.metric_type ?? 'tokens') as
      | 'tokens'
      | 'requests'
      | 'cost_micros'
      | 'credit_micros';
    const isMicros = metric === 'credit_micros' || metric === 'cost_micros';
    const requestedAmount = isMicros ? Math.round(rawNum * 1_000_000) : Math.trunc(rawNum);
    setReqSubmitting(true);
    setReqFeedback(null);
    const res = await submitGenesisQuotaRequest({
      model_scope_type:
        (selectedRequestWindow.model_scope_type as 'all_enterprise' | 'model_group' | 'tenant_model') ??
        'all_enterprise',
      model_scope_id: selectedRequestWindow.model_scope_id ?? null,
      window_type: selectedRequestWindow.window_type,
      metric_type: metric,
      requested_amount: requestedAmount,
      reason: reqReason.trim(),
    });
    setReqSubmitting(false);
    if (!res.ok) {
      setReqFeedback({
        kind: 'err',
        text: res.errorMessage || t('genesis.models.usageModal.loadFailed'),
      });
      return;
    }
    setReqReason('');
    setReqFeedback({ kind: 'ok', text: t('genesis.models.usageModal.reqSubmitSuccess') });
    void fetchRequests();
    void refreshQuota({ force: true });
  };

  const handleCancelRequest = async (reqId: string) => {
    setCancellingId(reqId);
    setReqFeedback(null);
    const res = await cancelGenesisQuotaRequest(reqId);
    setCancellingId(null);
    if (!res.ok) {
      setReqFeedback({
        kind: 'err',
        text: res.errorMessage || t('genesis.models.usageModal.loadFailed'),
      });
      return;
    }
    setReqFeedback({ kind: 'ok', text: t('genesis.models.usageModal.reqCancelled') });
    void fetchRequests();
    void refreshQuota({ force: true });
  };

  const primaryMetric = primaryWindow?.metric_type ?? 'tokens';
  const primaryPct =
    primaryWindow && primaryWindow.effective_limit_tokens > 0
      ? Math.min(100, Math.max(0, Math.round((primaryWindow.used_tokens / primaryWindow.effective_limit_tokens) * 100)))
      : 0;
  const primaryTone =
    primaryWindow?.status === 'exceeded'
      ? 'danger'
      : primaryWindow?.status === 'warning'
        ? 'warn'
        : 'normal';

  const rankingItems = usageData?.ranking?.items ?? [];
  const rankingTotalVal = Math.max(
    1,
    rankingItems.reduce((sum, item) => sum + extractPrimaryMetricValue(item.metrics, summaryStats.mode), 0),
  );

  return createPortal(
    <div
      className="genesis-usage-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) closeDialog();
      }}
    >
      <div
        className="genesis-usage-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('genesis.models.usageModal.title')}
        data-testid="genesis-my-usage-dialog"
      >
        {/* Sticky Header */}
        <header className="genesis-usage-dialog__header">
          <div className="genesis-usage-dialog__title-block">
            <span className="genesis-usage-dialog__badge-icon" aria-hidden>
              <Coins size={17} strokeWidth={2.1} />
            </span>
            <div className="genesis-usage-dialog__title-copy">
              <div className="genesis-usage-dialog__title-row">
                <h2 className="genesis-usage-dialog__title">
                  {t('genesis.models.usageModal.title')}
                </h2>
                {session?.user.tenant_name ? (
                  <span className="genesis-usage-dialog__org-chip">{session.user.tenant_name}</span>
                ) : null}
                {billing?.period_key || quota?.period ? (
                  <span className="genesis-usage-dialog__period-chip">
                    {billing?.period_key || quota?.period}
                  </span>
                ) : null}
              </div>
              <div className="genesis-usage-dialog__subtitle">
                <span>{session?.user.display_name || session?.user.username}</span>
                <span>·</span>
                <span>{t('genesis.models.usageModal.timezoneTag')}</span>
              </div>
            </div>
          </div>

          <div className="genesis-usage-dialog__header-actions">
            <div className="genesis-usage-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'overview'}
                className={`genesis-usage-tab${activeTab === 'overview' ? ' genesis-usage-tab--active' : ''}`}
                onClick={() => setActiveTab('overview')}
                data-testid="genesis-usage-tab-overview"
              >
                {t('genesis.models.usageModal.tabOverview')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === 'requests'}
                className={`genesis-usage-tab${activeTab === 'requests' ? ' genesis-usage-tab--active' : ''}`}
                onClick={() => setActiveTab('requests')}
                data-testid="genesis-usage-tab-requests"
              >
                <span>{t('genesis.models.usageModal.tabRequests')}</span>
                {pendingReqCount > 0 ? (
                  <span className="genesis-usage-tab__count">{pendingReqCount}</span>
                ) : null}
              </button>
            </div>

            <button
              type="button"
              className="genesis-usage-icon-btn"
              onClick={handleRefreshAll}
              disabled={usageLoading || quotaRefreshing}
              title={t('genesis.models.usageModal.refresh')}
              aria-label={t('genesis.models.usageModal.refresh')}
            >
              <RefreshCw
                size={14}
                className={usageLoading || quotaRefreshing ? 'genesis-auth-spin' : ''}
                aria-hidden
              />
            </button>

            {studioUrl ? (
              <button
                type="button"
                className="genesis-usage-icon-btn"
                onClick={() => {
                  const target = `${studioUrl.replace(/\/+$/, '')}/settings/my-usage`;
                  void openEcosystemApp('genesis-studio', target, '/settings/my-usage');
                }}
                title={t('genesis.models.usageModal.openInWeb')}
                aria-label={t('genesis.models.usageModal.openInWeb')}
              >
                <ExternalLink size={14} aria-hidden />
              </button>
            ) : null}

            <button
              type="button"
              className="genesis-usage-icon-btn"
              onClick={closeDialog}
              title={t('genesis.models.usageModal.close')}
              aria-label={t('genesis.models.usageModal.close')}
              data-testid="genesis-usage-close"
            >
              <X size={16} aria-hidden />
            </button>
          </div>
        </header>

        {/* Scrollable Body */}
        <div className="genesis-usage-dialog__body">
          {activeTab === 'overview' ? (
            <>
              {/* Filter Bar */}
              <div className="genesis-usage-toolbar">
                <div className="genesis-usage-toolbar__left">
                  {availablePools.length > 1 ? (
                    <div className="genesis-usage-seg" role="group">
                      <button
                        type="button"
                        aria-pressed={pool === 'enterprise'}
                        className={`genesis-usage-seg__btn${pool === 'enterprise' ? ' genesis-usage-seg__btn--active' : ''}`}
                        onClick={() => setPool('enterprise')}
                      >
                        {t('genesis.models.usageModal.poolEnterprise')}
                      </button>
                      <button
                        type="button"
                        aria-pressed={pool === 'personal'}
                        className={`genesis-usage-seg__btn${pool === 'personal' ? ' genesis-usage-seg__btn--active' : ''}`}
                        onClick={() => setPool('personal')}
                      >
                        {t('genesis.models.usageModal.poolPersonal')}
                      </button>
                    </div>
                  ) : null}

                  <div className="genesis-usage-seg" role="group">
                    {([7, 14, 30] as RangeDays[]).map((d) => (
                      <button
                        key={d}
                        type="button"
                        aria-pressed={rangeDays === d}
                        className={`genesis-usage-seg__btn${rangeDays === d ? ' genesis-usage-seg__btn--active' : ''}`}
                        onClick={() => setRangeDays(d)}
                      >
                        {d === 7
                          ? t('genesis.models.usageModal.range7d')
                          : d === 14
                            ? t('genesis.models.usageModal.range14d')
                            : t('genesis.models.usageModal.range30d')}
                      </button>
                    ))}
                  </div>
                </div>

                {pool === 'enterprise' && visibleWindows.length > 0 && quota?.can_request_grant !== false ? (
                  <button
                    type="button"
                    className="genesis-usage-cta-btn"
                    onClick={() => setActiveTab('requests')}
                    data-testid="genesis-usage-go-request"
                  >
                    <PlusCircle size={13.5} aria-hidden />
                    <span>{t('genesis.models.usageModal.applyQuotaBtn')}</span>
                  </button>
                ) : null}
              </div>

              {/* Tenant-wide pool warning banner */}
              {pool === 'enterprise' && quota?.tenant_quota_status === 'exhausted' ? (
                <div className="genesis-usage-alert genesis-usage-alert--danger" role="alert">
                  <AlertTriangle size={15} aria-hidden />
                  <span>{t('genesis.models.usageModal.tenantPoolExhausted')}</span>
                </div>
              ) : pool === 'enterprise' && quota?.tenant_quota_status === 'warning' ? (
                <div className="genesis-usage-alert genesis-usage-alert--warn" role="status">
                  <AlertTriangle size={15} aria-hidden />
                  <span>{t('genesis.models.usageModal.tenantPoolWarning')}</span>
                </div>
              ) : null}

              {pool === 'personal' ? (
                <div className="genesis-usage-alert genesis-usage-alert--info">
                  <Info size={15} aria-hidden />
                  <span>{t('genesis.models.usageModal.personalPoolNotice')}</span>
                </div>
              ) : null}

              {/* Bento Hero Cockpit (Enterprise Pool) */}
              {pool === 'enterprise' ? (
                <div className="genesis-usage-bento">
                  {/* Left: Primary Quota / Credits Card */}
                  <section
                    className={`genesis-usage-card genesis-usage-card--hero genesis-usage-card--${alertLevel}`}
                    data-testid="genesis-usage-hero"
                  >
                    {primaryWindow ? (
                      <>
                        <div className="genesis-usage-card__head">
                          <span className="genesis-usage-card__label">
                            {t('genesis.models.billing.heroRemainingLabel', {
                              period: windowPeriodLabel(primaryWindow.window_type),
                            })}
                            {primaryWindow.model_scope_type &&
                            primaryWindow.model_scope_type !== 'all_enterprise' &&
                            primaryWindow.model_scope_name
                              ? ` · ${primaryWindow.model_scope_name}`
                              : ''}
                          </span>
                          <span
                            className={`genesis-usage-pill genesis-usage-pill--${primaryTone}`}
                          >
                            {primaryWindow.status === 'exceeded'
                              ? t('genesis.models.usageModal.statusExceeded')
                              : primaryWindow.status === 'warning'
                                ? t('genesis.models.usageModal.statusWarning')
                                : t('genesis.models.usageModal.statusAvailable')}
                          </span>
                        </div>

                        <div className="genesis-usage-hero-val">
                          <span className="genesis-usage-hero-val__num">
                            {primaryMetric === 'credit_micros'
                              ? formatCreditsMicros(primaryWindow.remaining_tokens)
                              : primaryMetric === 'cost_micros'
                                ? formatCurrencyMicros(primaryWindow.remaining_tokens, billing?.base_currency)
                                : primaryMetric === 'requests'
                                  ? Math.max(0, Math.round(primaryWindow.remaining_tokens)).toLocaleString('en-US')
                                  : formatTokensCompact(primaryWindow.remaining_tokens)}
                          </span>
                          {primaryMetric === 'credit_micros' ? (
                            <span className="genesis-usage-hero-val__unit">{unitName}</span>
                          ) : primaryMetric === 'requests' ? (
                            <span className="genesis-usage-hero-val__unit">
                              {t('genesis.models.billing.requestsUnit')}
                            </span>
                          ) : primaryMetric === 'tokens' ? (
                            <span className="genesis-usage-hero-val__unit">Tokens</span>
                          ) : null}
                        </div>

                        <div
                          className="genesis-usage-progress"
                          role="progressbar"
                          aria-valuemin={0}
                          aria-valuemax={100}
                          aria-valuenow={primaryPct}
                        >
                          <span
                            className={`genesis-usage-progress__fill genesis-usage-progress__fill--${primaryTone}`}
                            style={{ width: `${Math.max(primaryPct > 0 ? 3 : 0, primaryPct)}%` }}
                          />
                        </div>

                        <div className="genesis-usage-triple">
                          <div className="genesis-usage-triple__cell">
                            <span className="genesis-usage-triple__label">
                              {t('genesis.models.billing.tripleTotalLabel')}
                            </span>
                            <strong className="genesis-usage-triple__val">
                              {formatQuotaWindowValue(
                                primaryWindow.effective_limit_tokens,
                                primaryMetric,
                                unitName,
                                billing?.base_currency,
                              )}
                            </strong>
                          </div>
                          <div className="genesis-usage-triple__cell">
                            <span className="genesis-usage-triple__label">
                              {t('genesis.models.billing.tripleUsedLabel')}
                            </span>
                            <strong className="genesis-usage-triple__val">
                              {formatQuotaWindowValue(
                                primaryWindow.used_tokens,
                                primaryMetric,
                                unitName,
                                billing?.base_currency,
                              )}
                            </strong>
                          </div>
                          <div className="genesis-usage-triple__cell">
                            <span className="genesis-usage-triple__label">
                              {todayDisplay
                                ? t('genesis.models.billing.todayCompact', { value: '' }).trim()
                                : t('genesis.models.billing.tripleUsedPctLabel')}
                            </span>
                            <strong className="genesis-usage-triple__val">
                              {todayDisplay || `${primaryPct}%`}
                            </strong>
                          </div>
                        </div>

                        {resetLabel ? (
                          <div className="genesis-usage-card__foot">{resetLabel}</div>
                        ) : null}
                      </>
                    ) : (
                      <>
                        <div className="genesis-usage-card__head">
                          <span className="genesis-usage-card__label">
                            {showCredits || showCurrency
                              ? t('genesis.models.billing.monthUsedLabel')
                              : t('genesis.models.billing.tokenQuotaLabel')}
                          </span>
                          <span className="genesis-usage-pill genesis-usage-pill--muted">
                            {t('genesis.models.usageModal.statusUnlimited')}
                          </span>
                        </div>

                        <div className="genesis-usage-hero-val">
                          <span className="genesis-usage-hero-val__num">
                            {showCredits
                              ? formatCreditsMicros(billing?.month_credit_micros)
                              : showCurrency
                                ? formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency)
                                : formatTokensCompact(quota?.user_used_tokens ?? 0)}
                          </span>
                          {showCredits ? (
                            <span className="genesis-usage-hero-val__unit">{unitName}</span>
                          ) : !showCurrency ? (
                            <span className="genesis-usage-hero-val__unit">Tokens</span>
                          ) : null}
                        </div>

                        <div className="genesis-usage-card__subrow">
                          {todayDisplay ? (
                            <span className="genesis-usage-today-badge">
                              <Flame size={11} aria-hidden />
                              <span>{t('genesis.models.billing.todayCompact', { value: todayDisplay })}</span>
                            </span>
                          ) : null}
                          {showCredits && showCurrency ? (
                            <span className="genesis-usage-card__approx">
                              {t('genesis.models.billing.currencyApprox', {
                                amount: formatCurrencyMicros(billing?.month_cost_micros, billing?.base_currency),
                              })}
                            </span>
                          ) : null}
                          {resetLabel ? <span className="genesis-usage-card__approx">{resetLabel}</span> : null}
                        </div>
                      </>
                    )}

                    {/* Secondary / Group Scoped Windows */}
                    {secondaryWindows.length > 0 ? (
                      <div className="genesis-usage-secondary">
                        {secondaryWindows.map((w) => {
                          const m = w.metric_type ?? 'tokens';
                          const pct =
                            w.effective_limit_tokens > 0
                              ? Math.min(100, Math.round((w.used_tokens / w.effective_limit_tokens) * 100))
                              : 0;
                          const wTone =
                            w.status === 'exceeded' ? 'danger' : w.status === 'warning' ? 'warn' : 'normal';
                          return (
                            <div key={windowKeyId(w)} className="genesis-usage-secondary__item">
                              <div className="genesis-usage-secondary__head">
                                <span>
                                  {windowPeriodLabel(w.window_type)}
                                  {w.model_scope_type &&
                                  w.model_scope_type !== 'all_enterprise' &&
                                  w.model_scope_name
                                    ? ` · ${w.model_scope_name}`
                                    : ''}
                                </span>
                                <span className="genesis-usage-secondary__val">
                                  {t('genesis.models.billing.secondaryRemainingPair', {
                                    remaining: formatQuotaWindowValue(
                                      w.remaining_tokens,
                                      m,
                                      unitName,
                                      billing?.base_currency,
                                    ),
                                    total: formatQuotaWindowValue(
                                      w.effective_limit_tokens,
                                      m,
                                      unitName,
                                      billing?.base_currency,
                                    ),
                                  })}
                                </span>
                              </div>
                              <div className="genesis-usage-progress genesis-usage-progress--sm">
                                <span
                                  className={`genesis-usage-progress__fill genesis-usage-progress__fill--${wTone}`}
                                  style={{ width: `${Math.max(pct > 0 ? 3 : 0, pct)}%` }}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    ) : null}
                  </section>

                  {/* Right: Allowances + Selected-Range KPIs */}
                  <div className="genesis-usage-bento__right">
                    {allowances.length > 0 ? (
                      <section className="genesis-usage-card genesis-usage-card--allowances">
                        <div className="genesis-usage-card__head">
                          <span className="genesis-usage-card__label genesis-usage-card__label--emerald">
                            <Gift size={13} aria-hidden />
                            <span>{t('genesis.models.billing.allowancesTitle')}</span>
                          </span>
                          <span className="genesis-usage-pill genesis-usage-pill--emerald">
                            {t('genesis.models.billing.allowancesPriorityBadge')}
                          </span>
                        </div>
                        <div className="genesis-usage-allowances-list">
                          {allowances.slice(0, 3).map((item) => {
                            const remRatio = computeAllowanceRemainingRatio(item);
                            const pct = Math.round(remRatio * 100);
                            const expiry = formatExpiryShort(item.expires_at);
                            const tone = remRatio <= 0.1 ? 'danger' : remRatio <= 0.25 ? 'warn' : 'emerald';
                            return (
                              <div key={item.id} className="genesis-usage-allowance-row">
                                <div className="genesis-usage-allowance-row__head">
                                  <span className="genesis-usage-allowance-row__name" title={item.name}>
                                    {item.name}
                                  </span>
                                  <span className="genesis-usage-allowance-row__val">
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
                                    {expiry ? ` · ${t('genesis.models.billing.allowanceExpires', { date: expiry })}` : ''}
                                  </span>
                                </div>
                                <div className="genesis-usage-progress genesis-usage-progress--sm">
                                  <span
                                    className={`genesis-usage-progress__fill genesis-usage-progress__fill--${tone}`}
                                    style={{ width: `${pct}%` }}
                                  />
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </section>
                    ) : null}

                    {/* Selected Range Summary KPIs */}
                    <section className="genesis-usage-card genesis-usage-card--kpis">
                      <div className="genesis-usage-kpi-grid">
                        <div className="genesis-usage-kpi">
                          <span className="genesis-usage-kpi__label">
                            {summaryStats.mode === 'tokens'
                              ? t('genesis.models.usageModal.kpiRangeTokens')
                              : t('genesis.models.usageModal.kpiRangeSpend')}
                          </span>
                          <strong className="genesis-usage-kpi__val">
                            {usageLoading && !usageData ? '…' : summaryStats.primaryFormatted}
                          </strong>
                          {summaryStats.secondaryCurrencyFormatted ? (
                            <span className="genesis-usage-kpi__sub">
                              {t('genesis.models.billing.currencyApprox', {
                                amount: summaryStats.secondaryCurrencyFormatted,
                              })}
                            </span>
                          ) : null}
                        </div>
                        <div className="genesis-usage-kpi">
                          <span className="genesis-usage-kpi__label">
                            {t('genesis.models.usageModal.kpiCalls')}
                          </span>
                          <strong className="genesis-usage-kpi__val">
                            {usageLoading && !usageData ? '…' : formatExactInteger(summaryStats.callsCount)}
                          </strong>
                        </div>
                        <div className="genesis-usage-kpi">
                          <span className="genesis-usage-kpi__label">
                            {t('genesis.models.usageModal.kpiTokens')}
                          </span>
                          <strong className="genesis-usage-kpi__val">
                            {usageLoading && !usageData ? '…' : formatTokensCompact(summaryStats.totalTokens)}
                          </strong>
                          <span className="genesis-usage-kpi__sub">
                            {t('genesis.models.usageModal.kpiInOut', {
                              input: formatTokensCompact(summaryStats.inputTokens),
                              output: formatTokensCompact(summaryStats.outputTokens),
                            })}
                          </span>
                        </div>
                      </div>
                    </section>
                  </div>
                </div>
              ) : (
                /* Personal Pool compact KPI strip */
                <section className="genesis-usage-card genesis-usage-card--kpis">
                  <div className="genesis-usage-kpi-grid">
                    <div className="genesis-usage-kpi">
                      <span className="genesis-usage-kpi__label">
                        {t('genesis.models.usageModal.kpiRangeTokens')}
                      </span>
                      <strong className="genesis-usage-kpi__val">
                        {usageLoading && !usageData ? '…' : formatTokensCompact(summaryStats.totalTokens)}
                      </strong>
                    </div>
                    <div className="genesis-usage-kpi">
                      <span className="genesis-usage-kpi__label">
                        {t('genesis.models.usageModal.kpiCalls')}
                      </span>
                      <strong className="genesis-usage-kpi__val">
                        {usageLoading && !usageData ? '…' : formatExactInteger(summaryStats.callsCount)}
                      </strong>
                    </div>
                    <div className="genesis-usage-kpi">
                      <span className="genesis-usage-kpi__label">
                        {t('genesis.models.usageModal.kpiTokens')}
                      </span>
                      <span className="genesis-usage-kpi__sub">
                        {t('genesis.models.usageModal.kpiInOut', {
                          input: formatTokensCompact(summaryStats.inputTokens),
                          output: formatTokensCompact(summaryStats.outputTokens),
                        })}
                      </span>
                    </div>
                  </div>
                </section>
              )}

              {/* Daily Trend + Ranking Area */}
              {usageLoading && !usageData ? (
                <div className="genesis-usage-loading">
                  <Loader2 size={18} className="genesis-auth-spin" aria-hidden />
                </div>
              ) : usageError?.code === 'METERING_NOT_READY' ? (
                <div className="genesis-usage-card genesis-usage-not-ready">
                  <strong>{t('genesis.models.usageModal.notReadyTitle')}</strong>
                  <p>{t('genesis.models.usageModal.notReadyDesc')}</p>
                </div>
              ) : usageError ? (
                <div className="genesis-usage-card genesis-usage-error">
                  <span>{usageError.message}</span>
                  <button
                    type="button"
                    className="genesis-usage-retry-btn"
                    onClick={() => void fetchUsage()}
                  >
                    {t('genesis.models.usageModal.retry')}
                  </button>
                </div>
              ) : usageData ? (
                <>
                  {/* Trend Card */}
                  <section className="genesis-usage-card">
                    <div className="genesis-usage-card__head">
                      <span className="genesis-usage-card__label">
                        <BarChart3 size={13.5} aria-hidden />
                        <span>{t('genesis.models.usageModal.trendTitle')}</span>
                      </span>
                      <span className="genesis-usage-card__meta">
                        {usageData.series[0]?.date} ~ {usageData.series[usageData.series.length - 1]?.date}
                      </span>
                    </div>
                    <GenesisUsageTrendChart data={usageData} mode={summaryStats.mode} />
                  </section>

                  {/* Ranking Card */}
                  <section className="genesis-usage-card">
                    <div className="genesis-usage-card__head">
                      <span className="genesis-usage-card__label">
                        <Sparkles size={13.5} aria-hidden />
                        <span>{t('genesis.models.usageModal.rankingTitle')}</span>
                      </span>
                      <div className="genesis-usage-seg genesis-usage-seg--sm" role="group">
                        {(
                          [
                            ['model', t('genesis.models.usageModal.dimModel')],
                            ['provider', t('genesis.models.usageModal.dimProvider')],
                            ['scene', t('genesis.models.usageModal.dimScene')],
                          ] as Array<[GenesisUsageDimension, string]>
                        ).map(([dimKey, dimLabel]) => (
                          <button
                            key={dimKey}
                            type="button"
                            aria-pressed={dimension === dimKey}
                            className={`genesis-usage-seg__btn${dimension === dimKey ? ' genesis-usage-seg__btn--active' : ''}`}
                            onClick={() => setDimension(dimKey)}
                          >
                            {dimLabel}
                          </button>
                        ))}
                      </div>
                    </div>

                    {rankingItems.length === 0 ? (
                      <div className="genesis-usage-empty">
                        <span>{t('genesis.models.usageModal.rankingEmpty')}</span>
                      </div>
                    ) : (
                      <div className="genesis-usage-ranking" data-testid="genesis-usage-ranking">
                        {rankingItems.map((item) => {
                          const val = extractPrimaryMetricValue(item.metrics, summaryStats.mode);
                          const sharePct = Math.min(100, Math.round((val / rankingTotalVal) * 1000) / 10);
                          const calls = parseDecimalCount(item.metrics.attempt_counts.dispatched);
                          const inTok = parseDecimalCount(item.metrics.tokens.input.confirmed_subtotal);
                          const outTok = parseDecimalCount(item.metrics.tokens.output.confirmed_subtotal);
                          const badge = item.model?.billing_badge;
                          const pillTone = resolveRankPillTone(badge?.multiplier_bps);
                          return (
                            <div key={item.key} className="genesis-usage-rank-row">
                              <div className="genesis-usage-rank-row__top">
                                <div className="genesis-usage-rank-row__name-group">
                                  <span className="genesis-usage-rank-row__name" title={item.label}>
                                    {item.label}
                                  </span>
                                  {badge?.multiplier_label ? (
                                    <span
                                      className={`genesis-usage-mult-pill genesis-usage-mult-pill--${pillTone}`}
                                    >
                                      {badge.multiplier_label}
                                    </span>
                                  ) : null}
                                  {item.model?.provider_label && dimension === 'model' ? (
                                    <span className="genesis-usage-rank-row__provider">
                                      {item.model.provider_label}
                                    </span>
                                  ) : null}
                                </div>
                                <div className="genesis-usage-rank-row__metrics">
                                  <strong className="genesis-usage-rank-row__val">
                                    {formatPrimaryMetric(val, summaryStats.mode, usageData.meta.billing)}
                                  </strong>
                                  <span className="genesis-usage-rank-row__pct">{sharePct.toFixed(1)}%</span>
                                </div>
                              </div>
                              <div className="genesis-usage-progress genesis-usage-progress--xs">
                                <span
                                  className="genesis-usage-progress__fill genesis-usage-progress__fill--normal"
                                  style={{ width: `${Math.max(sharePct > 0 ? 2 : 0, sharePct)}%` }}
                                />
                              </div>
                              <div className="genesis-usage-rank-row__sub">
                                <span>
                                  {t('genesis.models.usageModal.trendTooltipCalls', {
                                    count: formatExactInteger(calls),
                                  })}
                                </span>
                                <span>·</span>
                                <span>
                                  {t('genesis.models.usageModal.kpiInOut', {
                                    input: formatTokensCompact(inTok),
                                    output: formatTokensCompact(outTok),
                                  })}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>
                </>
              ) : null}

              {pool === 'enterprise' ? (
                <p className="genesis-usage-footnote">
                  {t('genesis.models.usageModal.sharedExemptNote')}
                </p>
              ) : null}
            </>
          ) : (
            /* Tab 2: Self-Service Temporary Quota Requests */
            <div className="genesis-usage-requests">
              {reqFeedback ? (
                <div
                  className={`genesis-usage-alert ${
                    reqFeedback.kind === 'ok' ? 'genesis-usage-alert--ok' : 'genesis-usage-alert--danger'
                  }`}
                  role="status"
                >
                  {reqFeedback.kind === 'ok' ? (
                    <CheckCircle2 size={15} aria-hidden />
                  ) : (
                    <AlertTriangle size={15} aria-hidden />
                  )}
                  <span>{reqFeedback.text}</span>
                </div>
              ) : null}

              <section className="genesis-usage-card">
                <div className="genesis-usage-card__head">
                  <span className="genesis-usage-card__label">
                    <PlusCircle size={14} aria-hidden />
                    <span>{t('genesis.models.usageModal.reqFormTitle')}</span>
                  </span>
                </div>
                <p className="genesis-usage-req-desc">
                  {t('genesis.models.usageModal.reqFormDesc')}
                </p>

                {visibleWindows.length === 0 ? (
                  <div className="genesis-usage-empty">
                    <span>{t('genesis.models.usageModal.reqNoLimits')}</span>
                  </div>
                ) : (
                  <div className="genesis-usage-req-form">
                    <div className="genesis-usage-req-grid">
                      <label className="genesis-usage-field">
                        <span>{t('genesis.models.usageModal.reqWindowLabel')}</span>
                        <select
                          value={selectedWinKey}
                          onChange={(e) => {
                            const nextKey = e.target.value;
                            setSelectedWinKey(nextKey);
                            const found = visibleWindows.find((w) => windowKeyId(w) === nextKey);
                            if (found) setReqAmountInput(suggestRequestAmountInput(found));
                          }}
                        >
                          {visibleWindows.map((w) => (
                            <option key={windowKeyId(w)} value={windowKeyId(w)}>
                              {windowPeriodLabel(w.window_type)}
                              {w.model_scope_type && w.model_scope_type !== 'all_enterprise' && w.model_scope_name
                                ? ` · ${w.model_scope_name}`
                                : ''}{' '}
                              (
                              {t('genesis.models.billing.secondaryRemainingPair', {
                                remaining: formatQuotaWindowValue(
                                  w.remaining_tokens,
                                  w.metric_type,
                                  unitName,
                                  billing?.base_currency,
                                ),
                                total: formatQuotaWindowValue(
                                  w.effective_limit_tokens,
                                  w.metric_type,
                                  unitName,
                                  billing?.base_currency,
                                ),
                              })}
                              )
                            </option>
                          ))}
                        </select>
                      </label>

                      <label className="genesis-usage-field">
                        <span>
                          {t('genesis.models.usageModal.reqAmountLabel', {
                            unit: requestUnitLabel(selectedRequestWindow?.metric_type),
                          })}
                        </span>
                        <input
                          type="number"
                          min={selectedRequestWindow?.metric_type === 'cost_micros' ? '0.01' : '1'}
                          step={selectedRequestWindow?.metric_type === 'cost_micros' ? '0.01' : '1'}
                          value={reqAmountInput}
                          onChange={(e) => setReqAmountInput(e.target.value)}
                          placeholder={t('genesis.models.usageModal.reqAmountPlaceholder')}
                        />
                      </label>
                    </div>

                    <label className="genesis-usage-field">
                      <span>{t('genesis.models.usageModal.reqReasonLabel')}</span>
                      <input
                        type="text"
                        maxLength={500}
                        value={reqReason}
                        onChange={(e) => setReqReason(e.target.value)}
                        placeholder={t('genesis.models.usageModal.reqReasonPlaceholder')}
                      />
                    </label>

                    <div className="genesis-usage-req-actions">
                      <button
                        type="button"
                        className="genesis-usage-submit-btn"
                        disabled={reqSubmitting}
                        onClick={() => void handleSubmitRequest()}
                        data-testid="genesis-usage-submit-request"
                      >
                        <Send size={13} aria-hidden />
                        <span>
                          {reqSubmitting
                            ? t('genesis.models.usageModal.reqSubmitting')
                            : t('genesis.models.usageModal.reqSubmit')}
                        </span>
                      </button>
                    </div>
                  </div>
                )}
              </section>

              <section className="genesis-usage-card">
                <div className="genesis-usage-card__head">
                  <span className="genesis-usage-card__label">
                    {t('genesis.models.usageModal.reqListTitle')}
                  </span>
                </div>

                {requestsLoading && requests.length === 0 ? (
                  <div className="genesis-usage-loading">
                    <Loader2 size={16} className="genesis-auth-spin" aria-hidden />
                  </div>
                ) : requestsError ? (
                  <div className="genesis-usage-error">
                    <span>{requestsError}</span>
                    <button
                      type="button"
                      className="genesis-usage-retry-btn"
                      onClick={() => void fetchRequests()}
                    >
                      {t('genesis.models.usageModal.retry')}
                    </button>
                  </div>
                ) : requests.length === 0 ? (
                  <div className="genesis-usage-empty">
                    <span>{t('genesis.models.usageModal.reqListEmpty')}</span>
                  </div>
                ) : (
                  <div className="genesis-usage-req-list" data-testid="genesis-usage-req-list">
                    {requests.map((req) => (
                      <div key={req.id} className="genesis-usage-req-item">
                        <div className="genesis-usage-req-item__main">
                          <div className="genesis-usage-req-item__head">
                            <span className={`genesis-usage-req-status genesis-usage-req-status--${req.status}`}>
                              {t(`genesis.models.usageModal.reqStatus.${req.status}`)}
                            </span>
                            <strong className="genesis-usage-req-item__amount">
                              {windowPeriodLabel(req.window_type)}
                              {req.model_scope_name && req.model_scope_type !== 'all_enterprise'
                                ? ` · ${req.model_scope_name}`
                                : ''}{' '}
                              +{formatQuotaWindowValue(req.requested_amount, req.metric_type, unitName, billing?.base_currency)}
                            </strong>
                            {req.status === 'approved' && req.approved_amount != null ? (
                              <span className="genesis-usage-req-item__approved">
                                {t('genesis.models.usageModal.reqApprovedAmount', {
                                  amount: formatQuotaWindowValue(
                                    req.approved_amount,
                                    req.metric_type,
                                    unitName,
                                    billing?.base_currency,
                                  ),
                                })}
                              </span>
                            ) : null}
                          </div>
                          <div className="genesis-usage-req-item__meta">
                            <span>{req.reason}</span>
                            <span>·</span>
                            <span>{formatDateTimeShort(req.created_at)}</span>
                            {req.review_comment ? (
                              <>
                                <span>·</span>
                                <span>{req.review_comment}</span>
                              </>
                            ) : null}
                          </div>
                        </div>

                        {req.status === 'pending' ? (
                          <button
                            type="button"
                            className="genesis-usage-cancel-btn"
                            disabled={cancellingId === req.id}
                            onClick={() => void handleCancelRequest(req.id)}
                          >
                            {cancellingId === req.id
                              ? t('genesis.models.usageModal.reqCancelling')
                              : t('genesis.models.usageModal.reqCancel')}
                          </button>
                        ) : null}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
