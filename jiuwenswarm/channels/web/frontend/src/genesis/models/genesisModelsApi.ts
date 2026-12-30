/**
 * Client for WorkPal's local /api/genesis/models/* enterprise model endpoints.
 */

import i18n from '../../i18n';
import type { GenesisAuthErrorInfo } from '../auth/genesisAuthApi';

export const GENESIS_PLATFORM_MODEL_SOURCE = 'genesis-platform';

export type GenesisModelResourceScope = 'tenant' | 'user';
export type GenesisModelType = 'chat' | 'vision' | 'image' | 'video';

export interface GenesisModelBillingBadge {
  pricing_source: 'tenant_override' | 'platform_inherited' | 'unpriced';
  billing_mode?: 'free' | 'token' | 'per_image' | 'per_second' | 'per_request' | 'hybrid' | null;
  multiplier_bps?: number | null;
  multiplier_label?: string | null;
  multiplier_source?: 'auto' | 'manual' | 'free' | null;
  promo_label?: string | null;
  tone: 'emerald' | 'sky' | 'amber' | 'violet' | 'slate';
  is_free: boolean;
  is_priced: boolean;
  credit_unit_name: string;
  base_multiplier_bps?: number | null;
  base_multiplier_label?: string | null;
  price_status?: 'normal' | 'discounted' | 'free_promo' | 'peak' | string;
  promo_detail?: string | null;
  schedule_hint?: string | null;
}

export interface GenesisEnterpriseModel {
  id: string;
  display_name: string;
  provider_code?: string;
  provider_name?: string;
  resource_scope?: GenesisModelResourceScope;
  model_type?: GenesisModelType;
  is_default: boolean;
  supports_stream: boolean;
  supports_tools: boolean;
  capabilities?: string[];
  supports_multimodal?: boolean;
  supports_vision_input?: boolean;
  supports_audio_input?: boolean;
  supports_audio_output?: boolean;
  supports_video_input?: boolean;
  supports_reference_image?: boolean;
  context_window: number | null;
  max_input_tokens?: number | null;
  max_output_tokens?: number | null;
  supports_reasoning?: boolean;
  reasoning_mode?: string;
  created: number;
  owned_by: string;
  billing_badge?: GenesisModelBillingBadge | null;
}

export function isGenesisPersonalModel(model: Pick<GenesisEnterpriseModel, 'resource_scope' | 'owned_by'>): boolean {
  return model.resource_scope === 'user' || model.owned_by === 'user';
}

export interface GenesisBillingAllowance {
  id: string;
  name: string;
  scope_label: string;
  unit: 'credit_micros' | 'tokens' | 'requests' | 'cost_micros' | string;
  total_amount: number;
  used_amount: number;
  remaining_amount: number;
  reset_window: 'daily' | 'monthly' | 'total' | string;
  expires_at?: string | null;
}

export interface GenesisBillingTopModel {
  tenant_model_id?: string | null;
  display_name: string;
  multiplier_label?: string | null;
  multiplier_bps?: number | null;
  credit_micros?: number | null;
  cost_micros?: number | null;
  share_pct: number;
}

export interface GenesisBillingSummary {
  billing_enabled?: boolean;
  period_key: string;
  accounting_mode: 'currency' | 'credits' | 'dual' | string;
  display_mode: 'hidden' | 'credits_only' | 'currency_only' | 'both' | string;
  credit_unit_name: string;
  show_currency: boolean;
  show_credits: boolean;
  base_currency?: 'CNY' | 'USD' | string | null;
  month_cost_micros?: number | null;
  today_cost_micros?: number | null;
  month_allowance_offset_micros?: number | null;
  month_credit_micros?: number | null;
  today_credit_micros?: number | null;
  allowances: GenesisBillingAllowance[];
  top_models?: GenesisBillingTopModel[];
}

export interface GenesisQuotaWindow {
  model_scope_type?: 'all_enterprise' | 'model_group' | 'tenant_model' | string;
  model_scope_id?: string | null;
  model_scope_name?: string | null;
  metric_type?: 'tokens' | 'requests' | 'cost_micros' | 'credit_micros' | string;
  window_type: 'daily' | 'monthly' | 'total';
  window_key: string;
  used_tokens: number;
  base_limit_tokens: number;
  bonus_tokens?: number;
  effective_limit_tokens: number;
  remaining_tokens: number;
  usage_pct?: number | null;
  warn_threshold_pct?: number;
  exceed_action?: 'warn_only' | 'block' | 'degrade';
  source_level?: string | null;
  status?: 'normal' | 'warning' | 'exceeded' | 'unlimited';
  reset_at?: string | null;
}

export interface GenesisQuotaSummary {
  period: string;
  timezone?: string;
  reset_at: string;
  user_used_tokens: number;
  user_limit_tokens: number | null;
  user_remaining_tokens: number | null;
  tenant_used_tokens: number | null;
  tenant_limit_tokens: number | null;
  tenant_remaining_tokens: number | null;
  tenant_quota_status?: 'normal' | 'warning' | 'exhausted';
  has_personal_limits?: boolean;
  can_switch_personal_model?: boolean;
  can_request_grant?: boolean;
  windows?: GenesisQuotaWindow[];
  scoped_windows?: GenesisQuotaWindow[];
  billing?: GenesisBillingSummary | null;
}

export interface GenesisModelCatalogResponse {
  authenticated: boolean;
  gateway_ready: boolean;
  tenant_name: string;
  models: GenesisEnterpriseModel[];
  quota: GenesisQuotaSummary | null;
  synced_at: number | null;
  error: GenesisAuthErrorInfo | null;
}

const API_PREFIX = '/api/genesis/models';

async function requestCatalog(path: string, method: 'GET' | 'POST'): Promise<GenesisModelCatalogResponse> {
  try {
    const resp = await fetch(`${API_PREFIX}${path}`, {
      method,
      headers: {
        Accept: 'application/json',
        'X-Genesis-Origin': window.location.origin,
      },
    });
    const contentType = resp.headers.get('content-type') || '';
    if (!contentType.includes('application/json')) {
      return {
        authenticated: false,
        gateway_ready: false,
        tenant_name: '',
        models: [],
        quota: null,
        synced_at: null,
        error: {
          code: 'LOCAL_SERVICE_UNAVAILABLE',
          message: '本地企业模型服务暂不可用',
          hint: i18n.t('genesis.localServiceRetryHint'),
          detail: `HTTP ${resp.status}`,
          recoverable: true,
        },
      };
    }
    const data = (await resp.json()) as GenesisModelCatalogResponse;
    return data;
  } catch (err) {
    return {
      authenticated: false,
      gateway_ready: false,
      tenant_name: '',
      models: [],
      quota: null,
      synced_at: null,
      error: {
        code: 'LOCAL_NETWORK_ERROR',
        message: '无法连接本地企业模型服务',
        hint: '请稍后重试，本地自定义模型不受影响。',
        detail: err instanceof Error ? err.message : String(err),
        recoverable: true,
      },
    };
  }
}

export function fetchGenesisModelCatalog(): Promise<GenesisModelCatalogResponse> {
  return requestCatalog('/catalog', 'GET');
}

export function syncGenesisModelCatalog(): Promise<GenesisModelCatalogResponse> {
  return requestCatalog('/sync', 'POST');
}

export interface GenesisQuotaRefreshResponse {
  authenticated: boolean;
  quota: GenesisQuotaSummary | null;
  error?: GenesisAuthErrorInfo | null;
}

export async function refreshGenesisQuotaOnly(): Promise<GenesisQuotaRefreshResponse> {
  try {
    const resp = await fetch(`${API_PREFIX}/quota?fresh=1`, {
      method: 'GET',
      headers: {
        Accept: 'application/json',
        'X-Genesis-Origin': window.location.origin,
      },
    });
    const contentType = resp.headers.get('content-type') || '';
    if (!resp.ok || !contentType.includes('application/json')) {
      return { authenticated: true, quota: null };
    }
    return (await resp.json()) as GenesisQuotaRefreshResponse;
  } catch {
    return { authenticated: true, quota: null };
  }
}

export type GenesisUsagePool = 'enterprise' | 'personal';
export type GenesisUsageDimension = 'model' | 'provider' | 'scene';

export interface GenesisUsageFieldMetrics {
  confirmed_subtotal: string | null;
  state: string;
}

export interface GenesisUsageBillingMetrics {
  credit_micros?: string | null;
  cost_micros?: string | null;
  list_cost_micros?: string | null;
  saved_micros?: string | null;
  unbilled_calls?: string;
}

export interface GenesisUsageMetrics {
  attempt_counts: {
    dispatched: string;
    retry: string;
    succeeded?: string;
    failed?: string;
  };
  tokens: {
    input: GenesisUsageFieldMetrics;
    output: GenesisUsageFieldMetrics;
    total: GenesisUsageFieldMetrics;
  };
  billing?: GenesisUsageBillingMetrics | null;
}

export interface GenesisUsageSeriesPoint {
  date: string;
  metrics: GenesisUsageMetrics | null;
  coverage_state: 'full' | 'partial' | 'unavailable';
}

export interface GenesisUsageRankingItem {
  key: string;
  label: string;
  metrics: GenesisUsageMetrics;
  model?: {
    provider_code?: string | null;
    provider_label: string;
    pool: GenesisUsagePool;
    billing_badge?: GenesisModelBillingBadge | null;
  } | null;
}

export interface GenesisUsageBillingMeta {
  enabled: boolean;
  primary_metric: 'tokens' | 'credits' | 'currency';
  accounting_mode: 'currency' | 'credits' | 'dual';
  credit_unit_name: string;
  show_credits: boolean;
  show_currency: boolean;
  base_currency: 'CNY' | 'USD' | null;
}

export interface GenesisUsageQueryData {
  meta: {
    scope_tenant_id: string;
    query_snapshot_at: string;
    timezone: string;
    coverage_started_at: string;
    coverage_state: 'full' | 'partial' | 'unavailable';
    pool: GenesisUsagePool | null;
    available_pools?: GenesisUsagePool[] | null;
    billing?: GenesisUsageBillingMeta | null;
  };
  summary: GenesisUsageMetrics | null;
  series: GenesisUsageSeriesPoint[];
  ranking: {
    group_by: GenesisUsageDimension;
    items: GenesisUsageRankingItem[];
    next_cursor: string | null;
  };
}

export interface GenesisUsageQueryPayload {
  start_date: string;
  end_date: string;
  timezone?: string;
  group_by: GenesisUsageDimension;
  pool: GenesisUsagePool;
  sort_by?: 'total_tokens' | 'dispatched_calls' | 'credit_micros' | 'cost_micros';
  page_size?: number;
}

export interface GenesisQuotaRequestItem {
  id: string;
  model_scope_type: 'all_enterprise' | 'model_group' | 'tenant_model';
  model_scope_id: string | null;
  model_scope_name?: string | null;
  window_type: 'daily' | 'monthly' | 'total';
  window_key: string;
  metric_type: 'tokens' | 'requests' | 'cost_micros' | 'credit_micros';
  requested_amount: number;
  approved_amount?: number | null;
  reason: string;
  status: 'pending' | 'approved' | 'rejected' | 'cancelled' | 'expired';
  review_comment?: string | null;
  created_at: string;
  reviewed_at?: string | null;
}

export interface GenesisQuotaRequestsData {
  items: GenesisQuotaRequestItem[];
  total: number;
  pending_count?: number;
  page: number;
  page_size: number;
}

export interface GenesisApiResult<T> {
  ok: boolean;
  status: number;
  data: T | null;
  errorCode?: string;
  errorMessage?: string;
}

function extractApiError(body: unknown, status: number): { code: string; message: string } {
  if (body && typeof body === 'object') {
    const rec = body as Record<string, unknown>;
    const errObj = rec.error && typeof rec.error === 'object' ? (rec.error as Record<string, unknown>) : null;
    if (errObj) {
      return {
        code: String(errObj.code || `HTTP_${status}`),
        message: String(errObj.message || `请求失败（HTTP ${status}）`),
      };
    }
    const detailObj = rec.detail && typeof rec.detail === 'object' ? (rec.detail as Record<string, unknown>) : null;
    if (detailObj) {
      return {
        code: String(detailObj.code || `HTTP_${status}`),
        message: String(detailObj.message || detailObj.code || `请求失败（HTTP ${status}）`),
      };
    }
  }
  return { code: `HTTP_${status}`, message: `请求失败（HTTP ${status}）` };
}

async function requestUsageApi<T>(
  subpath: string,
  init: RequestInit = {},
): Promise<GenesisApiResult<T>> {
  try {
    const resp = await fetch(`${API_PREFIX}${subpath}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        'X-Genesis-Origin': window.location.origin,
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...(init.headers || {}),
      },
    });
    const contentType = resp.headers.get('content-type') || '';
    const body = contentType.includes('application/json') ? await resp.json() : null;
    if (!resp.ok) {
      const { code, message } = extractApiError(body, resp.status);
      return { ok: false, status: resp.status, data: null, errorCode: code, errorMessage: message };
    }
    const data =
      body && typeof body === 'object' && 'data' in (body as Record<string, unknown>)
        ? ((body as Record<string, unknown>).data as T)
        : (body as T);
    return { ok: true, status: resp.status, data };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      data: null,
      errorCode: 'LOCAL_NETWORK_ERROR',
      errorMessage: err instanceof Error ? err.message : '无法连接本地服务',
    };
  }
}

export function queryGenesisMyUsage(
  payload: GenesisUsageQueryPayload,
  signal?: AbortSignal,
): Promise<GenesisApiResult<GenesisUsageQueryData>> {
  return requestUsageApi<GenesisUsageQueryData>('/usage/query', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  });
}

export function listGenesisQuotaRequests(
  page = 1,
  pageSize = 20,
): Promise<GenesisApiResult<GenesisQuotaRequestsData>> {
  return requestUsageApi<GenesisQuotaRequestsData>(
    `/quota/requests?page=${encodeURIComponent(page)}&page_size=${encodeURIComponent(pageSize)}`,
    { method: 'GET' },
  );
}

export function submitGenesisQuotaRequest(payload: {
  model_scope_type?: 'all_enterprise' | 'model_group' | 'tenant_model';
  model_scope_id?: string | null;
  window_type: 'daily' | 'monthly' | 'total';
  metric_type?: 'tokens' | 'requests' | 'cost_micros' | 'credit_micros';
  requested_amount: number;
  reason: string;
}): Promise<GenesisApiResult<GenesisQuotaRequestItem>> {
  return requestUsageApi<GenesisQuotaRequestItem>('/quota/requests', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function cancelGenesisQuotaRequest(
  requestId: string,
): Promise<GenesisApiResult<GenesisQuotaRequestItem>> {
  return requestUsageApi<GenesisQuotaRequestItem>(
    `/quota/requests/${encodeURIComponent(requestId)}/cancel`,
    { method: 'POST' },
  );
}
