import type { TFunction } from 'i18next';
import type { TaskContract, TaskPlan } from './verification';

interface Props {
  plan: TaskContract;
  t: TFunction;
  tabName: (id: string) => string | undefined;
  disabled: boolean;
  onConfirm: () => void;
}

export function WorkbenchScopeCard({ plan, t, tabName, disabled, onConfirm }: Props) {
  const labels = (key: string) => t('workbenchVerification.' + key);
  const unavailable = plan.sources.some((source) => !tabName(source.tab_id));
  return (
    <section className="gwb-scope" data-testid="workbench-scope">
      <strong>{labels('candidate')}</strong>
      {plan.sources.map((source) => (
        <div key={source.tab_id} className="gwb-scope-source" data-testid={'workbench-source-' + source.tab_id}>
          <b>{tabName(source.tab_id) || source.app_id}</b>
          <div>{labels('visibility')}</div>

          {Object.keys(source.scope_values).length ? (
            <div className="gwb-scope-filters">
              <strong>{labels('applied')}</strong>
              {Object.entries(source.scope_values).map(([field, value]) => (
                <div key={field}>{field} = <bdi>{JSON.stringify(value)}</bdi></div>
              ))}
            </div>
          ) : <div>{labels('noFilters')}</div>}
          <details>
            <summary>{labels('evidence')}</summary>
            <div>{labels('grain')} · {source.grain}　{labels('key')} · {source.key_path}</div>
            <div>{source.url}</div>
            <div>{labels('digest')} · {source.scope_digest}</div>
          </details>
        </div>
      ))}
      {plan.metrics.map((metric) => (
        <div key={JSON.stringify(metric)}>
          <b>{labels('metric.' + metric.metric)}</b>
          {Object.entries(metric).filter(([k]) => k !== 'metric').map(([key, value]) => (
            <div key={key}>{labels('parameter.' + key)} · {value}</div>
          ))}
        </div>
      ))}
      {plan.comparisons.map((field) => (
        <div key={field.left}>{field.left} ↔ {field.right} · {labels('parameter.' + field.type)}
          {field.field_paths && <div>{labels('parameter.field_paths')} · {field.field_paths}</div>}
          {field.left_unit && <div>{field.left_unit} ↔ {field.right_unit}</div>}
        </div>
      ))}
      {(plan.formats.length > 0 || plan.charts) && (
        <b>{[...plan.formats.map((v) => v.toUpperCase()), ...(plan.charts ? [labels('chart')] : [])].join(' · ')}</b>
      )}
      <div>{labels(unavailable ? 'reopen' : disabled ? 'removeAttachments' : 'reuse')}</div>
      <button type="button" data-testid="workbench-confirm-scope" className="gwb-btn-primary"
        disabled={disabled || unavailable} onClick={onConfirm}>
        {labels('repeat')}
      </button>
    </section>
  );
}

interface TaskPlanProps {
  plan: TaskPlan;
  t: TFunction;
  disabled: boolean;
  onConfirm: (plan: TaskPlan) => void;
  onEdit: (prompt: string) => void;
}

export function TaskPlanCard({ plan, t, disabled, onConfirm, onEdit }: TaskPlanProps) {
  const source = plan.intent.sources[0];
  const snapshot = plan.read_contract;
  return (
    <section className="gwb-scope" data-testid="workbench-task-plan">
      <strong>{t('workbenchPlan.check')}</strong>
      {plan.activation_id && <div>{t('workbenchSkills.active')}</div>}
      {plan.pin?.calendar && <div data-testid="workbench-plan-calendar">
        <strong>{plan.pin.calendar.time_zone} · {plan.pin.calendar.business_date}</strong>
        {Object.entries(plan.pin.calendar.ranges).map(([id, range]) => <div key={id}>
          {id} · {t('workbenchDraft.' + range.period)} · {t('workbenchDraft.interval', range)}
        </div>)}
      </div>}
      <div><bdi>{plan.original}</bdi>{plan.pin && <small> · r{plan.pin.flow_ref.revision}</small>}</div>
      <ol>{plan.intent.goals.map((goal, index) => (
        <li key={index}>
          <bdi>{plan.draft_id && goal.kind ? t('workbenchDraft.goal.' + goal.kind) : goal.quote}</bdi>
          {goal.metric && (
            <div>{t('workbenchVerification.metric.' + goal.metric.metric)} {Object.entries(goal.metric)
              .filter(([k]) => k !== 'metric').map(([k, value]) =>
                t('workbenchVerification.parameter.' + k) + ' ' + value).join(' · ')}</div>
          )}
        </li>
      ))}</ol>
      {plan.intent.exclusions.map((text, index) => (
        <div key={index}>{t('workbenchPlan.exclude')} · <bdi>{text}</bdi></div>
      ))}
      {source.kind === 'mcp' && (
        <div className="gwb-scope-source">
          <bdi>{source.server} / {source.tool}</bdi>
          <div>{t('workbenchPlan.params')} · <bdi>{JSON.stringify(source.arguments)}</bdi></div>
          <div>{t('workbenchPlan.path')} · <bdi>{JSON.stringify(source.path)}</bdi></div>
          {snapshot && (
            <>
              <div>{t('workbenchVerification.grain')} · <bdi>{snapshot.sources[0].grain}</bdi>
                {'　'}{t('workbenchVerification.key')} · <bdi>{snapshot.sources[0].key_path}</bdi></div>
              {snapshot.metrics.map((metric, index) => metric.measure_unit && (
                <div key={index}>{metric.value_column} · {metric.input_unit} → {metric.measure_unit}</div>
              ))}
              <b>{[...snapshot.formats.map((v) => v.toUpperCase()),
                ...(snapshot.charts ? [t('workbenchVerification.chart')] : [])].join(' · ')}</b>
            </>
          )}
          <p>{t(snapshot ? 'workbenchPlan.reviewSnapshot' : 'workbenchPlan.review')}</p>
          <button type="button" className="gwb-btn-primary" data-testid="workbench-mcp-read"
            disabled={disabled} onClick={() => onConfirm(plan)}>{t(snapshot ? 'workbenchPlan.runSnapshot' : 'workbenchPlan.run')}</button>
        </div>
      )}
      {disabled && <div>{t('workbenchPlan.blocked')}</div>}
      <button type="button" disabled={disabled} data-testid="workbench-edit-plan"
        onClick={() => onEdit(plan.original)}>{t(plan.draft_id ? 'workbenchDraft.back' : 'workbenchPlan.edit')}</button>
    </section>
  );
}
