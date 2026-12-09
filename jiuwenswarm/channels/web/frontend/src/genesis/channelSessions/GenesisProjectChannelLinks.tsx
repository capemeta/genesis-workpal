import { useMemo, useState } from 'react';
import { ChevronRight, Link2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { Session } from '../../types';
import { ChannelBadge } from './ChannelBadge';
import {
  getChannelLabel,
  getChannelSessionTitle,
  resolveSessionExternalPlatform,
} from './catalog';
import { useChannelSessionsStore } from './useChannelSessionsStore';

export interface GenesisProjectChannelLinksProps {
  projectId: string;
  activeSessionId: string | null;
  onSelectSession: (session: Session) => void;
}

export function GenesisProjectChannelLinks({
  projectId,
  activeSessionId,
  onSelectSession,
}: GenesisProjectChannelLinksProps) {
  const { t } = useTranslation();
  const sessions = useChannelSessionsStore((state) => state.sessions);
  const [expanded, setExpanded] = useState(false);

  const linkedSessions = useMemo(
    () => sessions.filter((session) => session.project_id === projectId),
    [sessions, projectId],
  );

  if (linkedSessions.length === 0) {
    return null;
  }

  return (
    <div
      className="genesis-project-channel-links"
      data-testid={`genesis-project-channel-links-${projectId}`}
    >
      <button
        type="button"
        className="genesis-project-channel-links__toggle"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
      >
        <ChevronRight
          size={12}
          strokeWidth={2.2}
          className={`genesis-project-channel-links__chevron${expanded ? ' is-open' : ''}`}
          aria-hidden="true"
        />
        <Link2 size={12} strokeWidth={2} aria-hidden="true" />
        <span className="genesis-project-channel-links__label">
          {t('genesis.channels.linkedInProject', {
            count: linkedSessions.length,
            defaultValue: `关联渠道对话 (${linkedSessions.length})`,
          })}
        </span>
      </button>

      {expanded ? (
        <div className="genesis-project-channel-links__list">
          {linkedSessions.map((session) => {
            const platform = resolveSessionExternalPlatform(session);
            const title = getChannelSessionTitle(session, t);
            const isActive = activeSessionId === session.session_id;
            return (
              <button
                key={session.session_id}
                type="button"
                className={`genesis-project-channel-links__item${isActive ? ' is-active' : ''}`}
                onClick={() => onSelectSession(session)}
                title={`${getChannelLabel(platform, t)} · ${title}`}
              >
                <ChannelBadge platform={platform} size="xs" />
                <span className="genesis-project-channel-links__title">{title}</span>
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
