import { useEffect, useMemo } from 'react';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import { resolveEffectiveIcon, useWorkbenchStore } from './useWorkbenchStore';

interface WorkbenchRailDockProps {
  activeNav: string;
}

/**
 * Compact left-rail quick-launch dock (max 5 pinned apps).
 * Renders nothing when no apps are docked so pure-AI users see zero visual noise.
 */
export function WorkbenchRailDock({ activeNav }: WorkbenchRailDockProps) {
  const initialized = useWorkbenchStore((s) => s.initialized);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const loadCatalog = useWorkbenchStore((s) => s.loadCatalog);
  const openApp = useWorkbenchStore((s) => s.openApp);

  useEffect(() => {
    if (!initialized) {
      void loadCatalog(true);
    }
  }, [initialized, loadCatalog]);

  const dockedApps = useMemo(() => {
    const allAppsMap = new Map([...orgApps, ...personalApps].map((app) => [app.app_id, app]));
    return preferences.dock_ids
      .map((id) => allAppsMap.get(id))
      .filter((app): app is NonNullable<typeof app> => Boolean(app));
  }, [orgApps, personalApps, preferences.dock_ids]);

  if (dockedApps.length === 0) {
    return null;
  }

  return (
    <div className="gwb-rail-dock" data-testid="workbench-rail-dock">
      <div className="gwb-rail-dock__divider" aria-hidden="true" />
      <span className="gwb-rail-dock__caption">常用</span>
      <div className="gwb-rail-dock__list">
        {dockedApps.map((app) => {
          const isOpen = openTabs.some((t) => t.appId === app.app_id);
          const isCurrent = activeNav === 'appMarket' && openTabs.some((tab) => tab.tabId === activeTabId && tab.appId === app.app_id);
          const icon = resolveEffectiveIcon(app, preferences);
          return (
            <button
              key={app.app_id}
              type="button"
              className={`gwb-rail-dock__item${isCurrent ? ' gwb-rail-dock__item--active' : ''}`}
              title={`${app.name}${isOpen ? '（运行保活中）' : ''}`}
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
