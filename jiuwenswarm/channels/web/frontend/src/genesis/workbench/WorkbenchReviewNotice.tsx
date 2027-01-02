import { AlertTriangle, Clock, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchReviewNotice as WorkbenchReviewNoticeData, WorkbenchReviewNoticeReason } from './workbenchUxHelpers';

interface WorkbenchReviewNoticeProps {
  notice: WorkbenchReviewNoticeData;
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
      if (!partialCoverage) return t('workbenchCollection.partialUnknownRows');
      if (partialCoverage && partialCoverage.expectedRows != null) {
        return t('workbenchReview.reason.partialCoverageTotal', {
          captured: partialCoverage.capturedRows,
          expected: partialCoverage.expectedRows,
        });
      }
      return t('workbenchReview.reason.partialCoverage', {
        captured: partialCoverage.capturedRows,
      });
    case 'visual_extract':
      return t('workbenchReview.reason.visualExtract');
    case 'ui_table_extract':
      return t('workbenchReview.reason.uiTableExtract');
    case 'form_written':
      return t('workbenchReview.reason.formWritten');
    case 'data_deliverable':
    case 'numeric_summary':
      return t('workbenchCollection.reviewReminder');
  }
}

export function WorkbenchReviewNotice({ notice, historical = false }: WorkbenchReviewNoticeProps) {
  const { t } = useTranslation();
  const visualTone = historical ? 'history' : notice.level;
  const primaryText = historical
    ? t('workbenchReview.reason.historySnapshot')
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
        ) : visualTone === 'caution' ? (
          <AlertTriangle size={12} />
        ) : (
          <Info size={12} />
        )}
      </span>
      <span className="gwb-review-notice__text">{primaryText}</span>
    </div>
  );
}
