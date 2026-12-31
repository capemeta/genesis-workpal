import { ArrowUpRight, Store } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FEATURE_APP_ASSISTANTS_UI } from '../featureFlags';
import { dispatchOpenWorkbenchApp } from './workbench/workbenchBridgeEvents';
import { useWorkbenchStore } from './workbench/useWorkbenchStore';
import './CapabilityHubBar.css';

export type TeamCapabilityNavKey = 'agents' | 'skills' | 'connectorMarket';
export type CapabilityNavKey = TeamCapabilityNavKey | 'assistants' | 'workflows';

const PERSONAL_CAPABILITY_TABS: readonly { key: CapabilityNavKey; labelKey: string }[] = [
  { key: 'agents', labelKey: 'nav.agent' },
  { key: 'skills', labelKey: 'nav.skills' },
  { key: 'connectorMarket', labelKey: 'nav.connectorMarket' },
  { key: 'workflows', labelKey: 'workbenchFlow.title' },
  { key: 'assistants', labelKey: 'nav.assistants' },
];

const TEAM_CAPABILITY_TABS: readonly { key: TeamCapabilityNavKey; labelKey: string }[] = [
  { key: 'agents', labelKey: 'jiuwenmate.nav.plaza' },
  { key: 'skills', labelKey: 'jiuwenmate.nav.skills' },
  { key: 'connectorMarket', labelKey: 'jiuwenmate.nav.extensions' },
];

export function isCapabilityNavKey(nav: string): nav is CapabilityNavKey {
  return (
    nav === 'agents'
    || nav === 'skills'
    || nav === 'connectorMarket'
    || nav === 'assistants'
    || nav === 'workflows'
  );
}

export function isTeamCapabilityNavKey(nav: string): nav is TeamCapabilityNavKey {
  return nav === 'agents' || nav === 'skills' || nav === 'connectorMarket';
}

export interface CapabilityHubBarProps {
  activeNav: CapabilityNavKey;
  variant?: 'personal' | 'team';
  hiddenNavItems?: readonly string[];
  onNavigate: (nav: CapabilityNavKey) => void;
}

export function CapabilityHubBar({
  activeNav,
  variant = 'personal',
  hiddenNavItems = [],
  onNavigate,
}: CapabilityHubBarProps) {
  const { t } = useTranslation();
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const activeWorkbenchTab = openTabs.find((tab) => tab.tabId === activeTabId) ?? openTabs[0] ?? null;

  const sourceTabs = variant === 'team' ? TEAM_CAPABILITY_TABS : PERSONAL_CAPABILITY_TABS;
  const tabs = sourceTabs.filter(
    (item) => (FEATURE_APP_ASSISTANTS_UI || item.key !== 'assistants') && !hiddenNavItems.includes(item.key),
  );

  if (tabs.length <= 1) return null;

  const hubTitle = t('genesis.capabilityHub.title');
  const showReturnToWorkbench = variant === 'personal' && !hiddenNavItems.includes('appMarket');

  return (
    <div className="genesis-capability-bar" data-testid="genesis-capability-bar" data-variant={variant}>
      <div className="genesis-capability-bar__inner" role="tablist" aria-label={hubTitle}>
        <span className="genesis-capability-bar__eyebrow">{hubTitle}</span>
        <span className="genesis-capability-bar__divider" aria-hidden />
        <div className="genesis-capability-bar__tabs">
          {tabs.map((tab) => {
            const active = tab.key === activeNav;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                className={`genesis-capability-bar__tab${active ? ' is-active' : ''}`}
                onClick={() => onNavigate(tab.key)}
                data-testid={`genesis-capability-tab-${tab.key}`}
              >
                {t(tab.labelKey)}
              </button>
            );
          })}
        </div>
        {showReturnToWorkbench && (
          <div className="genesis-capability-bar__actions">
            <button
              type="button"
              className="genesis-capability-bar__return-btn"
              data-testid="genesis-capability-return-workbench"
              onClick={() => dispatchOpenWorkbenchApp({ appId: activeWorkbenchTab?.appId ?? undefined })}
            >
              <Store size={14} className="genesis-capability-bar__return-icon" aria-hidden />
              <span className="genesis-capability-bar__return-label">
                {activeWorkbenchTab?.title
                  ? t('workbenchFlow.studio.returnToApp', { app: activeWorkbenchTab.title })
                  : t('workbenchFlow.studio.returnToWorkbench')}
              </span>
              <ArrowUpRight size={13.5} strokeWidth={2.2} className="genesis-capability-bar__return-arrow" aria-hidden />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
