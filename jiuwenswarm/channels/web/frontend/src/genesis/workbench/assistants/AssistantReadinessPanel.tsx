/**
 * Readiness & Lifecycle rail panel (renders docked on wide screens and as a slide-out
 * drawer triggered by the compact top readiness bar on narrower laptop viewports).
 */

import { AlertTriangle, CheckCircle2, Clock, ShieldCheck, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  buildReadinessChecklist,
  isOwnLocalAppAssistant,
  mapReadinessCheckToTab,
} from './assistantUxHelpers';
import type { AssistantDetailPayload, AssistantTestTarget, AssistantWorkbenchTab } from './types';

interface AssistantReadinessPanelProps {
  detail: AssistantDetailPayload;
  testTarget: AssistantTestTarget;
  asDrawer?: boolean;
  onSelectTab?: (tab: AssistantWorkbenchTab) => void;
  onClose?: () => void;
}

export function AssistantReadinessPanel({
  detail,
  testTarget,
  asDrawer = false,
  onSelectTab,
  onClose,
}: AssistantReadinessPanelProps) {
  const { t } = useTranslation();
  const checks = buildReadinessChecklist(detail);
  const passedCount = checks.filter((c) => c.status === 'pass').length;
  const ownApp = isOwnLocalAppAssistant(detail.workspace);

  const lifecycleSteps: Array<{ labelKey: string; reached: boolean }> = [
    { labelKey: 'workbenchAssistants.lifecycle.draft', reached: true },
    { labelKey: 'workbenchAssistants.lifecycle.frozen', reached: detail.workspace.latest_revision_no > 0 },
    { labelKey: 'workbenchAssistants.lifecycle.tested', reached: detail.test_freshness.valid },
    {
      labelKey: 'workbenchAssistants.lifecycle.readyToDistribute',
      reached: detail.gates.share.eligible || detail.gates.submit_review.eligible,
    },
  ];

  return (
    <aside
      className={`aw-readiness${asDrawer ? ' aw-readiness--drawer' : ''}`}
      aria-label={t('workbenchAssistants.readiness.ariaLabel')}
    >
      <div className="aw-readiness__head">
        <div>
          <span className="aw-meta-label">{t('workbenchAssistants.readiness.eyebrow')}</span>
          <h3>
            {passedCount === checks.length
              ? t('workbenchAssistants.readiness.allReady')
              : t('workbenchAssistants.readiness.progress', { passed: passedCount, total: checks.length })}
          </h3>
        </div>
        {asDrawer && onClose && (
          <button
            type="button"
            className="aw-icon-btn"
            onClick={onClose}
            aria-label={t('common.close')}
          >
            <X size={16} aria-hidden />
          </button>
        )}
      </div>

      {ownApp && (
        <div className="aw-banner aw-banner--info">
          <ShieldCheck size={15} aria-hidden />
          <span>{t('workbenchAssistants.readiness.ownAppLocalOnly')}</span>
        </div>
      )}

      <ul className="aw-check-list">
        {checks.map((item) => (
          <li key={item.id}>
            <button
              type="button"
              className="aw-check-item aw-check-btn"
              onClick={() => onSelectTab?.(mapReadinessCheckToTab(item.id))}
            >
              <span className={`aw-check-item__icon aw-tone-${item.status === 'pass' ? 'safe' : item.status === 'blocked' ? 'danger' : 'warn'}`}>
                {item.status === 'pass' ? (
                  <CheckCircle2 size={15} aria-hidden />
                ) : item.status === 'blocked' ? (
                  <AlertTriangle size={15} aria-hidden />
                ) : (
                  <Clock size={15} aria-hidden />
                )}
              </span>
              <div className="aw-check-item__text">
                <strong>{t(item.labelKey)}</strong>
                <small>{t(item.detailKey)}</small>
              </div>
            </button>
          </li>
        ))}
      </ul>

      <div className="aw-divider" />

      <div className="aw-lifecycle">
        <span className="aw-meta-label">{t('workbenchAssistants.lifecycle.title')}</span>
        <ol className="aw-lifecycle__steps">
          {lifecycleSteps.map((step) => (
            <li key={step.labelKey} className={step.reached ? 'is-reached' : ''}>
              {step.reached ? <CheckCircle2 size={14} aria-hidden /> : <Clock size={14} aria-hidden />}
              <span>{t(step.labelKey)}</span>
            </li>
          ))}
        </ol>
      </div>

      <div className="aw-divider" />

      <div className="aw-readiness__meta">
        <div>
          <span>{t('workbenchAssistants.readiness.currentTarget')}</span>
          <strong>{t(`workbenchAssistants.testTargets.${testTarget}`)}</strong>
        </div>
        <div>
          <span>{t('workbenchAssistants.readiness.editVersion')}</span>
          <strong className="aw-tabular">v{detail.workspace.edit_version}</strong>
        </div>
        <div>
          <span>{t('workbenchAssistants.readiness.latestRevision')}</span>
          <strong className="aw-tabular">
            {detail.workspace.latest_revision_no > 0 ? `r${detail.workspace.latest_revision_no}` : '—'}
          </strong>
        </div>
      </div>
    </aside>
  );
}
