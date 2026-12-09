import { settingsChannelLogos } from '../../assets/settings';
import type { Session } from '../../types';
import { toDisplaySessionTitle } from '../../utils/documentMessage';
import type { ChannelMeta, ExternalChannelPlatform } from './types';

export const EXTERNAL_CHANNEL_PLATFORMS: readonly ExternalChannelPlatform[] = [
  'feishu',
  'dingtalk',
  'wecom',
  'wechat',
  'xiaoyi',
  'telegram',
  'discord',
  'slack',
  'whatsapp',
  'welink',
] as const;

const EXTERNAL_PLATFORM_SET = new Set<string>(EXTERNAL_CHANNEL_PLATFORMS);

const ENTERPRISE_PREFIX_MAP: readonly [string, ExternalChannelPlatform][] = [
  ['feishu_enterprise:', 'feishu'],
  ['dingtalk_enterprise:', 'dingtalk'],
  ['wecom_enterprise:', 'wecom'],
];

export interface ChannelDisplayConfig {
  id: string;
  labelKey: string;
  fallbackLabel: string;
  logo?: string;
  accentColor: string;
  softBg: string;
}

const CHANNEL_DISPLAY_MAP: Record<string, ChannelDisplayConfig> = {
  feishu: {
    id: 'feishu',
    labelKey: 'genesis.channels.platforms.feishu',
    fallbackLabel: '飞书',
    logo: settingsChannelLogos.feishu,
    accentColor: '#1456F0',
    softBg: 'rgba(20, 86, 240, 0.08)',
  },
  dingtalk: {
    id: 'dingtalk',
    labelKey: 'genesis.channels.platforms.dingtalk',
    fallbackLabel: '钉钉',
    logo: settingsChannelLogos.dingtalk,
    accentColor: '#007FFF',
    softBg: 'rgba(0, 127, 255, 0.08)',
  },
  wecom: {
    id: 'wecom',
    labelKey: 'genesis.channels.platforms.wecom',
    fallbackLabel: '企业微信',
    accentColor: '#2B79E5',
    softBg: 'rgba(43, 121, 229, 0.08)',
  },
  wechat: {
    id: 'wechat',
    labelKey: 'genesis.channels.platforms.wechat',
    fallbackLabel: '微信',
    accentColor: '#07C160',
    softBg: 'rgba(7, 193, 96, 0.08)',
  },
  xiaoyi: {
    id: 'xiaoyi',
    labelKey: 'genesis.channels.platforms.xiaoyi',
    fallbackLabel: '小艺',
    logo: settingsChannelLogos.xiaoyi,
    accentColor: '#E04E39',
    softBg: 'rgba(224, 78, 57, 0.08)',
  },
  telegram: {
    id: 'telegram',
    labelKey: 'genesis.channels.platforms.telegram',
    fallbackLabel: 'Telegram',
    logo: settingsChannelLogos.telegram,
    accentColor: '#229ED9',
    softBg: 'rgba(34, 158, 217, 0.08)',
  },
  discord: {
    id: 'discord',
    labelKey: 'genesis.channels.platforms.discord',
    fallbackLabel: 'Discord',
    logo: settingsChannelLogos.discord,
    accentColor: '#5865F2',
    softBg: 'rgba(88, 101, 242, 0.08)',
  },
  slack: {
    id: 'slack',
    labelKey: 'genesis.channels.platforms.slack',
    fallbackLabel: 'Slack',
    logo: settingsChannelLogos.slack,
    accentColor: '#611F69',
    softBg: 'rgba(97, 31, 105, 0.08)',
  },
  whatsapp: {
    id: 'whatsapp',
    labelKey: 'genesis.channels.platforms.whatsapp',
    fallbackLabel: 'WhatsApp',
    logo: settingsChannelLogos.whatsapp,
    accentColor: '#25D366',
    softBg: 'rgba(37, 211, 102, 0.08)',
  },
  welink: {
    id: 'welink',
    labelKey: 'genesis.channels.platforms.welink',
    fallbackLabel: 'WeLink',
    accentColor: '#2468F2',
    softBg: 'rgba(36, 104, 242, 0.08)',
  },
};

export function normalizeExternalChannelId(channelId?: string | null): string {
  const raw = (channelId || '').trim().toLowerCase();
  if (!raw) return '';
  if (EXTERNAL_PLATFORM_SET.has(raw)) return raw;
  for (const [prefix, platform] of ENTERPRISE_PREFIX_MAP) {
    if (raw.startsWith(prefix)) return platform;
  }
  return '';
}

export function inferExternalChannelFromSessionId(sessionId?: string | null): string {
  const raw = (sessionId || '').trim().toLowerCase();
  if (!raw) return '';
  for (const platform of EXTERNAL_CHANNEL_PLATFORMS) {
    if (raw.startsWith(`${platform}_`)) return platform;
  }
  if (raw.startsWith('feishu_enterprise_')) return 'feishu';
  return '';
}

export function resolveSessionExternalPlatform(
  session?: Pick<Session, 'session_id' | 'channel_id' | 'channel_meta'> | null,
): string {
  if (!session) return '';
  const fromMeta = normalizeExternalChannelId(session.channel_meta?.platform);
  if (fromMeta) return fromMeta;
  const fromChannel = normalizeExternalChannelId(session.channel_id);
  if (fromChannel) return fromChannel;
  return inferExternalChannelFromSessionId(session.session_id);
}

export function isExternalChannelSession(
  session?: Pick<Session, 'session_id' | 'channel_id' | 'channel_meta' | 'cron_id'> | null,
): boolean {
  if (!session || session.cron_id) return false;
  return Boolean(resolveSessionExternalPlatform(session));
}

export function getChannelDisplayConfig(platform: string): ChannelDisplayConfig {
  const normalized = normalizeExternalChannelId(platform) || platform.trim().toLowerCase();
  return (
    CHANNEL_DISPLAY_MAP[normalized] || {
      id: normalized || 'channel',
      labelKey: 'genesis.channels.platforms.unknown',
      fallbackLabel: normalized ? normalized.toUpperCase() : '外部渠道',
      accentColor: '#6366F1',
      softBg: 'rgba(99, 102, 241, 0.08)',
    }
  );
}

export function getChannelLabel(
  platform: string,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  const cfg = getChannelDisplayConfig(platform);
  return t(cfg.labelKey, { defaultValue: cfg.fallbackLabel });
}

export function getChatTypeLabel(
  meta: ChannelMeta | undefined,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  if (meta?.chat_type === 'group') {
    return t('genesis.channels.chatType.group', { defaultValue: '群聊' });
  }
  if (meta?.chat_type === 'direct') {
    return t('genesis.channels.chatType.direct', { defaultValue: '私聊' });
  }
  return '';
}

export function getChannelSessionTitle(
  session: Pick<Session, 'session_id' | 'title' | 'display_title' | 'channel_id' | 'channel_meta'>,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  const rawTitle = session.display_title?.trim() || session.title?.trim() || '';
  const cleaned = toDisplaySessionTitle(rawTitle);
  if (cleaned) return cleaned;
  const chatName = session.channel_meta?.chat_name?.trim();
  if (chatName) return chatName;
  const platform = resolveSessionExternalPlatform(session);
  const platformLabel = getChannelLabel(platform, t);
  const chatTypeLabel = getChatTypeLabel(session.channel_meta, t);
  return chatTypeLabel ? `${platformLabel} · ${chatTypeLabel}` : platformLabel;
}
