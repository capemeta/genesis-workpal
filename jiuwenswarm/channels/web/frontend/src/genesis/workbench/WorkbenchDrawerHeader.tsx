import { useTranslation } from 'react-i18next';
import {
  Bot,
  Check,
  ChevronDown,
  Copy,
  Eye,
  Lock,
  Maximize2,
  Minimize2,
  MoreHorizontal,
  PanelLeft,
  Pencil,
  Pin,
  Plus,
  Puzzle,
  ShieldAlert,
  ShieldCheck,
  Square,
  Trash2,
  X,
} from 'lucide-react';
import type {
  AiDrawerSpaceMode,
  WorkbenchAgentOption,
  WorkbenchApp,
  WorkbenchBindingSource,
  WorkbenchExecMode,
} from './types';
import { resolveBindingSourceLabelKey } from './assistants/assistantUxHelpers';

export type DrawerTabMode = 'chat' | 'skills' | 'history';
export type DrawerPopoverKind = 'none' | 'agent' | 'space' | 'more' | 'guardrail' | 'guardrail-composer';

interface AgentGroup {
  label: string;
  items: WorkbenchAgentOption[];
}

interface WorkbenchDrawerHeaderProps {
  app: WorkbenchApp | null;
  currentAppName: string;
  activeAgentId: string;
  activeAgentName: string;
  defaultAgentId: string;
  boundDefaultAgentId: string | null;
  isBoundDefault: boolean;
  bindingSource: WorkbenchBindingSource;
  agentGroups: AgentGroup[];
  cdpConnected: boolean;
  cdpTooltip: string;
  execMode: WorkbenchExecMode;
  popoverAgentSkills: string[];
  resolveSkillDisplayName: (skill: string) => string;
  spaceMode: AiDrawerSpaceMode;
  lastNonFocusMode: 'sidecar' | 'split';
  focusRailCollapsed: boolean;
  aiDrawerAutoHide: boolean;
  aiDrawerAutoYieldOnRun: boolean;
  showWidthBadge: boolean;
  widthBadgeText: string;
  drawerTabMode: DrawerTabMode;
  historyTotal: number;
  analyzing: boolean;
  hasMessages: boolean;
  openPopover: DrawerPopoverKind;
  onSetOpenPopover: (next: DrawerPopoverKind | ((prev: DrawerPopoverKind) => DrawerPopoverKind)) => void;
  onSetDrawerTabMode: (mode: DrawerTabMode) => void;
  onSelectAgent: (agentId: string) => void;
  onBindDefaultAgent: () => void;
  onOpenExpertCreator: () => void;
  onOpenExpertEditor: (agentId: string) => void;
  onStartNewSession: () => void;
  onSetSpaceMode: (mode: AiDrawerSpaceMode) => void;
  onToggleFocusRail: () => void;
  onToggleAutoHide: () => void;
  onToggleAutoYield: () => void;
  onTogglePeek: () => void;
  onClearMessages: () => void;
  onCloseDrawer: () => void;
  onOpenHistoryTab: () => void;
  developerModeEnabled?: boolean;
  activeSessionId?: string | null;
  onCopySessionId?: () => void;
}

export function WorkbenchDrawerHeader({
  app,
  currentAppName,
  activeAgentId,
  activeAgentName,
  defaultAgentId,
  boundDefaultAgentId,
  isBoundDefault,
  bindingSource,
  agentGroups,
  cdpConnected,
  cdpTooltip,
  execMode,
  popoverAgentSkills,
  resolveSkillDisplayName,
  spaceMode,
  lastNonFocusMode,
  focusRailCollapsed,
  aiDrawerAutoHide,
  aiDrawerAutoYieldOnRun,
  showWidthBadge,
  widthBadgeText,
  drawerTabMode,
  historyTotal,
  analyzing,
  hasMessages,
  openPopover,
  onSetOpenPopover,
  onSetDrawerTabMode,
  onSelectAgent,
  onBindDefaultAgent,
  onOpenExpertCreator,
  onOpenExpertEditor,
  onStartNewSession,
  onSetSpaceMode,
  onToggleFocusRail,
  onToggleAutoHide,
  onToggleAutoYield,
  onTogglePeek,
  onClearMessages,
  onCloseDrawer,
  onOpenHistoryTab,
  developerModeEnabled = false,
  activeSessionId = null,
  onCopySessionId,
}: WorkbenchDrawerHeaderProps) {
  const { t } = useTranslation();
  const isFocus = spaceMode === 'focus';
  const isSidecar = spaceMode === 'sidecar';

  return (
    <>
      {/* Layer 1: Unified Identity + Strictly 4 Clean Controls */}
      <div className="gwb-ai-drawer__head gwb-ai-drawer__head--unified">
        <div className="gwb-ai-drawer__identity-wrap" data-gwb-popover="true">
          {isFocus ? (
            <button
              type="button"
              className={`gwb-icon-btn${!focusRailCollapsed ? ' gwb-icon-btn--active' : ''}`}
              data-testid="workbench-focus-rail-toggle"
              title={t(focusRailCollapsed ? 'workbenchSpace.showHistoryRail' : 'workbenchSpace.hideHistoryRail')}
              aria-label={t(focusRailCollapsed ? 'workbenchSpace.showHistoryRail' : 'workbenchSpace.hideHistoryRail')}
              onClick={onToggleFocusRail}
            >
              <PanelLeft size={14} />
            </button>
          ) : null}

          <div className="gwb-popover-anchor gwb-ai-identity-anchor">
            <button
              type="button"
              className={`gwb-ai-identity-trigger${openPopover === 'agent' ? ' is-open' : ''}`}
              aria-label={t('workbenchSpace.switchAssistant')}
              aria-expanded={openPopover === 'agent'}
              data-testid="workbench-agent-switcher"
              onClick={() => onSetOpenPopover((p) => (p === 'agent' ? 'none' : 'agent'))}
            >
              <span className={`gwb-ai-identity-avatar gwb-ai-identity-avatar--${bindingSource}`}>
                <Bot size={13} />
              </span>
              <span className="gwb-ai-identity-trigger__name" title={activeAgentName}>
                {activeAgentName}
              </span>
              <span className={`gwb-role-badge gwb-role-badge--${bindingSource}`}>
                {t(resolveBindingSourceLabelKey(bindingSource))}
              </span>
              <ChevronDown size={12} className="gwb-ai-identity-trigger__caret" />
            </button>

            {openPopover === 'agent' ? (
              <div className="gwb-ai-popover gwb-ai-popover--agent">
                <div className="gwb-ai-agent-menu-scroll">
                  <div className="gwb-ai-agent-menu-group">
                    <button
                      type="button"
                      className={`gwb-ai-agent-option${activeAgentId === defaultAgentId ? ' gwb-ai-agent-option--active' : ''}`}
                      disabled={analyzing}
                      onClick={() => {
                        onSelectAgent(defaultAgentId);
                        onSetOpenPopover('none');
                      }}
                    >
                      <span className="gwb-ai-agent-option__name">{t('workbenchSpace.defaultGeneralAgent')}</span>
                      <span className="gwb-ai-agent-option__right">
                        {(boundDefaultAgentId || defaultAgentId) === defaultAgentId && app ? (
                          <span className="gwb-ai-default-tag">{t('workbenchSpace.defaultTag')}</span>
                        ) : null}
                        {activeAgentId === defaultAgentId ? <Check size={13} /> : null}
                      </span>
                    </button>
                  </div>

                  {agentGroups.map((group) => (
                    <div key={group.label} className="gwb-ai-agent-menu-group">
                      <div className="gwb-ai-agent-menu-label">{group.label}</div>
                      {group.items.map((agentItem) => {
                        const selected = activeAgentId === agentItem.agent_id;
                        const isDefault = Boolean(app && boundDefaultAgentId === agentItem.agent_id);
                        return (
                          <div
                            key={agentItem.agent_id}
                            className={`gwb-ai-agent-option-row${selected ? ' gwb-ai-agent-option-row--active' : ''}`}
                          >
                            <button
                              type="button"
                              className={`gwb-ai-agent-option${selected ? ' gwb-ai-agent-option--active' : ''}`}
                              disabled={analyzing}
                              onClick={() => {
                                onSelectAgent(agentItem.agent_id);
                                onSetOpenPopover('none');
                              }}
                            >
                              <span className="gwb-ai-agent-option__name">{agentItem.name}</span>
                              <span className="gwb-ai-agent-option__right">
                                {isDefault ? (
                                  <span className="gwb-ai-default-tag">{t('workbenchSpace.defaultTag')}</span>
                                ) : null}
                                {selected ? <Check size={13} /> : null}
                              </span>
                            </button>
                            {agentItem.editable ? (
                              <button
                                type="button"
                                className="gwb-ai-agent-edit-btn"
                                title={t('workbenchSpace.editAgentTitle', { name: agentItem.name })}
                                aria-label={t('workbenchSpace.editAgentTitle', { name: agentItem.name })}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onSetOpenPopover('none');
                                  onOpenExpertEditor(agentItem.agent_id);
                                }}
                              >
                                <Pencil size={11} />
                              </button>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  ))}
                </div>

                <div className="gwb-ai-agent-menu-foot">
                  {app && !isBoundDefault ? (
                    <button
                      type="button"
                      className="gwb-ai-menu-item"
                      onClick={() => {
                        onBindDefaultAgent();
                        onSetOpenPopover('none');
                      }}
                    >
                      <Pin size={13} />
                      <span>{t('workbenchSpace.setAppDefault', { app: app.name })}</span>
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="gwb-ai-menu-item gwb-ai-menu-item--accent"
                    onClick={() => {
                      onSetOpenPopover('none');
                      onOpenExpertCreator();
                    }}
                  >
                    <Plus size={13} />
                    <span>{t('workbenchSpace.createAppAssistant')}</span>
                  </button>
                </div>
              </div>
            ) : null}
          </div>

          {showWidthBadge ? <span className="gwb-ai-width-badge gwb-num">{widthBadgeText}</span> : null}
        </div>

        {/* Strictly 4 Head Actions: New Chat | Space Mode (Expand) | More | Close */}
        <div className="gwb-ai-drawer__head-actions" data-gwb-popover="true">
          <button
            type="button"
            className="gwb-icon-btn"
            title={t('workbenchSpace.newChatTitle')}
            aria-label={t('workbenchSpace.newChatTitle')}
            disabled={analyzing}
            data-testid="workbench-new-session-btn"
            onClick={() => {
              onSetOpenPopover('none');
              onStartNewSession();
            }}
          >
            <Plus size={15} />
          </button>

          <div className="gwb-popover-anchor gwb-space-split-wrap">
            <div className={`gwb-space-split-btn${isFocus ? ' is-focus' : ''}`}>
              <button
                type="button"
                className="gwb-space-split-btn__main"
                data-testid="workbench-space-expand-btn"
                title={t(isFocus ? 'workbenchSpace.restoreTip' : 'workbenchSpace.expandTip')}
                onClick={() => {
                  onSetOpenPopover('none');
                  onSetSpaceMode(isFocus ? lastNonFocusMode : 'focus');
                }}
              >
                {isFocus ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
                <span>{t(isFocus ? 'workbenchSpace.restore' : 'workbenchSpace.expand')}</span>
              </button>
              <button
                type="button"
                className="gwb-space-split-btn__caret"
                data-testid="workbench-space-menu-toggle"
                aria-label={t('workbenchSpace.chooseMode')}
                aria-expanded={openPopover === 'space'}
                onClick={() => onSetOpenPopover((p) => (p === 'space' ? 'none' : 'space'))}
              >
                <ChevronDown size={11} />
              </button>
            </div>

            {openPopover === 'space' ? (
              <div className="gwb-ai-popover gwb-ai-popover--space" data-testid="workbench-space-popover">
                <div className="gwb-ai-popover__section-label">{t('workbenchSpace.chooseMode')}</div>
                <div className="gwb-space-cards">
                  {(['sidecar', 'split', 'focus'] as const).map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      className={`gwb-space-card${spaceMode === mode ? ' is-active' : ''}`}
                      data-testid={`workbench-space-mode-${mode}`}
                      onClick={() => {
                        onSetSpaceMode(mode);
                        onSetOpenPopover('none');
                      }}
                    >
                      <span className={`gwb-space-wire gwb-space-wire--${mode}`} aria-hidden="true">
                        <span />
                      </span>
                      <span>{t(`workbenchSpace.mode.${mode}`)}</span>
                    </button>
                  ))}
                </div>
                <p className="gwb-space-pop-hint">{t('workbenchSpace.focusHint')}</p>
              </div>
            ) : null}
          </div>

          <div className="gwb-popover-anchor">
            <button
              type="button"
              className={`gwb-icon-btn${openPopover === 'more' || openPopover === 'guardrail' ? ' gwb-icon-btn--active' : ''}`}
              title={t('workbenchSpace.moreActions')}
              aria-label={t('workbenchSpace.moreActions')}
              onClick={() => onSetOpenPopover((p) => (p === 'more' ? 'none' : 'more'))}
            >
              <MoreHorizontal size={15} />
            </button>

            {openPopover === 'more' ? (
              <div className="gwb-ai-popover gwb-ai-popover--menu">
                {isSidecar ? (
                  <>
                    <button
                      type="button"
                      className="gwb-ai-menu-item"
                      onClick={() => {
                        onToggleAutoHide();
                        onSetOpenPopover('none');
                      }}
                    >
                      <Pin size={13} />
                      <span>{t('workbenchSpace.autoHideOnBlur')}</span>
                      {aiDrawerAutoHide ? <Check size={13} className="gwb-ai-menu-item__check" /> : null}
                    </button>
                    <button
                      type="button"
                      className="gwb-ai-menu-item"
                      onClick={() => {
                        onTogglePeek();
                        onSetOpenPopover('none');
                      }}
                    >
                      <Eye size={13} />
                      <span>{t('workbenchSpace.peekPage')}</span>
                    </button>
                  </>
                ) : null}
                <button
                  type="button"
                  className="gwb-ai-menu-item"
                  onClick={() => {
                    onToggleAutoYield();
                    onSetOpenPopover('none');
                  }}
                >
                  <Eye size={13} />
                  <span>{t('workbenchSpace.autoYieldOnRun')}</span>
                  {aiDrawerAutoYieldOnRun ? <Check size={13} className="gwb-ai-menu-item__check" /> : null}
                </button>
                <button
                  type="button"
                  className="gwb-ai-menu-item"
                  onClick={() => onSetOpenPopover('guardrail')}
                >
                  <ShieldCheck size={13} />
                  <span>{t('workbenchSpace.viewGuardrail')}</span>
                </button>
                <button
                  type="button"
                  className="gwb-ai-menu-item"
                  disabled={!hasMessages}
                  onClick={() => {
                    onSetOpenPopover('none');
                    onClearMessages();
                  }}
                >
                  <Trash2 size={13} />
                  <span>{t('workbenchSpace.clearChat')}</span>
                </button>
                {developerModeEnabled && activeSessionId && onCopySessionId ? (
                  <button
                    type="button"
                    className="gwb-ai-menu-item"
                    data-testid="workbench-copy-session-diag"
                    onClick={() => {
                      onSetOpenPopover('none');
                      onCopySessionId();
                    }}
                  >
                    <Copy size={13} />
                    <span>{t('workbenchSpace.copySessionId')}</span>
                  </button>
                ) : null}
              </div>
            ) : null}

            {openPopover === 'guardrail' ? (
              <div className="gwb-ai-popover gwb-ai-popover--guardrail">
                <div className="gwb-ai-popover__head">
                  <ShieldCheck size={13} />
                  <span>
                    {execMode === 'guided_auto'
                      ? t('workbenchSpace.guardrailGuidedTitle')
                      : t('workbenchSpace.guardrailReadOnlyTitle')}
                  </span>
                </div>
                <div className="gwb-ai-popover__list">
                  <div className="gwb-ai-popover__item">
                    <Lock size={12} />
                    <span>{t('workbenchSpace.guardrailSecrets')}</span>
                  </div>
                  {execMode === 'guided_auto' ? (
                    <div className="gwb-ai-popover__item gwb-ai-popover__item--amber">
                      <ShieldAlert size={12} />
                      <span>{t('workbenchSpace.guardrailHighRisk')}</span>
                    </div>
                  ) : (
                    <div className="gwb-ai-popover__item">
                      <Eye size={12} />
                      <span>{t('workbenchSpace.guardrailReadOnlyDesc')}</span>
                    </div>
                  )}
                  <div className="gwb-ai-popover__item">
                    <Square size={11} />
                    <span>{t('workbenchSpace.guardrailEscStop')}</span>
                  </div>
                </div>
                {popoverAgentSkills.length > 0 ? (
                  <div className="gwb-ai-popover__skills">
                    {popoverAgentSkills.map((skill) => (
                      <span key={skill} className="gwb-ai-cap-chip">
                        <Puzzle size={10} />
                        {resolveSkillDisplayName(skill)}
                      </span>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>

          <button
            type="button"
            className="gwb-icon-btn"
            title={t('workbenchSpace.closeDrawer')}
            aria-label={t('workbenchSpace.closeDrawer')}
            onClick={onCloseDrawer}
          >
            <X size={15} />
          </button>
        </div>
      </div>

      {/* Layer 2: Flat Navigation Bar (Chat | Common Tasks | History) */}
      <div className="gwb-ai-nav-bar">
        <div className="gwb-ai-view-tabs" role="tablist" aria-label={t('workbenchSpace.drawerViewsAria')}>
          <button
            type="button"
            role="tab"
            aria-selected={drawerTabMode === 'chat'}
            className={`gwb-ai-view-tab${drawerTabMode === 'chat' ? ' gwb-ai-view-tab--active' : ''}`}
            onClick={() => onSetDrawerTabMode('chat')}
          >
            <span>{t('workbenchSpace.tabChat')}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={drawerTabMode === 'skills'}
            className={`gwb-ai-view-tab${drawerTabMode === 'skills' ? ' gwb-ai-view-tab--active' : ''}`}
            onClick={() => onSetDrawerTabMode('skills')}
          >
            <span>{t('workbenchFlow.tasks')}</span>
          </button>
          {!isFocus ? (
            <button
              type="button"
              role="tab"
              aria-selected={drawerTabMode === 'history'}
              className={`gwb-ai-view-tab${drawerTabMode === 'history' ? ' gwb-ai-view-tab--active' : ''}`}
              data-testid="workbench-history-toggle"
              onClick={onOpenHistoryTab}
            >
              <span>{t('workbenchHistory.tabTitle')}</span>
              {historyTotal > 0 ? (
                <span className="gwb-ai-view-tab__num gwb-num">{historyTotal}</span>
              ) : null}
            </button>
          ) : null}
        </div>

        <span
          className="gwb-ai-nav-bar__ctx"
          title={cdpTooltip}
          aria-label={cdpTooltip}
        >
          <span className={`gwb-ai-status-dot${cdpConnected ? ' gwb-ai-status-dot--live' : ''}`} />
          <span className="gwb-ai-nav-bar__app">{currentAppName}</span>
        </span>
      </div>
    </>
  );
}
