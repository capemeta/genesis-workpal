import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, Folder, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../components/ui';
import { useChatStore, useWorkspaceStore } from '../../stores';
import { formatSessionTime, getSessionActivityAt, getSessionErrorMessage, getSessionIndicator } from '../../multi-session/sidebar/sidebarModel';
import { SidebarActionMenu } from '../../multi-session/sidebar/SidebarActionMenu';
import { toggleSessionPin, useSidebarMenu } from '../../multi-session/sidebar/useSidebarMenu';
import PinIcon from '../../assets/work-mode/pin.svg?react';
import UnpinIcon from '../../assets/work-mode/unpin.svg?react';
import type { ProjectInfo, Session } from '../../types';
import { ChannelBadge } from './ChannelBadge';
import { ChannelProjectPickerPopover } from './ChannelProjectPickerPopover';
import {
  getChannelLabel,
  getChannelSessionTitle,
  getChatTypeLabel,
  resolveSessionExternalPlatform,
} from './catalog';
import type { ChannelSessionSummary } from './types';
import {
  CHANNEL_SESSIONS_DEFAULT_VISIBLE,
  useChannelSessionsStore,
} from './useChannelSessionsStore';
import './channelSessions.css';

export interface GenesisChannelSessionsSectionProps {
  activeSessionId: string | null;
  unreadSessions: Set<string>;
  now: number;
  projects: ProjectInfo[];
  onSelectSession: (session: Session) => void;
  onLeaveActiveSession: () => void;
}

interface ChannelSessionRowProps {
  session: ChannelSessionSummary;
  active: boolean;
  unread: boolean;
  now: number;
  projects: ProjectInfo[];
  activeSessionId: string | null;
  onSelect: () => void;
  onLeaveActiveSession: () => void;
  onOpenProjectPicker: (session: ChannelSessionSummary, anchor: HTMLElement) => void;
}

function ChannelSessionRow({
  session,
  active,
  unread,
  now,
  projects,
  activeSessionId,
  onSelect,
  onLeaveActiveSession,
  onOpenProjectPicker,
}: ChannelSessionRowProps) {
  const { t, i18n } = useTranslation();
  const runtime = useChatStore((state) => state.runtimes[session.session_id]);
  const [menuOpen, setMenuOpen] = useState(false);
  const rowRef = useRef<HTMLDivElement>(null);

  const platform = resolveSessionExternalPlatform(session);
  const platformLabel = getChannelLabel(platform, t);
  const chatTypeLabel = getChatTypeLabel(session.channel_meta, t);
  const title = getChannelSessionTitle(session, t);

  const boundProject = useMemo(() => {
    if (!session.project_id || session.project_id === 'default' || session.project_id === 'default_code') {
      return null;
    }
    return projects.find((p) => p.project_id === session.project_id) || null;
  }, [projects, session.project_id]);

  const boundProjectName = boundProject?.name || session.project_name || '';
  const sessionProcessing = session.is_processing === true;
  const errorMessage = getSessionErrorMessage(runtime, sessionProcessing);
  const indicator = getSessionIndicator(runtime, unread, sessionProcessing, Boolean(errorMessage));
  const badgeStatus =
    indicator === 'processing' || indicator === 'unread' || indicator === 'error'
      ? indicator
      : null;

  const activityAt = getSessionActivityAt(session);
  const timeText = formatSessionTime(activityAt, now, i18n.language, t);

  const { items: baseMenuItems, dialogs } = useSidebarMenu({
    type: 'session',
    session,
    scope: 'conversation',
    activeSessionId,
    onLeaveActiveSession,
  });

  const menuItems = useMemo(() => {
    const projectItem = {
      key: 'bind-project',
      label: boundProjectName
        ? t('genesis.channels.changeProject', { defaultValue: '切换关联项目' })
        : t('genesis.channels.bindProject', { defaultValue: '关联到项目' }),
      icon: <Folder size={15} strokeWidth={1.85} aria-hidden="true" />,
      onSelect: () => {
        if (rowRef.current) {
          onOpenProjectPicker(session, rowRef.current);
        }
      },
    };
    const next = [...baseMenuItems];
    // Insert project binding right after pin
    const insertIdx = next.length > 0 && next[0].key === 'pin' ? 1 : 0;
    next.splice(insertIdx, 0, projectItem);
    return next;
  }, [baseMenuItems, boundProjectName, onOpenProjectPicker, session, t]);

  const hasSubMeta = Boolean(chatTypeLabel || boundProjectName);

  return (
    <>
      <div
        ref={rowRef}
        className={`genesis-channel-row${active ? ' is-active' : ''}${menuOpen ? ' is-menu-open' : ''}`}
        data-testid={`genesis-channel-session-${session.session_id}`}
        data-channel={platform}
      >
        <button
          type="button"
          className="genesis-channel-row__main"
          onClick={onSelect}
          aria-current={active ? 'page' : undefined}
        >
          <ChannelBadge
            platform={platform}
            size="md"
            status={badgeStatus}
            title={platformLabel}
          />
          <span className="genesis-channel-row__content">
            <span className="genesis-channel-row__top">
              <span className="genesis-channel-row__title" title={title}>
                {title}
              </span>
              {timeText ? (
                <span className="genesis-channel-row__time">{timeText}</span>
              ) : null}
            </span>
            {hasSubMeta ? (
              <span className="genesis-channel-row__meta">
                {chatTypeLabel ? (
                  <span className="genesis-channel-row__chat-type">{chatTypeLabel}</span>
                ) : null}
                {chatTypeLabel && boundProjectName ? (
                  <span className="genesis-channel-row__sep" aria-hidden="true">·</span>
                ) : null}
                {boundProjectName ? (
                  <span
                    className="genesis-channel-row__project-pill"
                    title={boundProject?.project_dir || boundProjectName}
                  >
                    <Folder size={10} strokeWidth={2} aria-hidden="true" />
                    <span className="genesis-channel-row__project-name">{boundProjectName}</span>
                  </span>
                ) : null}
              </span>
            ) : null}
          </span>
        </button>
        <div className="genesis-channel-row__actions">
          <SidebarActionMenu
            items={menuItems}
            ariaLabel={t('multiSession.moreActions')}
            triggerTestId={`genesis-channel-session-more-${session.session_id}`}
            onOpenChange={setMenuOpen}
          />
          <button
            type="button"
            className="genesis-channel-row__pin-btn"
            onClick={(event) => {
              event.stopPropagation();
              void toggleSessionPin(session, t);
            }}
            aria-label={t(session.pinned ? 'multiSession.project.unpin' : 'multiSession.project.pin')}
            title={t(session.pinned ? 'multiSession.project.unpin' : 'multiSession.project.pin')}
            data-testid={`genesis-channel-session-pin-${session.session_id}`}
          >
            {session.pinned ? <UnpinIcon aria-hidden /> : <PinIcon aria-hidden />}
          </button>
        </div>
      </div>
      {dialogs}
    </>
  );
}

export function GenesisChannelSessionsSection({
  activeSessionId,
  unreadSessions,
  now,
  projects,
  onSelectSession,
  onLeaveActiveSession,
}: GenesisChannelSessionsSectionProps) {
  const { t } = useTranslation();
  const {
    sessions,
    channels,
    selectedChannel,
    sectionCollapsed,
    visibleCount,
    loading,
    bindingSessionId,
    refresh,
    setSelectedChannel,
    toggleSectionCollapsed,
    showMore,
    collapseList,
    bindProject,
  } = useChannelSessionsStore();

  const [pickerState, setPickerState] = useState<{
    session: ChannelSessionSummary;
    anchor: HTMLElement;
  } | null>(null);
  const [refreshSpinning, setRefreshSpinning] = useState(false);

  // Initial load + gentle refresh on window focus
  useEffect(() => {
    void refresh({ silent: true });
    let lastFocusRefresh = Date.now();
    const handleFocus = () => {
      const elapsed = Date.now() - lastFocusRefresh;
      if (elapsed < 4000) return;
      lastFocusRefresh = Date.now();
      void refresh({ silent: true });
    };
    window.addEventListener('focus', handleFocus);
    return () => {
      window.removeEventListener('focus', handleFocus);
    };
  }, [refresh]);

  const filteredSessions = useMemo(() => {
    if (selectedChannel === 'all') return sessions;
    return sessions.filter((item) => resolveSessionExternalPlatform(item) === selectedChannel);
  }, [sessions, selectedChannel]);

  const visibleSessions = useMemo(
    () => filteredSessions.slice(0, visibleCount),
    [filteredSessions, visibleCount],
  );

  // Zero-noise rule: hide section completely when user has no external channel sessions
  if (sessions.length === 0) {
    return null;
  }

  const totalCount = sessions.length;
  const showChannelPills = channels.length >= 2;
  const canShowMore = filteredSessions.length > visibleSessions.length;
  const canCollapse = visibleCount > CHANNEL_SESSIONS_DEFAULT_VISIBLE && filteredSessions.length > CHANNEL_SESSIONS_DEFAULT_VISIBLE;

  const handleManualRefresh = async () => {
    setRefreshSpinning(true);
    try {
      await refresh({ silent: true });
    } finally {
      window.setTimeout(() => setRefreshSpinning(false), 320);
    }
  };

  const handleBindProject = async (projectId: string | null) => {
    if (!pickerState) return;
    const targetSession = pickerState.session;
    try {
      const updated = await bindProject(targetSession.session_id, projectId);
      const targetName = updated.project_name
        || t('genesis.channels.defaultWorkspace', { defaultValue: '默认工作区' });
      toast.open({
        content: t('genesis.channels.projectBoundToast', {
          projectName: targetName,
          defaultValue: `已关联至「${targetName}」`,
        }),
        variant: 'success',
      });
      // Keep workspace store metadata synced if this session is pinned or cached
      void useWorkspaceStore.getState().loadPinnedSessions();
    } catch (error) {
      toast.open({
        content: error instanceof Error
          ? error.message
          : t('genesis.channels.projectBindFailed', { defaultValue: '关联项目失败' }),
        variant: 'error',
      });
    }
  };

  return (
    <div
      className="conversation-sidebar__group genesis-channels-section"
      data-testid="genesis-channel-sessions-section"
    >
      <div className="conversation-sidebar__section-heading genesis-channels-section__heading">
        <button
          type="button"
          className="genesis-channels-section__toggle"
          onClick={toggleSectionCollapsed}
          aria-expanded={!sectionCollapsed}
          data-testid="genesis-channel-sessions-toggle"
        >
          <ChevronDown
            size={13}
            strokeWidth={2.2}
            className={`genesis-channels-section__chevron${sectionCollapsed ? ' is-collapsed' : ''}`}
            aria-hidden="true"
          />
          <span className="conversation-sidebar__label">
            {t('genesis.channels.sectionTitle', { defaultValue: '外部渠道' })}
          </span>
          <span className="genesis-channels-section__count" aria-label={String(totalCount)}>
            {totalCount}
          </span>
        </button>
        <div className="conversation-sidebar__section-actions">
          <button
            type="button"
            className="conversation-sidebar__section-action genesis-channels-section__refresh"
            onClick={() => void handleManualRefresh()}
            disabled={loading}
            aria-label={t('genesis.channels.refresh', { defaultValue: '同步渠道会话' })}
            title={t('genesis.channels.refresh', { defaultValue: '同步渠道会话' })}
            data-testid="genesis-channel-sessions-refresh"
          >
            <RefreshCw
              size={13}
              strokeWidth={2}
              className={refreshSpinning || loading ? 'genesis-spin' : ''}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>

      {!sectionCollapsed ? (
        <>
          {showChannelPills ? (
            <div
              className="genesis-channels-pills"
              role="tablist"
              aria-label={t('genesis.channels.filterByPlatform', { defaultValue: '按渠道筛选' })}
              data-testid="genesis-channel-filter-pills"
            >
              <button
                type="button"
                role="tab"
                aria-selected={selectedChannel === 'all'}
                className={`genesis-channels-pill${selectedChannel === 'all' ? ' is-active' : ''}`}
                onClick={() => setSelectedChannel('all')}
              >
                <span>{t('genesis.channels.allChannels', { defaultValue: '全部' })}</span>
                <span className="genesis-channels-pill__count">{totalCount}</span>
              </button>
              {channels.map((stat) => {
                const label = getChannelLabel(stat.channel, t);
                const isSelected = selectedChannel === stat.channel;
                return (
                  <button
                    key={stat.channel}
                    type="button"
                    role="tab"
                    aria-selected={isSelected}
                    className={`genesis-channels-pill${isSelected ? ' is-active' : ''}`}
                    onClick={() => setSelectedChannel(stat.channel)}
                    data-testid={`genesis-channel-pill-${stat.channel}`}
                  >
                    <ChannelBadge platform={stat.channel} size="xs" />
                    <span>{label}</span>
                    <span className="genesis-channels-pill__count">{stat.count}</span>
                  </button>
                );
              })}
            </div>
          ) : null}

          <div className="conversation-sidebar__group-list genesis-channels-section__list">
            {visibleSessions.map((session) => (
              <ChannelSessionRow
                key={session.session_id}
                session={session}
                active={activeSessionId === session.session_id}
                unread={unreadSessions.has(session.session_id)}
                now={now}
                projects={projects}
                activeSessionId={activeSessionId}
                onSelect={() => onSelectSession(session)}
                onLeaveActiveSession={onLeaveActiveSession}
                onOpenProjectPicker={(target, anchor) => setPickerState({ session: target, anchor })}
              />
            ))}
          </div>

          {canShowMore || canCollapse ? (
            <div className="conversation-sidebar__pagination">
              {canShowMore ? (
                <button
                  type="button"
                  className="conversation-sidebar__pagination-button"
                  onClick={showMore}
                >
                  {t('multiSession.showMore')}
                </button>
              ) : null}
              {canCollapse ? (
                <button
                  type="button"
                  className="conversation-sidebar__pagination-button"
                  onClick={collapseList}
                >
                  {t('multiSession.collapse')}
                </button>
              ) : null}
            </div>
          ) : null}
        </>
      ) : null}

      <ChannelProjectPickerPopover
        anchorEl={pickerState?.anchor || null}
        open={Boolean(pickerState)}
        projects={projects}
        currentProjectId={pickerState?.session.project_id}
        busy={Boolean(pickerState && bindingSessionId === pickerState.session.session_id)}
        onSelect={(pid) => void handleBindProject(pid)}
        onClose={() => setPickerState(null)}
      />
    </div>
  );
}
