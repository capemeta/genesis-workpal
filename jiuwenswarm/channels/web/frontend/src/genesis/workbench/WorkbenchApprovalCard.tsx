import { ShieldAlert } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchPendingApproval } from './types';

interface WorkbenchApprovalCardProps {
  approval: WorkbenchPendingApproval;
  tabUrl: string;
  inset?: boolean;
  onResolve: (decision: 'manual_done' | 'approve_once' | 'abort') => void;
}

const MAX_PREVIEW_FIELDS = 4;

export function WorkbenchApprovalCard({
  approval,
  tabUrl,
  inset = true,
  onResolve,
}: WorkbenchApprovalCardProps) {
  const { t } = useTranslation();
  const fillItems = Array.isArray(approval.action?.fill_items)
    ? approval.action.fill_items.filter((item) => (item.label || item.field_id || '').trim() || (item.value || '').trim())
    : [];
  const visibleFields = fillItems.slice(0, MAX_PREVIEW_FIELDS);
  const remainingCount = Math.max(0, fillItems.length - visibleFields.length);

  return (
    <div
      className={`gwb-ai-approval-card${inset ? ' gwb-ai-approval-card--inset' : ''}`}
      role="alertdialog"
      aria-label={t('workbenchReview.approval.ariaLabel')}
      data-testid="workbench-approval-card"
    >
      <div className="gwb-ai-approval-card__head">
        <ShieldAlert size={14} aria-hidden="true" />
        <span>{t('workbenchReview.approval.title')}</span>
      </div>
      <div className="gwb-ai-approval-card__guide">
        {t('workbenchReview.approval.verifyGuide')}
      </div>
      <div className="gwb-ai-approval-card__detail">
        <div>
          <strong>{t('workbenchReview.approval.targetLabel')}</strong>「{approval.targetText}」
        </div>
        <div className="gwb-ai-approval-card__url">
          <strong>{t('workbenchReview.approval.pageLabel')}</strong>
          {approval.pageUrl || tabUrl}
        </div>
        <div>
          <strong>{t('workbenchReview.approval.reasonLabel')}</strong>
          {approval.reason}
        </div>
      </div>
      {visibleFields.length > 0 ? (
        <div className="gwb-ai-approval-card__fields" data-testid="workbench-approval-fields">
          <div className="gwb-ai-approval-card__fields-label">
            {t('workbenchReview.approval.fieldsLabel', { count: fillItems.length })}
          </div>
          <div className="gwb-ai-approval-card__fields-list">
            {visibleFields.map((item, idx) => (
              <div key={item.field_id || `${item.label}-${idx}`} className="gwb-ai-approval-card__field-row">
                <span className="gwb-ai-approval-card__field-k">{item.label || item.field_id}</span>
                <span className="gwb-ai-approval-card__field-v">{item.value}</span>
              </div>
            ))}
          </div>
          {remainingCount > 0 ? (
            <div className="gwb-ai-approval-card__fields-more">
              {t('workbenchReview.approval.fieldsMore', { count: remainingCount })}
            </div>
          ) : null}
        </div>
      ) : null}
      <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
        <button
          type="button"
          className="gwb-btn-secondary gwb-btn-sm"
          onClick={() => onResolve('manual_done')}
        >
          {t('workbenchReview.approval.manualDone')}
        </button>
        <button
          type="button"
          className="gwb-btn-primary gwb-btn-sm"
          onClick={() => onResolve('approve_once')}
        >
          {t('workbenchReview.approval.approveOnce')}
        </button>
        <button
          type="button"
          className="gwb-btn-secondary gwb-btn-sm"
          onClick={() => onResolve('abort')}
        >
          {t('workbenchReview.approval.abort')}
        </button>
      </div>
    </div>
  );
}
