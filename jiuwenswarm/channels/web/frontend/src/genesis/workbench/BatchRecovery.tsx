import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { InteractionCard } from '../interaction';
import { canSubmitRowResolution } from './automationAdmission';
import type { AutomationHistoryResult, AutomationLedgerQueryResult, AutomationRunResult } from './workbenchApi';

type BatchHistoryProps = {
  runs: NonNullable<AutomationHistoryResult['batch_runs']>;
  disabled: boolean;
  onOpen: (runId: string) => void;
};

export function BatchHistory({ runs, disabled, onOpen }: BatchHistoryProps) {
  const { t } = useTranslation();
  if (!runs.length) return null;
  return (
    <div className="wfs-field">
      <strong>{t('workbenchFlow.studio.recentBatches')}</strong>
      {runs.map(run => (
        <button
          key={run.run_id}
          type="button"
          className="aw-btn aw-btn--secondary"
          data-testid={`workbench-batch-${run.run_id}`}
          disabled={disabled}
          onClick={() => onOpen(run.run_id)}
        >
          {new Date(run.updated_at).toLocaleString()} · {run.run_id} ·{' '}
          {t(run.execution_mode === 'execute' ? 'workbenchFlow.studio.executeFullBtn' : 'workbenchFlow.studio.sampleTrialBtn')} ·{' '}
          {t(`workbenchFlow.studio.batchStatus.${run.status}`)}
        </button>
      ))}
    </div>
  );
}

type RecoveryProps = {
  result: AutomationRunResult;
  ledger?: AutomationLedgerQueryResult;
  disabled: boolean;
  onRefresh: () => void;
  onResume: () => void;
};

export function BatchRecovery({ result, ledger, disabled, onRefresh, onResume }: RecoveryProps) {
  const { t } = useTranslation();
  const human = result.status === 'waiting_human';
  const interrupted = result.interrupted_purchase === true;
  if (!human && !interrupted && result.status !== 'paused') return null;
  const pending = result.counters.unknown_outcome > 0 || Boolean(ledger?.counts.pending);
  const consistent = Boolean(ledger);
  const ready = interrupted || (consistent && !pending && (!human || Boolean(result.checkpoint_id)));
  const hint = interrupted ? 'interruptedBatch' : pending ? 'verifyBeforeResume' :
    !consistent ? 'refreshBeforeResume' : human ? 'checkpointHint' : 'resumeHint';
  return (
    <InteractionCard
      title={t(human ? 'workbenchFlow.studio.humanTakeoverBannerTitle' : 'workbenchFlow.studio.batchRecovery')}
      status={t(`workbenchFlow.studio.${hint}`)}
      actions={
        <>
          <button type="button" disabled={disabled} onClick={onRefresh}>
            {t('workbenchFlow.studio.refreshRunBtn')}
          </button>
          <button
            type="button"
            className="wp-interaction-primary"
            data-testid={human ? 'workbench-human-continue-btn' : 'workbench-batch-resume'}
            disabled={disabled || !ready}
            onClick={onResume}
          >
            {t(human ? 'workbenchFlow.studio.humanContinueBtn' : 'workbenchFlow.studio.resumeRunBtn')}
          </button>
        </>
      }
    >
      <p>{result.run_id}{human && result.checkpoint_id ? ` · ${result.checkpoint_id}` : ''}</p>
      {human && <p>{result.human_instruction}</p>}
    </InteractionCard>
  );
}

type ResolutionProps = {
  disabled: boolean;
  onResolve: (decision: 'mark_succeeded' | 'retry_once', evidence: string) => void;
};

export function UnknownOutcome({ disabled, onResolve }: ResolutionProps) {
  const { t } = useTranslation();
  const [evidence, setEvidence] = useState('');
  const blocked = disabled || !canSubmitRowResolution(evidence);
  return (
    <>
      <input
        type="text"
        maxLength={128}
        autoComplete="off"
        disabled={disabled}
        className="aw-input"
        aria-label={t('workbenchFlow.studio.resolveEvidenceLabel')}
        placeholder={t('workbenchFlow.studio.resolveEvidencePlaceholder')}
        value={evidence}
        onChange={event => setEvidence(event.target.value)}
      />
      <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm" disabled={blocked}
        onClick={() => onResolve('mark_succeeded', evidence.trim())}>
        {t('workbenchFlow.studio.resolveMarkDoneBtn')}
      </button>
      <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm" disabled={blocked}
        onClick={() => onResolve('retry_once', evidence.trim())}>
        {t('workbenchFlow.studio.resolveAllowRetryBtn')}
      </button>
    </>
  );
}
