import { create } from 'zustand';
import i18n from '../../i18n';
import { toast } from '../../components/ui/Toast/toastStore';
import {
  cancelGenesisLogin,
  fetchGenesisAuthStatus,
  logoutGenesisSession,
  pollGenesisLogin,
  probeGenesisAuthConnectivity,
  refreshGenesisSession,
  requestGenesisSsoLaunch,
  resetGenesisAuthConfig,
  startGenesisLogin,
  toGenesisAuthError,
  updateGenesisAuthConfig,
  type GenesisAuthConfig,
  type GenesisAuthConfigUpdatePayload,
  type GenesisAuthErrorInfo,
  type GenesisAuthSessionStatus,
  type GenesisProbeResult,
  type GenesisSessionSummary,
} from './genesisAuthApi';
import { useGenesisModelsStore } from '../models/useGenesisModelsStore';
import { useGenesisSkillsStore } from '../skills/useGenesisSkillsStore';
import { useWorkbenchStore } from '../workbench/useWorkbenchStore';
import {
  broadcastGenesisAuthChange,
  GENESIS_AUTH_STALE_EVENT,
  subscribeGenesisAuthSync,
} from './genesisAuthEvents';
import { notifyGovernanceRefreshNeeded } from '../governance/governanceStatus';

export type GenesisLoginPhase = 'idle' | 'starting' | 'waiting' | 'error';
export type GenesisLoginDialogTab = 'login' | 'config';

interface GenesisAuthStoreState {
  initialized: boolean;
  loading: boolean;
  authenticated: boolean;
  status: GenesisAuthSessionStatus;
  session: GenesisSessionSummary | null;
  config: GenesisAuthConfig | null;
  error: GenesisAuthErrorInfo | null;
  loginDialogOpen: boolean;
  loginDialogTab: GenesisLoginDialogTab;
  loginPhase: GenesisLoginPhase;
  activeFlowId: string | null;
  activeAuthorizeUrl: string | null;
  popupBlocked: boolean;
  probeLoading: boolean;
  probeResult: GenesisProbeResult | null;
  configSaving: boolean;
  refreshing: boolean;
  loggingOut: boolean;

  initialize: () => Promise<void>;
  refreshStatus: (silent?: boolean) => Promise<void>;
  openLoginDialog: (tab?: GenesisLoginDialogTab) => void;
  closeLoginDialog: () => void;
  setLoginDialogTab: (tab: GenesisLoginDialogTab) => void;
  clearError: () => void;
  startLogin: () => Promise<void>;
  reopenAuthorizeUrl: () => void;
  cancelLogin: () => Promise<void>;
  refreshSession: (force?: boolean, silent?: boolean) => Promise<boolean>;
  logout: (unified?: boolean) => Promise<void>;
  openEcosystemApp: (targetApp: string, fallbackUrl: string, targetPath?: string) => Promise<void>;
  saveConfig: (updates: GenesisAuthConfigUpdatePayload) => Promise<boolean>;
  resetConfig: () => Promise<boolean>;
  probeConnectivity: (
    overrides?: Partial<Pick<GenesisAuthConfig, 'base_url' | 'auth_issuer' | 'platform_base_url' | 'client_id'>>,
  ) => Promise<GenesisProbeResult | null>;
}

let pollTimer: number | null = null;
let keepaliveTimer: number | null = null;
let staleRefreshTimer: number | null = null;
let messageListenerAttached = false;
let keepaliveListenersAttached = false;
let initPromise: Promise<void> | null = null;
let inFlightRefreshPromise: Promise<boolean> | null = null;

const LAST_AUTH_IDENTITY_STORAGE_KEY = 'genesis_workpal_last_auth_identity';

function resolveSessionIdentityKey(session: GenesisSessionSummary | null | undefined): string | null {
  const user = session?.user;
  if (!user) return null;
  const principal = (user.sub || user.username || '').trim();
  if (!principal) return null;
  const tenant = (user.tenant_id || '').trim();
  return JSON.stringify([session?.issuer, tenant, principal]);
}

function readLastAuthIdentity(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage.getItem(LAST_AUTH_IDENTITY_STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeLastAuthIdentity(identity: string | null): void {
  if (typeof window === 'undefined') return;
  try {
    if (identity) {
      window.localStorage.setItem(LAST_AUTH_IDENTITY_STORAGE_KEY, identity);
    } else {
      window.localStorage.removeItem(LAST_AUTH_IDENTITY_STORAGE_KEY);
    }
  } catch {
    // Ignore localStorage unavailability.
  }
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
}

function stopKeepalive() {
  if (keepaliveTimer !== null) {
    window.clearTimeout(keepaliveTimer);
    keepaliveTimer = null;
  }
}

function openExternalAuthUrl(url: string): boolean {
  // RFC 8252: in Electron desktop host, always launch the system default browser
  // instead of an Electron defaultSession child window so IdP SSO cookies stay unified.
  if (typeof window !== 'undefined' && window.jiuwenDesktop?.openAppLink) {
    void window.jiuwenDesktop.openAppLink(url).catch(() => undefined);
    return true;
  }
  try {
    const popup = window.open(url, '_blank', 'noopener=no,noreferrer=no');
    if (popup && !popup.closed) {
      try {
        popup.focus();
      } catch {
        // Ignore focus restriction in embedded webviews.
      }
      return true;
    }
  } catch {
    // Fall through to popupBlocked handling.
  }
  return false;
}

function openExternalTargetUrl(url: string): void {
  if (!url) return;
  if (typeof window !== 'undefined' && window.jiuwenDesktop?.openAppLink) {
    void window.jiuwenDesktop.openAppLink(url).catch(() => undefined);
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

export const useGenesisAuthStore = create<GenesisAuthStoreState>((set, get) => {
  let sessionGeneration = 0;

  const synchronizeWorkbenchOwner = async (nextSession: GenesisSessionSummary | null, generation: number) => {
    const previous = resolveSessionIdentityKey(get().session) ?? readLastAuthIdentity();
    const next = resolveSessionIdentityKey(nextSession);
    if (previous !== next) {
      await useWorkbenchStore.getState().handleAuthChanged(false);
    }
    if (generation === sessionGeneration) writeLastAuthIdentity(next);
  };

  const clearUserSessionState = (generation: number) => {
    useGenesisModelsStore.getState().clear();
    useGenesisSkillsStore.getState().clear();
    void useWorkbenchStore.getState().handleAuthChanged(false).catch(() => undefined);
    if (generation === sessionGeneration) writeLastAuthIdentity(null);
  };

  const scheduleStaleRefresh = () => {
    if (typeof window === 'undefined' || typeof window.setTimeout !== 'function') {
      void get().refreshStatus(true);
      return;
    }
    if (staleRefreshTimer !== null) {
      window.clearTimeout(staleRefreshTimer);
    }
    staleRefreshTimer = window.setTimeout(() => {
      staleRefreshTimer = null;
      void get().refreshStatus(true);
    }, 300);
  };

  const notifySessionExpired = () => {
    toast.open({
      id: 'genesis-session-expired',
      content: i18n.t('genesis.auth.sessionExpiredToast'),
      variant: 'info',
    });
  };

  const handlePollTick = async () => {
    const flowId = get().activeFlowId;
    if (!flowId) {
      stopPolling();
      return;
    }
    try {
      const result = await pollGenesisLogin(flowId);
      if (get().activeFlowId !== flowId) return;

      if (result.status === 'completed') {
        stopPolling();
        sessionGeneration += 1;
        inFlightRefreshPromise = null;
        useGenesisModelsStore.getState().clear();
        useGenesisSkillsStore.getState().clear();
        set({ refreshing: false, loading: false });
        await get().refreshStatus(true);
        if (get().activeFlowId !== flowId) return;
        void useGenesisModelsStore.getState().syncCatalog();
        void useGenesisSkillsStore.getState().fetchCatalog({ forceRefresh: true });
        void useWorkbenchStore.getState().handleAuthChanged(true);
        void useGenesisSkillsStore.getState().fetchInstalledStatus();
        set({
          loginPhase: 'idle',
          activeFlowId: null,
          activeAuthorizeUrl: null,
          popupBlocked: false,
          error: null,
          loginDialogOpen: false,
        });
        broadcastGenesisAuthChange('login');
        notifyGovernanceRefreshNeeded();
        if (typeof window !== 'undefined' && window.jiuwenDesktop?.focusWindow) {
          void window.jiuwenDesktop.focusWindow().catch(() => undefined);
        }
        return;
      }

      if (result.status === 'cancelled' || result.status === 'error' || result.status === 'expired') {
        stopPolling();
        set({
          loginPhase: 'error',
          activeFlowId: null,
          activeAuthorizeUrl: null,
          popupBlocked: false,
          error: result.error ?? {
            code: 'LOGIN_FAILED',
            message: '未能完成启元 AI 登录',
            hint: '请重新点击登录按钮重试。',
            recoverable: true,
          },
        });
      }
    } catch (err) {
      // Transient polling hiccups should not cancel an active browser login;
      // keep waiting unless the user cancels or the flow expires.
      const info = toGenesisAuthError(err);
      if (info.code === 'LOCAL_SERVICE_UNAVAILABLE') {
        set({ error: info });
      }
    }
  };

  const scheduleKeepalive = (
    authenticated: boolean,
    status: GenesisAuthSessionStatus,
    session: GenesisSessionSummary | null,
  ) => {
    stopKeepalive();
    if (typeof window === 'undefined' || !authenticated || !session) {
      return;
    }
    const hasRefreshToken = Boolean(session.has_refresh_token);
    let delayMs: number;
    if (hasRefreshToken) {
      if (status === 'needs_refresh') {
        delayMs = 300;
      } else if (session.expires_at > 0) {
        const remainingSeconds = Math.max(0, session.expires_at - Date.now() / 1000);
        const leadSeconds = Math.min(300, Math.max(30, Math.floor(remainingSeconds * 0.2)));
        delayMs = Math.max(15_000, Math.min(45 * 60 * 1000, (remainingSeconds - leadSeconds) * 1000));
      } else if (session.expires_in !== null && session.expires_in > 0) {
        const leadSeconds = Math.min(300, Math.max(30, Math.floor(session.expires_in * 0.2)));
        delayMs = Math.max(15_000, Math.min(45 * 60 * 1000, (session.expires_in - leadSeconds) * 1000));
      } else {
        return;
      }
    } else if (session.expires_at > 0) {
      // Without a refresh token the access token simply expires: reconcile shortly after the deadline.
      delayMs = Math.max(0, session.expires_at * 1000 - Date.now()) + 500;
      delayMs = Math.min(delayMs, 45 * 60 * 1000);
    } else if (session.expires_in !== null && session.expires_in > 0) {
      delayMs = Math.min(session.expires_in * 1000 + 500, 45 * 60 * 1000);
    } else {
      return;
    }
    keepaliveTimer = window.setTimeout(() => {
      const state = get();
      if (!state.authenticated) return;
      if (hasRefreshToken) {
        if (!state.session?.has_refresh_token) return;
        void state.refreshSession(false, true);
        return;
      }
      void state.refreshStatus(true);
    }, delayMs);
  };

  const attachKeepaliveListeners = () => {
    if (keepaliveListenersAttached || typeof window === 'undefined' || typeof document === 'undefined') return;
    keepaliveListenersAttached = true;
    const maybeRenewOnResume = () => {
      if (document.visibilityState === 'hidden') return;
      const state = get();
      if (!state.authenticated || state.refreshing) return;
      const expiresAt = state.session?.expires_at ?? 0;
      const remainingSeconds = expiresAt > 0 ? expiresAt - Date.now() / 1000 : null;
      const expiredLocally = remainingSeconds !== null && remainingSeconds <= 0;
      if (!state.session?.has_refresh_token) {
        if (expiredLocally) {
          void state.refreshStatus(true);
        }
        return;
      }
      if (
        state.status === 'needs_refresh' ||
        expiredLocally ||
        (remainingSeconds !== null && remainingSeconds < 600)
      ) {
        void state.refreshSession(false, true);
      }
    };
    if (typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', maybeRenewOnResume);
    }
    if (typeof window.addEventListener === 'function') {
      window.addEventListener('online', maybeRenewOnResume);
      window.addEventListener('pageshow', maybeRenewOnResume);
      window.addEventListener(GENESIS_AUTH_STALE_EVENT, scheduleStaleRefresh);
    }
    subscribeGenesisAuthSync(scheduleStaleRefresh);
  };

  const attachMessageListener = () => {
    attachKeepaliveListeners();
    if (messageListenerAttached || typeof window === 'undefined') return;
    messageListenerAttached = true;
    if (typeof window.addEventListener !== 'function') return;
    window.addEventListener('message', (event: MessageEvent) => {
      const data = event.data;
      if (
        data &&
        typeof data === 'object' &&
        (data as { type?: unknown }).type === 'genesis-auth-callback'
      ) {
        if (get().activeFlowId) {
          void handlePollTick();
        } else {
          void get().refreshStatus(true);
        }
      }
    });
  };

  return {
    initialized: false,
    loading: false,
    authenticated: false,
    status: 'signed_out',
    session: null,
    config: null,
    error: null,
    loginDialogOpen: false,
    loginDialogTab: 'login',
    loginPhase: 'idle',
    activeFlowId: null,
    activeAuthorizeUrl: null,
    popupBlocked: false,
    probeLoading: false,
    probeResult: null,
    configSaving: false,
    refreshing: false,
    loggingOut: false,

    initialize: async () => {
      attachMessageListener();
      if (get().initialized) return;
      if (!initPromise) {
        initPromise = get()
          .refreshStatus(true)
          .finally(() => {
            set({ initialized: true });
            initPromise = null;
          });
      }
      await initPromise;
    },

    refreshStatus: async (silent = false) => {
      if (get().loggingOut) return;
      const generation = sessionGeneration;
      if (!silent) set({ loading: true });
      try {
        const res = await fetchGenesisAuthStatus();
        if (generation !== sessionGeneration) return;
        const wasAuthenticated = get().authenticated;
        if (!res.authenticated) {
          const expired = res.status === 'expired' || res.last_error?.code === 'SESSION_EXPIRED';
          const hadSession =
            wasAuthenticated ||
            Boolean(resolveSessionIdentityKey(get().session) ?? readLastAuthIdentity());
          stopKeepalive();
          if (hadSession) {
            clearUserSessionState(generation);
          }
          if (generation !== sessionGeneration) return;
          const expiredError =
            res.last_error ??
            (expired
              ? {
                  code: 'SESSION_EXPIRED',
                  message: i18n.t('genesis.auth.sessionExpiredToast'),
                  hint: i18n.t('genesis.auth.sessionExpiredHint'),
                  recoverable: true,
                }
              : null);
          set({
            authenticated: false,
            status: expired ? 'expired' : res.status,
            session: null,
            config: res.config,
            error: expired ? expiredError : res.last_error,
            loading: false,
            refreshing: false,
          });
          if (wasAuthenticated && expired) {
            notifySessionExpired();
            broadcastGenesisAuthChange('expired');
            notifyGovernanceRefreshNeeded();
          }
          return;
        }
        const previousIdentity =
          resolveSessionIdentityKey(get().session) ?? readLastAuthIdentity();
        const nextIdentity = resolveSessionIdentityKey(res.session);
        const identityChanged = previousIdentity !== nextIdentity;
        await synchronizeWorkbenchOwner(res.session, generation);
        if (generation !== sessionGeneration) return;
        if (identityChanged) {
          useGenesisModelsStore.getState().clear();
          useGenesisSkillsStore.getState().clear();
        }
        if (get().initialized && (!wasAuthenticated || identityChanged)) {
          notifyGovernanceRefreshNeeded();
          void useGenesisModelsStore.getState().fetchCatalog();
          void useGenesisSkillsStore.getState().fetchCatalog();
          void useGenesisSkillsStore.getState().fetchInstalledStatus();
        }
        set({
          authenticated: res.authenticated,
          status: res.status,
          session: res.session,
          config: res.config,
          error: silent ? get().error : res.last_error,
          loading: false,
        });
        scheduleKeepalive(res.authenticated, res.status, res.session);
      } catch (err) {
        if (generation !== sessionGeneration) return;
        // Offline / local-only startup must never disrupt normal WorkPal usage.
        set({
          loading: false,
          error: silent ? get().error : toGenesisAuthError(err),
        });
        const state = get();
        const expiresAt = state.session?.expires_at ?? 0;
        if (
          typeof window !== 'undefined' &&
          typeof window.setTimeout === 'function' &&
          state.authenticated &&
          state.session &&
          !state.session.has_refresh_token &&
          expiresAt > 0 &&
          expiresAt - Date.now() / 1000 <= 0
        ) {
          stopKeepalive();
          keepaliveTimer = window.setTimeout(() => {
            const latest = get();
            if (latest.authenticated && latest.session && !latest.session.has_refresh_token) {
              void latest.refreshStatus(true);
            }
          }, 60_000);
        }
      }
    },

    openLoginDialog: (tab = 'login') => {
      attachMessageListener();
      set({
        loginDialogOpen: true,
        loginDialogTab: tab,
        probeResult: null,
      });
      if (!get().config) {
        void get().refreshStatus(true);
      }
    },

    closeLoginDialog: () => {
      const flowId = get().activeFlowId;
      if (flowId && get().loginPhase === 'waiting') {
        stopPolling();
        void cancelGenesisLogin(flowId).catch(() => undefined);
      }
      set({
        loginDialogOpen: false,
        loginPhase: 'idle',
        activeFlowId: null,
        activeAuthorizeUrl: null,
        popupBlocked: false,
      });
    },

    setLoginDialogTab: (tab) => {
      set({ loginDialogTab: tab });
    },

    clearError: () => {
      set({ error: null, loginPhase: get().loginPhase === 'error' ? 'idle' : get().loginPhase });
    },

    startLogin: async () => {
      if (get().loggingOut) return;
      const generation = sessionGeneration;
      attachMessageListener();
      stopPolling();
      set({
        loginPhase: 'starting',
        error: null,
        popupBlocked: false,
        activeFlowId: null,
        activeAuthorizeUrl: null,
      });
      try {
        const started = await startGenesisLogin();
        if (generation !== sessionGeneration) {
          void cancelGenesisLogin(started.flow_id).catch(() => undefined);
          return;
        }
        const opened = openExternalAuthUrl(started.authorize_url);
        set({
          loginPhase: 'waiting',
          activeFlowId: started.flow_id,
          activeAuthorizeUrl: started.authorize_url,
          popupBlocked: !opened,
          error: null,
        });
        pollTimer = window.setInterval(() => {
          void handlePollTick();
        }, 1000);
      } catch (err) {
        if (generation !== sessionGeneration) return;
        set({
          loginPhase: 'error',
          error: toGenesisAuthError(err),
          activeFlowId: null,
          activeAuthorizeUrl: null,
          popupBlocked: false,
        });
      }
    },

    reopenAuthorizeUrl: () => {
      const url = get().activeAuthorizeUrl;
      if (!url) return;
      const opened = openExternalAuthUrl(url);
      set({ popupBlocked: !opened });
    },

    cancelLogin: async () => {
      const flowId = get().activeFlowId;
      stopPolling();
      set({
        loginPhase: 'idle',
        activeFlowId: null,
        activeAuthorizeUrl: null,
        popupBlocked: false,
      });
      if (flowId) {
        try {
          await cancelGenesisLogin(flowId);
        } catch {
          // Ignore cancel errors when local flow already expired.
        }
      }
    },

    refreshSession: async (force = false, silent = false) => {
      if (get().loggingOut) return false;
      if (inFlightRefreshPromise && (silent || !force)) {
        return inFlightRefreshPromise;
      }
      const generation = sessionGeneration;
      if (!silent) {
        set({ refreshing: true, error: null });
      }
      const run = (async (): Promise<boolean> => {
        try {
          const res = await refreshGenesisSession(force);
          if (generation !== sessionGeneration) return false;
          await synchronizeWorkbenchOwner(res.authenticated ? res.session : null, generation);
          if (generation !== sessionGeneration) return false;
          set({
            authenticated: res.authenticated,
            status: 'authenticated',
            session: res.session,
            ...(res.config ? { config: res.config } : {}),
            refreshing: false,
            error: null,
          });
          scheduleKeepalive(res.authenticated, 'authenticated', res.session);
          return true;
        } catch (err) {
          if (generation !== sessionGeneration) return false;
          const info = toGenesisAuthError(err);
          if (info.code === 'SESSION_EXPIRED') {
            const wasAuthenticated = get().authenticated;
            const hadSession =
              wasAuthenticated ||
              Boolean(resolveSessionIdentityKey(get().session) ?? readLastAuthIdentity());
            stopKeepalive();
            if (hadSession) {
              clearUserSessionState(generation);
            }
            if (generation !== sessionGeneration) return false;
            set({
              authenticated: false,
              status: 'expired',
              session: null,
              refreshing: false,
              error: info,
            });
            if (wasAuthenticated) {
              notifySessionExpired();
              broadcastGenesisAuthChange('expired');
              notifyGovernanceRefreshNeeded();
            }
          } else {
            set({
              refreshing: false,
              error: silent ? get().error : info,
            });
            // Retry silent keepalive after 60s on transient network hiccups so a temporary
            // auth outage never stops proactive renewal permanently.
            if (silent && get().authenticated && get().session?.has_refresh_token) {
              stopKeepalive();
              keepaliveTimer = window.setTimeout(() => {
                const state = get();
                if (state.authenticated && state.session?.has_refresh_token) {
                  void state.refreshSession(false, true);
                }
              }, 60_000);
            }
          }
          return false;
        }
      })();
      inFlightRefreshPromise = run;
      void run.finally(() => {
        if (inFlightRefreshPromise === run) {
          inFlightRefreshPromise = null;
        }
      });
      return run;
    },

    logout: async (unified = false) => {
      if (get().loggingOut) return;
      sessionGeneration += 1;
      inFlightRefreshPromise = null;
      stopKeepalive();
      stopPolling();
      set({
        loggingOut: true,
        loading: false,
        refreshing: false,
        loginPhase: 'idle',
        activeFlowId: null,
        activeAuthorizeUrl: null,
        popupBlocked: false,
        error: null,
      });
      try {
        const res = await logoutGenesisSession(unified);
        writeLastAuthIdentity(null);
        useGenesisModelsStore.getState().clear();
        useGenesisSkillsStore.getState().clear();
        void useWorkbenchStore.getState().handleAuthChanged(false);
        set({
          authenticated: false,
          status: 'signed_out',
          session: null,
          loggingOut: false,
          error: null,
        });
        if (unified && res.logout_url) {
          openExternalAuthUrl(res.logout_url);
        }
        broadcastGenesisAuthChange('logout');
        notifyGovernanceRefreshNeeded();
      } catch (err) {
        set({
          loggingOut: false,
          error: toGenesisAuthError(err),
        });
        const state = get();
        scheduleKeepalive(state.authenticated, state.status, state.session);
      }
    },

    openEcosystemApp: async (targetApp, fallbackUrl, targetPath) => {
      const cleanedFallback = fallbackUrl.trim();
      if (!cleanedFallback) return;
      const cleanedTargetPath = targetPath?.trim() || undefined;
      const generation = sessionGeneration;
      const isDesktopHost = typeof window !== 'undefined' && Boolean(window.jiuwenDesktop?.openAppLink);
      let preOpened: Window | null = null;
      if (!isDesktopHost && get().authenticated && typeof window !== 'undefined') {
        try {
          preOpened = window.open('about:blank', '_blank');
          if (preOpened) {
            preOpened.opener = null;
          }
        } catch {
          preOpened = null;
        }
      }

      let targetToOpen = cleanedFallback;
      if (get().authenticated) {
        try {
          const res = await requestGenesisSsoLaunch({
            target_app: targetApp,
            fallback_url: cleanedFallback,
            ...(cleanedTargetPath ? { target_path: cleanedTargetPath } : {}),
            surface: 'external_browser',
          });
          if (generation !== sessionGeneration) {
            if (preOpened && !preOpened.closed) {
              try {
                preOpened.close();
              } catch {
                // Ignore popup close failure.
              }
            }
            return;
          }
          if (res.reauth_required) {
            if (res.reason === 'session_expired') {
              void get().refreshStatus(true);
            }
            toast.open({
              content: res.message || i18n.t('genesis.auth.reauthRequiredToast'),
              variant: 'info',
            });
          } else if (!res.supported && res.message) {
            toast.open({
              content: res.message,
              variant: 'info',
            });
          }
          if (res.launch_url) {
            targetToOpen = res.launch_url;
          }
        } catch {
          if (generation !== sessionGeneration) {
            if (preOpened && !preOpened.closed) {
              try {
                preOpened.close();
              } catch {
                // Ignore popup close failure.
              }
            }
            return;
          }
          // Graceful fallback to opening the direct URL when handoff endpoint is unavailable.
        }
      }

      if (preOpened && !preOpened.closed) {
        try {
          preOpened.location.replace(targetToOpen);
          return;
        } catch {
          // Fall through to standard external open.
        }
      }
      openExternalTargetUrl(targetToOpen);
    },

    saveConfig: async (updates) => {
      set({ configSaving: true, error: null });
      try {
        const res = await updateGenesisAuthConfig(updates);
        set({
          config: res.config,
          configSaving: false,
          error: null,
        });
        return true;
      } catch (err) {
        set({
          configSaving: false,
          error: toGenesisAuthError(err),
        });
        return false;
      }
    },

    resetConfig: async () => {
      set({ configSaving: true, error: null });
      try {
        const res = await resetGenesisAuthConfig();
        set({
          config: res.config,
          configSaving: false,
          probeResult: null,
          error: null,
        });
        return true;
      } catch (err) {
        set({
          configSaving: false,
          error: toGenesisAuthError(err),
        });
        return false;
      }
    },

    probeConnectivity: async (overrides) => {
      set({ probeLoading: true });
      try {
        const res = await probeGenesisAuthConnectivity(overrides);
        set({ probeLoading: false, probeResult: res });
        return res;
      } catch (err) {
        set({
          probeLoading: false,
          error: toGenesisAuthError(err),
        });
        return null;
      }
    },
  };
});
