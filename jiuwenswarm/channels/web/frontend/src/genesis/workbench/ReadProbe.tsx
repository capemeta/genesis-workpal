import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { WorkbenchSemanticLocator, WorkbenchPickOptions } from '../../types/electron';

import { requestRepair, type CatalogScope } from './workbenchApi';

type Suggestion = { ticket: string; index: number; locator: WorkbenchSemanticLocator };
const describe = (loc: WorkbenchSemanticLocator) => loc.by === 'role' ? loc.name : loc.value;

type Slot = 'region' | 'first' | 'second' | 'within' | 'next';
type Selection = Partial<Record<Slot, WorkbenchSemanticLocator>>;
type Field = NonNullable<WorkbenchPickOptions['layout']>['fields'][number];

export function ReadProbe({ tabId, disabled, onChoose, repair }: {
  repair?: CatalogScope & { scope: string; provider_revision: string; host: string };
  tabId: string; disabled: boolean; onChoose?: () => void;
}) {
  const { t } = useTranslation();
  const host = window.jiuwenDesktop?.workbench;
  const [picks, setPicks] = useState<Selection>({});
  const [documentKey, setDocumentKey] = useState<string>();
  const [by, setBy] = useState<Field['by']>('data_field');
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [web, setWeb] = useState(true);
  const [asking, setAsking] = useState(false);
  const [consent, setConsent] = useState(false);
  const [suggestion, setSuggestion] = useState<Suggestion>();
  const [unavailable, setUnavailable] = useState(false);
  const [issue, setIssue] = useState(false);
  const [count, setCount] = useState<number>();
  const epoch = useRef(0);
  const running = useRef(false);
  const tr = (name: string) => t('workbenchProbe.' + name);
  const clear = () => {
    setIssue(false);
    setCount(undefined);
    setConsent(false);
    setSuggestion(undefined);
    setUnavailable(false);
  };
  useEffect(() => () => {
    epoch.current++;
    if (running.current) void host?.cancelPickTarget?.(tabId).catch(() => {});
  }, [host, tabId]);
  useEffect(() => host?.onTabStateChanged?.(state => {
    if (state.tabId !== tabId || (!state.loading && !state.hibernated && state.visible)) return;
    if (!documentKey && !running.current) return;
    epoch.current++;
    setBusy(false);
    clear();
    setIssue(true);
  }), [host, tabId, documentKey]);
  const { region, first, second, within, next } = picks;
  const ready = !!(region && first && second && value.trim() && documentKey && !!within === !!next);
  const layout: WorkbenchPickOptions['layout'] = region && first && second && value.trim() ? {
    region, samples: [first, second],
    fields: [{ name: 'key', by, value: value.trim(), cardinality: 'one' }],
  } : undefined;
  async function suggest(previous?: Suggestion) {
    if (running.current || !repair || disabled || !host?.pickTargetElement || !layout || !within || !documentKey) return;
    const generation = ++epoch.current;
    setAsking(true);
    const common = { documentKey, layout, within };
    clear();
    running.current = true;
    setBusy(true);
    try {
      let ticket = previous?.ticket;
      let index = previous?.index;
      if (!previous) {
        const observed = await host.pickTargetElement(tabId, { ...common, kind: 'candidates' });
        if (generation !== epoch.current) return;
        if (!observed.ok || !observed.ticket || !observed.candidates?.length) throw Error();
        ticket = observed.ticket;
        const reply = await requestRepair(repair, observed.candidates);
        if (generation !== epoch.current) return;
        if (reply.advisory !== true || !Number.isInteger(reply.index) || !observed.candidates[reply.index]) throw Error();
        index = reply.index;
      }
      if (!ticket || index === undefined) throw Error();
      const checked = await host.pickTargetElement(tabId, {
        ...common, kind: previous ? 'confirm' : 'review', ticket, index,
      });
      if (generation !== epoch.current) return;
      if (!checked.ok || checked.documentKey !== documentKey || !checked.locator) throw Error();
      if (!previous) {
        setSuggestion({ ticket, index, locator: checked.locator });
      } else {
        if (JSON.stringify(previous.locator) !== JSON.stringify(checked.locator)) throw Error();
        setPicks({ ...picks, next: checked.locator });
      }
    } catch {
      if (generation === epoch.current) setUnavailable(true);
    } finally {
      running.current = false;
      setAsking(false);
      if (generation === epoch.current) setBusy(false);
    }
  }
  async function pick(slot?: Slot) {
    if (running.current || disabled || !host?.pickTargetElement || (!slot && !ready)) return;
    clear();
    running.current = true;
    setBusy(true);
    const ticket = ++epoch.current;
    const options: WorkbenchPickOptions = slot ? { kind: slot === 'next' ? 'control' : 'anchor', documentKey } : {
      kind: 'preview', documentKey,
      layout,
      next: within && next ? { within, locator: next } : undefined,
    };
    try {
      const result = await host.pickTargetElement(tabId, options);
      if (ticket !== epoch.current || result.cancelled) return;
      if (!result.ok) throw Error();
      if (!slot) {
        if (!Number.isSafeInteger(result.observed) || result.observed! < 2) throw Error();
        setCount(result.observed);
      } else {
        if (!result.picked || !result.locator || !result.documentKey ||
            (documentKey && documentKey !== result.documentKey)) throw Error();
        setDocumentKey(result.documentKey);
        setPicks({ ...picks, [slot]: result.locator });
      }
    } catch {
      if (ticket === epoch.current) setIssue(true);
    } finally {
      running.current = false;
      if (ticket === epoch.current) setBusy(false);
    }
  }
  if (!host?.pickTargetElement) return null;
  return <details className="gwb-task-draft gwb-read-probe" onToggle={event => {
    if (!event.currentTarget.open) {
      epoch.current++;
      setBusy(false);
      clear();
    }
  }}>
    <summary data-testid="workbench-probe-open">{tr('title')}</summary>
    <div className="gwb-flow-switch">
      {(['web', 'authorized'] as const).map(mode =>
        <button type="button" data-testid={'workbench-probe-' + mode} key={mode}
          disabled={disabled || busy} aria-pressed={web === (mode === 'web')} onClick={() => {
            clear();
            setWeb(mode === 'web');
          }}>{tr(mode)}</button>)}
    </div>
    {!web ? <>
      <p>{tr('authorizedHint')}</p>
      {onChoose && <button type="button" disabled={disabled} className="gwb-btn-secondary"
        data-testid="workbench-probe-choose" onClick={onChoose}>{t('workbenchTeaching.link')}</button>}
    </> : <>
    <fieldset disabled={disabled || busy} className="gwb-flow-controls">
      <small>{tr('hint')}</small>
      {(['region','first','second','within','next'] as Slot[]).map(slot => {
        const loc = picks[slot];
        return <button type="button" className="gwb-btn-secondary" key={slot} data-testid={'workbench-pick-' + slot}
          onClick={() => void pick(slot)}>
          {tr(slot)} {loc && <bdi>{loc.by === 'role' ? loc.name : loc.value}</bdi>}
        </button>;
      })}
      <label>{tr('field')}
        <select data-testid="workbench-probe-by" value={by} onChange={e => { clear(); setBy(e.target.value as Field['by']); }}>
          <option value="data_field">data-field</option><option value="test_id">data-testid</option>
          <option value="class">class</option><option value="itemprop">itemprop</option>
        </select>
        <input data-testid="workbench-probe-field" value={value} maxLength={120} placeholder={tr('example')}
          onChange={e => { clear(); setValue(e.target.value); }} />
      </label>
      {repair && layout && within && <section className="gwb-repair">
        {suggestion ? <>
          <strong>{tr('compare')}</strong>
          <div>{tr('within')} · <bdi>{describe(within)}</bdi></div>
          <div>{tr('next')} · <bdi>{next ? describe(next) : tr('empty')}</bdi> → <bdi>{describe(suggestion.locator)}</bdi></div>
          <small>{tr('impact')}</small>
          <button type="button" className="gwb-btn-secondary" data-testid="workbench-probe-adopt"
            onClick={() => void suggest(suggestion)}>{tr('adopt')}</button>
        </> : consent ? <>
          <small>{t('workbenchProbe.consent', { host: repair.host })}</small>
          <button type="button" className="gwb-btn-secondary" data-testid="workbench-probe-approve"
            onClick={() => void suggest()}>{tr('approve')}</button>
        </> : <button type="button" className="gwb-btn-secondary" data-testid="workbench-probe-suggest"
          onClick={() => { clear(); setConsent(true); }}>{tr('suggest')}</button>}
        {(consent || suggestion) && <button type="button" className="gwb-btn-secondary"
          data-testid="workbench-probe-cancel" onClick={clear}>{t('workbenchDraft.cancel')}</button>}
        {asking && busy && <small role="status">{tr('checking')}</small>}
        {unavailable && <p role="alert">{tr('unavailable')}</p>}
      </section>}
      <button type="button" className="gwb-btn-primary" data-testid="workbench-probe-read"
        disabled={!ready} onClick={() => void pick()}>{tr('read')}</button>
      <button type="button" className="gwb-btn-secondary" data-testid="workbench-probe-reset"
        onClick={() => { clear(); setPicks({}); setDocumentKey(undefined); }}>{tr('reset')}</button>
    </fieldset>
    {issue && <p role="alert">{tr('error')}</p>}
    {count && <p role="status" data-testid="workbench-probe-observation">{t('workbenchProbe.observed', { n: count })}</p>}
    </>}
  </details>;
}
