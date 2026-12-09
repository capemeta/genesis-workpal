import { MessageSquare } from 'lucide-react';
import { getChannelDisplayConfig } from './catalog';

export interface ChannelBadgeProps {
  platform: string;
  size?: 'xs' | 'sm' | 'md';
  status?: 'processing' | 'unread' | 'error' | null;
  title?: string;
}

export function ChannelBadge({
  platform,
  size = 'md',
  status = null,
  title,
}: ChannelBadgeProps) {
  const cfg = getChannelDisplayConfig(platform);

  return (
    <span
      className={`genesis-channel-badge genesis-channel-badge--${size}`}
      style={{
        backgroundColor: cfg.softBg,
        color: cfg.accentColor,
      }}
      title={title || cfg.fallbackLabel}
      aria-hidden={!title}
    >
      {cfg.logo ? (
        <img
          src={cfg.logo}
          alt=""
          className="genesis-channel-badge__img"
          draggable={false}
        />
      ) : (
        <MessageSquare className="genesis-channel-badge__fallback" strokeWidth={2.2} />
      )}
      {status ? (
        <span
          className={`genesis-channel-badge__dot genesis-channel-badge__dot--${status}`}
          aria-hidden="true"
        />
      ) : null}
    </span>
  );
}
