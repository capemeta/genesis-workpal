import { AlertTriangle, Clock, ShieldCheck } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchTurnOutcome } from './types';
import type { WorkbenchReviewNotice as WorkbenchReviewNoticeData, WorkbenchReviewNoticeReason } from './workbenchUxHelpers';

interface WorkbenchReviewNoticeProps {
  notice: WorkbenchReviewNoticeData;
  outcome?: WorkbenchTurnOutcome;
  historical?: boolean;
}

function formatReviewReason(
  t: ReturnType<typeof useTranslation>['t'],
  reason: WorkbenchReviewNoticeReason,
  partialCoverage?: WorkbenchReviewNoticeData['partialCoverage'],
): string {
  switch (reason) {
    case 'incomplete_turn':
      return t('workbenchReview.reason.incompleteTurn');
    case 'partial_coverage':
      if (partialCoverage && partialCoverage.expectedRows != null) {
        return t('workbenchReview.reason.partialCoverageTotal', {
          captured: partialCoverage.capturedRows,
          expected: partialCoverage.expectedRows,
        });
      }
      return t('workbenchReview.reason.partialCoverage', {
        captured: partialCoverage?.capturedRows ?? 0,
      });
    case 'visual_extract':
      return t('workbenchReview.reason.visualExtract');
    case 'step_error':
      return t('workbenchReview.reason.stepError');
    case 'ui_table_extract':
      return t('workbenchReview.reason.uiTableExtract');
    case 'form_written':
      return t('workbenchReview.reason.formWritten');
    case 'data_deliverable':
      return t('workbenchReview.reason.dataDeliverable');
    case 'numeric_summary':
      return t('workbenchReview.reason.numericSummary');
  }
}

export function WorkbenchReviewNotice({ notice, outcome, historical = false }: WorkbenchReviewNoticeProps) {
  const { t } = useTranslation();
  const isObservedLive =
    !historical &&
    notice.level === 'subtle' &&
    outcome === 'observed' &&
    (notice.primaryReason === 'data_deliverable' || notice.primaryReason === 'numeric_summary');
  const visualTone = historical
    ? 'history'
    : notice.level === 'caution'
      ? 'caution'
      : isObservedLive
        ? 'advisory'
        : 'subtle';
  const primaryText = historical
    ? t('workbenchReview.reason.historySnapshot')
    : isObservedLive
      ? t('workbenchReview.reason.observedLiveDeliverable')
      : formatReviewReason(t, notice.primaryReason, notice.partialCoverage);
  const secondaryReason = notice.reasons[1];
  const secondaryText = secondaryReason
    ? formatReviewReason(t, secondaryReason, notice.partialCoverage)
    : undefined;

  return (
    <div
      className={`gwb-review-notice gwb-review-notice--${visualTone}`}
      data-testid="workbench-review-notice"
      data-level={notice.level}
      data-tone={visualTone}
      data-reason={notice.primaryReason}
      role="note"
      title={secondaryText ? `${primaryText}；${secondaryText}` : primaryText}
    >
      <span className="gwb-review-notice__icon" aria-hidden="true">
        {visualTone === 'history' ? (
          <Clock size={12} />
        ) : visualTone === 'caution' || visualTone === 'advisory' ? (
          <AlertTriangle size={12} />
        ) : (
          <ShieldCheck size={11.5} />
        )}
      </span>
      <span className="gwb-review-notice__text">{primaryText}</span>
    </div>
  );
}
