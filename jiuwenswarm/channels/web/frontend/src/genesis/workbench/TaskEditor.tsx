import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { reviseTask, type CatalogScope, type TaskDraft, type TaskSettings } from './workbenchApi';
import { pinnedRead } from './verification';

type Props = {
  row: TaskDraft;
  scope: CatalogScope;
  disabled: boolean;
  onChange: (row: TaskDraft) => void;
  professional?: boolean;
  onDirty?: (dirty: boolean) => void;
};

export function TaskEditor({ row, scope, disabled, onChange, onDirty, professional = false }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(professional || !!row.pending);
  const [advanced, setAdvanced] = useState(professional);
  const [changes, setChanges] = useState<TaskSettings>({});
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const [error, setError] = useState(false);
  const [confirm, setConfirm] = useState<'freeze' | 'discard'>();
  const summary = row.pending_summary ?? row.summary;
  const definition = row.pending ?? row.definition;
  const dirty = Object.keys(changes).length > 0;
  const locked = disabled || busy;
  const key = (name: string) => t('workbenchFlow.' + name);
  const timeout = changes.timeout_ms === undefined ? summary.timeout_ms : changes.timeout_ms;
  const invalid = (timeout != null && (!Number.isInteger(timeout) || timeout < 1000 || timeout > 45000)) ||
    Object.values(changes.fixed ?? {}).some(v => typeof v === 'string' && !v.trim());
  const edit = (delta: TaskSettings) => {
    setConfirm(undefined);
    onDirty?.(true);
    setChanges(old => ({ ...old, ...delta }));
  };
  const submit = async (action: 'configure' | 'freeze' | 'discard') => {
    if (locked || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError(false);
    try {
      const next = await reviseTask(scope, row, action, action === 'configure' ? changes : undefined);
      const a = row.flow_ref, b = next.flow_ref;
      if (!pinnedRead(next) || next.runnable !== false || next.status !== 'draft' || next.edit_version === row.edit_version ||
          a.namespace !== b.namespace || a.task_id !== b.task_id ||
          (action === 'freeze' ? b.revision !== a.revision + 1 || next.draft_id === row.draft_id
            : next.draft_id !== row.draft_id || b.definition_digest !== a.definition_digest || b.revision !== a.revision) ||
          Boolean(next.pending) !== (action === 'configure') || Boolean(next.pending_summary) !== !!next.pending) throw Error();
      setChanges({});
      setConfirm(undefined);
      onDirty?.(false);
      onChange(next);
    } catch {
      setError(true);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };
  const last = summary.goals.length - 1;
  const differences: string[] = [];
  if (row.pending_summary) {
    const previous = row.summary;
    if (previous.timeout_ms !== summary.timeout_ms) {
      const seconds = (ms?: number) => ms == null ? key('default') : String(ms / 1000);
      differences.push(key('timeout') + ' · ' + seconds(previous.timeout_ms) + ' → ' + seconds(summary.timeout_ms));
    }
    for (const p of summary.parameters) {
      const old = previous.parameters.find(other => other.target === p.target);
      if (old && (old.mode !== p.mode || old.value !== p.value)) {
        const describe = (value: typeof p) => value.mode === 'fixed' ? JSON.stringify(value.value) : t('workbenchDraft.ask');
        differences.push(p.target + ' · ' + describe(old) + ' → ' + describe(p));
      }
    }
    for (let i = 0; i < Math.max(previous.goals.length, summary.goals.length); i++) {
      const old = previous.goals[i], goal = summary.goals[i];
      const name = (g: typeof goal) => g.metric ? t('workbenchVerification.metric.' + g.metric.metric)
        : t('workbenchDraft.goal.' + g.kind);
      if (!old || !goal) differences.push((old ? '− ' : '+ ') + name(old || goal));
      else if (old.metric?.group_column !== goal.metric?.group_column) {
        differences.push(name(goal) + ' · ' + (old.metric?.group_column ?? key('noGroup')) + ' → ' +
          (goal.metric?.group_column ?? key('noGroup')));
      }
    }
  }
  const hasCount = summary.goals.some((goal, i) => {
    const id = 'g' + (i + 1);
    const metric = goal.metric;
    const group = Object.hasOwn(changes.groups ?? {}, id) ? changes.groups![id] : metric?.group_column;
    return metric?.metric === 'count' && !group && !metric.date_column && !metric.field_paths;
  });
  const canRemove = ['docx', 'xlsx'].includes(summary.goals[last]?.kind) ||
    (last > 0 && summary.goals[last]?.kind === 'metric' &&
      !summary.goals.some(g => ['chart', 'docx', 'xlsx'].includes(g.kind)) &&
      !summary.parameters.some(p => p.target.startsWith('g' + (last + 1) + '.')));
  return <section className="gwb-flow-editor" data-testid="workbench-editor">
    <button type="button" className="gwb-btn-secondary" aria-expanded={open} data-testid="workbench-edit-task"
      disabled={busy || (dirty && open)} onClick={() => setOpen(!open)}>
      {key(open ? 'collapse' : 'edit')}
    </button>
    {open && <>
      <div className="gwb-flow-switch">
        {['simple','expert'].map((mode, i) => <button type="button" key={mode} data-testid={'workbench-' + mode}
          aria-pressed={advanced === !!i} onClick={() => setAdvanced(!!i)}>{key(mode)}</button>)}
      </div>
      <small>{key(row.pending ? 'pending' : 'isolation')}</small>
      {differences.length > 0 && <ul data-testid="workbench-revision-changes">
        {differences.map((text, i) => <li key={i}><bdi>{text}</bdi></li>)}
      </ul>}
      <fieldset disabled={locked} className="gwb-flow-controls">
        {advanced && <>
          <ol className="gwb-flow-steps">{definition.steps.map((raw, i) => {
            const step = raw as { id: string; op: string; source_ref?: string; fields?: string[]; format?: string };
            return <li key={step.id ?? i}>
              <b>{t('workbenchFlow.ops.' + step.op.replace('.', '_'))}</b>
              <small>{step.id} {step.format?.toUpperCase()}</small>
            </li>;
          })}</ol>
          {summary.sources.map((s, i) => <small key={i}>{s.app_id} · {s.grain} · {s.key_path}</small>)}
          <label>{key('timeout')}
            <input type="number" min={1} max={45} step={1} data-testid="workbench-timeout"
              placeholder={key('default')} value={timeout == null ? '' : timeout / 1000}
              onChange={(e) => edit({ timeout_ms: e.target.value ? Number(e.target.value) * 1000 : null })} />
          </label>
        </>}
        {summary.parameters.filter(p => !p.period && !p.choices && ['string','date'].includes(p.type)).map(p => {
          const value = Object.hasOwn(changes.fixed ?? {}, p.target) ? changes.fixed![p.target] : p.value;
          const update = (v: string | null) => edit({ fixed: { ...changes.fixed, [p.target]: v } });
          return <div key={p.target}>
            <label>{p.target.slice(p.target.indexOf('.') + 1)}
              <select value={value == null ? 'ask' : 'fixed'} data-testid={'workbench-bind-' + p.target}
                onChange={e => update(e.target.value === 'ask' ? null : '')}>
                <option value="ask">{t('workbenchDraft.ask')}</option>
                <option value="fixed">{t('workbenchDraft.fixed')}</option>
              </select>
            </label>
            {value != null && <input aria-label={p.target} value={String(value)} type={p.type === 'date' ? 'date' : 'text'}
              maxLength={80} data-testid={'workbench-fixed-' + p.target} onChange={e => update(e.target.value)} />}
          </div>;
        })}
        {summary.goals.map((goal, i) => {
          const id = 'g' + (i + 1);
          const metric = goal.metric;
          if (!metric) return <div key={id}>{t('workbenchDraft.goal.' + goal.kind)}</div>;
          const group = Object.hasOwn(changes.groups ?? {}, id) ? changes.groups![id] : metric.group_column;
          return <label key={id}>
            {t('workbenchVerification.metric.' + metric.metric)} {metric.value_column} · {key('group')}
            <input value={group ?? ''} maxLength={80} disabled={!!metric.field_paths} placeholder={key('noGroup')}
              data-testid={'workbench-group-' + id} onChange={e => edit({ groups: { ...changes.groups,
                [id]: e.target.value || null } })} />
          </label>;
        })}
        <label>{key('outputs')}
          <select data-testid="workbench-add-output" value={changes.append ?? (changes.remove ? 'remove' : '')}
            onChange={e => {
              const value = e.target.value;
              edit({ append: value && value !== 'remove' ? value as TaskSettings['append'] : undefined,
                remove: value === 'remove' ? 'g' + (last + 1) : undefined });
            }}>
            <option value="">{key('keep')}</option>
            {summary.goals.some(g => g.metric) && !hasCount && <option value="count">{key('addCount')}</option>}
            {!summary.goals.some(g => ['docx','detail'].includes(g.kind)) && <option value="docx">Word</option>}
            {!summary.goals.some(g => g.kind === 'xlsx') && <option value="xlsx">Excel</option>}
            {canRemove && <option value="remove">{key('removeLast')}</option>}
          </select>
        </label>
        {dirty ? <>
          <button type="button" data-testid="workbench-save-settings" disabled={invalid || (hasCount && changes.append === 'count')} className="gwb-btn-primary"
            onClick={() => void submit('configure')}>{key('save')}</button>
          <button type="button" data-testid="workbench-reset-settings" className="gwb-btn-secondary"
            onClick={() => { setChanges({}); setError(false); onDirty?.(false); }}>{key('reset')}</button>
        </> : row.pending && (confirm ? <>
          <p role="status">{key(confirm === 'freeze' ? 'freezeHint' : 'discardHint')}</p>
          <button type="button" data-testid="workbench-commit-settings" className="gwb-btn-primary"
            onClick={() => void submit(confirm)}>{key(confirm)}</button>
          <button type="button" data-testid="workbench-cancel-settings" className="gwb-btn-secondary"
            onClick={() => setConfirm(undefined)}>{t('workbenchDraft.cancel')}</button>
        </> : <>
          {(['freeze','discard'] as const).map(action => <button type="button" key={action}
            className={action === 'freeze' ? 'gwb-btn-primary' : 'gwb-btn-secondary'}
            data-testid={'workbench-' + action} onClick={() => setConfirm(action)}>{key(action)}</button>)}
        </>)}
      </fieldset>
      {invalid && <p role="alert">{key('invalid')}</p>}
      {error && <p role="alert">{key('conflict')}</p>}
    </>}
  </section>;
}
