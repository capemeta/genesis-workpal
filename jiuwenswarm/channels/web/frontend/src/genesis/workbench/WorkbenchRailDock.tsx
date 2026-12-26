import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../components/ui/Toast/toastStore';
import { detectLocalWps, openLocalWps } from './localApps';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import { resolveEffectiveIcon, useWorkbenchStore } from './useWorkbenchStore';
import wpsIconUrl from './wps-icon.svg';

interface WorkbenchRailDockProps {
  activeNav: string;
}

/**
 * Compact left-rail quick-launch dock (max 5 pinned apps + optional local WPS).
 * Renders nothing when no apps are docked and WPS is not installed.
 */
export function WorkbenchRailDock({ activeNav }: WorkbenchRailDockProps) {
  const { t } = useTranslation();
  const initialized = useWorkbenchStore((s) => s.initialized);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const loadCatalog = useWorkbenchStore((s) => s.loadCatalog);
  const openApp = useWorkbenchStore((s) => s.openApp);

  const [wpsInstalled, setWpsInstalled] = useState(false);
  const openingWpsRef = useRef(false);

  useEffect(() => {
    if (!initialized) {
      void loadCatalog(true);
    }
  }, [initialized, loadCatalog]);

  useEffect(() => {
    let cancelled = false;
    void detectLocalWps().then((status) => {
      if (!cancelled) {
        setWpsInstalled(status.installed);
      }
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const dockedApps = useMemo(() => {
    const allAppsMap = new Map([...orgApps, ...personalApps].map((app) => [app.app_id, app]));
    return preferences.dock_ids
      .map((id) => allAppsMap.get(id))
      .filter((app): app is NonNullable<typeof app> => Boolean(app));
  }, [orgApps, personalApps, preferences.dock_ids]);

  const handleOpenWps = async () => {
    if (openingWpsRef.current) return;
    openingWpsRef.current = true;
    try {
      const result = await openLocalWps();
      if (!result.ok) {
        if (result.error === 'not_installed') {
          setWpsInstalled(false);
          toast.open({ content: t('workbenchDock.wpsNotInstalled'), variant: 'warning' });
        } else {
          toast.open({ content: t('workbenchDock.wpsOpenFailed'), variant: 'error' });
        }
      }
    } finally {
      openingWpsRef.current = false;
    }
  };

  if (dockedApps.length === 0 && !wpsInstalled) {
    return null;
  }

  return (
    <div className="gwb-rail-dock" data-testid="workbench-rail-dock">
      <div className="gwb-rail-dock__divider" aria-hidden="true" />
      <span className="gwb-rail-dock__caption">{t('workbenchDock.caption')}</span>
      <div className="gwb-rail-dock__list">
        {wpsInstalled ? (
          <button
            type="button"
            className="gwb-rail-dock__item"
            data-testid="workbench-rail-dock-wps"
            title={t('workbenchDock.wpsTooltip')}
            aria-label={t('workbenchDock.wpsLabel')}
            onClick={() => {
              void handleOpenWps();
            }}
          >
            <span className="gwb-app-icon gwb-app-icon--sm gwb-app-icon--image" aria-hidden="true">
              <img src={wpsIconUrl} alt="" className="gwb-app-icon__img" draggable={false} />
            </span>
          </button>
        ) : null}
        {dockedApps.map((app) => {
          const isOpen = openTabs.some((tItem) => tItem.appId === app.app_id);
          const isCurrent = activeNav === 'appMarket' && openTabs.some((tab) => tab.tabId === activeTabId && tab.appId === app.app_id);
          const icon = resolveEffectiveIcon(app, preferences);
          return (
            <button
              key={app.app_id}
              type="button"
              className={`gwb-rail-dock__item${isCurrent ? ' gwb-rail-dock__item--active' : ''}`}
              title={`${app.name}${isOpen ? t('workbenchDock.keepAliveSuffix') : ''}`}
              aria-label={app.name}
              onClick={() => {
                void openApp(app, { navigateToPage: true });
              }}
            >
              <WorkbenchAppIcon icon={icon} fallbackText={app.short_name || app.name} size="sm" />
              {typeof app.badge_count === 'number' && app.badge_count > 0 ? (
                <span className="gwb-rail-dock__badge">{app.badge_count > 99 ? '99+' : app.badge_count}</span>
              ) : null}
              {isOpen ? <span className="gwb-rail-dock__live-dot" aria-hidden="true" /> : null}
            </button>
          );
        })}
      </div>
    </div>
  );
}
