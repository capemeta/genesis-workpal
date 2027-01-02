import { useCallback, useEffect, useRef, useState, type ReactElement } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import { useGenesisModelsStore } from '../models/useGenesisModelsStore';
import './GovernanceNoticeGate.css';
import {
  setGovernanceStatusSnapshot,
  subscribeGovernanceInfoModal,
  subscribeGovernanceRefresh,
} from './governanceStatus';

export interface GovernancePublicStatus {
  managed?: boolean;
  mode?: string;
  state?: string;
  action_required?: string;
  deployment_id?: string;
  prelogin_notice?: Record<string, string> | null;
  prelogin_notice_version?: string;
  notice?: (Record<string, string> & { notice_ref?: string; notice_revision?: number }) | null;
  managed_notice?: (Record<string, string> & { notice_revision?: number }) | null;
  surfaces?: string[];
  allow_personal_pool?: boolean;
  local_custom_models_blocked?: boolean;
}

const MANAGED_FALLBACK_POLL_MS = 180000;
const BOOTSTRAP_RETRY_DELAYS_MS = [800, 1000, 1500, 1500, 2000, 2000, 3000, 5000, 5000, 8000, 10000];
const HANDSHAKING_GOVERNANCE_STATES = new Set(['', 'verifying', 'login_pending', 'context_pending']);

export function buildPreNoticeDismissKey(deploymentId?: string, version?: string): string {
  const dep = String(deploymentId || 'default').trim();
  const ver = String(version || 'v1').trim();
  return `genesis.governance.prelogin.${dep}.${ver}`;
}

function readDismissedFlag(key: string): boolean {
  try {
    return typeof sessionStorage !== 'undefined' && sessionStorage.getItem(key) === '1';
  } catch {
    return false;
  }
}

function writeDismissedFlag(key: string): void {
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(key, '1');
    }
  } catch {
    // Ignore storage errors.
  }
}

export function GovernanceNoticeGate() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<GovernancePublicStatus | null>(null);
  const [bootstrapRetryCount, setBootstrapRetryCount] = useState(0);
  const [acking, setAcking] = useState(false);
  const [ackFailed, setAckFailed] = useState(false);
  const [dismissedPreKey, setDismissedPreKey] = useState<string>('');
  const [deferredNoticeKey, setDeferredNoticeKey] = useState<string>('');
  const [infoModalOpen, setInfoModalOpen] = useState(false);
  const inflightRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const prevStateRef = useRef<string>('');
  const prevActionRequiredRef = useRef<string>('');
  const prevAllowPersonalPoolRef = useRef<boolean | null>(null);

  const applyStatusUpdate = useCallback((data: GovernancePublicStatus) => {
    setGovernanceStatusSnapshot(data);
    setStatus(data);
    const nextState = String(data.state || '');
    const nextActionRequired = data.managed ? String(data.action_required || '') : '';
    const nextAllowPersonalPool =
      data.managed && typeof data.allow_personal_pool === 'boolean' ? data.allow_personal_pool : null;
    const prevState = prevStateRef.current;
    const prevActionRequired = prevActionRequiredRef.current;
    const prevAllowPersonalPool = prevAllowPersonalPoolRef.current;
    prevStateRef.current = nextState;
    prevActionRequiredRef.current = nextActionRequired;
    prevAllowPersonalPoolRef.current = nextAllowPersonalPool;
    if (data.managed && nextState === 'ready') {
      const becameReady = prevState !== 'ready';
      const personalPoolChanged =
        prevState === 'ready' &&
        prevAllowPersonalPool !== null &&
        nextAllowPersonalPool !== null &&
        prevAllowPersonalPool !== nextAllowPersonalPool;
      const authState = useGenesisAuthStore.getState();
      const modelsState = useGenesisModelsStore.getState();
      if (
        authState.authenticated &&
        !modelsState.syncing &&
        (personalPoolChanged || (becameReady && (!modelsState.gatewayReady || Boolean(modelsState.error))))
      ) {
        void modelsState.syncCatalog();
      }
    } else if (
      data.managed &&
      !HANDSHAKING_GOVERNANCE_STATES.has(nextState) &&
      (nextState !== prevState || nextActionRequired !== prevActionRequired)
    ) {
      const authState = useGenesisAuthStore.getState();
      const modelsState = useGenesisModelsStore.getState();
      const hasStalePendingError =
        modelsState.error?.code === 'GOVERNANCE_HANDSHAKING' ||
        modelsState.error?.code === 'GOVERNANCE_NOT_READY';
      if (authState.authenticated && !modelsState.syncing && hasStalePendingError) {
        void modelsState.syncCatalog();
      }
    }
  }, []);

  const refresh = useCallback(async () => {
    if (inflightRef.current) return;
    inflightRef.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const resp = await fetch('/api/genesis/governance/status', {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      if (!resp.ok) {
        setBootstrapRetryCount((count) => (count < BOOTSTRAP_RETRY_DELAYS_MS.length ? count + 1 : count));
        return;
      }
      const data = (await resp.json()) as GovernancePublicStatus;
      if (data && typeof data === 'object') {
        setBootstrapRetryCount(0);
        applyStatusUpdate(data);
      }
    } catch {
      // Status refresh is best-effort and silent for ordinary users; retry bounded times on startup 503/network race.
      setBootstrapRetryCount((count) => (count < BOOTSTRAP_RETRY_DELAYS_MS.length ? count + 1 : count));
    } finally {
      inflightRef.current = false;
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
    }
  }, [applyStatusUpdate]);

  // Bounded bootstrap recovery when AgentServer is still starting up (503) and status is still unknown.
  useEffect(() => {
    if (status !== null || bootstrapRetryCount <= 0 || bootstrapRetryCount > BOOTSTRAP_RETRY_DELAYS_MS.length) {
      return;
    }
    const delay = BOOTSTRAP_RETRY_DELAYS_MS[bootstrapRetryCount - 1];
    const timer = window.setTimeout(() => {
      void refresh();
    }, delay);
    return () => window.clearTimeout(timer);
  }, [bootstrapRetryCount, refresh, status]);

  // Single initial fetch on mount + always subscribe to auth login/logout refresh events (zero timers for ordinary mode).
  useEffect(() => {
    void refresh();
    const unsubscribe = subscribeGovernanceRefresh(() => {
      setDeferredNoticeKey('');
      void refresh();
    });
    const unsubscribeInfo = subscribeGovernanceInfoModal(() => {
      setInfoModalOpen(true);
    });
    return () => {
      unsubscribe();
      unsubscribeInfo();
      abortRef.current?.abort();
    };
  }, [refresh]);

  // Event-driven updates + low-frequency visible-only fallback ONLY for managed builds.
  const isManaged = Boolean(status?.managed);
  const currentState = String(status?.state || '');
  const isLoggedInManaged = isManaged && currentState !== '' && currentState !== 'unauthenticated' && currentState !== 'ordinary';
  const isTransientHandshake =
    isManaged && (currentState === 'verifying' || currentState === 'login_pending' || currentState === 'context_pending');

  useEffect(() => {
    if (!isManaged) return;
    const handleWake = () => {
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        void refresh();
      }
    };
    window.addEventListener('online', handleWake);
    window.addEventListener('focus', handleWake);
    document.addEventListener('visibilitychange', handleWake);

    let timer: number | undefined;
    if (isTransientHandshake) {
      timer = window.setInterval(() => {
        if (typeof document === 'undefined' || document.visibilityState === 'visible') {
          void refresh();
        }
      }, 1000);
    } else if (isLoggedInManaged) {
      timer = window.setInterval(() => {
        if (typeof document === 'undefined' || document.visibilityState === 'visible') {
          void refresh();
        }
      }, MANAGED_FALLBACK_POLL_MS);
    }
    return () => {
      window.removeEventListener('online', handleWake);
      window.removeEventListener('focus', handleWake);
      document.removeEventListener('visibilitychange', handleWake);
      if (timer !== undefined) {
        window.clearInterval(timer);
      }
    };
  }, [isManaged, isLoggedInManaged, isTransientHandshake, refresh]);

  const acknowledge = useCallback(async () => {
    const noticeRef = status?.notice?.notice_ref;
    if (!noticeRef || acking) return;
    setAcking(true);
    setAckFailed(false);
    try {
      const resp = await fetch('/api/genesis/governance/notice/ack', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ notice_ref: noticeRef }),
      });
      if (resp.ok) {
        const data = (await resp.json()) as GovernancePublicStatus & { accepted?: boolean };
        if (data?.accepted || data?.state !== 'notice_required') {
          applyStatusUpdate(data);
        } else {
          setAckFailed(true);
        }
      } else {
        setAckFailed(true);
      }
    } catch {
      setAckFailed(true);
    } finally {
      setAcking(false);
      void refresh();
    }
  }, [acking, applyStatusUpdate, refresh, status?.notice?.notice_ref]);

  const notice = status?.notice;
  const preNotice = status?.prelogin_notice;
  const noticeKey = notice?.notice_ref ? `${notice.notice_ref}:${notice.notice_revision ?? 0}` : '';
  const showNoticeDialog = Boolean(isManaged && currentState === 'notice_required' && notice && deferredNoticeKey !== noticeKey);

  const preKey = preNotice
    ? buildPreNoticeDismissKey(status?.deployment_id, status?.prelogin_notice_version)
    : '';
  const preAlreadyDismissed = Boolean(preKey && (dismissedPreKey === preKey || readDismissedFlag(preKey)));
  const showPreNoticeDialog = Boolean(
    isManaged && currentState === 'unauthenticated' && preNotice && !preAlreadyDismissed,
  );
  const managedNotice = status?.managed_notice;
  const showInfoDialog = Boolean(isManaged && infoModalOpen && managedNotice && !showNoticeDialog && !showPreNoticeDialog);

  // Move keyboard focus into the active modal dialog and allow Escape to back out / defer.
  useEffect(() => {
    if (!showNoticeDialog && !showPreNoticeDialog && !showInfoDialog) return;
    dialogRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (showInfoDialog) {
          setInfoModalOpen(false);
        } else if (showPreNoticeDialog && preKey) {
          setDismissedPreKey(preKey);
        } else if (showNoticeDialog && noticeKey && !acking) {
          setDeferredNoticeKey(noticeKey);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [acking, noticeKey, preKey, showInfoDialog, showNoticeDialog, showPreNoticeDialog]);

  if (!isManaged) return null;

  const renderInPortal = (node: ReactElement) => {
    if (typeof document === 'undefined') return node;
    return createPortal(node, document.body);
  };

  if (showNoticeDialog && notice) {
    return renderInPortal(
      <div
        className="gov-gate-backdrop"
        role="dialog"
        aria-modal="true"
        aria-labelledby="gov-notice-title"
      >
        <div className="gov-gate-card" ref={dialogRef} tabIndex={-1}>
          <h2 id="gov-notice-title" className="gov-gate-title">
            {notice.title || t('genesisGovernance.noticeTitle')}
          </h2>
          <dl className="gov-gate-list">
            {notice.purpose && (<><dt>{t('genesisGovernance.purpose')}</dt><dd>{notice.purpose}</dd></>)}
            {notice.collected_scope && (<><dt>{t('genesisGovernance.scope')}</dt><dd>{notice.collected_scope}</dd></>)}
            {notice.recipients && (<><dt>{t('genesisGovernance.recipients')}</dt><dd>{notice.recipients}</dd></>)}
            {notice.retention_summary && (<><dt>{t('genesisGovernance.retention')}</dt><dd>{notice.retention_summary}</dd></>)}
            {notice.controller && (<><dt>{t('genesisGovernance.controller')}</dt><dd>{notice.controller}</dd></>)}
            {notice.contact && (<><dt>{t('genesisGovernance.contact')}</dt><dd>{notice.contact}</dd></>)}
            {notice.rights_channel && (<><dt>{t('genesisGovernance.rights')}</dt><dd>{notice.rights_channel}</dd></>)}
          </dl>
          {ackFailed && (
            <div className="gov-gate-error" role="alert">
              {t('genesisGovernance.ackFailed')}
            </div>
          )}
          <div className="gov-gate-actions">
            <button
              type="button"
              className="gov-gate-secondary"
              disabled={acking}
              onClick={() => {
                setDeferredNoticeKey(noticeKey);
                void useGenesisAuthStore.getState().logout(false);
              }}
            >
              {t('genesisGovernance.declineAndSignOut')}
            </button>
            <button
              type="button"
              className="gov-gate-primary"
              disabled={acking}
              onClick={() => void acknowledge()}
            >
              {acking ? t('genesisGovernance.acking') : t('genesisGovernance.ack')}
            </button>
          </div>
        </div>
      </div>,
    );
  }

  if (showPreNoticeDialog && preNotice) {
    return renderInPortal(
      <div
        className="gov-gate-backdrop"
        role="dialog"
        aria-modal="true"
        aria-labelledby="gov-prenotice-title"
      >
        <div className="gov-gate-card" ref={dialogRef} tabIndex={-1}>
          <h2 id="gov-prenotice-title" className="gov-gate-title">
            {preNotice.title || t('genesisGovernance.preNoticeTitle')}
          </h2>
          <dl className="gov-gate-list">
            {preNotice.purpose && (<><dt>{t('genesisGovernance.purpose')}</dt><dd>{preNotice.purpose}</dd></>)}
            {preNotice.collected_scope && (<><dt>{t('genesisGovernance.scope')}</dt><dd>{preNotice.collected_scope}</dd></>)}
            {preNotice.recipients && (<><dt>{t('genesisGovernance.recipients')}</dt><dd>{preNotice.recipients}</dd></>)}
            {preNotice.retention_summary && (<><dt>{t('genesisGovernance.retention')}</dt><dd>{preNotice.retention_summary}</dd></>)}
            {preNotice.rights_channel && (<><dt>{t('genesisGovernance.rights')}</dt><dd>{preNotice.rights_channel}</dd></>)}
          </dl>
          <div className="gov-gate-actions">
            <button
              type="button"
              className="gov-gate-secondary"
              onClick={() => setDismissedPreKey(preKey)}
            >
              {t('genesisGovernance.backOut')}
            </button>
            <button
              type="button"
              className="gov-gate-primary"
              onClick={() => {
                writeDismissedFlag(preKey);
                setDismissedPreKey(preKey);
              }}
            >
              {t('genesisGovernance.preNoticeDismiss')}
            </button>
          </div>
        </div>
      </div>,
    );
  }

  if (showInfoDialog && managedNotice) {
    return renderInPortal(
      <div
        className="gov-gate-backdrop"
        role="dialog"
        aria-modal="true"
        aria-labelledby="gov-info-title"
        onClick={(event) => {
          if (event.target === event.currentTarget) {
            setInfoModalOpen(false);
          }
        }}
      >
        <div className="gov-gate-card" ref={dialogRef} tabIndex={-1}>
          <h2 id="gov-info-title" className="gov-gate-title">
            {managedNotice.title || t('genesisGovernance.noticeTitle')}
          </h2>
          <dl className="gov-gate-list">
            {managedNotice.purpose && (<><dt>{t('genesisGovernance.purpose')}</dt><dd>{managedNotice.purpose}</dd></>)}
            {managedNotice.collected_scope && (<><dt>{t('genesisGovernance.scope')}</dt><dd>{managedNotice.collected_scope}</dd></>)}
            {managedNotice.recipients && (<><dt>{t('genesisGovernance.recipients')}</dt><dd>{managedNotice.recipients}</dd></>)}
            {managedNotice.retention_summary && (<><dt>{t('genesisGovernance.retention')}</dt><dd>{managedNotice.retention_summary}</dd></>)}
            {managedNotice.controller && (<><dt>{t('genesisGovernance.controller')}</dt><dd>{managedNotice.controller}</dd></>)}
            {managedNotice.contact && (<><dt>{t('genesisGovernance.contact')}</dt><dd>{managedNotice.contact}</dd></>)}
            {managedNotice.rights_channel && (<><dt>{t('genesisGovernance.rights')}</dt><dd>{managedNotice.rights_channel}</dd></>)}
          </dl>
          <div className="gov-gate-actions">
            <button
              type="button"
              className="gov-gate-primary"
              onClick={() => setInfoModalOpen(false)}
            >
              {t('genesisGovernance.closeInfo')}
            </button>
          </div>
        </div>
      </div>,
    );
  }

  // Transient/internal governance states stay silent; ordinary users never see technical banners (§9.1).
  return null;
}
