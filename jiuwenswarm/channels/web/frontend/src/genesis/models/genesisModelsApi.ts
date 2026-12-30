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
  window_type: 'daily' | 'monthly' | 'total';
  window_key: string;
  used_tokens: number;
  base_limit_tokens: number;
  bonus_tokens?: number;
  effective_limit_tokens: number;
  remaining_tokens: number;
  usage_pct?: number | null;
  warn_threshold_pct?: number;
  exceed_action?: 'warn_only' | 'block';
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
  windows?: GenesisQuotaWindow[];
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
