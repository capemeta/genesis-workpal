import type { WorkbenchApp, WorkbenchOpenTab, WorkbenchTabAuthStatus } from './types';

export interface TabSessionBadge {
  kind: WorkbenchTabAuthStatus;
  label: string;
  title: string;
  isSsoActive: boolean;
}

const SSO_UNSUPPORTED_REASONS = new Set([
  'endpoint_not_enabled',
  'forbidden',
  'http_400',
  'http_404',
  'http_405',
  'http_501',
  'untrusted_launch_origin',
]);

/**
 * Normalize an http(s) URL to a canonical origin string for SSO scope comparison.
 * Treats loopback aliases (localhost / 127.0.0.1 / ::1) on the same scheme & port as equivalent.
 */
export function normalizeOrigin(rawUrl: string | null | undefined): string | null {
  const text = (rawUrl || '').trim();
  if (!text) return null;
  try {
    const parsed = new URL(text);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null;
    }
    const host = parsed.hostname.toLowerCase();
    const normalizedHost =
      host === 'localhost' || host === '::1' || host === '[::1]' ? '127.0.0.1' : host;
    const port = parsed.port ? `:${parsed.port}` : '';
    return `${parsed.protocol}//${normalizedHost}${port}`;
  } catch {
    return null;
  }
}

/** Collect deduplicated normalized origins from one or more URLs. */
export function collectAuthOrigins(...urls: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const origins: string[] = [];
  for (const raw of urls) {
    const origin = normalizeOrigin(raw);
    if (origin && !seen.has(origin)) {
      seen.add(origin);
      origins.push(origin);
    }
  }
  return origins;
}

/**
 * Whether an SSO bootstrap failure reason indicates the app/IdP does not support SSO
 * (as opposed to transient network errors or expired user session).
 */
export function isSsoUnsupportedReason(reason: string | null | undefined): boolean {
  const normalized = (reason || '').trim().toLowerCase();
  if (!normalized) return false;
  return SSO_UNSUPPORTED_REASONS.has(normalized);
}

/**
 * Resolve the truthful session badge for the currently active embedded tab URL.
 *
 * Rules:
 * - Never claim SSO solely from static app metadata (`app.auth_mode`): the tab must have
 *   actually established SSO on open (`tab.authStatus === 'oidc_sso' | 'gateway_ticket'`).
 * - Verify the currently displayed `tab.url` still belongs to the app's authorized origin(s);
 *   cross-origin navigation downgrades the badge to a neutral persistent session indicator.
 */
export function resolveTabSessionBadge(params: {
  tab: Pick<WorkbenchOpenTab, 'url' | 'authStatus' | 'authOrigins'> | null;
  app: Pick<WorkbenchApp, 'source' | 'auth_mode' | 'url' | 'sso_launch_url'> | null;
  authenticated: boolean;
}): TabSessionBadge {
  const { tab, app, authenticated } = params;

  if (tab?.authStatus === 'sandbox') {
    return {
      kind: 'sandbox',
      label: '临时会话',
      title: '沙箱隔离会话，关闭标签后不保留登录态',
      isSsoActive: false,
    };
  }

  if (tab && app && authenticated && app.source === 'org') {
    const currentOrigin = normalizeOrigin(tab.url);
    const allowedOrigins =
      tab.authOrigins && tab.authOrigins.length > 0
        ? tab.authOrigins
        : collectAuthOrigins(app.url, app.sso_launch_url);
    const isSameAuthOrigin = Boolean(currentOrigin && allowedOrigins.includes(currentOrigin));

    if (tab.authStatus === 'oidc_sso' && app.auth_mode === 'oidc_sso') {
      if (isSameAuthOrigin) {
        return {
          kind: 'oidc_sso',
          label: '启元 SSO 免登',
          title: '已通过启元统一身份完成 SSO 免登',
          isSsoActive: true,
        };
      }
      return {
        kind: 'persistent',
        label: '持久会话',
        title: '当前页面已跳转至其他站点，使用本地持久会话',
        isSsoActive: false,
      };
    }

    if (
      tab.authStatus === 'gateway_ticket' &&
      app.auth_mode === 'gateway_ticket' &&
      Boolean(app.sso_launch_url)
    ) {
      if (isSameAuthOrigin) {
        return {
          kind: 'gateway_ticket',
          label: '网关令牌免登',
          title: '已通过企业网关令牌完成免登跳转',
          isSsoActive: true,
        };
      }
      return {
        kind: 'persistent',
        label: '持久会话',
        title: '当前页面已跳转至其他站点，使用本地持久会话',
        isSsoActive: false,
      };
    }
  }

  return {
    kind: 'persistent',
    label: '持久会话',
    title: '当前页面使用本地持久会话（未启用 SSO 免登）',
    isSsoActive: false,
  };
}
