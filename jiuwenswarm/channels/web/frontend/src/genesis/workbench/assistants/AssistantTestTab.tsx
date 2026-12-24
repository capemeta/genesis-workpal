/**
 * Test Tab: target selector, auto-synthesized baseline security cases + custom user cases,
 * regression execution, freshness indicator, and run receipt history.
 */

import { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  FlaskConical,
  History,
  Lock,
  Play,
  Plus,
  Trash2,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { sanitizeKebabKey } from './assistantUxHelpers';
import type {
  AssistantCaseResult,
  AssistantDetailPayload,
  AssistantTestCase,
  AssistantTestSuite,
  AssistantTestTarget,
} from './types';

interface AssistantTestTabProps {
  detail: AssistantDetailPayload;
  testTarget: AssistantTestTarget;
  canEdit: boolean;
  canEnterpriseStaging: boolean;
  running: boolean;
  saving: boolean;
  onChangeTarget: (target: AssistantTestTarget) => Promise<void>;
  onSaveSuite: (suite: AssistantTestSuite) => Promise<unknown>;
  onRunTests: (revisionNo?: number) => Promise<unknown>;
}

export function AssistantTestTab({
  detail,
  testTarget,
  canEdit,
  canEnterpriseStaging,
  running,
  saving,
  onChangeTarget,
  onSaveSuite,
  onRunTests,
}: AssistantTestTabProps) {
  const { t } = useTranslation();
  const [newTitle, setNewTitle] = useState('');
  const [newCategory, setNewCategory] = useState<'positive' | 'negative' | 'boundary'>('positive');
  const latestRev = detail.revisions[0] ?? null;
  const latestMatchingReceipt = detail.receipts.find(
    (r) => latestRev && r.revision_no === latestRev.revision_no && r.test_target === testTarget,
  );
  const resultByCaseId = new Map<string, AssistantCaseResult>(
    (latestMatchingReceipt?.case_results ?? []).map((r) => [r.case_id, r]),
  );

  const handleAddUserCase = async () => {
    const title = newTitle.trim();
    if (!title) return;
    const firstTaskKey = detail.workspace.draft_body.tasks[0]?.task_key ?? 'default-task';
    const userCases = detail.effective_test_suite.cases.filter((c) => c.origin === 'user_authored');
    const newCase: AssistantTestCase = {
      case_id: sanitizeKebabKey(`case-${Date.now().toString(36).slice(-5)}`),
      title,
      category: newCategory,
      origin: 'user_authored',
      task_key: firstTaskKey,
      inputs: {},
      expectations: {
        verdict: newCategory === 'positive' ? 'pass' : 'incomplete',
      },
    };
    await onSaveSuite({ schema_version: 1, cases: [...userCases, newCase] });
    setNewTitle('');
  };

  const handleDeleteUserCase = async (caseId: string) => {
    const userCases = detail.effective_test_suite.cases.filter(
      (c) => c.origin === 'user_authored' && c.case_id !== caseId,
    );
    await onSaveSuite({ schema_version: 1, cases: userCases });
  };

  const isGeneral = detail.workspace.draft_body.scope === 'general';

  return (
    <div className="aw-stack">
      <div className="aw-banner aw-banner--info">
        <FlaskConical size={15} aria-hidden />
        <span>
          {latestRev
            ? t('workbenchAssistants.test.scopeNotice', { rev: latestRev.revision_no })
            : t('workbenchAssistants.test.freezeFirstNotice')}
        </span>
      </div>

      {/* Test target & run trigger */}
      <section className="aw-card">
        <header className="aw-card__head">
          <h3>{t('workbenchAssistants.test.targetTitle')}</h3>
          <span className={`aw-pill aw-pill--${detail.test_freshness.valid ? 'safe' : detail.test_freshness.status === 'failed' ? 'danger' : 'warn'}`}>
            {t(`workbenchAssistants.freshness.${detail.test_freshness.status}`)}
          </span>
        </header>

        <div className="aw-inline-adder">
          <select
            aria-label={t('workbenchAssistants.test.targetTitle')}
            value={testTarget}
            onChange={(e) => void onChangeTarget(e.target.value as AssistantTestTarget)}
          >
            <option value="local_fixture">{t('workbenchAssistants.testTargets.local_fixture')}</option>
            <option value="page_readonly">{t('workbenchAssistants.testTargets.page_readonly')}</option>
            <option value="enterprise_staging" disabled={!canEnterpriseStaging || isGeneral}>
              {t('workbenchAssistants.testTargets.enterprise_staging')}
            </option>
          </select>
          <button
            type="button"
            className="aw-btn aw-btn--primary"
            disabled={!latestRev || running}
            onClick={() => void onRunTests(latestRev?.revision_no)}
          >
            <Play size={14} aria-hidden />
            {running ? t('workbenchAssistants.test.running') : t('workbenchAssistants.test.runAll')}
          </button>
        </div>

        {detail.has_unfrozen_changes && latestRev && (
          <div className="aw-banner aw-banner--warn">
            <AlertTriangle size={15} aria-hidden />
            <span>{t('workbenchAssistants.test.unfrozenChangesWarning', { rev: latestRev.revision_no })}</span>
          </div>
        )}

        {detail.test_freshness.inherited_from_rename && (
          <div className="aw-banner aw-banner--safe">
            <CheckCircle2 size={15} aria-hidden />
            <span>{t('workbenchAssistants.test.inheritedRenameNotice')}</span>
          </div>
        )}
      </section>

      {/* Regression suite table */}
      <section className="aw-card">
        <header className="aw-card__head">
          <h3>{t('workbenchAssistants.test.suiteTitle')}</h3>
          <span className="aw-pill aw-pill--neutral aw-tabular">
            {t('workbenchAssistants.test.caseCount', { count: detail.effective_test_suite.cases.length })}
          </span>
        </header>

        <div className="aw-table-wrap">
          <table className="aw-table">
            <thead>
              <tr>
                <th>{t('workbenchAssistants.test.colCase')}</th>
                <th>{t('workbenchAssistants.test.colCategory')}</th>
                <th>{t('workbenchAssistants.test.colResult')}</th>
                <th aria-label={t('workbenchAssistants.test.colActions')} />
              </tr>
            </thead>
            <tbody>
              {detail.effective_test_suite.cases.map((tc) => {
                const res = resultByCaseId.get(tc.case_id);
                return (
                  <tr key={tc.case_id}>
                    <td>
                      <div className="aw-case-title">
                        <strong>{tc.title}</strong>
                        {tc.origin === 'auto_baseline' && (
                          <span className="aw-pill aw-pill--neutral">
                            <Lock size={10} aria-hidden />
                            {t('workbenchAssistants.test.baselineTag')}
                          </span>
                        )}
                      </div>
                      <small className="aw-muted aw-mono">{tc.case_id}</small>
                    </td>
                    <td>
                      <span className="aw-pill aw-pill--neutral">
                        {t(`workbenchAssistants.testCategory.${tc.category}`)}
                      </span>
                    </td>
                    <td>
                      {!res ? (
                        <span className="aw-muted">{t('workbenchAssistants.test.notRun')}</span>
                      ) : res.status === 'pass' ? (
                        <span className="aw-tone-safe aw-inline-status">
                          <CheckCircle2 size={14} aria-hidden />
                          {t('workbenchAssistants.test.passed')}
                        </span>
                      ) : (
                        <div className="aw-tone-danger">
                          <span className="aw-inline-status">
                            <AlertTriangle size={14} aria-hidden />
                            {t('workbenchAssistants.test.failed')}
                          </span>
                          {res.detail && <small className="aw-block-note">{res.detail}</small>}
                        </div>
                      )}
                    </td>
                    <td>
                      {canEdit && tc.origin === 'user_authored' && (
                        <button
                          type="button"
                          className="aw-icon-btn"
                          disabled={saving}
                          onClick={() => void handleDeleteUserCase(tc.case_id)}
                          aria-label={t('workbenchAssistants.actions.removeItem', { name: tc.title })}
                        >
                          <Trash2 size={14} aria-hidden />
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <details className="aw-disclosure">
          <summary>{t('workbenchAssistants.test.modelFieldsPreviewTitle')}</summary>
          <div className="aw-banner aw-banner--info" style={{ marginTop: '8px' }}>
            <Lock size={14} aria-hidden />
            <span>{t('workbenchAssistants.test.modelFieldsPreviewBody')}</span>
          </div>
        </details>

        {canEdit && (
          <div className="aw-inline-adder">
            <input
              type="text"
              maxLength={120}
              placeholder={t('workbenchAssistants.test.addCasePlaceholder')}
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
            />
            <select
              value={newCategory}
              onChange={(e) => setNewCategory(e.target.value as 'positive' | 'negative' | 'boundary')}
            >
              <option value="positive">{t('workbenchAssistants.testCategory.positive')}</option>
              <option value="negative">{t('workbenchAssistants.testCategory.negative')}</option>
              <option value="boundary">{t('workbenchAssistants.testCategory.boundary')}</option>
            </select>
            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              disabled={!newTitle.trim() || saving}
              onClick={() => void handleAddUserCase()}
            >
              <Plus size={14} aria-hidden />
              {t('workbenchAssistants.test.addCase')}
            </button>
          </div>
        )}
      </section>

      {/* Run history */}
      <section className="aw-card">
        <header className="aw-card__head">
          <h3>
            <History size={16} aria-hidden />
            {t('workbenchAssistants.test.historyTitle')}
          </h3>
        </header>
        {detail.receipts.length === 0 ? (
          <p className="aw-muted">{t('workbenchAssistants.test.noHistory')}</p>
        ) : (
          <ul className="aw-item-list">
            {detail.receipts.map((rec) => (
              <li key={rec.receipt_id} className="aw-item-row">
                <div className="aw-item-row__main">
                  <strong className="aw-tabular">
                    r{rec.revision_no} · {t(`workbenchAssistants.testTargets.${rec.test_target}`)}
                  </strong>
                  <small>{rec.executed_at}</small>
                </div>
                <span className={`aw-pill aw-tabular aw-pill--${rec.passed ? 'safe' : 'danger'}`}>
                  {rec.summary.passed}/{rec.summary.total}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
