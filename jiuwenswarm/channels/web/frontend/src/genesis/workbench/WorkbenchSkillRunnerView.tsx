import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  getWorkbenchRun,
  updateWorkbenchRun,
  WorkbenchApiError,
  type WorkbenchRunSnapshot,
} from './workbenchApi';
import type { WorkbenchExecMode } from './types';

interface Props {
  slug: string;
  tabId: string;
  appId: string;
  agentId: string;
  execMode: WorkbenchExecMode;
  onBack: () => void;
  existingRun: { sessionId: string; instanceId: string; runId: string };
}

const runStates = new Set<WorkbenchRunSnapshot['status']>([
  'pending', 'running', 'paused', 'completed', 'failed', 'aborted', 'waiting_human', 'waiting_auth',
]);

// Network responses can be truncated or reordered. Never derive an action target from an unchecked response.
function acceptsSnapshot(run: WorkbenchRunSnapshot, id: string, previous: WorkbenchRunSnapshot | null) {
  if (!run || run.run_id !== id || !runStates.has(run.status) || !Array.isArray(run.actions)
    || !Number.isSafeInteger(run.state_version) || run.state_version < 0
    || !Number.isSafeInteger(run.step_index) || run.step_index < 0
    || typeof run.goal_count !== 'number' || !Number.isSafeInteger(run.goal_count) || run.goal_count < run.step_index
    || (run.observed_rows !== null && (!Number.isSafeInteger(run.observed_rows) || run.observed_rows < 0))
    || (run.reason_key !== null && typeof run.reason_key !== 'string')
    || (run.intent_digest != null && (typeof run.intent_digest !== 'string' || !/^[a-f0-9]{64}$/.test(run.intent_digest)))) return false;

  const changed = run.reason_key === 'WORKBENCH_EVIDENCE_CHANGED';
  if (changed && run.status !== 'failed') return false;
  if (!changed && !run.goal_count) return false;
  if (run.status === 'completed' && (run.reason_key || run.step_index !== run.goal_count)) return false;
  // Only workflow runs have a task_id and enter this view. Data claims use the separate turn verifier.
  if (run.verification !== 'unknown') return false;
  const allowed = run.status === 'paused' ? 'resume' : ['pending', 'running'].includes(run.status) ? 'stop' : null;
  if (run.actions.length > 1 || run.actions.some(action => !allowed || action !== allowed)) return false;

  if (!previous) return true;
  if (run.state_version < previous.state_version) return false;
  // Evidence can be withdrawn without a new execution state, never upgraded by the same version.
  if (changed) return true;
  if (run.goal_count !== previous.goal_count || run.intent_digest !== previous.intent_digest
    || run.step_index < previous.step_index) return false;
  return run.state_version > previous.state_version || (
    run.status === previous.status && run.step_index === previous.step_index && run.reason_key === previous.reason_key
    && run.observed_rows === previous.observed_rows && run.verification === previous.verification
    && run.actions[0] === previous.actions[0]
  );
}

export function WorkbenchSkillRunnerView(props: Props) {
  const key = JSON.stringify([props.tabId, props.appId, props.agentId, props.execMode, props.existingRun]);
  return <BoundSkillRunner key={key} {...props} />;
}

function BoundSkillRunner({ slug, tabId, appId, agentId, execMode, onBack, existingRun }: Props) {
  const { t } = useTranslation();
  const [receipt] = useState(() => ({
    runId: existingRun.runId,
    context: {
      wb_session_id: existingRun.sessionId, session_instance_id: existingRun.instanceId,
      context_tab_id: tabId, app_id: appId, agent_id: agentId, mode: execMode,
    },
  }));
  const [run, setRun] = useState<WorkbenchRunSnapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [refreshCount, setRefreshCount] = useState(0);
  const busyRef = useRef(false);
  const [needsRefresh, setNeedsRefresh] = useState(false);

  const describeError = (error: unknown) => {
    if (error instanceof WorkbenchApiError) {
      const messages: Record<string, string> = {
        WORKBENCH_SESSION_TARGET_CHANGED: 'bindingUnavailable',
        WORKBENCH_PERMISSION_CHANGED: 'bindingUnavailable',
        WORKBENCH_CATALOG_UNAVAILABLE: 'catalogUnavailable',
        WORKBENCH_REPLAY_NOT_ALLOWED: 'bindingUnavailable',
        WORKBENCH_STEP_UNVERIFIABLE: 'stepUnverified',
        WORKBENCH_REQUEST_CONFLICT: 'requestConflict',
        WORKBENCH_STATE_CHANGED: 'stateChanged',
        WORKBENCH_EVIDENCE_CHANGED: 'evidenceChanged',
        SKILL_VERSION_CHANGED: 'stateChanged',
      };
      const key = messages[error.code];
      if (key) return t(`workbenchRuntime.${key}`);
    }
    return t('workbenchRuntime.requestUnavailable');
  };

  const latest = useRef<WorkbenchRunSnapshot | null>(null);
  const applySnapshot = (snapshot: WorkbenchRunSnapshot) => {
    if (!acceptsSnapshot(snapshot, receipt.runId, latest.current)) {
      setRun(null);
      setNotice(t('workbenchRuntime.stateChanged'));
      return false;
    }
    latest.current = snapshot;
    setRun(snapshot);
    setNotice('');
    return true;
  };

  useEffect(() => {
    if (busy || needsRefresh) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failedPolls = 0;
    async function poll() {
      if (controller.signal.aborted) return;
      try {
        const snapshot = await getWorkbenchRun(receipt.context, receipt.runId, controller.signal);
        if (controller.signal.aborted) return;
        failedPolls = 0;
        if (!applySnapshot(snapshot)) return;
        if (['pending', 'running'].includes(snapshot.status)) timer = setTimeout(poll, 700);
      } catch (error) {
        if (!controller.signal.aborted) {
          setRun(null);
          if (error instanceof WorkbenchApiError && [401, 403, 404, 409].includes(error.status)) {
            setNotice(t(error.code === 'WORKBENCH_EVIDENCE_CHANGED'
              ? 'workbenchRuntime.evidenceChanged' : 'workbenchRuntime.bindingUnavailable'));
            return;
          }
          if (++failedPolls < 3) {
            setNotice(t('workbenchRuntime.reconnecting'));
            timer = setTimeout(poll, 2000);
          } else {
            setNotice(t('workbenchRuntime.requestUnavailable'));
          }
        }
      }
    }
    void poll();
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [receipt, busy, needsRefresh, refreshCount, t]);

  async function act(action: 'cancel' | 'resume') {
    if (!run || busyRef.current || !run.actions.includes(action === 'cancel' ? 'stop' : 'resume')) return;
    busyRef.current = true;
    setBusy(true);
    setRun(null);
    setNotice(t('workbenchRuntime.reconnecting'));
    try {
      const response = await updateWorkbenchRun(receipt.context, run, action);
      if (acceptsSnapshot(response, receipt.runId, latest.current)) latest.current = response;
    } catch (error) {
      // A successful status lookup cannot undo a denial of action permission.
      if (error instanceof WorkbenchApiError && error.status >= 400 && error.status < 500) {
        setNeedsRefresh(true);
      }
      setNotice(describeError(error));
    } finally {
      busyRef.current = false;
      setBusy(false);
      setRefreshCount(n => n + 1);
    }
  }

  const range = (first: number, last: number) => first === last ? String(first) : first + '–' + last;
  const total = run?.goal_count ?? 0;
  return (
    <section className="gwb-ai-messages">
      <div className="gwb-ai-msg">
        <button type="button" className="gwb-btn-secondary" onClick={onBack}>{t('workbenchRuntime.back')}</button>
        <h3>{slug}</h3>
        {notice && <p className="gwb-ai-risk-card" role="status">{notice}</p>}
        {notice && (
          <button type="button" className="gwb-btn-secondary" disabled={busy} onClick={() => {
            setNeedsRefresh(false);
            setRefreshCount((n) => n + 1);
          }}>
            {t('workbenchRuntime.refreshRun')}
          </button>
        )}
        {run && (
          <div role="status" className="gwb-ai-risk-card">
            <strong>{run.status === 'paused' && !run.actions.includes('resume')
              ? t('workbenchRuntime.pausedReadOnly')
              : t(`workbenchRuntime.status.${run.status}`)}</strong>
            {run.reason_key === 'WORKBENCH_EVIDENCE_CHANGED' ? <p>{t('workbenchRuntime.evidenceChanged')}</p>
              : total > 0 && <p data-testid="workbench-step-progress">
                {t('workbenchRuntime.stepProgress', {
                  done: run.step_index ? range(1, run.step_index) : '—',
                  remaining: run.step_index < total ? range(run.step_index + 1, total) : '—',
                })}
              </p>}
            {typeof run.observed_rows === 'number' && (
              <p>{t('workbenchRuntime.observedRows', { count: run.observed_rows })}</p>
            )}
          </div>
        )}
        {run?.actions.includes('stop') && (
          <button type="button" className="gwb-btn-secondary" disabled={busy} onClick={() => void act('cancel')}>
            {t('workbenchRuntime.stop')}
          </button>
        )}
        {run?.actions.includes('resume') && (
          <button type="button" className="gwb-btn-primary" disabled={busy} onClick={() => void act('resume')}>
            {t('workbenchRuntime.resume')}
          </button>
        )}
      </div>
    </section>
  );
}
