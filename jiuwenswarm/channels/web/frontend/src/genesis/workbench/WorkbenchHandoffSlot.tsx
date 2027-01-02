import { useTranslation } from 'react-i18next';
import { HandoffCard } from '../interaction';
import { useWorkbenchStore } from './useWorkbenchStore';
import type { WorkbenchApp } from './types';

export function WorkbenchHandoffSlot({ apps }: { apps: Map<string, WorkbenchApp> }) {
  const { t } = useTranslation();
  const active = useWorkbenchStore((s) => s.activeTabId);
  const run = useWorkbenchStore((s) => {
    const waiting = Object.values(s.automationRunByTab).filter((r) => r?.pendingApproval?.handoff);
    return waiting.find((r) => r.pendingApproval?.targetTabId === active || r.pendingApproval?.tabId === active)
      ?? waiting[0];
  });
  const tabs = useWorkbenchStore((s) => s.openTabs);
  const switchTab = useWorkbenchStore((s) => s.setActiveTabId);
  const resolve = useWorkbenchStore((s) => s.resolveTabApproval);
  const stop = useWorkbenchStore((s) => s.abortTabAutomation);
  const card = run?.pendingApproval;
  const handoff = card?.handoff;
  if (!run || !card || !handoff) return null;
  const target = tabs.find((tab) => tab.tabId === card.targetTabId);
  const canSwitch = target && active !== target.tabId;
  const phase = run.status === 'stopping' ? 'ending'
    : handoff.checking || handoff.stoppingUnconfirmed ? 'checking'
    : !target || canSwitch || target.hibernated ? 'unavailable' : 'waiting';
  const status = handoff.stoppingUnconfirmed || handoff.uncertain ? 'uncertain'
    : phase === 'ending' ? 'ending'
    : phase === 'checking' ? 'checking'
    : phase === 'unavailable' ? 'switchPage' : handoff.reason;
  const name = target?.appId && apps.get(target.appId)?.name;
  return (
    <HandoffCard
      title={t('workbenchHandoff.title')}
      key={card.runtimeApprovalId}
      targetLabel={name || t('workbenchHandoff.target')}
      instruction={t('workbenchHandoff.instruction')}
      status={t('workbenchHandoff.' + status)}
      verifyLabel={t('workbenchHandoff.verify')}
      endLabel={t(handoff.stoppingUnconfirmed ? 'workbenchHandoff.retryStop' : 'workbenchHandoff.end')}
      onEnd={() => stop(card.tabId)}
      reveal={canSwitch ? { label: t('workbenchHandoff.reveal'), onClick: () => switchTab(card.targetTabId) } : undefined}
      {...(phase === 'waiting' ? { phase, onVerify: () => void resolve(card.tabId, 'verify') } : { phase })}
    />
  );
}
