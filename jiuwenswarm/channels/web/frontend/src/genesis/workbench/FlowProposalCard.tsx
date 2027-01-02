import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowRight, ArrowUpRight, ListChecks, ShieldCheck, Sparkles, Workflow } from 'lucide-react';
import type { WorkbenchFlowProposal } from './types';
import { dispatchOpenWorkflowsStudio } from './workbenchBridgeEvents';
import { previewCallableFlowProposal } from './workbenchApi';
import { proposalPreview, TRIAL_LIMIT } from './proposalPreview';

export function FlowProposalCard({
  proposal,
  sessionId,
  agentId,
  mode,
  disabled,
  historical = false,
  expectedOrigin,
}: {
  proposal: WorkbenchFlowProposal;
  sessionId: string;
  agentId: string;
  mode: 'read_only' | 'guided_auto';
  disabled: boolean;
  historical?: boolean;
  expectedOrigin?: string;
}) {
  const { t } = useTranslation();
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<ReturnType<typeof proposalPreview>>(null);
  const [error, setError] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  const isBatch = proposal.mode === 'batch_from_dataset';
  const busy = disabled || checking;
  const legacy = proposal.available_actions === undefined && proposal.execution_blocker === undefined;
  const supportsCheck = legacy || (proposal.execution_blocker === 'preview_only' &&
    Array.isArray(proposal.available_actions) && proposal.available_actions.includes('check_mapping'));
  const canCheck = supportsCheck && !historical && mode === 'guided_auto' && !!sessionId && !!agentId && !!expectedOrigin;
  const target = result?.target?.agent_id === agentId ? result?.target : undefined;
  const checkMapping = async () => {
    if (busy || !canCheck || pending.current || mode !== 'guided_auto') return;
    const controller = new AbortController();
    pending.current = controller;
    setChecking(true);
    setResult(null);
    setError(false);
    try {
      const receipt = await previewCallableFlowProposal({
        wb_session_id: sessionId,
        proposal_id: proposal.proposal_id,
        agent_id: agentId,
        mode,
        sample_limit: TRIAL_LIMIT,
        tab_id: proposal.tab_id,
        expected_origin: expectedOrigin,
      }, controller.signal);
      if (controller.signal.aborted) return;
      const preview = proposalPreview(receipt, proposal);
      setResult(preview);
      setError(!preview);
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setChecking(false);
    }
  };

  return (
    <section
      className="gwb-flow-proposal"
      aria-busy={checking}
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

      {canCheck ? (
        <div className="gwb-flow-proposal__actions">
          <button
            type="button"
            className="gwb-btn-primary gwb-btn-sm"
            disabled={busy}
            data-testid={`workbench-proposal-check-${proposal.proposal_id}`}
            aria-busy={checking}
            onClick={() => void checkMapping()}
          >
            <ListChecks size={13} aria-hidden="true" />
            {t(checking ? 'workbenchProposal.checking' : 'workbenchProposal.checkMapping')}
          </button>
          {target && (
            <button
              type="button"
              className="gwb-portal-jump-btn"
              disabled={busy}
              onClick={() => dispatchOpenWorkflowsStudio({ appId: target.app_id, proposalTarget: target })}
            >
              <Workflow size={12} className="gwb-portal-jump-btn__icon" aria-hidden="true" />
              {t('workbenchProposal.locateDraft')}
              <ArrowUpRight size={12} aria-hidden="true" />
            </button>
          )}
        </div>
      ) : (
        <small>{t(historical ? 'workbenchProposal.history' :
          mode === 'read_only' ? 'workbenchProposal.readOnly' : 'workbenchProposal.reselect')}</small>
      )}

      {error && <div role="alert">{t('workbenchProposal.checkFailed')}</div>}
      {result && (
        <div
          className="gwb-flow-proposal__report"
          role="status"
          data-testid={`workbench-proposal-result-${proposal.proposal_id}`}
        >
          <strong>{t(result.failed ? 'workbenchProposal.missing' : 'workbenchProposal.requiredPresent')}</strong>
          <div>{t('workbenchProposal.coverage', { total: result.total, failed: result.failed })}</div>
          {isBatch && <div>{t('workbenchProposal.trialScope', { rows: result.trial })}</div>}
          {result.missing.length > 0 && <div>{t('workbenchProposal.fields', { fields: result.missing.join(', ') })}</div>}
          {isBatch && result.failed > 0 && (
            <div>{t(result.truncated ? 'workbenchProposal.firstRows' : 'workbenchProposal.rows',
              { rows: result.indices.join(', '), shown: result.indices.length })}</div>
          )}
          {result.failed > 0 && <div>{t('workbenchProposal.correct')}</div>}
          {!target && <div>{t('workbenchProposal.reselect')}</div>}
        </div>
      )}
    </section>
  );
}
