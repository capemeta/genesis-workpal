import type { Session } from '../../types';

export type ExternalChannelPlatform =
  | 'feishu'
  | 'dingtalk'
  | 'wecom'
  | 'wechat'
  | 'xiaoyi'
  | 'telegram'
  | 'discord'
  | 'slack'
  | 'whatsapp'
  | 'welink';

export interface ChannelMeta {
  platform: string;
  raw_channel_id: string;
  chat_type?: 'direct' | 'group' | '';
  chat_name?: string;
  app_id?: string;
  app_name?: string;
  sender_name?: string;
}

export interface ChannelSessionSummary extends Session {
  channel_id: string;
  channel_meta: ChannelMeta;
  project_name?: string;
}

export interface ChannelSessionStat {
  channel: string;
  count: number;
  latest_at: number;
}

export interface ChannelSessionsListResponse {
  sessions: ChannelSessionSummary[];
  total: number;
  limit: number;
  offset: number;
  channels: ChannelSessionStat[];
  project_channel_counts: Record<string, number>;
}

export interface BindChannelProjectResponse {
  session: ChannelSessionSummary;
}

export interface ChannelSessionStatusResponse {
  session: ChannelSessionSummary;
  history_size: number | null;
}
