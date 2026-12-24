import { ArrowDownCircle, Box, FolderKanban, LayoutGrid, MessageCircle, Puzzle, Settings, UsersRound, Zap } from 'lucide-react';
import { useEffect, useMemo, useState, type ComponentType, type SVGProps } from 'react';
import { useTranslation } from 'react-i18next';
import MemoryIcon from '../../../assets/memory.svg?react';
import { GENESIS_APP_TITLE, GENESIS_LOGO_URL } from '../../../genesis/brandConfig';
import { GenesisAccountDock } from '../../../genesis/auth/GenesisAccountDock';
import { GenesisModeSwitcher } from '../../../genesis/GenesisModeSwitcher';
import { isTeamCapabilityNavKey, type TeamCapabilityNavKey } from '../../../genesis/CapabilityHubBar';
import { tLib } from '../../../genesis/library/i18n';
import { visibleJiuwenMatePublicPages } from '../publicNav';
import type { JiuwenMateExistingPage } from '../types';

export type JiuwenMateRailView = 'messages' | 'office';

interface JiuwenMateRailProps {
  activeView: JiuwenMateRailView;
  activePublicLabel: string | null;
  hiddenPages?: readonly JiuwenMateExistingPage[];
  onViewChange: (view: JiuwenMateRailView) => void;
  onOpenExistingPage: (nav: JiuwenMateExistingPage, labelKey: string) => void;
  onExit: () => void;
}

/* High-frequency workflow first: Chat -> Employee Center -> Capability Center */
const localItems = [
  { value: 'messages' as const, labelKey: 'jiuwenmate.nav.messages', icon: MessageCircle },
  { value: 'office' as const, labelKey: 'jiuwenmate.nav.office', icon: UsersRound },
];

const existingIcons: Record<string, ComponentType<SVGProps<SVGSVGElement>>> = {
  'jiuwenmate.nav.plaza': LayoutGrid,
  'jiuwenmate.nav.assets': Box,
  'nav.memory': MemoryIcon,
  'jiuwenmate.nav.skills': Zap,
  'jiuwenmate.nav.extensions': Puzzle,
  'jiuwenmate.nav.settings': Settings,
};

const TEAM_CAPABILITY_LABELS: Record<TeamCapabilityNavKey, string> = {
  agents: 'jiuwenmate.nav.plaza',
  skills: 'jiuwenmate.nav.skills',
  connectorMarket: 'jiuwenmate.nav.extensions',
};

export function JiuwenMateRail({
  activeView,
  activePublicLabel,
  hiddenPages = [],
  onViewChange,
  onOpenExistingPage,
  onExit,
}: JiuwenMateRailProps) {
  const { t, i18n } = useTranslation();
  const publicPages = useMemo(() => visibleJiuwenMatePublicPages(hiddenPages), [hiddenPages]);
  const capabilityPages = useMemo(
    () => publicPages.filter((item) => isTeamCapabilityNavKey(item.nav)),
    [publicPages],
  );
  const nonCapabilityPages = useMemo(
    () => publicPages.filter((item) => !isTeamCapabilityNavKey(item.nav) && item.nav !== 'settings'),
    [publicPages],
  );
  const settingsPage = useMemo(
    () => publicPages.find((item) => item.nav === 'settings') ?? null,
    [publicPages],
  );
  const showUpdatePage = !hiddenPages.includes('updatepanel');

  const [lastCapabilityNav, setLastCapabilityNav] = useState<TeamCapabilityNavKey>('agents');

  useEffect(() => {
    if (activePublicLabel === 'jiuwenmate.nav.plaza') setLastCapabilityNav('agents');
    else if (activePublicLabel === 'jiuwenmate.nav.skills') setLastCapabilityNav('skills');
    else if (activePublicLabel === 'jiuwenmate.nav.extensions') setLastCapabilityNav('connectorMarket');
  }, [activePublicLabel]);

  const isCapabilityActive =
    activePublicLabel === 'jiuwenmate.nav.plaza' ||
    activePublicLabel === 'jiuwenmate.nav.skills' ||
    activePublicLabel === 'jiuwenmate.nav.extensions';

  const handleOpenCapabilityHub = () => {
    const targetItem =
      capabilityPages.find((item) => item.nav === lastCapabilityNav) ?? capabilityPages[0];
    if (!targetItem) return;
    const labelKey = isTeamCapabilityNavKey(targetItem.nav)
      ? TEAM_CAPABILITY_LABELS[targetItem.nav]
      : targetItem.labelKey;
    onOpenExistingPage(targetItem.nav, labelKey);
  };

  return (
    <aside className="jiuwenmate-rail" data-testid="jiuwenmate-rail">
      <div className="jiuwenmate-rail__logo" aria-label={GENESIS_APP_TITLE}>
        <img src={GENESIS_LOGO_URL} alt="" width={28} height={28} />
      </div>
      <nav aria-label={GENESIS_APP_TITLE} data-testid="jiuwenmate-rail-nav">
        {localItems.slice(0, 1).map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.value}
              type="button"
              aria-pressed={activePublicLabel == null && activeView === item.value}
              onClick={() => onViewChange(item.value)}
              data-testid="jiuwenmate-rail-local-item"
              data-variant={item.value}
            >
              <Icon size={17} strokeWidth={1.75} aria-hidden />
              <span>{t(item.labelKey)}</span>
            </button>
          );
        })}
        <button
          type="button"
          aria-pressed={activePublicLabel === 'genesis.nav.library'}
          onClick={() => onOpenExistingPage('library', 'genesis.nav.library')}
          data-testid="jiuwenmate-rail-existing-item"
          data-variant="library"
        >
          <FolderKanban size={17} strokeWidth={1.75} aria-hidden />
          <span>{tLib('navTitle', i18n.language)}</span>
        </button>
        {localItems.slice(1).map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.value}
              type="button"
              aria-pressed={activePublicLabel == null && activeView === item.value}
              onClick={() => onViewChange(item.value)}
              data-testid="jiuwenmate-rail-local-item"
              data-variant={item.value}
            >
              <Icon size={17} strokeWidth={1.75} aria-hidden />
              <span>{t(item.labelKey)}</span>
            </button>
          );
        })}
        {capabilityPages.length > 0 && (
          <button
            type="button"
            aria-pressed={isCapabilityActive}
            onClick={handleOpenCapabilityHub}
            data-testid="jiuwenmate-rail-existing-item"
            data-variant="capabilityHub"
          >
            <LayoutGrid size={17} strokeWidth={1.75} aria-hidden />
            <span>{t('genesis.nav.capabilityHub')}</span>
          </button>
        )}
        {nonCapabilityPages.map((item) => {
          const Icon = existingIcons[item.labelKey];
          return (
            <button
              key={item.labelKey}
              type="button"
              aria-pressed={activePublicLabel === item.labelKey}
              onClick={() => onOpenExistingPage(item.nav, item.labelKey)}
              data-testid="jiuwenmate-rail-existing-item"
              data-variant={item.labelKey}
            >
              <Icon aria-hidden />
              <span>{t(item.labelKey)}</span>
            </button>
          );
        })}
      </nav>
      <div className="jiuwenmate-rail__spacer" />
      <div className="jiuwenmate-rail__footer" data-testid="jiuwenmate-rail-footer">
        {showUpdatePage && (
          <button
            type="button"
            className="jiuwenmate-rail__footer-item"
            aria-pressed={activePublicLabel === 'nav.update'}
            onClick={() => onOpenExistingPage('updatepanel', 'nav.update')}
            data-testid="jiuwenmate-rail-existing-item"
            data-variant="nav.update"
          >
            <ArrowDownCircle size={17} strokeWidth={1.75} aria-hidden />
            <span>{t('nav.update')}</span>
          </button>
        )}
        {settingsPage && (
          <button
            type="button"
            className="jiuwenmate-rail__footer-item"
            aria-pressed={activePublicLabel === settingsPage.labelKey}
            onClick={() => onOpenExistingPage(settingsPage.nav, settingsPage.labelKey)}
            data-testid="jiuwenmate-rail-existing-item"
            data-variant={settingsPage.labelKey}
          >
            <Settings size={17} strokeWidth={1.75} aria-hidden />
            <span>{t(settingsPage.labelKey)}</span>
          </button>
        )}
        <GenesisAccountDock />
        <GenesisModeSwitcher mode="team" onToggle={onExit} />
      </div>
    </aside>
  );
}
