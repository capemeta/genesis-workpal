import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowRight, ArrowUpRight, CheckCircle2, Play, ShieldCheck, Sparkles, Workflow } from 'lucide-react';
import type { WorkbenchFlowProposal } from './types';
import { dispatchOpenWorkflowsStudio } from './workbenchBridgeEvents';
import { automationStopReason, executeCallableFlowProposal, type CallableFlowProposalExecResult } from './workbenchApi';

export function FlowProposalCard({
  proposal,
  sessionId,
  agentId,
  mode,
  disabled,
  expectedOrigin,
}: {
  proposal: WorkbenchFlowProposal;
  sessionId: string;
  agentId: string;
  mode: 'read_only' | 'guided_auto';
  disabled: boolean;
  expectedOrigin?: string;
}) {
  const { t } = useTranslation();
  const [runningMode, setRunningMode] = useState<'sample_trial' | 'execute' | null>(null);
  const [result, setResult] = useState<CallableFlowProposalExecResult | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isBatch = proposal.mode === 'batch_from_dataset';
  const busy = disabled || runningMode !== null;

  const runProposal = async (executionMode: 'sample_trial' | 'execute') => {
    if (busy || !sessionId) return;
    setRunningMode(executionMode);
    setErrorMsg(null);
    try {
      const res = await executeCallableFlowProposal({
        wb_session_id: sessionId,
        proposal_id: proposal.proposal_id,
        agent_id: agentId,
        mode,
        execution_mode: executionMode,
        sample_limit: 3,
        tab_id: proposal.tab_id,
        expected_origin: expectedOrigin,
      });
      setResult(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : t('workbenchProposal.execFailed'));
    } finally {
      setRunningMode(null);
    }
  };

  return (
    <section
      className="gwb-flow-proposal"
      data-testid={`workbench-flow-proposal-${proposal.proposal_id}`}
    >
      <header className="gwb-flow-proposal__head">
        <span className="gwb-flow-proposal__icon" aria-hidden="true">
          <Sparkles size={13} />
        </span>
        <div className="gwb-flow-proposal__titles">
          <strong>
            {isBatch
              ? t('workbenchProposal.batchTitle', {
                  count: proposal.source_row_count,
                  app: proposal.app_name || proposal.app_id,
                  flow: proposal.flow_name,
                })
              : t('workbenchProposal.singleTitle', {
                  app: proposal.app_name || proposal.app_id,
                  flow: proposal.flow_name,
                })}
          </strong>
          {isBatch && proposal.source_app_name ? (
            <small>
              {t('workbenchProposal.sourceHint', {
                source: proposal.source_app_name,
                count: proposal.source_row_count,
              })}
            </small>
          ) : null}
        </div>
      </header>

      {isBatch && proposal.mapping_display.length > 0 ? (
        <div className="gwb-flow-proposal__mappings">
          <span className="gwb-flow-proposal__label">{t('workbenchProposal.mappingLabel')}</span>
          <div className="gwb-flow-proposal__chips">
            {proposal.mapping_display.map((m) => (
              <span key={m.target_ref} className="gwb-flow-proposal__chip">
                <span>{m.source_column}</span>
                <ArrowRight size={11} aria-hidden="true" />
                <strong>{m.target_label}</strong>
              </span>
            ))}
          </div>
        </div>
      ) : null}

      {!isBatch && proposal.input_display.length > 0 ? (
        <div className="gwb-flow-proposal__mappings">
          <span className="gwb-flow-proposal__label">{t('workbenchProposal.inputsLabel')}</span>
          <div className="gwb-flow-proposal__chips">
            {proposal.input_display.map((item) => (
              <span key={item.ref} className="gwb-flow-proposal__chip">
                <span>{item.label}</span>
                <strong>{item.value_preview}</strong>
              </span>
            ))}
          </div>
        </div>
      ) : null}

      {proposal.sample_preview.length > 0 ? (
        <details className="gwb-flow-proposal__samples">
          <summary>{t('workbenchProposal.previewSummary', { count: proposal.sample_preview.length })}</summary>
          <ul>
            {proposal.sample_preview.map((row, idx) => (
              <li key={idx}>
                {Object.entries(row)
                  .map(([k, v]) => `${k}: ${v || '—'}`)
                  .join(' · ')}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      <div className="gwb-flow-proposal__guard">
        <ShieldCheck size={12} aria-hidden="true" />
        <span>{t('workbenchProposal.guardNote')}</span>
      </div>

      <div className="gwb-flow-proposal__actions">
        {isBatch ? (
          <>
            <button
              type="button"
              className="gwb-btn-secondary gwb-btn-sm"
              disabled={busy}
              data-testid={`workbench-proposal-trial-${proposal.proposal_id}`}
              onClick={() => void runProposal('sample_trial')}
            >
              <Play size={11.5} aria-hidden="true" />
              <span>
                {runningMode === 'sample_trial'
                  ? t('workbenchProposal.running')
                  : t('workbenchProposal.trialFirst3')}
              </span>
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-btn-sm"
              disabled={busy}
              data-testid={`workbench-proposal-exec-${proposal.proposal_id}`}
              onClick={() => void runProposal('execute')}
            >
              <Play size={11.5} aria-hidden="true" />
              <span>
                {runningMode === 'execute'
                  ? t('workbenchProposal.running')
                  : t('workbenchProposal.confirmBatch', { count: proposal.source_row_count })}
              </span>
            </button>
          </>
        ) : (
          <button
            type="button"
            className="gwb-btn-primary gwb-btn-sm"
            disabled={busy}
            data-testid={`workbench-proposal-exec-${proposal.proposal_id}`}
            onClick={() => void runProposal('execute')}
          >
            <Play size={11.5} aria-hidden="true" />
            <span>
              {runningMode === 'execute'
                ? t('workbenchProposal.running')
                : t('workbenchProposal.confirmSingle')}
            </span>
          </button>
        )}
        <button
          type="button"
          className="gwb-portal-jump-btn"
          disabled={runningMode !== null}
          onClick={() => dispatchOpenWorkflowsStudio({ appId: proposal.app_id, taskId: proposal.task_id })}
        >
          <Workflow size={12} className="gwb-portal-jump-btn__icon" aria-hidden="true" />
          <span>{t('workbenchSkills.openStudio')}</span>
          <ArrowUpRight size={12} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden="true" />
        </button>
      </div>

      {errorMsg ? (
        <div className="gwb-automation-row__status is-warn" role="alert">
          <span>{errorMsg}</span>
        </div>
      ) : null}

      {result ? (
        <div
          className={`gwb-automation-row__status ${result.ok && result.status === 'completed' ? 'is-ok' : 'is-warn'}`}
          role="status"
          data-testid={`workbench-proposal-result-${proposal.proposal_id}`}
        >
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            {result.ok && result.status === 'completed' ? <CheckCircle2 size={13} aria-hidden="true" /> : null}
            {result.waiting_human
              ? result.human_instruction || t('workbenchSkills.quickRunWaitingHuman')
              : result.ok && result.status === 'completed'
                ? t('workbenchProposal.execDone', {
                    succeeded: result.succeeded_rows,
                    total: result.processed_rows,
                  })
                : t('workbenchProposal.execRestricted', {
                    succeeded: result.succeeded_rows,
                    failed: result.failed_rows,
                    notStarted: result.not_started ?? Math.max(0, result.total_rows - result.processed_rows),
                    reason: automationStopReason(result.stop_reason || result.status || 'WORKBENCH_WRITE_CONFIRMATION_REQUIRED'),
                  })}
          </span>
        </div>
      ) : null}
    </section>
  );
}
