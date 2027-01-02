import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  ArrowLeft,
  ArrowRight,
  BookmarkPlus,
  Download,
  ExternalLink,
  FolderPlus,
  Globe,
  LayoutGrid,
  Lock,
  Loader2,
  PanelRightOpen,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  X,
} from 'lucide-react';
import type { WorkbenchApp, WorkbenchOpenTab } from './types';
import { resolveTabSessionBadge } from './ssoBadge';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import { WorkbenchAiDrawer } from './WorkbenchAiDrawer';
import { shouldShowEmbeddedLiveBar } from './workbenchUxHelpers';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import { WorkbenchAppModal } from './WorkbenchAppModal';
import {
  isElectronWorkbenchAvailable,
  resolveEffectiveIcon,
  useWorkbenchStore,
} from './useWorkbenchStore';

interface WorkbenchEmbeddedViewProps {
  isPageActive: boolean;
  allAppsById: Map<string, WorkbenchApp>;
}

function WorkbenchAddressField({ tab }: { tab: WorkbenchOpenTab }) {
  const { t } = useTranslation();
  const navigateTab = useWorkbenchStore((state) => state.navigateTab);
  const [address, setAddress] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  return (
    <form
      className="gwb-address-form"
      onSubmit={async (event) => {
        event.preventDefault();
        if (submitting || !(address ?? tab.url).trim()) return;
        setSubmitting(true);
        try {
          if (await navigateTab(tab.tabId, address ?? tab.url)) setAddress(null);
        } finally {
          setSubmitting(false);
        }
      }}
    >
      <input
        data-testid="workbench-address-input"
        type="text"
        inputMode="url"
        autoComplete="off"
        spellCheck={false}
        autoFocus={!tab.url}
        aria-label={t('workbenchTabs.address')}
        placeholder={t('workbenchTabs.address')}
        value={address ?? tab.url}
        disabled={submitting}
        onFocus={(event) => event.currentTarget.select()}
        onChange={(event) => setAddress(event.currentTarget.value)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.stopPropagation();
            setAddress(null);
            event.currentTarget.blur();
          }
        }}
      />
    </form>
  );
}

/**
 * Multi-tab embedded WebContentsView host.
 * Synchronizes native Electron viewport bounds via ResizeObserver and swaps to a captured
 * static frame whenever a React overlay/modal opens to eliminate OS-level z-index occlusion.
 */
export function WorkbenchEmbeddedView({ isPageActive, allAppsById }: WorkbenchEmbeddedViewProps) {
  const { t } = useTranslation();
  const [pageToSave, setPageToSave] = useState<{ name: string; url: string }>();
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const overlayCount = useWorkbenchStore((s) => s.overlayCount);
  const loginDialogOpen = useGenesisAuthStore((s) => s.loginDialogOpen);
  const overlaySuspended = overlayCount > 0 || loginDialogOpen;
  const thumbnailByTabId = useWorkbenchStore((s) => s.thumbnailByTabId);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const authenticated = useWorkbenchStore((s) => s.authenticated);
  const aiDrawerOpen = useWorkbenchStore((s) => s.aiDrawerOpen);
  const aiDrawerWide = useWorkbenchStore((s) => s.aiDrawerWide);
  const aiDrawerLayoutMode = useWorkbenchStore((s) => s.aiDrawerLayoutMode);
  const aiDrawerSpaceMode = useWorkbenchStore((s) => s.aiDrawerSpaceMode);
  const aiDrawerWidth = useWorkbenchStore((s) => s.aiDrawerWidth);
  const aiDrawerSplitPct = useWorkbenchStore((s) => s.aiDrawerSplitPct);
  const aiDrawerPeek = useWorkbenchStore((s) => s.aiDrawerPeek);
  const aiDrawerAutoYieldOnRun = useWorkbenchStore((s) => s.aiDrawerAutoYieldOnRun);
  const aiDrawerYieldedForRun = useWorkbenchStore((s) => s.aiDrawerYieldedForRun);
  const aiEdgeHandleTopPct = useWorkbenchStore((s) => s.aiEdgeHandleTopPct);
  const toggleAiDrawer = useWorkbenchStore((s) => s.toggleAiDrawer);
  const setAiDrawerOpen = useWorkbenchStore((s) => s.setAiDrawerOpen);
  const exitFocusModeIfActive = useWorkbenchStore((s) => s.exitFocusModeIfActive);
  const setAiDrawerPeek = useWorkbenchStore((s) => s.setAiDrawerPeek);
  const setAiDrawerYieldedForRun = useWorkbenchStore((s) => s.setAiDrawerYieldedForRun);
  const setAiEdgeHandleTopPct = useWorkbenchStore((s) => s.setAiEdgeHandleTopPct);
  const recentDownload = useWorkbenchStore((s) => s.recentDownload);
  const archivingDownload = useWorkbenchStore((s) => s.archivingDownload);
  const dismissRecentDownload = useWorkbenchStore((s) => s.dismissRecentDownload);
  const archiveRecentDownloadToLibrary = useWorkbenchStore((s) => s.archiveRecentDownloadToLibrary);
  const attachRecentDownloadToAi = useWorkbenchStore((s) => s.attachRecentDownloadToAi);
  const automationRunByTab = useWorkbenchStore((s) => s.automationRunByTab);
  const skillRunBannerByTab = useWorkbenchStore((s) => s.skillRunBannerByTab);
  const crossTabFillBannerByTab = useWorkbenchStore((s) => s.crossTabFillBannerByTab);
  const dismissCrossTabFillBanner = useWorkbenchStore((s) => s.dismissCrossTabFillBanner);
  const undoTabLastFill = useWorkbenchStore((s) => s.undoTabLastFill);
  const recordingByTab = useWorkbenchStore((s) => s.recordingByTab);
  const abortTabAutomation = useWorkbenchStore((s) => s.abortTabAutomation);
  const abortTabSkillRun = useWorkbenchStore((s) => s.abortTabSkillRun);

  const setActiveTabId = useWorkbenchStore((s) => s.setActiveTabId);
  const closeTab = useWorkbenchStore((s) => s.closeTab);
  const dockTab = useWorkbenchStore((s) => s.dockTab);
  const reloadTab = useWorkbenchStore((s) => s.reloadTab);
  const goBackTab = useWorkbenchStore((s) => s.goBackTab);
  const goForwardTab = useWorkbenchStore((s) => s.goForwardTab);
  const openApp = useWorkbenchStore((s) => s.openApp);
  const openBlankTab = useWorkbenchStore((s) => s.openBlankTab);

  const stageRef = useRef<HTMLDivElement | null>(null);
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const prevRunStatusRef = useRef<string | null>(null);
  const lastViewportKeyRef = useRef<string | null>(null);
  const activeTab = openTabs.find((tab) => tab.tabId === activeTabId) ?? null;
  const activeTabKeyId = activeTab?.tabId ?? null;
  const activeTabUrl = activeTab?.url ?? '';
  const activeTabEmbedded = Boolean(activeTab?.embedded);
  const activeTabLoading = Boolean(activeTab?.loading);
  const activeTabHibernated = Boolean(activeTab?.hibernated);
  const activeApp = activeTab?.appId ? allAppsById.get(activeTab.appId) ?? null : null;
  const activeRunEntry = useMemo(() => {
    if (!activeTab) return null;
    const waiting = Object.entries(automationRunByTab).find(([, run]) => run.pendingApproval?.handoff);
    if (waiting) return { ownerTabId: waiting[0], run: waiting[1] };
    for (const [ownerTabId, run] of Object.entries(automationRunByTab)) {
      if (
        ownerTabId === activeTab.tabId
        || run.activeTargetTabId === activeTab.tabId
        || (Boolean(activeTab.ownerDrawerTabId) && ownerTabId === activeTab.ownerDrawerTabId)
      ) {
        return { ownerTabId, run };
      }
    }
    return null;
  }, [activeTab, automationRunByTab]);
  // Keep the AI drawer anchored to the originating conversation tab when viewing an AI-opened
  // temporary sandbox tab or while a cross-tab automation run is actively operating on this tab.
  const linkedDrawerOwnerId =
    (activeTab?.ownerDrawerTabId && openTabs.some((t) => t.tabId === activeTab.ownerDrawerTabId)
      ? activeTab.ownerDrawerTabId
      : null)
    ?? (activeRunEntry && activeRunEntry.ownerTabId !== activeTab?.tabId ? activeRunEntry.ownerTabId : null);
  const drawerTab = linkedDrawerOwnerId
    ? (openTabs.find((t) => t.tabId === linkedDrawerOwnerId) ?? activeTab)
    : activeTab;
  const drawerApp = drawerTab?.appId ? allAppsById.get(drawerTab.appId) ?? null : null;
  const activeSkillBanner = activeTab ? skillRunBannerByTab[activeTab.tabId] ?? null : null;
  const activeCrossTabFillBanner = activeTab ? crossTabFillBannerByTab[activeTab.tabId] ?? null : null;
  const recording = activeTab ? recordingByTab[activeTab.tabId]?.live : undefined;
  const activeIsRecording = Boolean(recording);
  const drawerVisible = aiDrawerOpen && !aiDrawerPeek && !aiDrawerYieldedForRun;
  const isFocusMode = drawerVisible && aiDrawerSpaceMode === 'focus';
  const isOverlayMode = aiDrawerLayoutMode === 'overlay' && !isFocusMode;
  const showEmbeddedLiveBar = shouldShowEmbeddedLiveBar(activeRunEntry?.run, {
    drawerVisible,
    drawerYielded: aiDrawerYieldedForRun,
  });
  const [liveBarElapsedSec, setLiveBarElapsedSec] = useState(0);

  useEffect(() => {
    if (!showEmbeddedLiveBar || !activeRunEntry?.run.startedAt) {
      setLiveBarElapsedSec(0);
      return;
    }
    const startedAt = activeRunEntry.run.startedAt;
    const tick = () => setLiveBarElapsedSec(Math.max(0, (Date.now() - startedAt) / 1000));
    tick();
    if (activeRunEntry.run.status !== 'running') return;
    const timer = window.setInterval(tick, 500);
    return () => window.clearInterval(timer);
  }, [showEmbeddedLiveBar, activeRunEntry?.run.startedAt, activeRunEntry?.run.status]);

  const liveBarStepCount = useMemo(() => {
    if (!activeRunEntry?.run) return 0;
    const timelineTools = (activeRunEntry.run.timeline || []).filter((s) => s.kind === 'tool').length;
    return Math.max(timelineTools, activeRunEntry.run.trace.length);
  }, [activeRunEntry?.run]);

  // Auto-yield overlay drawer only during real page automation so plain chat turns keep the drawer open.
  useEffect(() => {
    const isPageAutomationActive =
      activeRunEntry?.run.status === 'running' && activeRunEntry.run.hasPageActivity === true;
    const nextStatus = isPageAutomationActive ? 'running' : activeRunEntry?.run.status ?? null;
    const prevStatus = prevRunStatusRef.current;
    prevRunStatusRef.current = nextStatus;

    if (isPageAutomationActive && prevStatus !== 'running') {
      if (aiDrawerOpen && aiDrawerSpaceMode === 'focus') {
        exitFocusModeIfActive();
        return;
      }
      if (aiDrawerOpen && isOverlayMode && aiDrawerAutoYieldOnRun) {
        setAiDrawerYieldedForRun(true);
      }
      return;
    }
    if (prevStatus === 'running' && !isPageAutomationActive && aiDrawerYieldedForRun) {
      setAiDrawerYieldedForRun(false);
    }
  }, [
    activeRunEntry?.run.status,
    activeRunEntry?.run.hasPageActivity,
    aiDrawerOpen,
    aiDrawerSpaceMode,
    isOverlayMode,
    aiDrawerAutoYieldOnRun,
    aiDrawerYieldedForRun,
    exitFocusModeIfActive,
    setAiDrawerYieldedForRun,
  ]);

  const syncBounds = useCallback((force = false) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!wb) return;
    const { claimLiveViewport, releaseLiveViewport } = useWorkbenchStore.getState();
    if (!isPageActive || !activeTabKeyId || !activeTabUrl || !activeTabEmbedded || overlaySuspended || isFocusMode) {
      lastViewportKeyRef.current = null;
      void releaseLiveViewport('workbench');
      return;
    }
    const el = viewportRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) {
      lastViewportKeyRef.current = null;
      void releaseLiveViewport('workbench');
      return;
    }
    claimLiveViewport('workbench');
    const stageRect = stageRef.current?.getBoundingClientRect();
    const shouldLockFullLayout =
      drawerVisible &&
      isOverlayMode &&
      stageRect &&
      stageRect.width > rect.width;
    const x = Math.round(rect.left);
    const y = Math.round(rect.top);
    const width = Math.round(rect.width);
    const height = Math.round(rect.height);
    const layoutWidth = shouldLockFullLayout ? Math.round(stageRect.width) : width;
    const layoutHeight = shouldLockFullLayout ? Math.round(stageRect.height) : height;
    const viewportKey = `${activeTabKeyId}:${x},${y},${width},${height}:${layoutWidth},${layoutHeight}`;
    if (!force && lastViewportKeyRef.current === viewportKey) {
      return;
    }
    lastViewportKeyRef.current = viewportKey;
    void wb
      .setViewport(
        activeTabKeyId,
        { x, y, width, height },
        false,
        shouldLockFullLayout
          ? {
              layoutBounds: {
                width: layoutWidth,
                height: layoutHeight,
              },
            }
          : undefined,
      )
      .then((applied) => {
        if (!applied) {
          if (lastViewportKeyRef.current === viewportKey) {
            lastViewportKeyRef.current = null;
          }
          // An optimistic tab has no native view yet; hide the previous tab's view
          // so its stale page cannot cover the loading placeholder.
          if (activeTabLoading) {
            return useWorkbenchStore.getState().releaseLiveViewport('workbench');
          }
        }
      })
      .catch(() => {
        if (lastViewportKeyRef.current === viewportKey) {
          lastViewportKeyRef.current = null;
        }
      });
  }, [
    isPageActive,
    activeTabKeyId,
    activeTabUrl,
    activeTabEmbedded,
    activeTabLoading,
    activeTabHibernated,
    overlaySuspended,
    drawerVisible,
    isOverlayMode,
    isFocusMode,
  ]);

  useLayoutEffect(() => {
    syncBounds();
  }, [
    syncBounds,
    aiDrawerOpen,
    aiDrawerWide,
    aiDrawerLayoutMode,
    aiDrawerSpaceMode,
    aiDrawerWidth,
    aiDrawerSplitPct,
    aiDrawerPeek,
    aiDrawerYieldedForRun,
    recentDownload,
    showEmbeddedLiveBar,
    activeRunEntry?.run.status,
    activeSkillBanner?.status,
    activeIsRecording,
  ]);

  // Global Alt+K toggle and solo-Alt hold Ghost Peek (180ms guard prevents Alt+Tab / Alt+K flicker).
  useEffect(() => {
    if (!isPageActive || !activeTabKeyId) return;
    let altHoldTimer: number | null = null;
    let altPeeking = false;

    const clearAltPeek = () => {
      if (altHoldTimer !== null) {
        window.clearTimeout(altHoldTimer);
        altHoldTimer = null;
      }
      if (altPeeking) {
        altPeeking = false;
        setAiDrawerPeek(false);
      }
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        clearAltPeek();
        toggleAiDrawer();
        return;
      }
      if (event.key === 'Alt' && !event.repeat) {
        const state = useWorkbenchStore.getState();
        if (
          state.aiDrawerOpen &&
          state.aiDrawerLayoutMode === 'overlay' &&
          !state.aiDrawerPeek &&
          !state.aiDrawerYieldedForRun
        ) {
          altHoldTimer = window.setTimeout(() => {
            altHoldTimer = null;
            altPeeking = true;
            setAiDrawerPeek(true);
          }, 180);
        }
        return;
      }
      // Any other key pressed while Alt is held cancels pending Ghost Peek (e.g. Alt+Tab, Alt+Space).
      if (altHoldTimer !== null) {
        window.clearTimeout(altHoldTimer);
        altHoldTimer = null;
      }
    };

    const onKeyUp = (event: KeyboardEvent) => {
      if (event.key === 'Alt') {
        clearAltPeek();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', clearAltPeek);
    return () => {
      clearAltPeek();
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', clearAltPeek);
    };
  }, [isPageActive, activeTabKeyId, toggleAiDrawer, setAiDrawerPeek]);

  const handleEdgePillMouseDown = useCallback(
    (event: React.MouseEvent<HTMLButtonElement>) => {
      if (event.button !== 0) return;
      event.preventDefault();
      const stageEl = stageRef.current;
      if (!stageEl) {
        setAiDrawerOpen(true);
        return;
      }
      const stageRect = stageEl.getBoundingClientRect();
      const startY = event.clientY;
      let moved = false;

      const onMouseMove = (moveEvent: MouseEvent) => {
        if (Math.abs(moveEvent.clientY - startY) > 4) {
          moved = true;
        }
        if (!moved || stageRect.height <= 0) return;
        const nextPct = ((moveEvent.clientY - stageRect.top) / stageRect.height) * 100;
        setAiEdgeHandleTopPct(nextPct);
      };

      const onMouseUp = () => {
        window.removeEventListener('mousemove', onMouseMove);
        window.removeEventListener('mouseup', onMouseUp);
        if (!moved) {
          setAiDrawerOpen(true);
        }
      };

      window.addEventListener('mousemove', onMouseMove);
      window.addEventListener('mouseup', onMouseUp);
    },
    [setAiDrawerOpen, setAiEdgeHandleTopPct],
  );

  useEffect(() => {
    const canStopAutomation = Boolean(activeRunEntry && activeRunEntry.run.status !== 'stopping');
    const canStopSkill = Boolean(activeTab && activeSkillBanner && activeSkillBanner.status === 'running');
    if (!canStopAutomation && !canStopSkill) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (canStopSkill && activeTab) {
          abortTabSkillRun(activeTab.tabId);
        } else if (canStopAutomation && activeRunEntry) {
          abortTabAutomation(activeRunEntry.ownerTabId);
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [activeRunEntry, activeSkillBanner, activeTab, abortTabAutomation, abortTabSkillRun]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const onResize = () => syncBounds(false);
    const onInvalidated = () => syncBounds(true);
    const observer = new ResizeObserver(onResize);
    observer.observe(el);
    if (stageRef.current) {
      observer.observe(stageRef.current);
    }
    window.addEventListener('resize', onResize);
    const offLayout = window.jiuwenDesktop?.onLayoutInvalidated?.(onInvalidated);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', onResize);
      offLayout?.();
    };
  }, [syncBounds]);

  useEffect(() => {
    if (!isPageActive) {
      lastViewportKeyRef.current = null;
      void useWorkbenchStore.getState().releaseLiveViewport('workbench');
    }
  }, [isPageActive]);

  useEffect(() => {
    return () => {
      lastViewportKeyRef.current = null;
      void useWorkbenchStore.getState().releaseLiveViewport('workbench');
    };
  }, []);

  if (openTabs.length === 0 && !isElectronWorkbenchAvailable()) {
    return null;
  }

  const sessionBadge = resolveTabSessionBadge({
    tab: activeTab,
    app: activeApp,
    authenticated,
  });

  const frozenThumb = activeTab ? thumbnailByTabId[activeTab.tabId] : null;

  return (
    <>
      {/* Multi-tab bar */}
      <div className="gwb-tabs-bar" role="tablist" aria-label="已打开的应用中心应用">
        <button
          type="button"
          role="tab"
          aria-selected={activeTabId === null}
          className={`gwb-open-tab${activeTabId === null ? ' gwb-open-tab--active' : ''}`}
          onClick={() => setActiveTabId(null)}
        >
          <LayoutGrid size={14} />
          <span className="gwb-open-tab__title">应用中心总览</span>
        </button>

        {openTabs.map((tab) => {
          const app = tab.appId ? allAppsById.get(tab.appId) : undefined;
          const isCurrent = activeTabId === tab.tabId;
          return (
            <div
              key={tab.tabId}
              role="tab"
              aria-selected={isCurrent}
              aria-busy={tab.loading}
              className={`gwb-open-tab${isCurrent ? ' gwb-open-tab--active' : ''}`}
              onClick={() => {
                if (!tab.embedded) {
                  void dockTab(tab.tabId);
                } else {
                  setActiveTabId(tab.tabId);
                }
              }}
            >
              {app ? (
                <WorkbenchAppIcon
                  icon={resolveEffectiveIcon(app, preferences)}
                  fallbackText={app.short_name || app.name}
                  size="xs"
                />
              ) : null}
              {tab.loading ? (
                <Loader2 size={12} className="gwb-open-tab__spinner gwb-spin" aria-hidden="true" />
              ) : null}
              <span className="gwb-open-tab__title">
                {tab.title}
                {!tab.embedded ? '（独立窗）' : ''}
              </span>
              <button
                type="button"
                className="gwb-open-tab__close"
                aria-label={`关闭 ${tab.title}`}
                onClick={(e) => {
                  e.stopPropagation();
                  void closeTab(tab.tabId);
                }}
              >
                <X size={12} />
              </button>
            </div>
          );
        })}
        {isElectronWorkbenchAvailable() ? (
          <button
            type="button"
            className="gwb-icon-btn"
            data-testid="workbench-new-tab"
            aria-label={t('workbenchTabs.newTab')}
            title={t('workbenchTabs.newTab')}
            onClick={() => openBlankTab()}
          >
            <Plus size={16} />
          </button>
        ) : null}
      </div>

      {/* Active embedded toolbar + WebContentsView placeholder */}
      {activeTab ? (
        <div className="gwb-embedded-shell">
          <div className="gwb-embedded-toolbar">
            <div className="gwb-embedded-nav">
              <button
                type="button"
                className="gwb-icon-btn"
                title="返回应用中心总览"
                onClick={() => setActiveTabId(null)}
              >
                <LayoutGrid size={15} />
              </button>
              <button
                type="button"
                className="gwb-icon-btn"
                title="后退"
                disabled={!activeTab.canGoBack}
                onClick={() => void goBackTab(activeTab.tabId)}
              >
                <ArrowLeft size={15} />
              </button>
              <button
                type="button"
                className="gwb-icon-btn"
                title="前进"
                disabled={!activeTab.canGoForward}
                onClick={() => void goForwardTab(activeTab.tabId)}
              >
                <ArrowRight size={15} />
              </button>
              <button
                type="button"
                className="gwb-icon-btn"
                title="刷新页面"
                disabled={!activeTab.url}
                onClick={() => void reloadTab(activeTab.tabId)}
              >
                <RefreshCw size={14} className={activeTab.loading ? 'gwb-spin' : ''} />
              </button>
            </div>

            <div className="gwb-address-bar" title={activeTab.url}>
              <Lock size={12} className="gwb-address-bar__lock" />
              <WorkbenchAddressField key={activeTab.tabId} tab={activeTab} />
              <span
                className={`gwb-sso-pill${sessionBadge.isSsoActive ? '' : ' gwb-sso-pill--muted'}`}
                title={sessionBadge.title}
              >
                {sessionBadge.isSsoActive ? <ShieldCheck size={12} /> : <Globe size={12} />}
                {sessionBadge.label}
              </span>
            </div>

            <div className="gwb-embedded-actions">
              {!activeApp && activeTab.url ? (
                <button
                  type="button"
                  className="gwb-icon-btn"
                  data-testid="workbench-save-tab-as-app"
                  aria-label={t('workbenchTabs.saveAsApp')}
                  title={t('workbenchTabs.saveAsApp')}
                  onClick={() => setPageToSave({ name: activeTab.title, url: activeTab.url })}
                >
                  <BookmarkPlus size={16} />
                </button>
              ) : null}
              {activeApp ? (
                <button
                  type="button"
                  className="gwb-icon-btn"
                  data-testid="workbench-duplicate-app-tab"
                  aria-label={t('workbenchTabs.newAppTab')}
                  title={t('workbenchTabs.newAppTab')}
                  onClick={() => void openApp(activeApp, { forceMode: 'embedded', newTab: true })}
                >
                  <Plus size={16} />
                </button>
              ) : null}
              <button
                type="button"
                className={`gwb-ai-trigger-btn${drawerVisible ? ' gwb-ai-trigger-btn--active' : ''}`}
                title="展开或收起应用助理（快捷键 Alt+K）"
                onClick={toggleAiDrawer}
              >
                <Sparkles size={13} />
                应用助理
              </button>
              <button
                type="button"
                className="gwb-btn-secondary gwb-btn-sm"
                title="用系统默认浏览器打开"
                disabled={!activeTab.url}
                onClick={() => {
                  if (activeApp) {
                    void openApp(activeApp, { forceMode: 'external' });
                  } else {
                    void window.jiuwenDesktop?.workbench?.openExternal(activeTab.url);
                  }
                }}
              >
                <ExternalLink size={13} />
                浏览器
              </button>
            </div>
          </div>

          {recentDownload ? (
            <div className="gwb-download-bar" role="status">
              <div className="gwb-download-bar__info">
                <Download size={14} className="gwb-download-bar__icon" />
                <span className="gwb-download-bar__text">
                  已下载 <strong>{recentDownload.filename}</strong>
                  {recentDownload.archivedLibraryPath
                    ? `（已入资料库：${recentDownload.archivedLibraryPath}）`
                    : ''}
                </span>
              </div>
              <div className="gwb-download-bar__actions">
                {!recentDownload.archivedLibraryPath ? (
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    disabled={archivingDownload}
                    onClick={() => void archiveRecentDownloadToLibrary(activeApp?.name || activeTab.title)}
                  >
                    <FolderPlus size={13} />
                    {archivingDownload ? '归档中…' : '存入资料库'}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="gwb-btn-primary gwb-btn-sm"
                  onClick={() => void attachRecentDownloadToAi()}
                >
                  <Sparkles size={13} />
                  让 AI 分析 / 填表
                </button>
                <button
                  type="button"
                  className="gwb-icon-btn"
                  aria-label="关闭下载提示"
                  onClick={dismissRecentDownload}
                >
                  <X size={13} />
                </button>
              </div>
            </div>
          ) : null}

          {activeCrossTabFillBanner ? (
            <div
              className="gwb-crosstab-fill-bar"
              role="status"
              data-testid="workbench-crosstab-fill-banner"
            >
              <div className="gwb-crosstab-fill-bar__info">
                <ShieldCheck size={14} className="gwb-crosstab-fill-bar__icon" />
                <span className="gwb-crosstab-fill-bar__text">
                  {t('workbenchPlan.crossTabFillBanner', {
                    source: activeCrossTabFillBanner.sourceAppName,
                    count: activeCrossTabFillBanner.appliedCount,
                  })}
                </span>
              </div>
              <div className="gwb-crosstab-fill-bar__actions">
                <button
                  type="button"
                  className="gwb-btn-secondary gwb-btn-sm"
                  data-testid="workbench-crosstab-fill-undo"
                  onClick={() => void undoTabLastFill(activeTab.tabId, activeApp)}
                >
                  <RotateCcw size={12} />
                  {t('workbenchPlan.crossTabFillUndo')}
                </button>
                {openTabs.some((item) => item.tabId === activeCrossTabFillBanner.sourceTabId) ? (
                  <button
                    type="button"
                    className="gwb-btn-primary gwb-btn-sm"
                    data-testid="workbench-crosstab-fill-return"
                    onClick={() => setActiveTabId(activeCrossTabFillBanner.sourceTabId)}
                  >
                    <ArrowLeft size={12} />
                    {t('workbenchPlan.crossTabFillReturn', {
                      source: activeCrossTabFillBanner.sourceAppName,
                    })}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="gwb-icon-btn"
                  aria-label="Close"
                  onClick={() => dismissCrossTabFillBanner(activeTab.tabId)}
                >
                  <X size={13} />
                </button>
              </div>
            </div>
          ) : null}

          {showEmbeddedLiveBar && activeRunEntry ? (
            <div
              className={`gwb-ai-live-bar gwb-ai-live-bar--${activeRunEntry.run.status}`}
              role="status"
            >
              <div className="gwb-ai-live-bar__info">
                <span className="gwb-ai-live-bar__pill">
                  {activeRunEntry.run.status === 'waiting_approval' ? (
                    <ShieldAlert size={13} className="gwb-ai-live-bar__icon" />
                  ) : activeRunEntry.run.status === 'stopping' ? (
                    <Loader2 size={12} className="gwb-ai-live-bar__icon gwb-spin" />
                  ) : (
                    <span className="gwb-ai-live-bar__dot" aria-hidden="true" />
                  )}
                  <span className="gwb-ai-live-bar__tag">
                    {activeRunEntry.run.status === 'waiting_approval'
                      ? '等待人工确认'
                      : activeRunEntry.run.status === 'stopping'
                        ? '正在中止'
                        : activeRunEntry.run.hasPageActivity
                          ? 'AI 协同执行中'
                          : '应用助理处理中'}
                  </span>
                </span>
                <span className="gwb-ai-live-bar__text">
                  {activeRunEntry.run.currentLabel}
                </span>
                {liveBarStepCount > 0 ? (
                  <span className="gwb-ai-live-bar__metric">第 {liveBarStepCount} 步</span>
                ) : null}
                {liveBarElapsedSec >= 0.5 ? (
                  <span className="gwb-ai-live-bar__metric">{liveBarElapsedSec.toFixed(0)}s</span>
                ) : null}
              </div>
              <div className="gwb-ai-live-bar__actions">
                {aiDrawerYieldedForRun || (!drawerVisible && activeRunEntry.run.pendingApproval?.handoff) ? (
                  <button
                    type="button"
                    className="gwb-live-bar-btn gwb-live-bar-btn--ghost-light"
                    onClick={() => setAiDrawerOpen(true)}
                    data-testid="workbench-reopen-drawer"
                  >
                    <PanelRightOpen size={12} />
                    {t('workbenchHandoff.reopen')}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="gwb-live-bar-btn gwb-live-bar-btn--stop"
                  onClick={() => abortTabAutomation(activeRunEntry.ownerTabId)}
                  disabled={activeRunEntry.run.status === 'stopping'}
                >
                  <Square size={10} />
                  中止
                </button>
              </div>
            </div>
          ) : null}

          {!showEmbeddedLiveBar && activeSkillBanner ? (
            <div
              className={`gwb-ai-live-bar gwb-ai-live-bar--${activeSkillBanner.status === 'waiting_human' ? 'waiting_approval' : activeSkillBanner.status === 'error' ? 'paused' : 'running'}`}
              role="status"
            >
              <div className="gwb-ai-live-bar__info">
                {activeSkillBanner.status === 'waiting_human' ? (
                  <ShieldAlert size={14} className="gwb-ai-live-bar__icon" />
                ) : (
                  <Sparkles size={14} className="gwb-ai-live-bar__icon" />
                )}
                <span className="gwb-ai-live-bar__text">
                  {activeSkillBanner.status === 'teaching' || activeSkillBanner.status === 'takeover'
                    ? activeSkillBanner.label
                    : `技能「${activeSkillBanner.skillName}」· ${activeSkillBanner.currentStep}/${activeSkillBanner.totalSteps} 步：${activeSkillBanner.label}`}
                </span>
              </div>
              <div className="gwb-ai-live-bar__actions">
                {activeSkillBanner.status === 'running' ? (
                  <button
                    type="button"
                    className="gwb-btn-secondary gwb-btn-sm"
                    onClick={() => abortTabSkillRun(activeTab.tabId)}
                  >
                    <Square size={11} />
                    停止 (Esc)
                  </button>
                ) : null}
              </div>
            </div>
          ) : null}

          {activeIsRecording ? (
            <div className="gwb-record-live-bar" role="status">
              <span className="gwb-record-live-bar__dot" />
              <span className="gwb-record-live-bar__text">
                {t(recording?.paused ? 'workbenchTeaching.paused' : 'workbenchTeaching.live')}
              </span>
            </div>
          ) : null}

          <div
            ref={stageRef}
            className={`gwb-embedded-body${drawerVisible && isOverlayMode ? ' gwb-embedded-body--overlay' : ''}${isFocusMode ? ' gwb-embedded-body--focus' : ''}`}
          >
            <div ref={viewportRef} className="gwb-embedded-viewport">
              {overlaySuspended && frozenThumb ? (
                <img src={frozenThumb} alt="" className="gwb-frozen-frame" />
              ) : !activeTab.embedded ? (
                <div className="gwb-embedded-placeholder">
                  <p>「{activeTab.title}」正在独立桌面窗口中运行</p>
                  <button
                    type="button"
                    className="gwb-btn-primary"
                    onClick={() => void dockTab(activeTab.tabId)}
                  >
                    收回至应用中心标签
                  </button>
                </div>
              ) : !activeTab.url ? (
                <div className="gwb-embedded-placeholder">{t('workbenchTabs.blankHint')}</div>
              ) : activeTab.loading ? (
                <div
                  className="gwb-embedded-placeholder"
                  role="status"
                  aria-live="polite"
                  data-testid="workbench-tab-loading"
                >
                  <Loader2 size={20} className="gwb-spin" aria-hidden="true" />
                  <span>{t('workbenchTabs.loadingApp', { name: activeTab.title })}</span>
                </div>
              ) : null}
            </div>

            {!drawerVisible ? (
              <div className="gwb-edge-rail" aria-label="应用助理右缘快捷停靠栏">
                <button
                  type="button"
                  className="gwb-edge-pill"
                  style={{ top: `${aiEdgeHandleTopPct}%` }}
                  title="点击展开应用助理（按住上下拖动可调整停靠高度 · 快捷键 Alt+K）"
                  onMouseDown={handleEdgePillMouseDown}
                >
                  <Sparkles size={11} className="gwb-edge-pill__icon" />
                  <span className="gwb-edge-pill__label">应用助理</span>
                </button>
              </div>
            ) : null}

            {aiDrawerOpen && drawerTab ? (
              <WorkbenchAiDrawer apps={allAppsById} key={drawerTab.tabId} tab={drawerTab} app={drawerApp} hidden={!drawerVisible} />
            ) : null}
          </div>
        </div>
      ) : null}
      {pageToSave ? (
        <WorkbenchAppModal open editingApp={null} initialPage={pageToSave} onClose={() => setPageToSave(undefined)} />
      ) : null}
    </>
  );
}
