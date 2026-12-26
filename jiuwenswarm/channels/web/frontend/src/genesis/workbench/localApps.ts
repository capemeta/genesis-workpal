/**
 * Client helpers for whitelisted local desktop apps (currently WPS Office).
 * Prefers the Electron main-process IPC so detection/launch always runs on the
 * user's own machine; falls back to the loopback-only local backend endpoint
 * during non-enterprise local web development.
 */

import { isEnterprise } from '../../edition';
import { getApiBase } from '../../utils/env';

export interface LocalAppStatus {
  app_id: string;
  installed: boolean;
  name: string;
}

export interface LocalAppOpenResult {
  ok: boolean;
  error?: string;
}

function isLoopbackPage(): boolean {
  if (typeof window === 'undefined' || !window.location) return false;
  const host = (window.location.hostname || '').toLowerCase();
  return host === 'localhost' || host === '127.0.0.1' || host === '[::1]' || host === '::1';
}

function canUseBackendFallback(): boolean {
  return !isEnterprise() && isLoopbackPage();
}

export async function detectLocalWps(): Promise<LocalAppStatus> {
  if (typeof window !== 'undefined' && typeof window.jiuwenDesktop?.detectLocalApp === 'function') {
    try {
      const result = await window.jiuwenDesktop.detectLocalApp('wps');
      return {
        app_id: 'wps',
        installed: Boolean(result?.installed),
        name: result?.name || 'WPS Office',
      };
    } catch {
      return { app_id: 'wps', installed: false, name: 'WPS Office' };
    }
  }

  if (!canUseBackendFallback()) {
    return { app_id: 'wps', installed: false, name: 'WPS Office' };
  }

  try {
    const response = await fetch(`${getApiBase()}/api/genesis/workbench/local-apps/wps/status`, {
      method: 'GET',
      cache: 'no-store',
    });
    if (!response.ok) {
      return { app_id: 'wps', installed: false, name: 'WPS Office' };
    }
    const data = (await response.json()) as Partial<LocalAppStatus>;
    return {
      app_id: 'wps',
      installed: Boolean(data?.installed),
      name: data?.name || 'WPS Office',
    };
  } catch {
    return { app_id: 'wps', installed: false, name: 'WPS Office' };
  }
}

export async function openLocalWps(): Promise<LocalAppOpenResult> {
  if (typeof window !== 'undefined' && typeof window.jiuwenDesktop?.openLocalApp === 'function') {
    try {
      const result = await window.jiuwenDesktop.openLocalApp('wps');
      return { ok: Boolean(result?.ok), error: result?.error };
    } catch {
      return { ok: false, error: 'launch_failed' };
    }
  }

  if (!canUseBackendFallback()) {
    return { ok: false, error: 'unsupported_environment' };
  }

  try {
    const response = await fetch(`${getApiBase()}/api/genesis/workbench/local-apps/wps/open`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    });
    const data = (await response.json().catch(() => ({}))) as {
      ok?: boolean;
      error?: string | { code?: string };
    };
    if (!response.ok) {
      const errCode = typeof data.error === 'string' ? data.error : data.error?.code;
      return { ok: false, error: errCode || `http_${response.status}` };
    }
    return {
      ok: Boolean(data.ok),
      error: typeof data.error === 'string' ? data.error : undefined,
    };
  } catch {
    return { ok: false, error: 'launch_failed' };
  }
}
