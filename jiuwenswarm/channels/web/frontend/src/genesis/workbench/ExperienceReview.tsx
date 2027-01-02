import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { manageExperience, type AutomationRunResult, type CatalogScope, type TaskDraft } from './workbenchApi';

interface Props {
  scope: CatalogScope;
  draft: TaskDraft;
  result: AutomationRunResult | null;
  busy: boolean;
  onChange: (draft: TaskDraft) => void;
}

export function ExperienceReview({ scope, draft, result, busy, onChange }: Props) {
  const { t } = useTranslation();
  const [matchField, setMatchField] = useState('');
  const [reviewed, setReviewed] = useState(false);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState('');
  const experience = draft.catalog?.experience;
  const fields = Object.entries(result?.learning_fields ?? {});
  const multi = fields.length > 1;
  const published = draft.summary.ai_callable === true;
  const valid = result?.status === 'completed' && result.draft_id === draft.draft_id &&
    result.definition_digest === draft.flow_ref.definition_digest && result.revision === draft.flow_ref.revision;
  const trial = valid && result.execution_mode === 'dry_run' ? result.run_id : undefined;
  const submit = async (action: 'create' | 'publish' | 'revoke') => {
    if (pending || busy || (action === 'publish' && (!reviewed || !trial))) return;
    setPending(true);
    setFailure('');
    try {
      const next = await manageExperience(scope, action, action === 'create' ? result!.run_id : draft.draft_id,
        draft.edit_version, action === 'publish' ? trial : undefined,
        action === 'create' && multi ? matchField : undefined);
      onChange(next);
    } catch {
      setFailure(t('workbenchSkills.fieldStops.WORKBENCH_EXPERIENCE_CHANGED'));
      setReviewed(false);
    } finally {
      setPending(false);
    }
  };

  if (!experience && !(valid && result.learnable && result.execution_mode === 'execute')) return null;
  return (
    <section className="wfs-field" aria-busy={pending}>
      {!experience ? (
        <>
          {multi && (
            <label className="wfs-field">
              {t('workbenchFlow.studio.matchField')}
              <select disabled={busy || pending} value={matchField} onChange={event => setMatchField(event.target.value)}>
                <option value="">{t('workbenchFlow.studio.chooseStep')}</option>
                {fields.map(([alias, locator]) => <option key={alias} value={alias}>{alias} · {locator}</option>)}
              </select>
            </label>
          )}
          <button type="button" className="aw-btn aw-btn--secondary" disabled={busy || pending || (multi && !matchField)}
            onClick={() => void submit('create')}>{t('workbenchFlow.studio.learnRead')}</button>
        </>
      ) : <>
        <strong>{t(published ? 'workbenchFlow.studio.publishedRead' : 'workbenchFlow.studio.reviewRead')}</strong>
        <span>{t('workbenchFlow.studio.readSource', { run: experience.source, revision: draft.flow_ref.revision })}</span>
        <code>{experience.origin}{experience.path}</code>
        {Object.entries(experience.fields).map(([alias, shape]) => {
          const strategy = draft.catalog?.targets['t_' + alias]?.strategies[0];
          return (
            <code key={alias}>
              {alias} · {strategy?.by === 'css_safe' && strategy.selector} · {shape.parent} &gt; {shape.tag}
              {alias === experience.match_field && <strong> · {t('workbenchFlow.studio.matchValue')}</strong>}
            </code>
          );
        })}
        {published ? (
          <button type="button" className="aw-btn aw-btn--secondary" disabled={busy || pending}
            onClick={() => void submit('revoke')}>{t('workbenchFlow.studio.revokeRead')}</button>
        ) : <>
          <small>{t(trial ? 'workbenchFlow.studio.regressionPassed' : 'workbenchFlow.studio.regressionRequired')}</small>
          <label className="wfs-checkbox-label">
            <input type="checkbox" disabled={!trial || pending || busy} checked={reviewed}
              onChange={event => setReviewed(event.currentTarget.checked)} />
            {t('workbenchFlow.studio.reviewReadScope')}
          </label>
          <button type="button" className="aw-btn aw-btn--primary" disabled={!reviewed || !trial || pending || busy}
            onClick={() => void submit('publish')}>{t('workbenchFlow.studio.publishRead')}</button>
        </>}
      </>}
      {failure && <span role="alert">{failure}</span>}
    </section>
  );
}
