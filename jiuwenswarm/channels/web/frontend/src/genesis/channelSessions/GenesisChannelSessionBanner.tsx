import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, Folder, Info, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../components/ui';
import { useChatStore, useWorkspaceStore } from '../../stores';
import type { Session } from '../../types';
import { ChannelBadge } from './ChannelBadge';
import { ChannelProjectPickerPopover } from './ChannelProjectPickerPopover';
import { fetchChannelSessionStatus } from './client';
import {
  getChannelLabel,
  getChatTypeLabel,
  isExternalChannelSession,
  resolveSessionExternalPlatform,
} from './catalog';
import {
  buildChannelSessionSyncSignature,
  shouldTriggerChannelHistorySync,
} from './syncTracker';
import { useChannelSessionsStore } from './useChannelSessionsStore';

const LIVE_SYNC_POLL_INTERVAL_MS = 2500;
const FOCUS_SYNC_THROTTLE_MS = 1000;

export interface GenesisChannelSessionBannerProps {
  sessionId: string;
  session?: Session | null;
  isProcessing?: boolean;
  onSyncSession?: (sessionId: string) => void | Promise<void>;
}

export function GenesisChannelSessionBanner({
  sessionId,
  session,
  isProcessing = false,
  onSyncSession,
}: GenesisChannelSessionBannerProps) {
  const { t } = useTranslation();
  const projects = useWorkspaceStore((state) => state.projects);
  const pinnedSessions = useWorkspaceStore((state) => state.pinnedSessions);
  const channelSessions = useChannelSessionsStore((state) => state.sessions);
  const bindingSessionId = useChannelSessionsStore((state) => state.bindingSessionId);
  const bindProject = useChannelSessionsStore((state) => state.bindProject);
  const patchSessionLocal = useChannelSessionsStore((state) => state.patchSessionLocal);
  const refreshChannelSessions = useChannelSessionsStore((state) => state.refresh);

  const [pickerOpen, setPickerOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const projectBtnRef = useRef<HTMLButtonElement>(null);
  const lastKnownSignatureRef = useRef<{ sessionId: string; signature: string } | null>(null);
  const syncCheckInFlightRef = useRef(false);

  const resolvedSession = useMemo<Session | null>(() => {
    const fromStore = channelSessions.find((item) => item.session_id === sessionId);
    if (fromStore) return fromStore;
    const fromPinned = pinnedSessions.find((item) => item.session_id === sessionId);
    if (fromPinned && isExternalChannelSession(fromPinned)) return fromPinned;
    if (session && isExternalChannelSession(session)) return session;
    if (isExternalChannelSession({ session_id: sessionId })) {
      return {
        session_id: sessionId,
        title: '',
        project_id: 'default',
        project_dir: '',
        mode: 'agent.work.normal',
        message_count: 0,
        created_at: '',
        updated_at: '',
      };
    }
    return null;
  }, [channelSessions, pinnedSessions, session, sessionId]);

  const isExternal = Boolean(resolvedSession && isExternalChannelSession(resolvedSession));

  // Poll lightweight session status while viewing an external channel session,
  // and immediately check on window focus / tab visibility change so new IM messages
  // appear automatically without flickering when idle.
  useEffect(() => {
    if (!isExternal || !onSyncSession) return;
    let cancelled = false;
    let lastFocusCheck = 0;

    if (lastKnownSignatureRef.current?.sessionId !== sessionId) {
      lastKnownSignatureRef.current = null;
    }

    const checkForRemoteUpdates = async (options?: { fallbackSyncOnError?: boolean }) => {
      const currentRuntime = useChatStore.getState().getRuntime(sessionId);
      if (
        cancelled
        || isProcessing
        || currentRuntime?.isProcessing
        || currentRuntime?.isLoadingHistory
        || syncCheckInFlightRef.current
      ) {
        return;
      }
      syncCheckInFlightRef.current = true;
      try {
        const status = await fetchChannelSessionStatus(sessionId);
        const latestRuntime = useChatStore.getState().getRuntime(sessionId);
        if (cancelled || !status || latestRuntime?.isProcessing || latestRuntime?.isLoadingHistory) return;
        patchSessionLocal(sessionId, status.session);
        const nextSignature = buildChannelSessionSyncSignature({
          message_count: status.session.message_count,
          last_message_at: status.session.last_message_at,
          last_user_message_at: status.session.last_user_message_at,
          is_processing: status.session.is_processing,
          history_size: status.history_size,
        });
        const prev =
          lastKnownSignatureRef.current?.sessionId === sessionId
            ? lastKnownSignatureRef.current.signature
            : null;
        lastKnownSignatureRef.current = { sessionId, signature: nextSignature };
        if (shouldTriggerChannelHistorySync(prev, nextSignature)) {
          void onSyncSession(sessionId);
          void refreshChannelSessions({ silent: true });
        }
      } catch {
        if (!cancelled && options?.fallbackSyncOnError) {
          void onSyncSession(sessionId);
          void refreshChannelSessions({ silent: true });
        }
      } finally {
        syncCheckInFlightRef.current = false;
      }
    };

    void checkForRemoteUpdates();

    const triggerImmediateCheck = () => {
      if (document.visibilityState === 'hidden') return;
      const now = Date.now();
      if (now - lastFocusCheck < FOCUS_SYNC_THROTTLE_MS) return;
      lastFocusCheck = now;
      void checkForRemoteUpdates({ fallbackSyncOnError: true });
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        triggerImmediateCheck();
      }
    };

    const intervalId = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        void checkForRemoteUpdates();
      }
    }, LIVE_SYNC_POLL_INTERVAL_MS);

    window.addEventListener('focus', triggerImmediateCheck);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
      window.removeEventListener('focus', triggerImmediateCheck);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [isExternal, isProcessing, onSyncSession, patchSessionLocal, refreshChannelSessions, sessionId]);

  if (!isExternal || !resolvedSession) {
    return null;
  }

  const platform = resolveSessionExternalPlatform(resolvedSession);
  const platformLabel = getChannelLabel(platform, t);
  const chatTypeLabel = getChatTypeLabel(resolvedSession.channel_meta, t);
  const appName = resolvedSession.channel_meta?.app_name?.trim() || '';

  const boundProject =
    resolvedSession.project_id
    && resolvedSession.project_id !== 'default'
    && resolvedSession.project_id !== 'default_code'
      ? projects.find((p) => p.project_id === resolvedSession.project_id) || null
      : null;
  const projectDisplayName =
    boundProject?.name
    || resolvedSession.project_name
    || t('genesis.channels.defaultWorkspace', { defaultValue: '默认工作区' });

  const isBinding = bindingSessionId === sessionId;

  const handleSyncClick = async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      const [status] = await Promise.all([
        fetchChannelSessionStatus(sessionId).catch(() => null),
        onSyncSession ? Promise.resolve(onSyncSession(sessionId)) : Promise.resolve(),
        refreshChannelSessions({ silent: true }),
      ]);
      if (status) {
        patchSessionLocal(sessionId, status.session);
        lastKnownSignatureRef.current = {
          sessionId,
          signature: buildChannelSessionSyncSignature({
            message_count: status.session.message_count,
            last_message_at: status.session.last_message_at,
            last_user_message_at: status.session.last_user_message_at,
            is_processing: status.session.is_processing,
            history_size: status.history_size,
          }),
        };
      }
    } finally {
      window.setTimeout(() => setSyncing(false), 320);
    }
  };

  const handleBindProject = async (projectId: string | null) => {
    try {
      const updated = await bindProject(sessionId, projectId);
      const nextName =
        updated.project_name
        || t('genesis.channels.defaultWorkspace', { defaultValue: '默认工作区' });
      toast.open({
        content: t('genesis.channels.projectBoundToast', {
          projectName: nextName,
          defaultValue: `已关联至「${nextName}」`,
        }),
        variant: 'success',
      });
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
      className="genesis-channel-banner"
      data-testid="genesis-channel-session-banner"
      data-channel={platform}
    >
      <div className="genesis-channel-banner__left">
        <ChannelBadge platform={platform} size="sm" title={platformLabel} />
        <span className="genesis-channel-banner__source">
          <strong>{platformLabel}</strong>
          {chatTypeLabel ? <span className="genesis-channel-banner__sub">· {chatTypeLabel}</span> : null}
          {appName ? <span className="genesis-channel-banner__sub">（{appName}）</span> : null}
        </span>
        <span className="genesis-channel-banner__divider" aria-hidden="true" />
        <button
          ref={projectBtnRef}
          type="button"
          className={`genesis-channel-banner__project-btn${boundProject ? ' is-bound' : ''}`}
          disabled={isProcessing || isBinding}
          onClick={() => setPickerOpen((open) => !open)}
          title={
            isProcessing
              ? t('genesis.channels.projectBindBusyHint', { defaultValue: '回复生成中，完成后可切换项目' })
              : boundProject?.project_dir || t('genesis.channels.bindProjectHint', { defaultValue: '点击关联本地项目目录' })
          }
          aria-haspopup="menu"
          aria-expanded={pickerOpen}
          data-testid="genesis-channel-banner-project-trigger"
        >
          <Folder size={13} strokeWidth={1.9} aria-hidden="true" />
          <span className="genesis-channel-banner__project-label">{projectDisplayName}</span>
          <ChevronDown size={12} strokeWidth={2} aria-hidden="true" />
        </button>
      </div>

      <div className="genesis-channel-banner__right">
        <span
          className="genesis-channel-banner__local-hint"
          title={t('genesis.channels.localReplyHintFull', {
            platform: platformLabel,
            defaultValue: `桌面端续聊将接续同一上下文，新消息仅保存在本地，不同步回发至${platformLabel}`,
          })}
        >
          <Info size={12} strokeWidth={2} aria-hidden="true" />
          <span>
            {t('genesis.channels.localReplyHintShort', {
              platform: platformLabel,
              defaultValue: `桌面续聊不同步回发${platformLabel}`,
            })}
          </span>
        </span>
        <button
          type="button"
          className="genesis-channel-banner__sync-btn"
          onClick={() => void handleSyncClick()}
          disabled={syncing}
          title={t('genesis.channels.syncLatest', { defaultValue: '同步最新消息' })}
          data-testid="genesis-channel-banner-sync-btn"
        >
          <RefreshCw size={12} strokeWidth={2} className={syncing ? 'genesis-spin' : ''} aria-hidden="true" />
          <span>{t('genesis.channels.syncShort', { defaultValue: '同步' })}</span>
        </button>
      </div>

      <ChannelProjectPickerPopover
        anchorEl={projectBtnRef.current}
        open={pickerOpen}
        projects={projects}
        currentProjectId={resolvedSession.project_id}
        busy={isBinding || isProcessing}
        onSelect={(pid) => void handleBindProject(pid)}
        onClose={() => setPickerOpen(false)}
      />
    </div>
  );
}
