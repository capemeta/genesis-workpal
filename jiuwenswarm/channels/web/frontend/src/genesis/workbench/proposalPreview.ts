import type { CallableFlowProposalPreview, ProposalStudioTarget, TaskDraft } from './workbenchApi';
import type { WorkbenchFlowProposal } from './types';

export const TRIAL_LIMIT = 3;

export function proposalPreview(receipt: CallableFlowProposalPreview, proposal: WorkbenchFlowProposal) {
  const batch = proposal.mode === 'batch_from_dataset';
  const total = batch ? proposal.source_row_count : 1;
  const failed = receipt?.mapping_failed_rows;
  const indices = receipt?.mapping_failed_indices;
  const trial = Math.min(TRIAL_LIMIT, total);
  if (
    !Number.isSafeInteger(total) || total < 1 || !receipt || receipt.proposal_id !== proposal.proposal_id ||
    receipt.mode !== proposal.mode || receipt.execution_mode !== 'dry_run' || receipt.ok !== false ||
    receipt.processed_rows !== 0 || receipt.succeeded_rows !== 0 || receipt.total_rows !== total ||
    !Number.isSafeInteger(failed) || failed < 0 || failed > total ||
    !Array.isArray(indices) || indices.length !== Math.min(20, failed) ||
    indices.some((n, i) => !Number.isSafeInteger(n) || n < 1 || n > total || (i > 0 && n <= indices[i - 1]))
  ) return null;

  const truncated = indices.length < failed;
  const legacy = [
    receipt.available_actions, receipt.execution_blocker, receipt.dispatched_rows, receipt.mapping_checked_rows,
    receipt.proposed_trial_rows, receipt.mapping_valid, receipt.mapping_indices_truncated, receipt.missing_required_refs,
  ].every(value => value === undefined);
  if (!legacy && (
    !Array.isArray(receipt.available_actions) || receipt.available_actions.length !== 1 ||
    receipt.available_actions[0] !== 'check_mapping' || receipt.execution_blocker !== 'preview_only' ||
    receipt.mapping_checked_rows !== total || receipt.proposed_trial_rows !== trial || receipt.dispatched_rows !== 0 ||
    receipt.mapping_valid !== (failed === 0) || receipt.mapping_indices_truncated !== truncated ||
    !Array.isArray(receipt.missing_required_refs) || receipt.missing_required_refs.some(ref => typeof ref !== 'string')
  )) return null;

  const target = receipt.studio_target;
  const canLocate = !legacy && target && target.app_id === proposal.app_id && target.tab_id === proposal.tab_id &&
    target.task_id === proposal.task_id && target.draft_id === proposal.draft_id &&
    !!target.agent_id && !!target.task_id && !!target.draft_id && !!target.definition_digest &&
    Number.isSafeInteger(target.revision) && target.revision > 0;
  const labels = new Map(batch
    ? proposal.mapping_display.map(m => [m.target_ref, m.target_label] as const)
    : proposal.input_display.map(item => [item.ref, item.label] as const));
  return {
    total, trial, failed, indices, truncated,
    missing: legacy ? [] : (receipt.missing_required_refs ?? []).map(ref => labels.get(ref) || ref),
    target: canLocate ? target : undefined,
  };
}

export function proposalDraft(
  target: ProposalStudioTarget,
  context: { appId?: string; tabId?: string; agent?: string; mode?: string },
  drafts: TaskDraft[],
) {
  if (context.appId !== target.app_id || context.tabId !== target.tab_id ||
      context.agent !== target.agent_id || context.mode !== 'guided_auto') return null;
  return drafts.find(draft => draft.draft_id === target.draft_id && draft.editable && !draft.pending &&
    (draft.purpose === 'automation' || draft.definition.purpose === 'automation') &&
    draft.summary.ai_callable !== false && draft.definition.policy?.ai_callable !== false &&
    draft.flow_ref.task_id === target.task_id && draft.flow_ref.revision === target.revision &&
    draft.flow_ref.definition_digest === target.definition_digest) ?? null;
}
