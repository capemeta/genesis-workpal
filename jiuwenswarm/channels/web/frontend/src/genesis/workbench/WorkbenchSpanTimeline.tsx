import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Globe,
  Loader2,
  Plug,
  ShieldAlert,
  Square,
  Wrench,
  X,
} from 'lucide-react';
import type { WorkbenchAutomationRunState, WorkbenchExecutionSpan, WorkbenchTurnOutcome } from './types';
import { resolveActiveMicroStep } from './workbenchUxHelpers';

function formatSpanDuration(ms?: number): string {
  if (!ms || ms <= 0) return '';
  if (ms < 1000) return `${Math.max(100, Math.round(ms / 100) * 100)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function formatToolSpanHeading(span: WorkbenchExecutionSpan): { prefix: string; name: string } {
  const label = (span.label || span.toolName || '执行工具').trim();
  if (span.toolKind === 'mcp') {
    return { prefix: '调用 MCP', name: label };
  }
  if (span.toolKind === 'browser') {
    return { prefix: '页面操作', name: label };
  }
  return { prefix: '调用工具', name: label };
}

function SpanRow({
  span,
  isLast,
}: {
  span: WorkbenchExecutionSpan;
  isLast: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);

  if (span.kind === 'note') {
    const text = (span.content || '').trim();
    if (!text) return null;
    return (
      <div className={`gwb-span-item gwb-span-item--note${isLast ? ' is-last' : ''}`}>
        <div className="gwb-span-item__rail" aria-hidden="true">
          {!isLast ? <span className="gwb-span-item__line gwb-span-item__line--full" /> : null}
        </div>
        <div className="gwb-span-item__note-body">{text}</div>
      </div>
    );
  }

  if (span.kind === 'reasoning') {
    const text = (span.content || '').trim();
    const isRunning = span.status === 'running';
    const dur = formatSpanDuration(span.durationMs);
    const canToggle = text.length > 0;
    const latestLine = isRunning && text
      ? text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean).slice(-1)[0] || ''
      : '';

    return (
      <div
        className={`gwb-span-item gwb-span-item--reasoning gwb-span-item--${span.status}${isLast ? ' is-last' : ''}`}
        data-testid="workbench-span-reasoning"
      >
        <div className="gwb-span-item__rail" aria-hidden="true">
          <span className={`gwb-span-item__dot gwb-span-item__dot--${span.status}`} />
          {!isLast ? <span className="gwb-span-item__line" /> : null}
        </div>
        <div className="gwb-span-item__body">
          <button
            type="button"
            className={`gwb-span-item__trigger${canToggle ? '' : ' is-static'}`}
            aria-expanded={canToggle ? open : undefined}
            disabled={!canToggle}
            onClick={() => canToggle && setOpen((v) => !v)}
          >
            <span className="gwb-span-item__icon gwb-span-item__icon--reasoning">
              <Brain size={13} />
            </span>
            <span className="gwb-span-item__label">
              {isRunning ? '深度思考中…' : '深度思考'}
            </span>
            {dur && !isRunning ? <span className="gwb-span-item__dur">{dur}</span> : null}
            {canToggle ? (
              <span className="gwb-span-item__chevron">
                {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
              </span>
            ) : null}
          </button>

          {!open && isRunning && latestLine ? (
            <div className="gwb-span-item__peek">{latestLine}</div>
          ) : null}

          {open && text ? (
            <div className="gwb-span-item__detail gwb-span-item__detail--reasoning">
              {text}
            </div>
          ) : null}
        </div>
      </div>
    );
  }

  // Tool / MCP / Browser span
  const { prefix, name } = formatToolSpanHeading(span);
  const isRunning = span.status === 'running';
  const dur = formatSpanDuration(span.durationMs);
  const hasDetail = Boolean(
    (span.args && span.args.trim()) ||
    (span.result && span.result.trim()) ||
    (span.toolName && span.toolName !== name),
  );
  const inlineHint = span.argsPreview
    ? `参数: ${span.argsPreview}`
    : !isRunning && span.resultPreview && span.resultPreview !== '浏览器工具执行成功'
      ? span.resultPreview
      : '';

  return (
    <div
      className={`gwb-span-item gwb-span-item--tool gwb-span-item--${span.status}${isLast ? ' is-last' : ''}`}
      data-testid="workbench-span-tool"
    >
      <div className="gwb-span-item__rail" aria-hidden="true">
        <span className={`gwb-span-item__dot gwb-span-item__dot--${span.status}`} />
        {!isLast ? <span className="gwb-span-item__line" /> : null}
      </div>
      <div className="gwb-span-item__body">
        <button
          type="button"
          className={`gwb-span-item__trigger${hasDetail ? '' : ' is-static'}`}
          aria-expanded={hasDetail ? open : undefined}
          disabled={!hasDetail}
          onClick={() => hasDetail && setOpen((v) => !v)}
        >
          <span className={`gwb-span-item__icon gwb-span-item__icon--${span.toolKind || 'tool'}`}>
            {span.toolKind === 'mcp' ? (
              <Plug size={12.5} />
            ) : span.toolKind === 'browser' ? (
              <Globe size={12.5} />
            ) : (
              <Wrench size={12.5} />
            )}
          </span>
          <span className="gwb-span-item__label">
            <span className="gwb-span-item__prefix">{prefix}</span>
            <span className="gwb-span-item__sep" aria-hidden="true">·</span>
            <span className="gwb-span-item__name">{name}</span>
          </span>
          {inlineHint ? (
            <span className="gwb-span-item__inline-arg" title={inlineHint}>
              {inlineHint}
            </span>
          ) : null}
          <span className="gwb-span-item__right">
            {isRunning ? <Loader2 size={11.5} className="gwb-spin gwb-span-item__spinner" /> : null}
            {span.status === 'error' ? (
              <span
                className="gwb-span-item__err-icon"
                role="img"
                aria-label={t('workbenchTrace.attemptFailed')}
                title={t('workbenchTrace.attemptFailed')}
              >
                <AlertTriangle size={11.5} aria-hidden="true" />
              </span>
            ) : null}
            {dur && !isRunning ? <span className="gwb-span-item__dur">{dur}</span> : null}
            {hasDetail ? (
              <span className="gwb-span-item__chevron">
                {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
              </span>
            ) : null}
          </span>
        </button>

        {open && hasDetail ? (
          <div className="gwb-span-item__detail">
            {span.toolName && span.toolName !== name ? (
              <div className="gwb-span-detail-row">
                <span className="gwb-span-detail-row__k">工具</span>
                <code className="gwb-span-detail-row__code">{span.toolName}</code>
              </div>
            ) : null}
            {span.args && span.args.trim() ? (
              <div className="gwb-span-detail-block">
                <div className="gwb-span-detail-block__label">参数</div>
                <pre className="gwb-span-detail-block__pre">{span.args}</pre>
              </div>
            ) : null}
            {span.result && span.result.trim() ? (
              <div className="gwb-span-detail-block">
                <div className="gwb-span-detail-block__label">
                  {span.status === 'error' ? '错误信息' : '执行结果'}
                </div>
                <pre className="gwb-span-detail-block__pre">{span.result}</pre>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

const outcomeIcons = {
  completed: Check,
  incomplete: AlertTriangle,
  failed: X,
  cancelled: Square,
};

export function WorkbenchTurnStatus({ outcome }: { outcome: WorkbenchTurnOutcome }) {
  const { t } = useTranslation();
  const Icon = outcomeIcons[outcome];
  return (
    <span className="gwb-span-card__outcome" data-testid="workbench-turn-outcome" data-variant={outcome}>
      <span className={`gwb-span-card__status-badge is-${outcome}`} aria-hidden="true">
        <Icon size={10.5} strokeWidth={2.5} />
      </span>
      <span className="gwb-span-card__status-text">{t(`workbenchTrace.outcome.${outcome}`)}</span>
    </span>
  );
}

export function CompletedSpanTimelineCard({
  spans,
  outcome,
  defaultExpanded = false,
}: {
  spans: WorkbenchExecutionSpan[];
  outcome: WorkbenchTurnOutcome;
  defaultExpanded?: boolean;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(defaultExpanded);
  if (!spans.length) return null;

  const toolCount = spans.filter((s) => s.kind === 'tool').length;
  const totalMs = spans.reduce((acc, s) => acc + (s.durationMs || 0), 0);

  const summary = [
    toolCount > 0 ? t('workbenchTrace.toolCalls', { count: toolCount }) : '',
    formatSpanDuration(totalMs),
  ].filter(Boolean).join(' · ');

  return (
    <div
      className={`gwb-span-card gwb-span-card--done${expanded ? ' is-open' : ''}`}
      data-testid="workbench-execution-details"
    >
      <button
        type="button"
        className="gwb-span-card__head"
        data-testid="workbench-execution-details-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="gwb-span-card__head-left">
          <WorkbenchTurnStatus outcome={outcome} />
          <span className="gwb-span-card__sep" aria-hidden="true">·</span>
          <span className="gwb-span-card__subtitle">{t('workbenchTrace.executionProcess')}</span>
          {summary ? <span className="gwb-span-card__meta">{summary}</span> : null}
        </span>
        <span className="gwb-span-card__toggle">
          {expanded ? <ChevronDown size={13.5} /> : <ChevronRight size={13.5} />}
        </span>
      </button>

      {expanded ? (
        <div className="gwb-span-card__list" data-testid="workbench-execution-details-list">
          {spans.map((span, idx) => (
            <SpanRow
              key={span.id || `${span.kind}-${idx}`}
              span={span}
              isLast={idx === spans.length - 1}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function LiveSpanTimelineCard({
  run,
  tabUrl,
  onAbort,
  onResolveApproval,
}: {
  run: WorkbenchAutomationRunState;
  tabUrl: string;
  onAbort: () => void;
  onResolveApproval: (decision: 'manual_done' | 'approve_once' | 'abort') => void;
}) {
  const [expanded, setExpanded] = useState(true);
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    const start = run.startedAt || Date.now();
    const update = () => setElapsedSec(Math.max(0, (Date.now() - start) / 1000));
    update();
    if (run.status !== 'running') return;
    const timer = window.setInterval(update, 250);
    return () => window.clearInterval(timer);
  }, [run.startedAt, run.status]);

  const spans = run.timeline || [];
  const completedTools = spans.filter((s) => s.kind === 'tool' && s.status === 'done').length;
  const activeMicroStep = resolveActiveMicroStep(run);

  const headerTitle = run.status === 'waiting_approval'
    ? `等待确认「${run.pendingApproval?.targetText || '高危操作'}」`
    : run.currentLabel || '正在执行任务';

  return (
    <div
      className={`gwb-span-card gwb-span-card--live gwb-span-card--${run.status}${expanded ? ' is-open' : ''}`}
      data-testid="workbench-live-automation-card"
    >
      <button
        type="button"
        className="gwb-span-card__head"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="gwb-span-card__head-left">
          {run.status === 'running' ? (
            <span className="gwb-live-pulse gwb-live-pulse--sm" aria-hidden="true" />
          ) : run.status === 'waiting_approval' ? (
            <span className="gwb-span-card__status-badge is-amber">
              <ShieldAlert size={11} />
            </span>
          ) : (
            <span className="gwb-span-card__status-badge is-muted">
              <Loader2 size={11} className="gwb-spin" />
            </span>
          )}
          <span className="gwb-span-card__live-title">{headerTitle}</span>
        </span>
        <span className="gwb-span-card__head-right">
          {completedTools > 0 ? (
            <span className="gwb-span-card__count">已执行 {completedTools} 步</span>
          ) : null}
          {elapsedSec > 0 ? (
            <span className="gwb-span-card__timer">{elapsedSec.toFixed(1)}s</span>
          ) : null}
          <span className="gwb-span-card__toggle">
            {expanded ? <ChevronDown size={13.5} /> : <ChevronRight size={13.5} />}
          </span>
        </span>
      </button>

      {expanded ? (
        <div className="gwb-span-card__list" data-testid="workbench-live-automation-list">
          {spans.map((span, idx) => (
            <SpanRow
              key={span.id || `${span.kind}-${idx}`}
              span={span}
              isLast={!activeMicroStep && idx === spans.length - 1}
            />
          ))}
          {activeMicroStep ? (
            <div className="gwb-span-item gwb-span-item--tool gwb-span-item--running is-last">
              <div className="gwb-span-item__rail" aria-hidden="true">
                <span className="gwb-span-item__dot gwb-span-item__dot--running" />
              </div>
              <div className="gwb-span-item__body">
                <div className="gwb-span-item__trigger is-static">
                  <span className="gwb-span-item__icon gwb-span-item__icon--browser">
                    <Loader2 size={12} className="gwb-spin" />
                  </span>
                  <span className="gwb-span-item__label">{activeMicroStep.title}</span>
                  {activeMicroStep.detail ? (
                    <span className="gwb-span-item__inline-arg">{activeMicroStep.detail}</span>
                  ) : null}
                </div>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {run.status === 'waiting_approval' && run.pendingApproval ? (
        <div className="gwb-ai-approval-card gwb-ai-approval-card--inset" role="alertdialog" aria-label="高危操作人工确认">
          <div className="gwb-ai-approval-card__head">
            <ShieldAlert size={14} />
            <span>高危操作已暂停 · 请人工确认</span>
          </div>
          <div className="gwb-ai-approval-card__detail">
            <div>
              <strong>目标控件：</strong>「{run.pendingApproval.targetText}」
            </div>
            <div className="gwb-ai-approval-card__url">
              <strong>所在页面：</strong>
              {run.pendingApproval.pageUrl || tabUrl}
            </div>
            <div>
              <strong>拦截原因：</strong>
              {run.pendingApproval.reason}
            </div>
          </div>
          <div className="gwb-ai-plan-actions gwb-ai-plan-actions--wrap">
            <button
              type="button"
              className="gwb-btn-secondary gwb-btn-sm"
              onClick={() => onResolveApproval('manual_done')}
            >
              我已手动点击，继续
            </button>
            <button
              type="button"
              className="gwb-btn-primary gwb-btn-sm"
              onClick={() => onResolveApproval('approve_once')}
            >
              仅本次授权点击
            </button>
            <button
              type="button"
              className="gwb-btn-secondary gwb-btn-sm"
              onClick={() => onResolveApproval('abort')}
            >
              中止
            </button>
          </div>
        </div>
      ) : (
        <div className="gwb-exec-card__foot">
          <span className="gwb-exec-card__foot-hint">按 Esc 可中止当前执行</span>
          <div className="gwb-exec-card__foot-actions">
            <button
              type="button"
              className="gwb-exec-ghost-btn gwb-exec-ghost-btn--danger"
              onClick={onAbort}
              disabled={run.status === 'stopping'}
            >
              <Square size={10} />
              中止
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
