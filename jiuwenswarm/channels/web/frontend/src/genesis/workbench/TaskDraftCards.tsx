import { ArrowUpRight, FileSpreadsheet, Play, Sparkles, Workflow } from 'lucide-react';
import { TaskEditor } from './TaskEditor';
import type { RelativePeriod } from './workbenchApi';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  isReadOnlyAutomationDraft,
  canPreviewTableRead,
  readReceiptKey,
  runtimeInputs,
  missingRuntimeInput,
  isStrictlyCompletedReceipt,
  type OaDraftPrefillReviewCardModel,
} from './automationAdmission';
import { draftFields, matchesSavedDraft, pinnedRead } from './verification';
import { dispatchOpenWorkflowsStudio } from './workbenchBridgeEvents';
import {
  automationStopReason, favoriteTask, fetchTaskDrafts, reviseAutomationDraft, runAutomationDraft, saveTaskDraft, switchTaskRevision,
  type CatalogScope, type TaskEntry, type DraftTrial, type SkillMethod, type TaskCatalog, type TaskDraft, type TeachingNote, type VerifiedInput,
} from './workbenchApi';

function Goals({ goals }: { goals: TaskDraft['summary']['goals'] }) {
  const { t } = useTranslation();
  return <ol>{goals.map(({ kind, metric, comparisons }, index) => (
    <li key={index}>
      {metric ? [t('workbenchVerification.metric.' + metric.metric),
        ...Object.entries(metric).filter(([key]) => !['metric', 'field_paths'].includes(key))
          .map(([key, value]) => t('workbenchVerification.parameter.' + key) + ' ' + value)].join(' · ')
        : t('workbenchDraft.goal.' + kind)}
      {comparisons?.map((c, i) => <div key={i}>{c.left} ↔ {c.right} · {c.type}</div>)}
    </li>
  ))}</ol>;
}

// Cards mounted together share only the in-flight lookup. Never cache authority across turns.
const reading = new Map<string, Promise<TaskCatalog>>();
const favoriteUpdates = new EventTarget();

export function readDirectory({ app_id, agent_id, mode }: CatalogScope, options?: { refresh?: boolean }) {
  const key = JSON.stringify([app_id, agent_id, mode, Boolean(options?.refresh)]);
  const pending = reading.get(key);
  if (pending) return pending;
  const request = fetchTaskDrafts(app_id, agent_id, mode, options).finally(() => {
    if (reading.get(key) === request) reading.delete(key);
  });
  reading.set(key, request);
  return request;
}

export function VerifiedDraftCard({ source, disabled }: { source: VerifiedInput; disabled: boolean }) {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<TaskCatalog>();
  const [reload, setReload] = useState(0);
  const [failed, setFailed] = useState(false);
  const { app_id, agent_id, mode, entryKey } = source;
  useEffect(() => {
    let alive = true;
    const refresh = () => setReload(n => n + 1);
    if (entryKey) favoriteUpdates.addEventListener(entryKey, refresh);
    readDirectory({ app_id, agent_id, mode }).then((data) => {
      if (alive) setCatalog(data);
    }).catch(() => { if (alive) setFailed(true); });
    return () => {
      alive = false;
      if (entryKey) favoriteUpdates.removeEventListener(entryKey, refresh);
    };
  }, [app_id, agent_id, mode, entryKey, reload]);
  if (!entryKey) return catalog?.access?.design ? <SaveDraftForm source={source} disabled={disabled} /> : null;
  const item = catalog?.entries?.find((row) => row.key === entryKey);
  if (failed || (catalog && !item)) return <small role="alert">{t('workbenchSkills.changed')}</small>;
  if (!catalog || !item || (!catalog.access.favorite && !item.favorite)) return null;
  return <button type="button" className="gwb-btn-secondary" disabled={disabled}
    data-testid="workbench-result-favorite" onClick={async () => {
      setCatalog(undefined);
      try {
        const reply = await favoriteTask({ app_id, agent_id, mode }, catalog.scope, item.key, !item.favorite);
        if (reply.key !== item.key || reply.enabled !== !item.favorite) throw Error();
        reading.clear();
        favoriteUpdates.dispatchEvent(new Event(item.key));
      } catch { setFailed(true); }
    }}>{t(item.favorite ? 'workbenchFlow.unstar' : 'workbenchFlow.star')}</button>;
}

function SaveDraftForm({ source, disabled }: { source: VerifiedInput; disabled: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [fixed, setFixed] = useState<string[]>([]);
  const [periods, setPeriods] = useState<Record<string, RelativePeriod>>({});
  const [zone, setZone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC');
  const dynamic = Object.keys(periods).length > 0;
  const [stage, setStage] = useState<'edit' | 'saving' | 'saved' | 'error'>('edit');
  const busy = disabled || stage === 'saving';
  if (stage === 'saved') return <p role="status" className="gwb-scope" data-testid="workbench-draft-saved">
    {t('workbenchDraft.saved')}
  </p>;
  if (!open) return <button type="button" data-testid="workbench-draft-open" className="gwb-btn-secondary"
    disabled={disabled} onClick={() => setOpen(true)}>{t('workbenchDraft.open')}</button>;
  const save = async () => {
    if (busy || !name.trim() || (dynamic && !zone.trim())) return;
    setStage('saving');
    try {
      const calendar = dynamic ? { relative_dates: periods, time_zone: zone.trim() } : {};
      const saved = await saveTaskDraft({ ...source, name: name.trim(), fixed, ...calendar });
      if (!matchesSavedDraft(saved, source, name.trim(), fixed, periods, calendar.time_zone)) throw Error();
      setStage('saved');
    } catch {
      setStage('error');
    }
  };
  const fields = Array.from(draftFields(source.intent, source.contract));
  return <section className="gwb-scope gwb-task-draft" data-testid="workbench-draft-preview">
    <strong>{t('workbenchDraft.open')}</strong>
    <bdi>{source.original}</bdi>
    <Goals goals={source.intent.goals.map((goal) => ({ ...goal, kind: goal.kind ?? 'metric' }))} />
    {source.contract.sources.map((binding, i) => <div key={i}>
      {['s' + (i + 1), binding.app_id, source.intent.sources[i]?.server, source.intent.sources[i]?.tool,
        binding.grain, binding.key_path].filter(Boolean).join(' · ')}</div>)}
    {[...(source.intent.context ?? []), ...source.intent.exclusions].map((text, i) =>
      <div key={i}>{t('workbenchDraft.retain')} · <bdi>{text}</bdi></div>)}
    <label>{t('workbenchDraft.name')}
      <input data-testid="workbench-draft-name" disabled={busy} maxLength={60} value={name}
        onChange={(e) => setName(e.target.value)} />
    </label>
    {fields.length > 0 && <strong>{t('workbenchDraft.choose')}</strong>}
    {source.intent.goals.map(({ metric }, i) => {
      if (!metric?.date_column || !metric.from_date || !metric.until_date) return null;
      const id = 'g' + (i + 1);
      return <label key={id}>{id} · {metric.date_column} · {t('workbenchDraft.period')}
        <select data-testid={'workbench-draft-period-' + id} disabled={busy} value={periods[id] ?? ''}
          onChange={(e) => {
            const next = { ...periods };
            const value = e.target.value;
            if (value === 'previous_day' || value === 'previous_month') next[id] = value;
            else delete next[id];
            setPeriods(next);
            setFixed(fixed.filter((key) => !key.startsWith(id + '.')));
          }}>
          <option value="">{t('workbenchDraft.custom')}</option>
          <option value="previous_day">{t('workbenchDraft.previous_day')}</option>
          <option value="previous_month">{t('workbenchDraft.previous_month')}</option>
        </select>
      </label>;
    })}
    {dynamic && <label>{t('workbenchDraft.timeZone')}
      <input data-testid="workbench-draft-time-zone" value={zone} maxLength={128} disabled={busy}
        onChange={(e) => setZone(e.target.value)} />
      <small>{t('workbenchDraft.onlyMetric')}</small>
    </label>}
    {fields.filter(([target]) => !periods[target.split('.')[0]]).map(([target, value]) => <label key={target}>
      <input data-testid={'workbench-draft-fixed-' + target} type="checkbox" disabled={busy}
        checked={fixed.includes(target)} onChange={(e) => setFixed(e.target.checked
          ? [...fixed, target] : fixed.filter((key) => key !== target))} />
      {target} · <bdi>{JSON.stringify(value)}</bdi> · {t(fixed.includes(target) ? 'workbenchDraft.fixed' : 'workbenchDraft.ask')}
    </label>)}
    <small>{t('workbenchDraft.notice')}</small>
    {stage === 'error' && <div role="alert">{t('workbenchDraft.invalid')}</div>}
    <div>
      <button type="button" data-testid="workbench-draft-save" className="gwb-btn-primary" disabled={busy || !name.trim() || (dynamic && !zone.trim())}
        onClick={() => void save()}>{t('workbenchDraft.save')}</button>
      <button type="button" data-testid="workbench-draft-cancel" className="gwb-btn-secondary" disabled={busy}
        onClick={() => setOpen(false)}>{t('workbenchDraft.cancel')}</button>
    </div>
  </section>;
}

function trialInput(draft: Pick<TaskDraft, 'draft_id' | 'flow_ref'> & {
  summary: Pick<TaskDraft['summary'], 'parameters' | 'time_zone'>;
}, input: Record<string, string>): DraftTrial | undefined {
  const values: DraftTrial['values'] = {};
  for (const { mode, target, type, choices, period } of draft.summary.parameters) {
    if (mode === 'fixed' || (mode === 'relative_date' && period && draft.summary.time_zone)) continue;
    if (mode !== 'ask') return;
    const raw = input[target];
    if (!raw?.trim()) return;
    if (type === 'integer' && (!/^-?(0|[1-9]\d*)$/.test(raw) || !Number.isSafeInteger(Number(raw)))) return;
    if (type === 'boolean' && !['true', 'false'].includes(raw)) return;
    values[target] = type === 'boolean' ? raw === 'true' : type === 'integer' ? Number(raw) : raw;
    if (choices && !choices.includes(values[target])) return;
  }
  return { draft_id: draft.draft_id, flow_ref: draft.flow_ref, values };
}

function EntryRow({ item, busy, disabled, canSave, change, onTrial }: {
  item: TaskEntry; busy: boolean; disabled: boolean; canSave: boolean; change: () => void;
  onTrial: (prompt: string, trial: DraftTrial) => void;
}) {
  const { t } = useTranslation();
  const [values, setValues] = useState<Record<string, string>>({});
  const [open, setOpen] = useState(false);
  const trial = trialInput({ ...item, summary: { parameters: item.fields } }, values);
  return <article className="gwb-flow-entry">
    <div className="gwb-skill-heading">
      <button type="button" className="gwb-btn-secondary" aria-expanded={open} disabled={busy}
        data-testid={'workbench-entry-' + item.entry_id} onClick={() => { setValues({}); setOpen(!open); }}>
        <bdi>{item.name}</bdi> · r{item.flow_ref.revision}
      </button>
      {(canSave || item.favorite) && <button type="button" className="gwb-btn-secondary" disabled={busy}
        data-testid={'workbench-star-' + item.entry_id} aria-pressed={item.favorite} onClick={change}>
        {t(item.favorite ? 'workbenchFlow.unstar' : 'workbenchFlow.star')}
      </button>}
    </div>
    {open && <><p><bdi>{item.prompt}</bdi></p>
      {item.fields.map(({ target, type, choices }) => {
        const list = choices ?? (type === 'boolean' ? [true, false] : undefined);
        const props = { 'data-testid': 'workbench-entry-value-' + target, value: values[target] ?? '',
          onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
            setValues({ ...values, [target]: e.target.value }) };
        return <label key={target}>{target.slice(target.indexOf('.') + 1)} · {t('workbenchDraft.' + type)}
          {list ? <select {...props}><option value="">{t('workbenchDraft.select')}</option>
            {list.map(v => <option key={String(v)} value={String(v)}>{String(v)}</option>)}</select>
            : <input type={type === 'date' ? 'date' : 'text'} maxLength={80} {...props} />}
        </label>;
      })}
      <small>{t('workbenchSkills.confirm')}</small>
      <button type="button" className="gwb-btn-primary" disabled={!trial || busy || disabled}
        data-testid={'workbench-review-' + item.entry_id} onClick={() => trial && onTrial(item.prompt, {
          ...trial, activation_id: item.activation_id, entry_id: item.entry_id, entry_key: item.key,
        })}>{t('workbenchDraft.review')}</button>
    </>}
  </article>;
}

export function enabledRead(draft: TaskCatalog['drafts'][number]): draft is TaskDraft {
  const a = draft.status === 'draft' && draft.activation;
  return !!a && draft.status === 'draft' && pinnedRead(draft) && draft.runnable === false && a.status === 'active' && a.passed === 2 &&
    /^[a-f0-9]{32}$/.test(a.activation_id ?? '') && /^[a-f0-9]{64}$/.test(a.version ?? '');
}

export function clearTaskDirectoryCache() {
  reading.clear();
}

export function TaskDraftList({ appId, agentId, mode, tabId, tabUrl, disabled, automationDisabled, onTrial, onMethod, selectedId, unified, refreshNonce, onCountChange }: {
  onEditTeaching?: (note: TeachingNote) => void;
  onMethod?: (method: SkillMethod) => void;
  selectedId?: string;
  tabId?: string;
  tabUrl?: string;
  unified?: boolean;
  refreshNonce?: number;
  onCountChange?: (count: number) => void;
  appId: string; agentId: string; mode: VerifiedInput['mode']; disabled: boolean;
  automationDisabled?: boolean;
  onTrial: (prompt: string, trial: DraftTrial) => void;
}) {
  const { t } = useTranslation();
  const [catalog, setCatalog] = useState<TaskCatalog>();
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const forceRefreshRef = useRef(false);
  const mountedRef = useRef(true);
  const [active, setActive] = useState(selectedId);
  const [editing, setEditing] = useState(false);
  const [input, setInput] = useState<Record<string, string>>({});
  const pageAbort = useRef<AbortController | null>(null);
  const [runningDraftId, setRunningDraftId] = useState<string | null>(null);
  const [togglingCallableId, setTogglingCallableId] = useState<string | null>(null);
  const [expandedParamDraftId, setExpandedParamDraftId] = useState<string | null>(null);
  const [automationInputsByDraft, setAutomationInputsByDraft] = useState<Record<string, Record<string, string>>>({});
  const [quickRunFeedback, setQuickRunFeedback] = useState<Record<string, { ok: boolean; text: string; previewId?: string }>>({});
  const scope: CatalogScope = { app_id: appId, agent_id: agentId, mode };
  const flowRunBlocked = automationDisabled ?? disabled;
  const viewKey = JSON.stringify([appId, agentId, mode, tabId, tabUrl]);
  const viewRef = useRef(viewKey);
  viewRef.current = viewKey;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  useEffect(() => {
    setExpandedParamDraftId(null);
    setAutomationInputsByDraft({});
    setQuickRunFeedback({});
    setRunningDraftId(null);
    return () => pageAbort.current?.abort();
  }, [viewKey]);
  useEffect(() => {
    if (refreshNonce && refreshNonce > 0) {
      reading.clear();
      forceRefreshRef.current = true;
      setRefresh((n) => n + 1);
    }
  }, [refreshNonce]);
  useEffect(() => {
    let current = true;
    const explicit = forceRefreshRef.current;
    forceRefreshRef.current = false;
    setBusy(true);
    setError(false);
    setInput({});
    readDirectory({ app_id: appId, agent_id: agentId, mode }, explicit ? { refresh: true } : undefined).then((data) => {
      if (current) setCatalog(data);
    }).catch(() => {
      if (current) {
        setCatalog(undefined);
        setError(true);
      }
    }).finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [appId, agentId, mode, refresh]);
  const update = async (request?: () => Promise<unknown>, explicitRefresh = false) => {
    if (busy) return;
    setBusy(true);
    setError(false);
    setInput({});
    reading.clear();
    try { await request?.(); } catch { setError(true); }
    forceRefreshRef.current = explicitRefresh;
    setRefresh((n) => n + 1);
  };
  const entries = catalog?.entries ?? [];
  const favorite = (key: string, enabled: boolean) => void update(async () => {
    const applied = await favoriteTask(scope, catalog!.scope, key, enabled);
    if (applied.key !== key || applied.enabled !== enabled) throw Error();
    reading.clear();
    favoriteUpdates.dispatchEvent(new Event(key));
  });
  const items = catalog?.drafts.filter((d) => d.runnable === false && ['draft', 'needs_review'].includes(d.status)) ?? [];
  useEffect(() => {
    if (!busy) {
      onCountChange?.(items.length + entries.length);
    }
  }, [busy, items.length, entries.length, onCountChange]);

  const handleToggleAutomationCallable = async (draft: TaskDraft) => {
    if (togglingCallableId || busy || editing) return;
    const currentCallable = draft.summary.ai_callable !== false;
    setTogglingCallableId(draft.draft_id);
    try {
      await reviseAutomationDraft(
        scope,
        draft.draft_id,
        draft.edit_version,
        'set_ai_callable',
        { ai_callable: !currentCallable },
      );
      if (!mountedRef.current) return;
      reading.clear();
      forceRefreshRef.current = true;
      setRefresh((n) => n + 1);
    } catch (err) {
      if (!mountedRef.current || viewRef.current !== viewKey) return;
      setQuickRunFeedback((prev) => ({
        ...prev,
        [draft.draft_id]: {
          ok: false,
          text: err instanceof Error ? err.message : t('workbenchSkills.changed'),
        },
      }));
    } finally {
      if (mountedRef.current) setTogglingCallableId(null);
    }
  };
  const handleQuickRunAutomation = async (draft: TaskDraft, suppliedInputs?: Record<string, string>) => {
    if (!tabId || runningDraftId) return;
    if (draft.catalog?.recording_blocked || (!isReadOnlyAutomationDraft(draft) && !canPreviewTableRead(draft, mode))) return;
    const dynamicFields = runtimeInputs(draft);
    const readPage = draft.catalog?.parameterized_page;
    const previewId = quickRunFeedback[draft.draft_id]?.previewId;
    const values = suppliedInputs ?? automationInputsByDraft[draft.draft_id] ?? {};
    if (dynamicFields.length > 0 && suppliedInputs === undefined) {
      setExpandedParamDraftId((prev) => (prev === draft.draft_id ? null : draft.draft_id));
      return;
    }
    const missing = missingRuntimeInput(dynamicFields, values);
    if (missing) {
      setExpandedParamDraftId(draft.draft_id);
      setQuickRunFeedback((prev) => ({
        ...prev,
        [draft.draft_id]: {
          ok: false,
          text: t('workbenchSkills.quickRunMissingInput', { label: missing.label }),
        },
      }));
      return;
    }
    const control = draft.catalog?.read_paging && previewId ? new AbortController() : null;
    pageAbort.current = control;
    setRunningDraftId(draft.draft_id);
    setQuickRunFeedback((prev) => {
      const next = { ...prev };
      delete next[draft.draft_id];
      return next;
    });
    let expectedOrigin: string | undefined;
    try {
      if (tabUrl) expectedOrigin = new URL(tabUrl).origin;
    } catch {}
    try {
      const res = await runAutomationDraft(scope, draft.draft_id, {
        tab_id: tabId,
        expected_origin: expectedOrigin,
        execution_mode: readPage && !previewId ? 'dry_run' : 'execute',
        ...(previewId ? { preview_run_id: previewId, ...(draft.catalog?.read_paging ? { confirm_page_turns: true } : {}) } : {}),
        inputs: values,
      }, control?.signal);
      if (!mountedRef.current || viewRef.current !== viewKey) return;
      if (readPage && res.status === 'completed' && res.read_page &&
          res.execution_mode === (previewId ? 'execute' : 'dry_run')) {
        setQuickRunFeedback(prev => ({
          ...prev,
          [draft.draft_id]: {
            ok: Boolean(previewId),
            text: t(readReceiptKey(res.read_page, !previewId), res.read_page),
            ...(previewId ? {} : { previewId: res.run_id }),
          },
        }));
        return;
      }
      if (readPage && res.status === 'completed') throw new Error(t('workbenchSkills.changed'));
      if (isStrictlyCompletedReceipt(res)) {
        setExpandedParamDraftId(null);
        setAutomationInputsByDraft((prev) => {
          if (!(draft.draft_id in prev)) return prev;
          const next = { ...prev };
          delete next[draft.draft_id];
          return next;
        });
        setQuickRunFeedback((prev) => ({
          ...prev,
          [draft.draft_id]: { ok: true, text: t('workbenchSkills.quickRunOk') },
        }));
      } else if (res.status === 'waiting_human') {
        setQuickRunFeedback((prev) => ({
          ...prev,
          [draft.draft_id]: {
            ok: false,
            text: res.human_instruction || t('workbenchSkills.quickRunWaitingHuman'),
          },
        }));
      } else {
        setQuickRunFeedback((prev) => ({
          ...prev,
          [draft.draft_id]: {
            ok: false,
            text: t('workbenchSkills.quickRunFailed', { reason: automationStopReason(res.stop_reason || res.status) }),
          },
        }));
      }
    } catch (err) {
      if (!mountedRef.current || viewRef.current !== viewKey) return;
      setQuickRunFeedback((prev) => ({
        ...prev,
        [draft.draft_id]: {
          ok: false,
          text: control?.signal.aborted ? t('workbenchFlow.studio.pagingStopped')
            : err instanceof Error ? err.message : t('workbenchSkills.changed'),
        },
      }));
    } finally {
      if (pageAbort.current === control) pageAbort.current = null;
      if (mountedRef.current && viewRef.current === viewKey) setRunningDraftId(null);
    }
  };
  return <section className={`gwb-scope gwb-task-draft${unified ? ' gwb-task-draft--unified' : ''}`} aria-busy={busy} data-testid="workbench-draft-list">
    {!unified && (
      <div className="gwb-skill-heading">
        <strong>{t('workbenchSkills.title')}</strong>
        <div className="gwb-skill-heading__ops">
          <button
            type="button"
            className="gwb-portal-jump-btn"
            data-testid="workbench-open-flow-studio-btn"
            onClick={() => dispatchOpenWorkflowsStudio({ appId })}
          >
            <Workflow size={12.5} className="gwb-portal-jump-btn__icon" aria-hidden />
            <span>{t('workbenchSkills.openStudio')}</span>
            <ArrowUpRight size={12.5} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden />
          </button>
          <button type="button" className="gwb-btn-secondary gwb-btn-sm" disabled={busy || editing}
            data-testid="skill-refresh" onClick={() => void update(undefined, true)}>{t('workbenchSkills.refresh')}</button>
        </div>
      </div>
    )}
    {busy && !unified && <small role="status">{t('workbenchSkills.loading')}</small>}
    {error && <div role="alert">{t('workbenchSkills.changed')}</div>}
    {catalog && !busy && <>
      {onMethod && catalog.methods?.map(method => (
        <button key={method.slug} type="button" className="gwb-btn-secondary" disabled={disabled || editing}
          data-testid="skill-method" onClick={() => onMethod(method)}>
          {method.slug} · {t('workbenchSkills.assist')}
        </button>
      ))}
      {catalog.unavailable?.map((key, i) => <div role="alert" key={key}>
        {t('workbenchFlow.stale', { n: i + 1 })}
        <button type="button" className="gwb-btn-secondary" disabled={editing} data-testid={'workbench-unstar-' + i}
          onClick={() => favorite(key, false)}>{t('workbenchFlow.unstar')}</button>
      </div>)}
      {[true, false].map((starred) => {
        const rows = entries.filter((row) => row.favorite === starred);
        if (!rows.length) return null;
        return <section className="gwb-flow-section" key={String(starred)}>
          <strong>{t(starred ? 'workbenchFlow.common' : 'workbenchFlow.available')}</strong>
          {rows.map(item => <EntryRow key={item.key} item={item} busy={busy || editing} disabled={disabled || editing}
            canSave={catalog.access.favorite} change={() => favorite(item.key, !starred)} onTrial={onTrial} />)}
        </section>;
      })}
    </>}
    {!unified && !busy && !error && !entries.length && !items.length && <small>{t('workbenchDraft.noSkills')}</small>}
    {!busy && selectedId && !items.some((d) => d.draft_id === selectedId) &&
      <div role="alert">{t('workbenchSkills.changed')}</div>}
    {items.map((draft) => {
      if (draft.status === 'needs_review') {
        const note = draft.summary;
        return <button type="button" className="gwb-btn-secondary"
          key={draft.draft_id} disabled={busy || editing || !note.teaching}
          onClick={() => dispatchOpenWorkflowsStudio({ appId })}>
          {note.name} · {t('workbenchTeaching.needsReview')} ↗
        </button>;
      }
      if (draft.purpose === 'automation' || draft.definition?.purpose === 'automation') {
        const riskTier = draft.summary.risk_tier;
        const riskKey = riskTier ? `workbenchFlow.studio.riskTier_${riskTier}` : null;
        const recordingBlocked = Boolean(draft.catalog?.recording_blocked);
        const isBatchWrite = recordingBlocked || Boolean(draft.catalog?.experience || draft.catalog?.check_role) ||
          (!isReadOnlyAutomationDraft(draft) && !canPreviewTableRead(draft, mode)) || riskTier === 'write_batch';
        const dynamicFields = runtimeInputs(draft);
        const paramValues = automationInputsByDraft[draft.draft_id] ?? {};
        const paramsExpanded = expandedParamDraftId === draft.draft_id;
        const isRunning = runningDraftId === draft.draft_id;
        const isCallable = !recordingBlocked && draft.summary.ai_callable !== false;
        const isToggling = togglingCallableId === draft.draft_id;
        const fb = quickRunFeedback[draft.draft_id];
        return <div className={`gwb-automation-row${unified ? ' gwb-automation-row--unified' : ''}`} key={draft.draft_id}>
          <div className="gwb-automation-row__main">
            <button type="button" className="gwb-btn-secondary gwb-automation-row__title"
              disabled={busy || editing}
              data-testid={`workbench-automation-draft-${draft.draft_id}`}
              onClick={() => dispatchOpenWorkflowsStudio({ appId, taskId: draft.flow_ref.task_id })}>
              <div className="gwb-automation-row__title-line">
                {unified && (
                  <span className="gwb-flow-type-badge gwb-flow-type-badge--action">
                    {t('workbenchSkills.typeBadgeAction')}
                  </span>
                )}
                <bdi>{draft.summary.name}</bdi>
              </div>
              <small>
                {t('workbenchFlow.studio.stepCount', { count: draft.definition?.steps?.length ?? 0 })}
                {riskKey ? ` · ${t(riskKey)}` : ''}
                {recordingBlocked ? ` · ${t('workbenchFlow.studio.recordingReviewRequired')}` : ''}
                {dynamicFields.length > 0 ? ` · ${t('workbenchSkills.paramCountHint', { count: dynamicFields.length })}` : ''}
              </small>
            </button>
          </div>
          <div className="gwb-automation-row__foot">
            {tabId && (
              isBatchWrite ? (
                <button
                  type="button"
                  className="gwb-btn-primary gwb-btn-sm"
                  disabled={busy || editing}
                  data-testid={`workbench-automation-quickrun-${draft.draft_id}`}
                  onClick={() => dispatchOpenWorkflowsStudio({ appId, taskId: draft.flow_ref.task_id })}
                >
                  <span>{t(draft.catalog?.experience || draft.catalog?.check_role ? 'workbenchSkills.openStudio' : recordingBlocked
                    ? 'workbenchTeaching.openStudioRefine' : 'workbenchSkills.openBatchRun')}</span>
                  <ArrowUpRight size={12} aria-hidden />
                </button>
              ) : (
                <button
                  type="button"
                  className="gwb-btn-primary gwb-btn-sm"
                  disabled={flowRunBlocked || busy || editing || Boolean(runningDraftId)}
                  data-testid={`workbench-automation-quickrun-${draft.draft_id}`}
                  onClick={() => void handleQuickRunAutomation(draft)}
                >
                  <Play size={11.5} aria-hidden />
                  <span>
                    {isRunning
                      ? t('workbenchSkills.runningFlow')
                      : paramsExpanded
                        ? t('workbenchSkills.collapseParams')
                        : t('workbenchSkills.quickRun')}
                  </span>
                </button>
              )
            )}
            {draft.catalog?.experience ? (
              <button type="button" className="gwb-btn-secondary"
                onClick={() => dispatchOpenWorkflowsStudio({ appId, taskId: draft.flow_ref.task_id })}>
                {t(isCallable ? 'workbenchFlow.studio.publishedRead' : 'workbenchFlow.studio.reviewRead')}
              </button>
            ) : <button
              type="button"
              className={`gwb-ai-callable-pill${isCallable ? ' is-on' : ''}`}
              disabled={recordingBlocked || isToggling || busy || editing}
              aria-pressed={isCallable}
              title={t(isCallable ? 'workbenchSkills.aiCallableOnTip' : 'workbenchSkills.aiCallableOffTip')}
              data-testid={`workbench-automation-callable-${draft.draft_id}`}
              onClick={() => void handleToggleAutomationCallable(draft)}
            >
              <Sparkles size={11} aria-hidden />
              <span>{t(isCallable ? 'workbenchSkills.aiCallableOn' : 'workbenchSkills.aiCallableOff')}</span>
            </button>}
          </div>
          {!recordingBlocked && paramsExpanded && dynamicFields.length > 0 && (
            <div className="gwb-automation-params" data-testid={`workbench-automation-params-${draft.draft_id}`}>
              <div className="gwb-automation-params__hint">{t('workbenchSkills.quickRunParamsHint')}</div>
              <div className="gwb-automation-params__grid">
                {dynamicFields.map((field) => (
                  <label key={field.ref} className="gwb-automation-params__field">
                    <span>{field.label}</span>
                    <input
                      type="text"
                      maxLength={draft.catalog?.parameterized_page ? 120 : 4096} autoComplete="off"
                      disabled={isRunning}
                      value={paramValues[field.ref] ?? ''}
                      placeholder={t('workbenchFlow.studio.trialInputPlaceholder', { label: field.label })}
                      onChange={(ev) => {
                        setQuickRunFeedback(prev => {
                          const next = { ...prev };
                          delete next[draft.draft_id];
                          return next;
                        });
                        setAutomationInputsByDraft((prev) => ({
                          ...prev,
                          [draft.draft_id]: {
                            ...(prev[draft.draft_id] ?? {}),
                            [field.ref]: ev.target.value,
                          },
                        }));
                      }}
                    />
                  </label>
                ))}
              </div>
              <div className="gwb-automation-params__actions">
                <button
                  type="button"
                  className="gwb-btn-primary gwb-btn-sm"
                  disabled={flowRunBlocked || isRunning || Boolean(runningDraftId)}
                  data-testid={`workbench-automation-exec-params-${draft.draft_id}`}
                  onClick={() => void handleQuickRunAutomation(draft, paramValues)}
                >
                  <Play size={11.5} aria-hidden />
                  <span>{isRunning ? t('workbenchSkills.runningFlow') : draft.catalog?.parameterized_page
                    ? t(fb?.previewId
                      ? draft.catalog.read_paging ? 'workbenchFlow.studio.confirmPaging' : 'workbenchFlow.studio.executePage'
                      : 'workbenchFlow.studio.previewPage')
                    : t('workbenchSkills.quickRunConfirm')}</span>
                </button>
                {isRunning && pageAbort.current && <button type="button" className="gwb-btn-secondary"
                  onClick={() => pageAbort.current?.abort()}>{t('workbenchFlow.studio.stopPaging')}</button>}
                <button
                  type="button"
                  className="gwb-portal-jump-btn"
                  disabled={isRunning}
                  onClick={() => dispatchOpenWorkflowsStudio({ appId, taskId: draft.flow_ref.task_id })}
                >
                  <FileSpreadsheet size={12} className="gwb-portal-jump-btn__icon" aria-hidden />
                  <span>{t('workbenchSkills.quickRunBatchExcel')}</span>
                  <ArrowUpRight size={12} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden />
                </button>
              </div>
            </div>
          )}
          {fb && (
            <div className={`gwb-automation-row__status ${fb.ok ? 'is-ok' : 'is-warn'}`} role="status">
              <span>{fb.text}</span>
              {!fb.ok && (
                <button
                  type="button"
                  className="gwb-portal-jump-btn"
                  onClick={() => dispatchOpenWorkflowsStudio({ appId, taskId: draft.flow_ref.task_id })}
                >
                  <span>{t('workbenchSkills.openStudio')}</span>
                  <ArrowUpRight size={12} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden />
                </button>
              )}
            </div>
          )}
        </div>;
      }
      if (!pinnedRead(draft)) return <div key={draft.draft_id} role="alert">{t('workbenchSkills.missing')}</div>;
      const d = draft.summary;
      const a = draft.activation;
      const live = enabledRead(draft);
      const status = a?.status === 'active' && !live ? 'unavailable' : a?.status ?? 'unavailable';
      const allowTrial = !a?.activation_id && !!a?.version && ['testing', 'invalid', 'ready'].includes(status);
      const trial = trialInput(draft, input);
      const version = a?.version;
      return <article key={draft.draft_id} className="gwb-task-draft gwb-skill-entry">
        <button type="button" disabled={busy || editing} data-testid="workbench-draft-select" aria-expanded={active === draft.draft_id}
          className="gwb-btn-secondary" onClick={() => {
            setInput({});
            setActive(active === draft.draft_id ? undefined : draft.draft_id);
          }}>{d.name} · r{draft.flow_ref.revision} · {t('workbenchSkills.' + status)}</button>
        {active === draft.draft_id && <>
          {catalog?.access?.design && draft.editable && <TaskEditor row={draft} scope={scope}
            onDirty={setEditing} disabled={busy || disabled}
            onChange={(next) => { setActive(next.draft_id); void update(); }} />}
          {!editing && !draft.pending && <>
          {status === 'invalid' || status === 'unavailable'
            ? <div role="alert" data-testid="skill-invalid">{t('workbenchSkills.missing')}</div>
            : live ? <small>{t('workbenchSkills.check')}</small>
              : <small>{t(a?.variable ? 'workbenchSkills.variable' : 'workbenchSkills.fixed', { passed: a?.passed })}</small>}
          {version && (a?.activation_id || status === 'ready') &&
            <button type="button" className="gwb-btn-secondary" data-testid="skill-switch"
              disabled={busy || (disabled && !a?.activation_id)} onClick={() => void update(() =>
                switchTaskRevision({
                  ...scope, draft_id: draft.draft_id, flow_ref: draft.flow_ref, edit_version: draft.edit_version,
                  request_id: crypto.getRandomValues(new Uint32Array(4)).join('-'), version, enable: !a?.activation_id,
                }))}>
              {t(a?.activation_id ? 'workbenchSkills.disable' : 'workbenchSkills.enable')}
            </button>}
          {d.sources.map((s, i) => <div key={i}>
            {['s' + (i + 1), s.app_id, s.server, s.tool, s.grain, s.key_path].filter(Boolean).join(' · ')}
          </div>)}
          {d.teaching && <small>{t('workbenchTeaching.readOnly')}</small>}
          <Goals goals={d.goals} />
          {d.context.map((text, i) => <bdi key={i}>{text}</bdi>)}
          {d.exclusions.map((text, i) => <div key={i}>{t('workbenchPlan.exclude')} · <bdi>{text}</bdi></div>)}
          {d.parameters.map(({ target, type, mode, value, choices, period }) => mode === 'relative_date'
            ? target.endsWith('.from_date') && <div key={target}>
              {target.split('.')[0]} · {t('workbenchDraft.' + period)} · {d.time_zone}
            </div> : <label key={target}>
            {target} · {t('workbenchDraft.' + type)}
            {mode === 'fixed' ? ' · ' + t('workbenchDraft.fixed') + ' ' + JSON.stringify(value)
              : choices ? <select data-testid={'workbench-draft-value-' + target} value={input[target] ?? ''}
                onChange={(e) => setInput({ ...input, [target]: e.target.value })}>
                <option value="">{t('workbenchDraft.select')}</option>
                {choices.map((v) => <option key={String(v)} value={String(v)}>{String(v)}</option>)}
              </select> : type === 'boolean' ? <select data-testid={'workbench-draft-value-' + target} value={input[target] ?? ''}
                onChange={(e) => setInput({ ...input, [target]: e.target.value })}>
                <option value="">{t('workbenchDraft.select')}</option>
                <option value="true">{t('workbenchDraft.yes')}</option>
                <option value="false">{t('workbenchDraft.no')}</option>
              </select> : <input data-testid={'workbench-draft-value-' + target} maxLength={80}
                type={type === 'date' ? 'date' : 'text'} value={input[target] ?? ''}
                onChange={(e) => setInput({ ...input, [target]: e.target.value })} />}
          </label>)}
          {d.sources.some((s) => s.kind === 'api') && <small>{t('workbenchDraft.applyFilters')}</small>}
          {(live || allowTrial) && <>
            <small>{t(disabled ? 'workbenchPlan.blocked' : live ? 'workbenchSkills.confirm' : 'workbenchDraft.trialNotice')}</small>
            <button type="button" data-testid={live ? 'skill-run' : 'workbench-draft-trial'} className="gwb-btn-primary"
              disabled={busy || disabled || !trial} onClick={() => trial && onTrial(draft.prompt,
                live ? { ...trial, activation_id: a!.activation_id! } : trial)}>
              {t(live ? 'workbenchSkills.run' : 'workbenchDraft.review')}
            </button>
          </>}
          </>}
        </>}
      </article>;
    })}
  </section>;
}

export function OaDraftPrefillReviewCard({ review }: { review: OaDraftPrefillReviewCardModel }) {
  const { t } = useTranslation();
  return (
    <article className="gwb-card" data-testid="oa-draft-prefill-review-card">
      <header className="gwb-card-head">
        <strong>{t('workbenchPrefill.title')}</strong>
        <span data-testid="oa-draft-submit-state">
          {review.submitted ? t('workbenchPrefill.submitted') : t('workbenchPrefill.draftOnlyBadge')}
        </span>
      </header>
      <p className="gwb-notice" data-testid="oa-draft-notice">
        {t('workbenchPrefill.draftOnlyNotice')}
      </p>
      {review.blocked_reason && (
        <p className="gwb-error" data-testid="oa-draft-blocked-reason">
          {t('workbenchPrefill.blockedPrefix', { reason: review.blocked_reason })}
        </p>
      )}
      {review.excluded_review_count > 0 && (
        <p className="gwb-muted" data-testid="oa-draft-excluded-count">
          {t('workbenchPrefill.excludedCount', { count: review.excluded_review_count })}
        </p>
      )}
      <div className="gwb-prefill-fields">
        {review.fields.map((field) => (
          <div key={field.field_id} className="gwb-prefill-field-row" data-testid={`oa-draft-field-${field.field_id}`}>
            <div>
              <strong>{field.label}</strong>
              <small>
                {t('workbenchPrefill.sourceTransform', {
                  source: field.source_dataset_ref || '-',
                  transform: field.transform || 'identity',
                })}
              </small>
            </div>
            <div>
              <span>{t('workbenchPrefill.beforeValue', { value: field.original_value || '-' })}</span>
              <span> · </span>
              <span>{t('workbenchPrefill.proposedValue', { value: field.proposed_value || '-' })}</span>
              <span> · </span>
              <span>{t('workbenchPrefill.actualValue', { value: field.actual_value ?? '-' })}</span>
            </div>
            <small data-testid={`oa-draft-field-status-${field.field_id}`}>
              {t(`workbenchPrefill.status.${field.review_status}`)}
              {field.error_code ? ` (${field.error_code})` : ''}
            </small>
          </div>
        ))}
      </div>
    </article>
  );
}
