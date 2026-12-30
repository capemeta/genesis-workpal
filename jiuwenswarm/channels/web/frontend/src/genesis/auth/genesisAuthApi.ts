/**
 * Client for WorkPal's local /api/genesis/auth/* OIDC authentication endpoints.
 * All network/parse failures are normalized into structured GenesisAuthErrorInfo
 * objects so the UI can always render graceful, actionable error states.
 */

import i18n from '../../i18n';

export interface GenesisAuthErrorInfo {
  code: string;
  message: string;
  hint?: string;
  detail?: string;
  recoverable?: boolean;
}

export interface GenesisUserProfile {
  sub: string;
  display_name: string;
  username: string;
  email: string;
  avatar_url: string;
  tenant_id: string;
  tenant_name: string;
  roles: string[];
}

export interface GenesisSessionSummary {
  issuer: string;
  client_id: string;
  scope: string;
  expires_at: number;
  expires_in: number | null;
  obtained_at: number;
  auth_time?: number;
  has_refresh_token: boolean;
  user: GenesisUserProfile;
  platform_connected: boolean;
  platform_status_message: string;
  platform_auth_degraded?: boolean;
  platform_auth_message?: string;
  model_gateway_ready: boolean;
  credentials_protection?: string;
}

export interface GenesisSsoLaunchResponse {
  supported: boolean;
  mode: 'handoff_redirect' | 'bootstrap_only' | 'direct' | string;
  reason?: string | null;
  reauth_required?: boolean;
  launch_url: string;
  bootstrap_url?: string | null;
  expires_in?: number | null;
  message?: string;
}

export type GenesisAuthConfigFieldSource =
  | 'default'
  | 'derived'
  | 'bootstrap'
  | 'packaged'
  | 'env'
  | 'override';

export interface GenesisAuthConfig {
  base_url?: string;
  auth_issuer: string;
  platform_base_url: string;
  assistant_web_url: string;
  studio_web_url: string;
  admin_web_url?: string;
  portal_web_url?: string;
  hub_base_url?: string;
  client_id: string;
  scopes: string;
  redirect_uri: string;
  effective_redirect_uri: string;
  environment_name?: string;
  deployment_mode?: 'standard' | 'private';
  environment_fingerprint?: string;
  config_locked?: boolean;
  has_local_overrides?: boolean;
  has_packaged_env?: boolean;
  field_sources?: Record<string, GenesisAuthConfigFieldSource>;
}

export type GenesisAuthConfigEditableKey =
  | 'base_url'
  | 'auth_issuer'
  | 'platform_base_url'
  | 'assistant_web_url'
  | 'studio_web_url'
  | 'admin_web_url'
  | 'portal_web_url'
  | 'client_id'
  | 'scopes'
  | 'redirect_uri';

export type GenesisAuthConfigUpdatePayload = Partial<Record<GenesisAuthConfigEditableKey, string>> & {
  reset_fields?: GenesisAuthConfigEditableKey[];
};

export type GenesisAuthSessionStatus = 'signed_out' | 'authenticated' | 'needs_refresh' | 'expired';

export interface GenesisAuthStatusResponse {
  authenticated: boolean;
  status: GenesisAuthSessionStatus;
  session: GenesisSessionSummary | null;
  config: GenesisAuthConfig;
  last_error: GenesisAuthErrorInfo | null;
}

export interface GenesisLoginStartResponse {
  flow_id: string;
  authorize_url: string;
  redirect_uri: string;
  expires_in: number;
}

export interface GenesisLoginPollResponse {
  flow_id: string;
  status: 'pending' | 'completed' | 'error' | 'cancelled' | 'expired';
  error: GenesisAuthErrorInfo | null;
  session?: GenesisSessionSummary | null;
}

export interface GenesisProbeNodeResult {
  ok: boolean;
  skipped?: boolean;
  latency_ms?: number;
  issuer?: string;
  message?: string;
  error?: GenesisAuthErrorInfo;
}

export interface GenesisProbeResult {
  auth: GenesisProbeNodeResult;
  platform: GenesisProbeNodeResult;
}

export interface GenesisLogoutResponse {
  logged_out: boolean;
  revoked_remote: boolean;
  logout_url: string | null;
}

export class GenesisAuthRequestError extends Error {
  readonly info: GenesisAuthErrorInfo;

  constructor(info: GenesisAuthErrorInfo) {
    super(info.message);
    this.name = 'GenesisAuthRequestError';
    this.info = info;
  }
}

const API_PREFIX = '/api/genesis/auth';

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function normalizeErrorPayload(payload: unknown, status: number): GenesisAuthErrorInfo {
  if (isRecord(payload) && isRecord(payload.error)) {
    const err = payload.error;
    return {
      code: typeof err.code === 'string' && err.code ? err.code : `HTTP_${status}`,
      message: typeof err.message === 'string' && err.message ? err.message : '认证请求失败',
      hint: typeof err.hint === 'string' ? err.hint : '',
      detail: typeof err.detail === 'string' ? err.detail : '',
      recoverable: typeof err.recoverable === 'boolean' ? err.recoverable : true,
    };
  }
  if (status === 502 || status === 503 || status === 504) {
    return {
      code: 'LOCAL_SERVICE_UNAVAILABLE',
      message: '本地认证服务暂不可用',
      hint: i18n.t('genesis.localServiceRetryHint'),
      detail: `HTTP ${status}`,
      recoverable: true,
    };
  }
  return {
    code: `HTTP_${status}`,
    message: '启元认证请求未能完成',
    hint: '请稍后重试，或在服务配置中检查连接地址。',
    detail: `HTTP ${status}`,
    recoverable: true,
  };
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      'X-Genesis-Origin': window.location.origin,
      ...(init?.headers as Record<string, string> | undefined),
    };
    if (init?.body && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    response = await fetch(`${API_PREFIX}${path}`, {
      ...init,
      headers,
    });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    throw new GenesisAuthRequestError({
      code: 'LOCAL_NETWORK_ERROR',
      message: '无法连接本地认证服务',
      hint: i18n.t('genesis.localServiceRetryHint'),
      detail,
      recoverable: true,
    });
  }

  let payload: unknown = null;
  const contentType = response.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    throw new GenesisAuthRequestError(normalizeErrorPayload(payload, response.status));
  }

  if (payload === null) {
    throw new GenesisAuthRequestError({
      code: 'INVALID_RESPONSE',
      message: '认证服务返回了无效的响应格式',
      hint: '请确认当前服务已正确挂载 /api/genesis/auth 路由。',
      detail: `HTTP ${response.status} (${contentType || 'unknown'})`,
      recoverable: true,
    });
  }

  return payload as T;
}

export function fetchGenesisAuthStatus(): Promise<GenesisAuthStatusResponse> {
  return requestJson<GenesisAuthStatusResponse>('/status', { method: 'GET' });
}

export function updateGenesisAuthConfig(
  updates: GenesisAuthConfigUpdatePayload,
): Promise<{ ok: boolean; config: GenesisAuthConfig }> {
  return requestJson<{ ok: boolean; config: GenesisAuthConfig }>('/config', {
    method: 'PUT',
    body: JSON.stringify(updates),
  });
}

export function resetGenesisAuthConfig(): Promise<{ ok: boolean; config: GenesisAuthConfig }> {
  return requestJson<{ ok: boolean; config: GenesisAuthConfig }>('/config', {
    method: 'DELETE',
  });
}

export function probeGenesisAuthConnectivity(
  overrides?: Partial<Pick<GenesisAuthConfig, 'base_url' | 'auth_issuer' | 'platform_base_url' | 'client_id'>>,
): Promise<GenesisProbeResult> {
  return requestJson<GenesisProbeResult>('/probe', {
    method: 'POST',
    body: JSON.stringify(overrides ?? {}),
  });
}

export function startGenesisLogin(): Promise<GenesisLoginStartResponse> {
  const clientSurface =
    typeof window !== 'undefined' && Boolean(window.jiuwenDesktop?.openAppLink) ? 'desktop' : 'web';
  return requestJson<GenesisLoginStartResponse>('/login/start', {
    method: 'POST',
    body: JSON.stringify({ origin: window.location.origin, client_surface: clientSurface }),
  });
}

export function pollGenesisLogin(flowId: string): Promise<GenesisLoginPollResponse> {
  return requestJson<GenesisLoginPollResponse>(
    `/login/poll?flow_id=${encodeURIComponent(flowId)}`,
    { method: 'GET' },
  );
}

export function cancelGenesisLogin(flowId: string): Promise<{ flow_id: string; status: string }> {
  return requestJson<{ flow_id: string; status: string }>('/login/cancel', {
    method: 'POST',
    body: JSON.stringify({ flow_id: flowId }),
  });
}

export function refreshGenesisSession(force = false): Promise<{
  ok: boolean;
  authenticated: boolean;
  session: GenesisSessionSummary;
  config?: GenesisAuthConfig;
}> {
  return requestJson('/refresh', {
    method: 'POST',
    body: JSON.stringify({ force }),
  });
}

export function logoutGenesisSession(unified = false): Promise<GenesisLogoutResponse> {
  return requestJson<GenesisLogoutResponse>('/logout', {
    method: 'POST',
    body: JSON.stringify({ unified }),
  });
}

export function requestGenesisSsoLaunch(params: {
  target_app: string;
  fallback_url?: string;
  target_path?: string;
  surface?: 'external_browser' | 'workpal_embedded';
}): Promise<GenesisSsoLaunchResponse> {
  return requestJson<GenesisSsoLaunchResponse>('/sso/launch', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function toGenesisAuthError(err: unknown): GenesisAuthErrorInfo {
  if (err instanceof GenesisAuthRequestError) {
    return err.info;
  }
  const detail = err instanceof Error ? err.message : String(err);
  return {
    code: 'UNKNOWN_ERROR',
    message: '启元登录操作出现异常',
    hint: '请稍后重试，或在服务配置中检测连接状态。',
    detail,
    recoverable: true,
  };
}
