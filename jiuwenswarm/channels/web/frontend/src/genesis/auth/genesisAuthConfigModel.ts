import type {
  GenesisAuthConfig,
  GenesisAuthConfigEditableKey,
  GenesisAuthConfigUpdatePayload,
  GenesisAuthErrorInfo,
  GenesisProbeResult,
  GenesisUserProfile,
} from './genesisAuthApi';

const ADMIN_ROLE_EXACT = new Set([
  'admin',
  'super_admin',
  'superadmin',
  'system_admin',
  'sys_admin',
  'tenant_admin',
  'org_admin',
  'platform_admin',
  'administrator',
  'root',
  'owner',
]);

const URL_FIELDS = new Set<GenesisAuthConfigEditableKey>([
  'base_url',
  'auth_issuer',
  'platform_base_url',
  'assistant_web_url',
  'studio_web_url',
  'admin_web_url',
  'portal_web_url',
  'redirect_uri',
]);

export interface GenesisAuthConfigDraft {
  base_url?: string;
  auth_issuer: string;
  platform_base_url: string;
  assistant_web_url: string;
  studio_web_url: string;
  admin_web_url: string;
  portal_web_url?: string;
  client_id: string;
  scopes: string;
  redirect_uri: string;
}

export function isAdminRole(role: string): boolean {
  const normalized = role.trim().toLowerCase();
  if (!normalized) return false;
  if (ADMIN_ROLE_EXACT.has(normalized)) return true;
  return (
    normalized.endsWith('_admin') ||
    normalized.endsWith(':admin') ||
    normalized.endsWith('-admin')
  );
}

/**
 * Determine whether the Genesis Admin ecosystem entry should be displayed.
 *
 * - Hidden when no admin URL is configured.
 * - Always visible in developer mode for local/staging diagnostics.
 * - When the identity provider supplies roles, restrict to admin roles so
 *   regular employees do not click into a 403 console.
 * - When roles are not yet populated by the backend (empty array), keep the
 *   configured entry accessible so existing deployments work seamlessly.
 */
export function canAccessGenesisAdmin(
  user: GenesisUserProfile | null | undefined,
  adminUrl: string | null | undefined,
  developerModeEnabled: boolean,
): boolean {
  if (!(adminUrl || '').trim()) return false;
  if (developerModeEnabled) return true;
  const roles = Array.isArray(user?.roles)
    ? user.roles.map((r) => String(r).trim()).filter(Boolean)
    : [];
  if (roles.length === 0) return true;
  return roles.some(isAdminRole);
}

function normalizeComparableField(key: GenesisAuthConfigEditableKey, value: string): string {
  const trimmed = (value || '').trim();
  if (key === 'scopes') {
    return trimmed.split(/\s+/).filter(Boolean).join(' ');
  }
  if (URL_FIELDS.has(key)) {
    return trimmed.replace(/\/+$/, '');
  }
  return trimmed;
}

/**
 * Compute only fields that genuinely changed relative to the loaded config so
 * sparse local overrides do not accidentally freeze untouched environment defaults.
 */
export function computeDirtyConfigUpdates(
  draft: Partial<GenesisAuthConfigDraft>,
  current: GenesisAuthConfig | null | undefined,
  allowedKeys?: readonly GenesisAuthConfigEditableKey[],
): GenesisAuthConfigUpdatePayload {
  const keys: readonly GenesisAuthConfigEditableKey[] = allowedKeys ?? [
    'base_url',
    'auth_issuer',
    'platform_base_url',
    'assistant_web_url',
    'studio_web_url',
    'admin_web_url',
    'portal_web_url',
    'client_id',
    'scopes',
    'redirect_uri',
  ];
  const updates: GenesisAuthConfigUpdatePayload = {};
  for (const key of keys) {
    if (!(key in draft)) continue;
    const rawNext = draft[key] ?? '';
    const nextVal = normalizeComparableField(key, rawNext);
    const prevVal = normalizeComparableField(key, String(current?.[key] ?? ''));
    if (!current || nextVal !== prevVal) {
      updates[key] = rawNext.trim();
    }
  }
  return updates;
}

export function extractEndpointDisplay(url: string | null | undefined): string {
  const trimmed = (url || '').trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    const path = parsed.pathname && parsed.pathname !== '/' ? parsed.pathname.replace(/\/+$/, '') : '';
    return `${parsed.host}${path}`;
  } catch {
    return trimmed.replace(/^https?:\/\//i, '').replace(/\/+$/, '');
  }
}

export function isLoopbackEndpoint(url: string | null | undefined): boolean {
  const trimmed = (url || '').trim();
  if (!trimmed) return false;
  try {
    const hostname = new URL(trimmed).hostname.toLowerCase();
    return hostname === '127.0.0.1' || hostname === 'localhost' || hostname === '::1' || hostname === '[::1]';
  } catch {
    return false;
  }
}

export interface DiagnosticReportInput {
  environmentLabel: string;
  authenticated: boolean;
  config: GenesisAuthConfig | null;
  effectiveRedirectUri: string;
  probeResult: GenesisProbeResult | null;
  error: GenesisAuthErrorInfo | null;
}

export function buildDiagnosticSnapshotText(input: DiagnosticReportInput): string {
  const { environmentLabel, authenticated, config, effectiveRedirectUri, probeResult, error } = input;
  const ecosystemItems: string[] = [];
  if (config?.portal_web_url?.trim()) ecosystemItems.push('Portal');
  if (config?.assistant_web_url?.trim()) ecosystemItems.push('Assistant');
  if (config?.studio_web_url?.trim()) ecosystemItems.push('Studio');
  if (config?.admin_web_url?.trim()) ecosystemItems.push('Admin');

  const lines = [
    `Environment: ${environmentLabel}`,
    `Auth Status: ${authenticated ? 'signed_in' : 'signed_out'}`,
    `Config Policy: ${config?.config_locked ? 'locked' : config?.has_local_overrides ? 'local_override' : config?.has_packaged_env ? 'packaged' : 'default'}`,
    ...(config?.deployment_mode ? [`Deployment Mode: ${config.deployment_mode}`] : []),
    ...(config?.base_url ? [`Base URL: ${extractEndpointDisplay(config.base_url)}`] : []),
    `Auth Issuer: ${extractEndpointDisplay(config?.auth_issuer) || '-'}`,
    `Platform URL: ${extractEndpointDisplay(config?.platform_base_url) || '-'}`,
    ...(config?.hub_base_url ? [`Hub URL: ${extractEndpointDisplay(config.hub_base_url)}`] : []),
    ...(config?.environment_fingerprint ? [`Env Fingerprint: ${config.environment_fingerprint}`] : []),
    `Effective Redirect URI: ${effectiveRedirectUri || '-'}`,
    `Ecosystem Shortcuts: ${ecosystemItems.length > 0 ? ecosystemItems.join(', ') : 'none'}`,
  ];
  if (probeResult) {
    lines.push(
      `Probe Auth: ${probeResult.auth.ok ? `ok (${probeResult.auth.latency_ms ?? 0}ms)` : probeResult.auth.error?.code || 'failed'}`,
    );
    lines.push(
      `Probe Platform: ${probeResult.platform.ok ? `ok (${probeResult.platform.latency_ms ?? 0}ms)` : probeResult.platform.skipped ? 'skipped' : 'failed'}`,
    );
  }
  if (error) {
    lines.push(`Last Error: ${error.code} - ${error.message}`);
  }
  lines.push(`Captured At: ${new Date().toISOString()}`);
  return lines.join('\n');
}
