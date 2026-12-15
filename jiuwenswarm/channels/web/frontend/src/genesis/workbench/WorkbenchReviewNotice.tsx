import { AlertTriangle, ShieldCheck } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchReviewNotice as WorkbenchReviewNoticeData, WorkbenchReviewNoticeReason } from './workbenchUxHelpers';

interface WorkbenchReviewNoticeProps {
  notice: WorkbenchReviewNoticeData;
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

export function WorkbenchReviewNotice({ notice }: WorkbenchReviewNoticeProps) {
  const { t } = useTranslation();
  const primaryText = formatReviewReason(t, notice.primaryReason, notice.partialCoverage);
  const secondaryReason = notice.reasons[1];
  const secondaryText = secondaryReason
    ? formatReviewReason(t, secondaryReason, notice.partialCoverage)
    : undefined;

  return (
    <div
      className={`gwb-review-notice gwb-review-notice--${notice.level}`}
      data-testid="workbench-review-notice"
      data-level={notice.level}
      data-reason={notice.primaryReason}
      role="note"
      title={secondaryText ? `${primaryText}；${secondaryText}` : primaryText}
    >
      <span className="gwb-review-notice__icon" aria-hidden="true">
        {notice.level === 'caution' ? <AlertTriangle size={12} /> : <ShieldCheck size={11.5} />}
      </span>
      <span className="gwb-review-notice__text">{primaryText}</span>
    </div>
  );
}
