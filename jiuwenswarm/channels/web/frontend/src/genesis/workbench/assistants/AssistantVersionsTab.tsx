/**
 * Versions Tab: immutable revision timeline, structured diff viewer, and permission-checked rollback.
 */

import { GitCompare, History, Lock, Undo2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { AssistantDetailPayload, RevisionDiffPayload } from './types';

interface AssistantVersionsTabProps {
  detail: AssistantDetailPayload;
  diffPayload: RevisionDiffPayload | null;
  canEdit: boolean;
  saving: boolean;
  onCompare: (fromRev: number, toRev: number) => Promise<unknown>;
  onRollback: (targetRev: number) => Promise<unknown>;
}

export function AssistantVersionsTab({
  detail,
  diffPayload,
  canEdit,
  saving,
  onCompare,
  onRollback,
}: AssistantVersionsTabProps) {
  const { t } = useTranslation();
  const revisions = detail.revisions;
  const latestNo = detail.workspace.latest_revision_no;

  return (
    <div className="aw-stack">
      <div className="aw-banner aw-banner--info">
        <Lock size={15} aria-hidden />
        <span>{t('workbenchAssistants.versions.immutabilityNotice')}</span>
      </div>

      <section className="aw-card">
        <header className="aw-card__head">
          <h3>
            <History size={16} aria-hidden />
            {t('workbenchAssistants.versions.historyTitle')}
          </h3>
          <span className="aw-pill aw-pill--neutral aw-tabular">
            {t('workbenchAssistants.versions.count', { count: revisions.length })}
          </span>
        </header>

        {revisions.length === 0 ? (
          <p className="aw-muted">{t('workbenchAssistants.versions.empty')}</p>
        ) : (
          <ul className="aw-item-list">
            {revisions.map((rev, idx) => {
              const prevRev = revisions[idx + 1];
              const isLatest = rev.revision_no === latestNo;
              return (
                <li key={rev.revision_no} className="aw-item-row aw-item-row--wrap">
                  <div className="aw-item-row__main">
                    <div className="aw-inline-status">
                      <strong className="aw-tabular">r{rev.revision_no}</strong>
                      {isLatest && (
                        <span className="aw-pill aw-pill--safe">
                          {t('workbenchAssistants.versions.latestTag')}
                        </span>
                      )}
                      {rev.frozen_for_submission && (
                        <span className="aw-pill aw-pill--warn">
                          <Lock size={10} aria-hidden />
                          {t('workbenchAssistants.versions.frozenCandidate')}
                        </span>
                      )}
                    </div>
                    <small>
                      {rev.created_at}
                      {rev.note ? ` · ${rev.note}` : ''}
                    </small>
                    <small className="aw-mono">
                      {t('workbenchAssistants.versions.digestLabel')}: {rev.content_digest.slice(0, 12)} ·{' '}
                      {t('workbenchAssistants.versions.semanticLabel')}: {rev.execution_semantic_digest.slice(0, 12)}
                    </small>
                  </div>
                  <div className="aw-row-actions">
                    {prevRev && (
                      <button
                        type="button"
                        className="aw-btn aw-btn--secondary"
                        onClick={() => void onCompare(prevRev.revision_no, rev.revision_no)}
                      >
                        <GitCompare size={13} aria-hidden />
                        {t('workbenchAssistants.versions.comparePrev', { prev: prevRev.revision_no })}
                      </button>
                    )}
                    {canEdit && !isLatest && (
                      <button
                        type="button"
                        className="aw-btn aw-btn--secondary"
                        disabled={saving}
                        onClick={() => void onRollback(rev.revision_no)}
                      >
                        <Undo2 size={13} aria-hidden />
                        {t('workbenchAssistants.versions.rollbackToDraft')}
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {diffPayload && (
        <section className="aw-card">
          <header className="aw-card__head">
            <h3>
              <GitCompare size={16} aria-hidden />
              {t('workbenchAssistants.versions.diffTitle', {
                from: diffPayload.from_revision,
                to: diffPayload.to_revision,
              })}
            </h3>
            <span className={`aw-pill aw-pill--${diffPayload.semantic_changed ? 'warn' : 'safe'}`}>
              {diffPayload.semantic_changed
                ? t('workbenchAssistants.versions.semanticChanged')
                : t('workbenchAssistants.versions.metadataOnly')}
            </span>
          </header>

          {diffPayload.changes.length === 0 ? (
            <p className="aw-muted">{t('workbenchAssistants.versions.noChanges')}</p>
          ) : (
            <ul className="aw-diff-list">
              {diffPayload.changes.map((chg, idx) => (
                <li key={idx} className={`aw-diff-item aw-diff-item--${String(chg.kind ?? 'modified')}`}>
                  <span className="aw-mono">
                    {chg.kind === 'added' ? '+' : chg.kind === 'removed' ? '-' : '~'}
                  </span>
                  <span>
                    <strong>{String(chg.section ?? '')}</strong>
                    {chg.key ? ` · ${String(chg.key)}` : chg.field ? ` · ${String(chg.field)}` : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
