import { useState } from 'react';
import { selectionFromModel } from '../../features/settings/modules/models/modelGroupAdapters';
import { selectConversationModel } from '../../multi-session/state/modelSelectionActions';
import { NEW_CONVERSATION_ID } from '../../multi-session/state/newConversationLifecycle';
import { useChatStore } from '../../stores/chatStore';
import { resolveChatModelSelection, useSessionStore } from '../../stores/sessionStore';
import type { ModelEntry } from '../../types';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import { GenesisHighMultiplierGuard } from './GenesisHighMultiplierGuard';
import { useGenesisModelsStore } from './useGenesisModelsStore';

/**
 * Self-contained slot mounted above the chat composer container.
 * Renders null unless the user is signed into Genesis AI and either selects a
 * flagship (>=5x) enterprise model or hits an org quota warning/exhausted state.
 */
export function GenesisChatMultiplierGuardSlot({
  disabled = false,
}: {
  disabled?: boolean;
}): JSX.Element | null {
  const authenticated = useGenesisAuthStore((s) => s.authenticated);
  const quota = useGenesisModelsStore((s) => s.quota);
  const lastQuotaError = useGenesisModelsStore((s) => s.lastQuotaError);
  const clearQuotaExceeded = useGenesisModelsStore((s) => s.clearQuotaExceeded);
  const openUsageDialog = useGenesisModelsStore((s) => s.openUsageDialog);
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const models = useSessionStore((s) => s.chatAvailableModels);
  const defaultModelName = useSessionStore((s) => s.defaultModelName);
  const selectedModelName = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.selectedModelName ?? null,
  );
  const selectedModelSelection = useSessionStore(
    (s) => s.runtimes[activeSessionId ?? '']?.selectedModelSelection ?? null,
  );

  const [dismissedSessions, setDismissedSessions] = useState<Record<string, boolean>>({});

  if (!authenticated) return null;

  const sessionKey = activeSessionId || NEW_CONVERSATION_ID;
  const currentModel =
    selectedModelSelection?.type === 'model'
      ? models.find((m) => m.model_id === selectedModelSelection.id) ??
        resolveChatModelSelection(models, selectedModelName, defaultModelName)
      : selectedModelSelection?.type === 'model_group'
        ? null
        : resolveChatModelSelection(models, selectedModelName, defaultModelName);

  const handleSwitchModel = (target: ModelEntry) => {
    const next = selectionFromModel(target);
    clearQuotaExceeded();
    if (!next || !activeSessionId) return;
    void selectConversationModel(activeSessionId, next).catch(() => {
      // Switching failure is surfaced by the session model selector on next interaction.
    });
  };

  const handleRequestQuota = () => {
    openUsageDialog('requests');
  };

  return (
    <GenesisHighMultiplierGuard
      currentModel={currentModel}
      models={models}
      quota={quota}
      quotaErrorMessage={lastQuotaError?.message ?? null}
      dismissed={Boolean(dismissedSessions[sessionKey])}
      disabled={disabled}
      onSwitchModel={handleSwitchModel}
      onRequestQuota={handleRequestQuota}
      onDismiss={() => {
        clearQuotaExceeded();
        setDismissedSessions((prev) => ({ ...prev, [sessionKey]: true }));
      }}
    />
  );
}
