import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  BarChart3,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Compass,
  Database,
  FileText,
  Globe,
  History,
  Link2,
  Loader2,
  Navigation,
  Plug,
  Search,
  ShieldAlert,
  Square,
  Wrench,
  X,
} from 'lucide-react';
import type {
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchExecutionSpan,
  WorkbenchTurnOutcome,
} from './types';
import { resolveActiveMicroStep, resolveLiveStageRail, shouldShowLiveStageRail } from './workbenchUxHelpers';
import { WorkbenchApprovalCard } from './WorkbenchApprovalCard';

function resolveStageIcon(stageId?: string) {
  switch (stageId) {
    case 'preparing':
      return Plug;
    case 'navigating':
      return Navigation;
    case 'discovering':
      return Search;
    case 'binding':
      return Link2;
    case 'collecting':
      return Database;
    case 'analyzing':
      return BarChart3;
    case 'delivering':
      return FileText;
    default:
      return Compass;
  }
}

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

export interface GroupedTimelineEntry {
  span: WorkbenchExecutionSpan;
  children: WorkbenchExecutionSpan[];
}

export function groupTimelineSpans(spans: readonly WorkbenchExecutionSpan[]): GroupedTimelineEntry[] {
  const delegateIds = new Set<string>();
  for (const s of spans) {
    if (s.kind === 'delegate' && s.id) delegateIds.add(s.id);
  }
  const childrenByParent = new Map<string, WorkbenchExecutionSpan[]>();
  const topLevel: WorkbenchExecutionSpan[] = [];
  for (const s of spans) {
    if (s.parentSpanId && delegateIds.has(s.parentSpanId)) {
      const list = childrenByParent.get(s.parentSpanId) || [];
      list.push(s);
      childrenByParent.set(s.parentSpanId, list);
    } else {
      topLevel.push(s);
    }
  }
  return topLevel.map((span) => ({
    span,
    children: span.kind === 'delegate' ? (childrenByParent.get(span.id) || []) : [],
  }));
}

function SpanRow({
  span,
  isLast,
  nowMs,
  childSpans,
}: {
  span: WorkbenchExecutionSpan;
  isLast: boolean;
  nowMs?: number;
  childSpans?: WorkbenchExecutionSpan[];
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(span.kind === 'delegate' && span.status === 'running');

  useEffect(() => {
    if (span.kind !== 'delegate') return;
    if (span.status === 'running') {
      setOpen(true);
    } else if (span.status === 'done') {
      setOpen(false);
    }
  }, [span.kind, span.status]);

  if (span.kind === 'delegate') {
    const meta = span.delegateMeta;
    const isRunning = span.status === 'running';
    const liveDurMs = isRunning && span.startedAt && nowMs ? Math.max(0, nowMs - span.startedAt) : undefined;
    const dur = isRunning
      ? liveDurMs !== undefined && liveDurMs >= 500
        ? `${(liveDurMs / 1000).toFixed(1)}s`
        : ''
      : formatSpanDuration(span.durationMs);
    const children = childSpans || [];
    const canToggle = children.length > 0 || Boolean(span.resultPreview);
    const sourceBadge = meta?.selection === 'forced'
      ? t('workbenchAssistants.delegate.badges.officialForced')
      : meta?.assistantSource === 'official'
        ? t('workbenchAssistants.delegate.badges.official')
        : meta?.assistantSource === 'personal'
          ? t('workbenchAssistants.delegate.badges.personal')
          : meta?.assistantSource === 'shared'
            ? t('workbenchAssistants.delegate.badges.shared')
            : '';
    const complianceBadge = meta && (meta.modelEgressZone === 'intranet' || meta.modelEgressZone === 'local')
      ? t(
          meta.modelEgressZone === 'local'
            ? 'workbenchAssistants.delegate.badges.localCompliant'
            : 'workbenchAssistants.delegate.badges.intranetCompliant',
        )
      : '';
    const rowSummary = !isRunning && typeof meta?.rowCount === 'number' && meta.rowCount > 0
      ? t('workbenchAssistants.delegate.rowsCollected', { count: meta.rowCount })
      : '';

    return (
      <div
        className={`gwb-span-item gwb-span-item--delegate gwb-span-item--${span.status}${isLast ? ' is-last' : ''}`}
        data-testid="workbench-span-delegate"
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
            <span className={`gwb-span-item__icon gwb-span-item__icon--stage${isRunning ? ' is-running' : ''}`}>
              <Compass size={12.5} />
            </span>
            <span className="gwb-span-item__label">
              <span className="gwb-span-item__name">
                {span.label || (meta ? `${meta.targetAppName} · ${meta.assistantName}` : t('workbenchAssistants.delegate.defaultLabel'))}
              </span>
              {sourceBadge ? <span className="gwb-span-item__inline-arg">{sourceBadge}</span> : null}
              {complianceBadge ? <span className="gwb-span-item__inline-arg">{complianceBadge}</span> : null}
              {rowSummary ? <span className="gwb-span-item__inline-arg">{rowSummary}</span> : null}
            </span>
            <span className="gwb-span-item__right">
              {isRunning ? <Loader2 size={11.5} className="gwb-spin gwb-span-item__spinner" /> : null}
              {span.status === 'done' ? (
                <span className="gwb-span-item__done-check" aria-hidden="true">
                  <Check size={11} strokeWidth={2.6} />
                </span>
              ) : null}
              {span.status === 'error' ? (
                <span className="gwb-span-item__err-icon" aria-hidden="true">
                  <AlertTriangle size={11.5} />
                </span>
              ) : null}
              {dur ? <span className={`gwb-span-item__dur${isRunning ? ' is-live' : ''}`}>{dur}</span> : null}
              {canToggle ? (
                <span className="gwb-span-item__chevron">
                  {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                </span>
              ) : null}
            </span>
          </button>
          {open ? (
            <div className="gwb-span-item__detail" data-testid="workbench-span-delegate-children">
              {span.resultPreview ? (
                <div className="gwb-span-item__subline">{span.resultPreview}</div>
              ) : null}
              {children.map((child, cIdx) => (
                <SpanRow
                  key={child.id || `${child.kind}-${cIdx}`}
                  span={child}
                  isLast={cIdx === children.length - 1}
                  nowMs={nowMs}
                />
              ))}
            </div>
          ) : null}
        </div>
      </div>
    );
  }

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

  if (span.kind === 'stage') {
    const isRunning = span.status === 'running';
    const liveDurMs = isRunning && span.startedAt && nowMs ? Math.max(0, nowMs - span.startedAt) : undefined;
    const dur = isRunning
      ? liveDurMs !== undefined && liveDurMs >= 500
        ? `${(liveDurMs / 1000).toFixed(1)}s`
        : ''
      : formatSpanDuration(span.durationMs);
    const detailText = (span.resultPreview || span.content || '').trim();
    const StageIcon = resolveStageIcon(span.stageId);
    return (
      <div
        className={`gwb-span-item gwb-span-item--stage gwb-span-item--${span.status}${isLast ? ' is-last' : ''}`}
        data-testid="workbench-span-stage"
      >
        <div className="gwb-span-item__rail" aria-hidden="true">
          <span className={`gwb-span-item__dot gwb-span-item__dot--${span.status}`} />
          {!isLast ? <span className="gwb-span-item__line" /> : null}
        </div>
        <div className="gwb-span-item__body">
          <div className="gwb-span-item__trigger is-static">
            <span className={`gwb-span-item__icon gwb-span-item__icon--stage${isRunning ? ' is-running' : ''}`}>
              <StageIcon size={12.5} />
            </span>
            <span className="gwb-span-item__label gwb-span-item__label--stage">
              <span className="gwb-span-item__name">{span.label || t('workbenchTrace.stageFallback')}</span>
            </span>
            <span className="gwb-span-item__right">
              {isRunning ? <Loader2 size={11.5} className="gwb-spin gwb-span-item__spinner" /> : null}
              {span.status === 'done' ? (
                <span className="gwb-span-item__done-check" aria-hidden="true">
                  <Check size={11} strokeWidth={2.6} />
                </span>
              ) : null}
              {span.status === 'error' ? (
                <span className="gwb-span-item__err-icon" aria-hidden="true">
                  <AlertTriangle size={11.5} />
                </span>
              ) : null}
              {dur ? (
                <span className={`gwb-span-item__dur${isRunning ? ' is-live' : ''}`}>{dur}</span>
              ) : null}
            </span>
          </div>
          {detailText ? (
            <div
              className={`gwb-span-item__subline${isRunning ? ' is-live' : ''}`}
              data-testid="workbench-span-stage-detail"
            >
              {detailText}
            </div>
          ) : null}
        </div>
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
  reply: Brain,
  observed: Globe,
  blocked: Compass,
  incomplete: AlertTriangle,
  failed: X,
  cancelled: Square,
};

export function WorkbenchTurnStatus({
  outcome,
  historyExecution,
}: {
  outcome: WorkbenchTurnOutcome;
  historyExecution?: WorkbenchAssistantMessage['historyExecution'];
}) {
  const { t } = useTranslation();
  const isEndedHistory = outcome === 'incomplete' && historyExecution === 'ended';
  const Icon = isEndedHistory ? History : outcomeIcons[outcome];
  const badgeVariant = isEndedHistory ? 'muted' : outcome;
  const variantAttr = isEndedHistory ? 'history_ended' : outcome;
  const labelKey = isEndedHistory ? 'workbenchTrace.outcome.historyEnded' : `workbenchTrace.outcome.${outcome}`;
  return (
    <span className="gwb-span-card__outcome" data-testid="workbench-turn-outcome" data-variant={variantAttr}>
      <span className={`gwb-span-card__status-badge is-${badgeVariant}`} aria-hidden="true">
        <Icon size={10.5} strokeWidth={2.5} />
      </span>
      <span className="gwb-span-card__status-text">{t(labelKey)}</span>
    </span>
  );
}

export function computeTimelineTotalDurationMs(spans: readonly WorkbenchExecutionSpan[]): number {
  if (!spans.length) return 0;
  let total = 0;
  let idx = 0;
  // Leading tool spans before any stage span (e.g. legacy tool-only traces)
  while (idx < spans.length && spans[idx].kind !== 'stage') {
    if ((spans[idx].kind === 'tool' && !spans[idx].parentSpanId) || spans[idx].kind === 'delegate') {
      total += spans[idx].durationMs || 0;
    }
    idx += 1;
  }
  // Each sequential stage encloses its subsequent child tool spans until the next stage;
  // take max(stage, childTools) per segment to avoid both missing non-tool stages and double-counting.
  while (idx < spans.length) {
    const stageMs = spans[idx].durationMs || 0;
    idx += 1;
    let childToolMs = 0;
    while (idx < spans.length && spans[idx].kind !== 'stage') {
      if ((spans[idx].kind === 'tool' && !spans[idx].parentSpanId) || spans[idx].kind === 'delegate') {
        childToolMs += spans[idx].durationMs || 0;
      }
      idx += 1;
    }
    total += Math.max(stageMs, childToolMs);
  }
  return total;
}

export function CompletedSpanTimelineCard({
  spans,
  outcome,
  historyExecution,
  defaultExpanded = false,
}: {
  spans: WorkbenchExecutionSpan[];
  outcome: WorkbenchTurnOutcome;
  historyExecution?: WorkbenchAssistantMessage['historyExecution'];
  defaultExpanded?: boolean;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(defaultExpanded);
  if (!spans.length) return null;

  const toolCount = spans.filter((s) => s.kind === 'tool').length;
  const stageCount = spans.filter((s) => s.kind === 'stage').length;
  const totalMs = computeTimelineTotalDurationMs(spans);

  const summary = [
    toolCount > 0
      ? t('workbenchTrace.toolCalls', { count: toolCount })
      : stageCount > 0
        ? t('workbenchTrace.stageCount', { count: stageCount })
        : '',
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
          <WorkbenchTurnStatus outcome={outcome} historyExecution={historyExecution} />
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
          {groupTimelineSpans(spans).map((entry, idx, arr) => (
            <SpanRow
              key={entry.span.id || `${entry.span.kind}-${idx}`}
              span={entry.span}
              childSpans={entry.children}
              isLast={idx === arr.length - 1}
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
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(true);
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    setNowMs(Date.now());
    if (run.status !== 'running') return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [run.startedAt, run.status]);

  const elapsedSec = Math.max(0, (nowMs - (run.startedAt || nowMs)) / 1000);
  const spans = run.timeline || [];
  const completedTools = spans.filter((s) => s.kind === 'tool' && s.status === 'done').length;
  const activeMicroStep = resolveActiveMicroStep(run);
  const showStageRail = run.status === 'running' && shouldShowLiveStageRail(spans);
  const rail = resolveLiveStageRail(spans);

  const headerTitle = run.status === 'waiting_approval'
    ? t('workbenchTrace.waitingApproval', { target: run.pendingApproval?.targetText || t('workbenchTrace.highRiskAction') })
    : run.currentLabel || t('workbenchTrace.runningDefault');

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
            <span className="gwb-span-card__count">
              {t('workbenchTrace.stepsExecuted', { count: completedTools })}
            </span>
          ) : null}
          {elapsedSec > 0 ? (
            <span className="gwb-span-card__timer">{elapsedSec.toFixed(1)}s</span>
          ) : null}
          <span className="gwb-span-card__toggle">
            {expanded ? <ChevronDown size={13.5} /> : <ChevronRight size={13.5} />}
          </span>
        </span>
      </button>

      {showStageRail ? (
        <div
          className="gwb-stage-rail"
          role="progressbar"
          aria-valuemin={1}
          aria-valuemax={rail.segments.length}
          aria-valuenow={rail.activeIndex + 1}
          aria-label={t(`workbenchTrace.stageRail.${rail.segments[rail.activeIndex]}`)}
          data-testid="workbench-live-stage-rail"
        >
          {rail.segments.map((segKey, segIdx) => {
            const state =
              segIdx < rail.activeIndex
                ? 'done'
                : segIdx === rail.activeIndex
                  ? 'active'
                  : 'pending';
            return (
              <div key={segKey} className={`gwb-stage-rail__seg is-${state}`}>
                <span className="gwb-stage-rail__bar" aria-hidden="true" />
                <span className="gwb-stage-rail__label">
                  {t(`workbenchTrace.stageRail.${segKey}`)}
                </span>
              </div>
            );
          })}
        </div>
      ) : null}

      {expanded ? (
        <div className="gwb-span-card__list" data-testid="workbench-live-automation-list">
          {groupTimelineSpans(spans).map((entry, idx, arr) => (
            <SpanRow
              key={entry.span.id || `${entry.span.kind}-${idx}`}
              span={entry.span}
              childSpans={entry.children}
              isLast={!activeMicroStep && idx === arr.length - 1}
              nowMs={nowMs}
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

      {run.status === 'waiting_approval' && run.pendingApproval && !run.pendingApproval.handoff ? (
        <WorkbenchApprovalCard
          approval={run.pendingApproval}
          tabUrl={tabUrl}
          onResolve={onResolveApproval}
        />
      ) : (
        <div className="gwb-exec-card__foot">
          <span className="gwb-exec-card__foot-hint">{t('workbenchTrace.abortHint')}</span>
          <div className="gwb-exec-card__foot-actions">
            <button
              type="button"
              className="gwb-exec-ghost-btn gwb-exec-ghost-btn--danger"
              onClick={onAbort}
              disabled={run.status === 'stopping'}
            >
              <Square size={10} />
              {t('workbenchTrace.abort')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
