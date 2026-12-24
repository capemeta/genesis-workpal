/**
 * Zero-reload live Electron WebContentsView host embedded directly inside Automation Flow Studio.
 *
 * Reuses the exact same in-memory WebContentsView (`setViewport` / `captureThumbnail` / `popout` / `dock`)
 * so users NEVER lose login state, cookies, SPA route, or open business modals while editing & verifying flows.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  ExternalLink,
  Globe,
  Minimize2,
  RefreshCw,
  Store,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import type { WorkbenchApp, WorkbenchOpenTab } from './types';
import { useWorkbenchStore } from './useWorkbenchStore';

export interface LiveSplitViewportProps {
  tab?: WorkbenchOpenTab;
  app?: WorkbenchApp;
  suspended: boolean;
  highlightBadge?: { tone: 'safe' | 'warn' | 'danger' | 'neutral'; text: string; tooltip?: string } | null;
  onPopout: () => Promise<void>;
  onDock: () => Promise<void>;
  onOpenApp?: () => void;
}

export function LiveSplitViewport({
  tab,
  app,
  suspended,
  highlightBadge,
  onPopout,
  onDock,
  onOpenApp,
}: LiveSplitViewportProps) {
  const { t } = useTranslation();
  const overlayCount = useWorkbenchStore((s) => s.overlayCount);
  const loginDialogOpen = useGenesisAuthStore((s) => s.loginDialogOpen);
  const goBackTab = useWorkbenchStore((s) => s.goBackTab);
  const goForwardTab = useWorkbenchStore((s) => s.goForwardTab);
  const reloadTab = useWorkbenchStore((s) => s.reloadTab);
  const storeThumb = useWorkbenchStore((s) => (tab?.tabId ? s.thumbnailByTabId[tab.tabId] : undefined));

  const effectiveSuspended = suspended || overlayCount > 0 || loginDialogOpen;
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const lastKeyRef = useRef<string | null>(null);
  const [frozenThumb, setFrozenThumb] = useState<string | null>(null);
  const prevSuspendedRef = useRef(false);

  const tabId = tab?.tabId;
  const tabUrl = tab?.url ?? '';
  const tabEmbedded = Boolean(tab?.embedded);

  const syncBounds = useCallback(
    (force = false) => {
      const wb = window.jiuwenDesktop?.workbench;
      if (!wb) return;
      const { claimLiveViewport, releaseLiveViewport } = useWorkbenchStore.getState();
      if (effectiveSuspended) {
        // Suspension transition is handled by capture-then-hide effect so thumbnail is captured while visible.
        lastKeyRef.current = null;
        return;
      }
      if (!tabId || !tabUrl || !tabEmbedded) {
        lastKeyRef.current = null;
        void releaseLiveViewport('studio');
        return;
      }
      const el = viewportRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      if (rect.width < 40 || rect.height < 40) {
        lastKeyRef.current = null;
        void releaseLiveViewport('studio');
        return;
      }
      claimLiveViewport('studio');
      const x = Math.round(rect.left);
      const y = Math.round(rect.top);
      const width = Math.round(rect.width);
      const height = Math.round(rect.height);
      const key = `${tabId}:${x},${y},${width},${height}`;
      if (!force && lastKeyRef.current === key) return;
      lastKeyRef.current = key;
      void wb
        .setViewport(tabId, { x, y, width, height }, false)
        .then((applied) => {
          if (!applied && lastKeyRef.current === key) {
            lastKeyRef.current = null;
          }
        })
        .catch(() => {
          if (lastKeyRef.current === key) lastKeyRef.current = null;
        });
    },
    [tabId, tabUrl, tabEmbedded, effectiveSuspended],
  );

  // Capture a static frame BEFORE hiding the native view when modals/overlays open
  useEffect(() => {
    const wb = window.jiuwenDesktop?.workbench;
    const wasSuspended = prevSuspendedRef.current;
    prevSuspendedRef.current = effectiveSuspended;

    if (effectiveSuspended && wb) {
      if (!wasSuspended && tabId && tabEmbedded) {
        let active = true;
        void wb
          .captureThumbnail(tabId)
          .then((dataUrl) => {
            if (active && dataUrl) setFrozenThumb(dataUrl);
          })
          .catch(() => {})
          .finally(() => {
            if (active) {
              lastKeyRef.current = null;
              void useWorkbenchStore.getState().releaseLiveViewport('studio');
            }
          });
        return () => {
          active = false;
        };
      }
      lastKeyRef.current = null;
      void useWorkbenchStore.getState().releaseLiveViewport('studio');
      return;
    }

    if (wasSuspended && !effectiveSuspended) {
      setFrozenThumb(null);
      syncBounds(true);
    }
  }, [effectiveSuspended, tabId, tabEmbedded, syncBounds]);

  useLayoutEffect(() => {
    syncBounds(true);
  }, [syncBounds]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    let rafId = window.requestAnimationFrame(() => {
      syncBounds(true);
    });
    const ro = new ResizeObserver(() => {
      syncBounds();
    });
    ro.observe(el);
    const onWinResize = () => syncBounds(true);
    window.addEventListener('resize', onWinResize);
    return () => {
      window.cancelAnimationFrame(rafId);
      ro.disconnect();
      window.removeEventListener('resize', onWinResize);
    };
  }, [syncBounds]);

  // Always release the native WebContentsView when leaving Live Split mode or unmounting
  useEffect(() => {
    return () => {
      lastKeyRef.current = null;
      void useWorkbenchStore.getState().releaseLiveViewport('studio');
    };
  }, []);

  const displayThumb = frozenThumb || storeThumb || null;

  return (
    <section
      className="wfs-live-pane"
      data-testid="workbench-live-split-pane"
      aria-label={t('workbenchFlow.studio.livePaneAria')}
    >
      <header className="wfs-live-pane__bar">
        <div className="wfs-live-pane__nav">
          <button
            type="button"
            className="aw-icon-btn"
            disabled={!tabId || !tab?.canGoBack}
            title={t('workbenchTabs.back')}
            aria-label={t('workbenchTabs.back')}
            onClick={() => tabId && void goBackTab(tabId)}
          >
            <ArrowLeft size={13} aria-hidden />
          </button>
          <button
            type="button"
            className="aw-icon-btn"
            disabled={!tabId || !tab?.canGoForward}
            title={t('workbenchTabs.forward')}
            aria-label={t('workbenchTabs.forward')}
            onClick={() => tabId && void goForwardTab(tabId)}
          >
            <ArrowRight size={13} aria-hidden />
          </button>
          <button
            type="button"
            className="aw-icon-btn"
            disabled={!tabId}
            title={t('workbenchTabs.reload')}
            aria-label={t('workbenchTabs.reload')}
            onClick={() => tabId && void reloadTab(tabId)}
          >
            <RefreshCw size={13} aria-hidden />
          </button>
        </div>

        <div className="wfs-live-pane__url" title={tabUrl || app?.url || ''}>
          <Globe size={12} aria-hidden />
          <span>{tabUrl || app?.name || t('workbenchFlow.selectApp')}</span>
        </div>

        {highlightBadge && (
          <span
            className={`aw-pill aw-pill--${
              highlightBadge.tone === 'safe'
                ? 'safe'
                : highlightBadge.tone === 'warn'
                  ? 'warn'
                  : highlightBadge.tone === 'danger'
                    ? 'danger'
                    : 'neutral'
            }`}
            title={highlightBadge.tooltip || highlightBadge.text}
            data-testid="workbench-live-highlight-badge"
          >
            {highlightBadge.text}
          </span>
        )}

        {tabId && (
          <button
            type="button"
            className="aw-btn aw-btn--secondary aw-btn--sm"
            data-testid="workbench-live-popout-toggle"
            title={tabEmbedded ? t('workbenchFlow.studio.popoutDualScreenBtn') : t('workbenchFlow.studio.dockBackSplitBtn')}
            onClick={() => void (tabEmbedded ? onPopout() : onDock())}
          >
            {tabEmbedded ? <ExternalLink size={12} aria-hidden /> : <Minimize2 size={12} aria-hidden />}
            <span>
              {tabEmbedded ? t('workbenchFlow.studio.popoutDualScreenBtn') : t('workbenchFlow.studio.dockBackSplitBtn')}
            </span>
          </button>
        )}
      </header>

      <div className="wfs-live-pane__stage" ref={viewportRef}>
        {!tabId ? (
          <div className="wfs-live-pane__placeholder">
            <Store size={24} aria-hidden />
            <strong>{t('workbenchFlow.studio.liveNoTabTitle')}</strong>
            <p>{t('workbenchFlow.studio.liveNoTabDesc')}</p>
            {onOpenApp && (
              <button type="button" className="aw-btn aw-btn--primary aw-btn--sm" onClick={onOpenApp}>
                <Store size={13} aria-hidden />
                {t('workbenchFlow.studio.openEmbeddedTabBtn')}
              </button>
            )}
          </div>
        ) : !tabEmbedded ? (
          <div className="wfs-live-pane__placeholder">
            <ExternalLink size={24} aria-hidden />
            <strong>{t('workbenchFlow.studio.livePoppedOutTitle')}</strong>
            <p>{t('workbenchFlow.studio.livePoppedOutDesc')}</p>
            <button type="button" className="aw-btn aw-btn--primary aw-btn--sm" onClick={() => void onDock()}>
              <Minimize2 size={13} aria-hidden />
              {t('workbenchFlow.studio.dockBackSplitBtn')}
            </button>
          </div>
        ) : effectiveSuspended ? (
          displayThumb ? (
            <img
              src={displayThumb}
              alt={tab?.title || ''}
              className="wfs-live-pane__frozen"
            />
          ) : (
            <div className="wfs-live-pane__placeholder">
              <span>{t('workbenchFlow.studio.livePausedForModal')}</span>
            </div>
          )
        ) : null}
      </div>
    </section>
  );
}
