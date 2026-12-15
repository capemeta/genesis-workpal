/**
 * Attach-menu toggle item controlling whether AI Office collaboration tools
 * (`office_get_state`, `excel_read`/`excel_edit`, `word_read`/`word_edit`) are injected
 * into the active Agent session.
 *
 * - OFF: All Office tools are pruned from AgentServer before the next turn (0 token overhead,
 *   zero interference when running scripts or general chat).
 * - ON: Only tools matching the currently bound online Excel/Word document are injected.
 */

import { useCallback, useEffect, useState } from 'react';
import { FilePenLine } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Switch } from '../../components/Switch';
import { getOfficeAiCollab, setOfficeAiCollab } from './core/officeApi';

const COLLAB_STATE_CACHE = new Map<string, { enabled: boolean; activeFile: string | null }>();

export interface OfficeAiCollabToggleProps {
  sessionId?: string | null;
}

export function OfficeAiCollabToggle({ sessionId }: OfficeAiCollabToggleProps) {
  const { t } = useTranslation();
  const assocId = sessionId && sessionId !== 'new' ? sessionId : '__global__';
  const cached = COLLAB_STATE_CACHE.get(assocId);
  const [enabled, setEnabled] = useState<boolean>(cached?.enabled ?? true);
  const [activeFile, setActiveFile] = useState<string | null>(cached?.activeFile ?? null);
  const [busy, setBusy] = useState(false);

  const refreshState = useCallback(async () => {
    try {
      const res = await getOfficeAiCollab(assocId);
      const nextEnabled = Boolean(res.enabled);
      const nextFile = res.active?.fileName ?? null;
      COLLAB_STATE_CACHE.set(assocId, { enabled: nextEnabled, activeFile: nextFile });
      setEnabled(nextEnabled);
      setActiveFile(nextFile);
    } catch {
      // Non-fatal in offline/degraded mode; keep last known toggle state
    }
  }, [assocId]);

  useEffect(() => {
    const snap = COLLAB_STATE_CACHE.get(assocId);
    if (snap) {
      setEnabled(snap.enabled);
      setActiveFile(snap.activeFile);
    }
    void refreshState();
  }, [assocId, refreshState]);

  useEffect(() => {
    const onSessionChanged = () => {
      void refreshState();
    };
    window.addEventListener('workpal:office-session-changed', onSessionChanged);
    return () => window.removeEventListener('workpal:office-session-changed', onSessionChanged);
  }, [refreshState]);

  const handleToggle = useCallback(
    async (nextValue?: boolean) => {
      if (busy) return;
      const next = typeof nextValue === 'boolean' ? nextValue : !enabled;
      setEnabled(next);
      COLLAB_STATE_CACHE.set(assocId, { enabled: next, activeFile });
      setBusy(true);
      try {
        await setOfficeAiCollab(next, assocId);
      } catch {
        setEnabled(!next);
        COLLAB_STATE_CACHE.set(assocId, { enabled: !next, activeFile });
      } finally {
        setBusy(false);
      }
    },
    [busy, enabled, assocId, activeFile],
  );

  const tooltip = enabled
    ? activeFile
      ? t('office.collab.tooltipActive', { file: activeFile })
      : t('office.collab.tooltipOn')
    : t('office.collab.tooltipOff');

  return (
    <div
      className="chat-mode-select__option"
      role="menuitem"
      data-testid="chat-panel-office-collab-toggle"
      data-active={enabled ? 'true' : 'false'}
      title={tooltip}
      onClick={() => void handleToggle()}
    >
      <span className="chat-mode-select__option-main">
        <span className="chat-mode-select__icon" aria-hidden="true">
          <FilePenLine className="w-4 h-4" />
        </span>
        <span className="chat-mode-select__label">{t('office.collab.toggleLabel')}</span>
      </span>
      <Switch checked={enabled} disabled={busy} title={tooltip} onChange={(next) => void handleToggle(next)} />
    </div>
  );
}
