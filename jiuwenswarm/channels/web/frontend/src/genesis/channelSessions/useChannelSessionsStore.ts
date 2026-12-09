import { create } from 'zustand';
import { bindChannelSessionProjectApi, fetchChannelSessions } from './client';
import type { ChannelSessionStat, ChannelSessionSummary } from './types';

const COLLAPSED_STORAGE_KEY = 'genesis_channel_sessions_collapsed';
const DEFAULT_VISIBLE_COUNT = 5;
const PAGE_INCREMENT = 8;

function loadCollapsedState(): boolean {
  try {
    return localStorage.getItem(COLLAPSED_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function saveCollapsedState(collapsed: boolean): void {
  try {
    localStorage.setItem(COLLAPSED_STORAGE_KEY, collapsed ? 'true' : 'false');
  } catch {
    // Ignore storage failures in restricted contexts.
  }
}

interface ChannelSessionsState {
  sessions: ChannelSessionSummary[];
  channels: ChannelSessionStat[];
  projectChannelCounts: Record<string, number>;
  selectedChannel: string;
  sectionCollapsed: boolean;
  visibleCount: number;
  loading: boolean;
  loadedOnce: boolean;
  bindingSessionId: string | null;
  error: string | null;
  refresh: (options?: { silent?: boolean }) => Promise<void>;
  setSelectedChannel: (channel: string) => void;
  toggleSectionCollapsed: () => void;
  showMore: () => void;
  collapseList: () => void;
  bindProject: (sessionId: string, projectId: string | null) => Promise<ChannelSessionSummary>;
  patchSessionLocal: (sessionId: string, patch: Partial<ChannelSessionSummary>) => void;
  removeSessionLocal: (sessionId: string) => void;
}

let inFlightRefresh: Promise<void> | null = null;

export const useChannelSessionsStore = create<ChannelSessionsState>((set, get) => ({
  sessions: [],
  channels: [],
  projectChannelCounts: {},
  selectedChannel: 'all',
  sectionCollapsed: loadCollapsedState(),
  visibleCount: DEFAULT_VISIBLE_COUNT,
  loading: false,
  loadedOnce: false,
  bindingSessionId: null,
  error: null,

  refresh: async (options = {}) => {
    if (inFlightRefresh) {
      return inFlightRefresh;
    }
    const silent = options.silent === true;
    if (!silent) {
      set({ loading: true, error: null });
    }
    const task = (async () => {
      try {
        const res = await fetchChannelSessions({ limit: 120, includePinned: false });
        const channels = Array.isArray(res.channels) ? res.channels : [];
        const currentSelected = get().selectedChannel;
        const nextSelected =
          currentSelected === 'all' || channels.some((c) => c.channel === currentSelected)
            ? currentSelected
            : 'all';
        set({
          sessions: Array.isArray(res.sessions) ? res.sessions : [],
          channels,
          projectChannelCounts: res.project_channel_counts || {},
          selectedChannel: nextSelected,
          loading: false,
          loadedOnce: true,
          error: null,
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        set({
          loading: false,
          loadedOnce: true,
          error: silent ? get().error : message,
        });
      } finally {
        inFlightRefresh = null;
      }
    })();
    inFlightRefresh = task;
    return task;
  },

  setSelectedChannel: (channel) => {
    set({ selectedChannel: channel || 'all', visibleCount: DEFAULT_VISIBLE_COUNT });
  },

  toggleSectionCollapsed: () => {
    const next = !get().sectionCollapsed;
    saveCollapsedState(next);
    set({ sectionCollapsed: next });
  },

  showMore: () => {
    set((state) => ({ visibleCount: state.visibleCount + PAGE_INCREMENT }));
  },

  collapseList: () => {
    set({ visibleCount: DEFAULT_VISIBLE_COUNT });
  },

  bindProject: async (sessionId, projectId) => {
    set({ bindingSessionId: sessionId });
    try {
      const { session } = await bindChannelSessionProjectApi(sessionId, projectId);
      set((state) => {
        const nextSessions = state.sessions.map((item) =>
          item.session_id === sessionId ? { ...item, ...session } : item,
        );
        const counts: Record<string, number> = {};
        for (const item of nextSessions) {
          if (item.project_id && item.project_id !== 'default' && item.project_id !== 'default_code') {
            counts[item.project_id] = (counts[item.project_id] || 0) + 1;
          }
        }
        return {
          sessions: nextSessions,
          projectChannelCounts: counts,
          bindingSessionId: null,
        };
      });
      return session;
    } catch (error) {
      set({ bindingSessionId: null });
      throw error;
    }
  },

  patchSessionLocal: (sessionId, patch) => {
    set((state) => ({
      sessions: state.sessions.map((item) =>
        item.session_id === sessionId ? { ...item, ...patch } : item,
      ),
    }));
  },

  removeSessionLocal: (sessionId) => {
    set((state) => {
      const nextSessions = state.sessions.filter((item) => item.session_id !== sessionId);
      const counts: Record<string, number> = {};
      const channelCounts = new Map<string, { count: number; latest_at: number }>();
      for (const item of nextSessions) {
        if (item.project_id && item.project_id !== 'default' && item.project_id !== 'default_code') {
          counts[item.project_id] = (counts[item.project_id] || 0) + 1;
        }
        const platform = item.channel_meta?.platform || item.channel_id;
        const ts = item.last_user_message_at || item.last_message_at || 0;
        const prev = channelCounts.get(platform);
        channelCounts.set(platform, {
          count: (prev?.count || 0) + 1,
          latest_at: Math.max(prev?.latest_at || 0, typeof ts === 'number' ? ts : 0),
        });
      }
      const nextChannels = Array.from(channelCounts.entries())
        .map(([channel, info]) => ({ channel, count: info.count, latest_at: info.latest_at }))
        .sort((a, b) => b.latest_at - a.latest_at || a.channel.localeCompare(b.channel));
      const nextSelected =
        state.selectedChannel === 'all' || nextChannels.some((c) => c.channel === state.selectedChannel)
          ? state.selectedChannel
          : 'all';
      return {
        sessions: nextSessions,
        channels: nextChannels,
        projectChannelCounts: counts,
        selectedChannel: nextSelected,
      };
    });
  },
}));

export const CHANNEL_SESSIONS_DEFAULT_VISIBLE = DEFAULT_VISIBLE_COUNT;
