import { ArrowUpRight } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { RecordedControlHint, TeachingCapture } from '../../types/electron';
import { runtimeInputs, missingRuntimeInput } from './automationAdmission';
import { clearTaskDirectoryCache, readDirectory } from './TaskDraftCards';
import { dispatchOpenWorkflowsStudio } from './workbenchBridgeEvents';
import {
  automationStopReason,
  compileTeachingNote,
  runAutomationDraft,
  saveTeaching,
  type AutomationRunResult,
  type TaskCatalog,
  type TaskDraft,
  type Teaching,
  type TeachingNote,
  type VerifiedInput,
} from './workbenchApi';

export type TeachingEditor = Teaching & {
  session: string;
  scope?: string;
  originalId?: string;
  name: string;
  live?: TeachingCapture;
  busy?: boolean;
  error?: string;
  insertAt?: number;
  repair?: number;
  baseId?: string;
  savedNoteId?: string;
  saved?: boolean;
  compiledDraft?: TaskDraft;
  discard?: boolean;
};

export function newTeaching(note?: TeachingNote): TeachingEditor {
  return { session: crypto.getRandomValues(new Uint32Array(4)).join('-'), version: 3, name: note?.summary.name ?? '', steps: [], gaps: [], originalId: note?.draft_id,
    ...note?.summary.teaching };
}

export function mergeCapture(editor: TeachingEditor, result: TeachingCapture): TeachingEditor {
  if (result.version !== 3 || result.recording !== false || result.recordingId !== editor.live?.recordingId ||
      !result.steps || result.steps.length !== result.stepCount || !Array.isArray(result.gaps) ||
      result.steps.some((s) => !s.eventId) || new Set(result.steps.map((s) => s.eventId)).size !== result.steps.length) {
    throw Error('Invalid capture');
  }
  const at = editor.insertAt ?? editor.steps.length;
  const offset = Math.max(0, ...editor.steps.map((s) => s.frame));
  const mergedControls: Record<string, RecordedControlHint> = { ...(editor.controls ?? {}) };
  const added = result.steps.slice(0, 240 - editor.steps.length).map(({ kind, frame, control, controlRef, control_ref, frame_origin }) => {
    const newFrame = frame + offset;
    const rawRef = controlRef ?? control_ref;
    let mappedRef: string | undefined;
    if (frame_origin === 'main' && rawRef === `c_${frame}_${control}` && result.controls?.[rawRef]) {
      mappedRef = `c_${newFrame}_${control}`;
      if (Object.keys(mergedControls).length < 120 || mergedControls[mappedRef]) {
        mergedControls[mappedRef] = result.controls[rawRef];
      } else {
        mappedRef = undefined;
      }
    }
    return {
      kind, frame: newFrame, control,
      ...(mappedRef ? { control_ref: mappedRef, frame_origin: 'main' as const } : {}),
    };
  });
  const steps = [...editor.steps.slice(0, at), ...added, ...editor.steps.slice(at)];
  const complete = added.length > 0 && added.length === result.stepCount && !result.limitReached &&
    !result.gaps.length && added.every((step) => step.frame_origin === 'main');
  const gaps = editor.gaps.filter((_, i) => i !== editor.repair || !complete)
    .map((g) => ({ ...g, after: g.after > at ? g.after + added.length : g.after }));
  for (const g of result.gaps) gaps.push({ reason: g.reason, after: at + Math.min(g.after, added.length) });
  if ((result.limitReached || steps.length >= 240 || added.length < result.stepCount) &&
      !gaps.some((g) => g.reason === 'limit')) gaps.push({ reason: 'limit', after: at + added.length });
  if (gaps.length > 64) gaps.splice(63, gaps.length, { reason: 'limit', after: at + added.length });
  const hasControls = Object.keys(mergedControls).length > 0;
  return {
    ...editor,
    steps,
    gaps,
    ...(hasControls ? { controls: mergedControls } : {}),
    ...(result.pagePath || editor.page_path ? { page_path: editor.page_path || result.pagePath } : {}),
    busy: false,
    live: undefined,
    insertAt: undefined,
    repair: undefined,
    error: !added.length && !result.gaps.length ? 'empty' : undefined,
  };
}

export function TeachingPanel({ tabId, tabUrl, appId, agentId, mode, editor: e, change, disabled }: {
  tabId: string; tabUrl?: string; appId: string; agentId: string; mode: VerifiedInput['mode']; editor: TeachingEditor;
  change: (next?: TeachingEditor) => void; disabled: boolean;
}) {
  const { t } = useTranslation();
  const tr = (key: string, params?: Record<string, unknown>) => t('workbenchTeaching.' + key, params);
  const [catalog, setCatalog] = useState<TaskCatalog>();
  const [failed, setFailed] = useState(false);
  const [reload, setReload] = useState(0);
  const [debugBusy, setDebugBusy] = useState(false);
  const [previewInputs, setPreviewInputs] = useState<Record<string, string>>({});
  const previewKey = JSON.stringify([appId, agentId, mode, tabId, tabUrl, e.session, e.compiledDraft?.draft_id]);
  const previewRef = useRef(previewKey);
  const inFlight = useRef(false);
  useEffect(() => {
    previewRef.current = previewKey;
    setPreviewInputs({});
    setDebugResult(null);
    setDebugError(null);
    setDebugBusy(false);
    inFlight.current = false;
    return () => { previewRef.current = ''; };
  }, [previewKey]);
  const [debugResult, setDebugResult] = useState<AutomationRunResult | null>(null);
  const [debugError, setDebugError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const wb = window.jiuwenDesktop?.workbench;
  useEffect(() => {
    let current = true;
    setCatalog(undefined);
    setFailed(false);
    readDirectory({ app_id: appId, agent_id: agentId, mode }).then((data) => {
      if (!current) return;
      if (!/^[a-f0-9]{64}$/.test(data.scope) || !Array.isArray(data.drafts)) setFailed(true);
      else setCatalog(data);
    }).catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [appId, agentId, mode, reload]);
  const preparing = !catalog && !failed;
  const mismatch = !!catalog && ((e.scope && e.scope !== catalog.scope) ||
    (e.originalId && !catalog.drafts.some((d) => d.draft_id === e.originalId)));
  const locked = !!(disabled || e.busy || !catalog || mismatch);

  useEffect(() => {
    if (!e.live || e.busy || !wb?.getRecordingStatus) return;
    let current = true;
    const poll = setTimeout(async () => {
      try {
        const live = await wb.getRecordingStatus!(tabId);
        if (!live.recording || live.recordingId !== e.live?.recordingId) throw Error();
        if (current) change({ ...e, live });
      } catch {
        if (current) change({ ...e, error: 'interrupted' });
      }
    }, 1000);
    return () => { current = false; clearTimeout(poll); };
  }, [tabId, wb, e, change]);

  async function capture(action: 'start' | 'pause' | 'stop' | 'drop', at = e.steps.length, repair?: number) {
    if (e.busy) return;
    change({ ...e, busy: true, error: undefined });
    try {
      if (!wb?.startRecording || !wb.pauseRecording || !wb.stopRecording || !wb.getRecordingStatus) {
        change({ ...e, busy: false, error: 'incompatible' });
        return;
      }
      if (action === 'start' && catalog && !locked) {
        const live = await wb.startRecording(tabId);
        if (live.version !== 3 || !live.recordingId || !live.recording) throw Error();
        change({ ...e, scope: catalog.scope, live, busy: false, error: undefined, insertAt: at, repair });
      } else if (e.live && action === 'pause') {
        const live = await wb.pauseRecording(tabId, e.live.recordingId, !e.live.paused);
        if (live.recordingId !== e.live.recordingId || live.paused === e.live.paused) throw Error();
        change({ ...e, live, busy: false, error: undefined });
      } else if (e.live) {
        const result = await wb.stopRecording(tabId, e.live.recordingId);
        change(action === 'drop' ? undefined : mergeCapture(e, result));
      }
    } catch {
      const status = await wb?.getRecordingStatus?.(tabId).catch(() => undefined);
      if (action === 'drop' && status?.recording === false) change();
      else change({ ...e, busy: false, error: 'interrupted' });
    }
  }

  async function saveAndCompile() {
    if (locked || !catalog || e.live || !e.name.trim()) return;
    change({ ...e, busy: true, error: undefined });
    const name = e.name.trim();
    let noteId = e.savedNoteId;
    try {
      if (!noteId) {
        const usedRefs = new Set(e.steps.map((s) => s.control_ref).filter((r): r is string => Boolean(r)));
        const filteredControls = e.controls
          ? Object.fromEntries(Object.entries(e.controls).filter(([k]) => usedRefs.has(k)))
          : undefined;
        const saved = await saveTeaching({
          app_id: appId,
          agent_id: agentId,
          mode,
          scope: catalog.scope,
          version: 3,
          steps: e.steps,
          gaps: e.gaps,
          ...(filteredControls && Object.keys(filteredControls).length ? { controls: filteredControls } : {}),
          ...(e.page_path ? { page_path: e.page_path } : {}),
          name,
          read_only: false,
        });
        noteId = saved.draft_id;
        clearTaskDirectoryCache();
      }
      const compiled = await compileTeachingNote(
        { app_id: appId, agent_id: agentId, mode },
        noteId,
        { compile_mode: 'direct', name },
      );
      clearTaskDirectoryCache();
      if (!mountedRef.current) return;
      setDebugResult(null);
      setDebugError(null);
      change({ ...e, savedNoteId: noteId, saved: true, compiledDraft: compiled, busy: false, error: undefined });
    } catch (err) {
      if (!mountedRef.current) return;
      const errCode = (err as { code?: string; message?: string } | null)?.code || '';
      const errMsg = err instanceof Error ? err.message : '';
      const isConflict =
        errCode === 'WORKBENCH_COMPILE_NAME_CONFLICT'
        || errMsg.includes('WORKBENCH_COMPILE_NAME_CONFLICT');
      change({
        ...e,
        ...(noteId ? { savedNoteId: noteId } : {}),
        busy: false,
        error: isConflict ? 'compileNameConflict' : 'invalid',
      });
    }
  }

  async function runCompiledDebugTrial() {
    const draft = e.compiledDraft;
    if (!draft || draft.catalog?.recording_blocked || inFlight.current || disabled || !tabId) return;
    const missing = missingRuntimeInput(runtimeInputs(draft), previewInputs);
    if (missing) {
      setDebugError(t('workbenchFlow.studio.trialInputMissingWarn', { label: missing.label }));
      return;
    }
    const current = () => mountedRef.current && previewRef.current === previewKey;
    inFlight.current = true;
    setDebugBusy(true);
    setDebugError(null);
    let expectedOrigin: string | undefined;
    try {
      if (tabUrl) expectedOrigin = new URL(tabUrl).origin;
    } catch {}
    try {
      const res = await runAutomationDraft(
        { app_id: appId, agent_id: agentId, mode },
        draft.draft_id,
        {
          tab_id: tabId,
          expected_origin: expectedOrigin,
          execution_mode: 'dry_run',
          inputs: { ...previewInputs },
        },
      );
      if (!current()) return;
      if (res.execution_mode !== 'dry_run' || res.single_step_id) {
        setDebugError(tr('invalid'));
        return;
      }
      setDebugResult(res);
    } catch (err) {
      if (!current()) return;
      setDebugError(err instanceof Error ? err.message : tr('invalid'));
    } finally {
      if (current()) {
        setDebugBusy(false);
        inFlight.current = false;
      }
    }
  }

  if (e.saved) {
    const draft = e.compiledDraft;
    const stepCount = draft?.definition?.steps?.length ?? e.steps.length;
    const reviewCount = draft?.catalog?.review_items?.length ?? 0;
    const parameters = runtimeInputs(draft);
    const debugPassed = debugResult?.status === 'completed' && debugResult.execution_mode === 'dry_run';
    const debugStopped = Boolean(debugResult && debugResult.status !== 'completed');
    return (
      <section className="gwb-scope gwb-teaching gwb-teaching-verified" role="status" data-testid="teaching-compiled-card">
        <strong>{draft ? tr('compiledTitle', { name: draft.summary.name }) : tr('saved')}</strong>
        <p>
          {tr('compiledMeta', {
            steps: stepCount,
            reviewNote: reviewCount > 0 ? tr('compiledReviewNote', { count: reviewCount }) : '',
          })}
        </p>

        {draft?.catalog?.recording_blocked && <p>{t('workbenchFlow.studio.recordingReviewRequired')}</p>}
        {draft && !draft.catalog?.recording_blocked && (
          <div className="wfs-trial-inputs__grid">
            {parameters.map(({ ref, label, required }) => (
              <label key={ref} className="wfs-trial-inputs__field">
                <span>{label}</span>
                <input type="text" required={required} autoComplete="off" maxLength={4096} disabled={debugBusy || disabled}
                  data-testid={`teaching-param-${ref}`} value={previewInputs[ref] ?? ''}
                  onChange={event => {
                    setPreviewInputs({ ...previewInputs, [ref]: event.currentTarget.value });
                    setDebugResult(null);
                    setDebugError(null);
                  }} />
              </label>
            ))}
          </div>
        )}
        {draft?.catalog?.requires_batch && <p>{t('workbenchFlow.studio.previewOnly')}</p>}
        {debugPassed && (
          <div className="gwb-automation-row__status is-ok" data-testid="teaching-debug-passed">
            <span>{tr('debugPassed')}</span>
          </div>
        )}
        {debugStopped && (
          <div className="gwb-automation-row__status is-warn" role="alert" data-testid="teaching-debug-stopped">
            <span>{tr('debugStopped', { reason: automationStopReason(debugResult?.stop_reason || debugResult?.status || 'FAILED') })}</span>
          </div>
        )}
        {debugError && (
          <div className="gwb-automation-row__status is-warn" role="alert">
            <span>{debugError}</span>
          </div>
        )}

        <div className="gwb-teaching-actions">
          {draft && (
            <button
              type="button"
              className={debugPassed || debugStopped ? 'gwb-btn-secondary' : 'gwb-btn-primary'}
              disabled={debugBusy || disabled || !tabId || draft.catalog?.recording_blocked}
              data-testid="workbench-teaching-debug-run-btn"
              onClick={() => void runCompiledDebugTrial()}
            >
              {debugBusy ? tr('debugRunningBtn') : tr('debugRunBtn')}
            </button>
          )}
          <button
            type="button"
            className={debugStopped ? 'gwb-btn-primary gwb-portal-jump-btn--solid' : 'gwb-portal-jump-btn'}
            disabled={debugBusy}
            data-testid="workbench-teaching-open-studio-btn"
            onClick={() => {
              const targetTaskId = draft?.flow_ref?.task_id;
              change();
              dispatchOpenWorkflowsStudio({ appId, ...(targetTaskId ? { taskId: targetTaskId } : {}) });
            }}
          >
            <span>{tr('openStudioRefine')}</span>
            <ArrowUpRight size={13} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden />
          </button>
          <button
            type="button"
            className={debugPassed ? 'gwb-btn-primary' : 'gwb-btn-secondary'}
            disabled={debugBusy}
            data-testid="workbench-teaching-done-btn"
            onClick={() => change()}
          >
            {tr('backToTaskList')}
          </button>
        </div>
      </section>
    );
  }

  const issues = [...e.gaps, ...(e.live?.gaps ?? [])];
  const previewSteps = e.steps.slice(0, 4);
  return <section className="gwb-scope gwb-teaching" data-testid="teaching">
    <strong>{tr('title')} · {e.steps.length + (e.live?.stepCount ?? 0)} / 240</strong>
    <p>
      {e.live
        ? tr(e.live.paused ? 'paused' : 'live')
        : e.steps.length
          ? tr('reviewCompact', { count: e.steps.length })
          : tr('intro')}
    </p>
    {(mismatch || e.error || failed) && <div role="alert">{tr(mismatch ? 'changed' : e.error || 'invalid')}
      {failed && <button onClick={() => setReload(reload + 1)}>{tr('retry')}</button>}</div>}
    {e.live?.latest && <div role="status" data-testid="teaching-latest">
      {tr('kind.' + e.live.latest.kind)} · {e.live.latest.hintLabel || t('workbenchTeaching.control', {
        frame: e.live.latest.frame + Math.max(0, ...e.steps.map((s) => s.frame)), control: e.live.latest.control,
      })}
    </div>}
    {e.live ? <div className="gwb-teaching-actions">
      <button disabled={e.busy} onClick={() => void capture('pause')}>{tr(e.live.paused ? 'resume' : 'pause')}</button>
      <button disabled={e.busy} className="gwb-btn-primary" onClick={() => void capture('stop')}>{tr('stop')}</button>
    </div> : e.steps.length === 0 ? (
      <button disabled={locked} aria-busy={preparing} className="gwb-btn-primary"
        onClick={() => void capture('start')}>{preparing ? tr('preparing') : tr('start')}</button>
    ) : null}
    {issues.map((g, i) => <div key={i} role="alert">
      {t('workbenchTeaching.after', { n: g.after + (i >= e.gaps.length ? e.insertAt ?? 0 : 0) })} · {tr('reason.' + g.reason)}
      {!e.live && <button disabled={locked || e.steps.length >= 240}
        onClick={() => void capture('start', g.after, i)}>{tr('repair')}</button>}
    </div>)}
    {!e.live && (e.steps.length > 0 || e.gaps.length > 0) && !mismatch && <>
      <label>{tr('name')}<input disabled={locked} maxLength={60} value={e.name}
        data-testid="workbench-teaching-name-input"
        onChange={(ev) => change({ ...e, name: ev.target.value })} /></label>
      <ul className="gwb-teaching-preview">
        {previewSteps.map((s, i) => {
          const hint = s.control_ref ? e.controls?.[s.control_ref] : undefined;
          const hintLabel = hint?.accessibleName || hint?.labelText || hint?.textExact;
          return (
            <li key={i}>
              <span>{i + 1}.</span> <b>{tr('kind.' + s.kind)}</b> ·{' '}
              {hintLabel ? `「${hintLabel}」` : t('workbenchTeaching.control', { frame: s.frame, control: s.control })}
            </li>
          );
        })}
        {e.steps.length > previewSteps.length && (
          <li className="gwb-teaching-preview__more">{tr('moreStepsHint', { count: e.steps.length })}</li>
        )}
      </ul>
      <div className="gwb-teaching-actions">
        <button
          type="button"
          className="gwb-btn-primary"
          disabled={locked || !e.name.trim() || e.steps.length === 0}
          data-testid="workbench-teaching-save-compile-btn"
          onClick={() => void saveAndCompile()}
        >
          {e.busy ? tr('compiling') : tr('saveAndCompile')}
        </button>
        <button
          type="button"
          className="gwb-btn-secondary"
          disabled={locked || e.steps.length >= 240}
          onClick={() => void capture('start')}
        >
          {tr('append')}
        </button>
      </div>
    </>}
    {e.discard ? <div className="gwb-teaching-actions">{tr('confirm')}
      <button disabled={e.busy} onClick={() => e.live ? void capture('drop') : change()}>{tr('discard')}</button>
      <button onClick={() => change({ ...e, discard: false })}>{tr('keep')}</button>
    </div> : <button disabled={e.busy} onClick={() => change({ ...e, discard: true })}>{tr('discard')}</button>}
  </section>;
}
