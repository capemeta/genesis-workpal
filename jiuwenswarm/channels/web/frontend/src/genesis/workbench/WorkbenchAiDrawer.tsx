import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  AtSign,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  Compass,
  Copy,
  Database,
  Download,
  ExternalLink,
  Eye,
  FolderOpen,
  History,
  Image as ImageIcon,
  Lock,
  Loader2,
  Maximize2,
  Paperclip,
  Puzzle,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Terminal,
  X,
  Zap,
} from 'lucide-react';
import { LibraryPickerModal } from '../library/LibraryPickerModal';
import { FileIcon, resolveFileIconType } from '../../components/FileIcon';
import { FilePreview } from '../../components/ArtifactsPanel/FilePreview';
import { MarkdownRenderer } from '../../components/MarkdownRenderer';
import {
  openWorkbenchLocalFile,
  triggerWorkbenchFileDownload,
  WorkbenchFileCard,
  type WorkbenchFilePreviewTarget,
} from './WorkbenchFileCard';
import {
  SkillSavePreviewCard,
  type SkillSaveConfirmPayload,
} from './SkillSavePreviewCard';
import { WorkbenchSkillRunnerView } from './WorkbenchSkillRunnerView';
import { TeachingPanel, newTeaching, type TeachingEditor } from './TeachingPanel';
import { fetchObservedRecipes, type TaskCatalog, type SkillMethod, type TeachingNote } from './workbenchApi';
import { enabledRead, readDirectory, OaDraftPrefillReviewCard, TaskDraftList, VerifiedDraftCard } from './TaskDraftCards';
import { notifyObservedRecipesChanged, ObservedRecipeList, SaveObservedRecipeBar, subscribeObservedRecipesChanged } from './ObservedRecipePanel';
import { FlowProposalCard } from './FlowProposalCard';
import { dispatchOpenWorkflowsStudio } from './workbenchBridgeEvents';
import { WorkbenchScopeCard, TaskPlanCard } from './WorkbenchScopeCard';
import {
  WorkbenchCollectionCard,
  isCollectionItemCleanObserved,
  isCollectionItemVerified,
} from './WorkbenchCollectionCard';
import { collectionPresentation } from './collectionPresentation';
import { WorkbenchPageTrendCard } from './WorkbenchPageTrendCard';
import { WorkbenchHistoryView } from './WorkbenchHistoryView';
import { WorkbenchArtifactLightbox } from './WorkbenchArtifactLightbox';
import {
  WorkbenchDrawerHeader,
  type DrawerPopoverKind,
  type DrawerTabMode,
} from './WorkbenchDrawerHeader';
import { WorkbenchReportHandoff } from './WorkbenchReportHandoff';
import { WorkbenchMentionMenu, type WorkbenchMentionItem } from './WorkbenchMentionMenu';
import { removeSlashQuery, WorkbenchSlashMenu, type WorkbenchSlashMenuItem } from './WorkbenchSlashMenu';
import { CompletedSpanTimelineCard, LiveSpanTimelineCard, WorkbenchTurnStatus } from './WorkbenchSpanTimeline';
import { WorkbenchHandoffSlot } from './WorkbenchHandoffSlot';
import { WorkbenchApprovalCard } from './WorkbenchApprovalCard';
import { WorkbenchNavChoiceCard, WorkbenchTabChoiceCard } from './WorkbenchNavChoiceCard';
import { WorkbenchReviewNotice } from './WorkbenchReviewNotice';
import { WorkbenchExtensionSupplementCard } from './assistants/WorkbenchExtensionSupplementCard';
import { resolveBindingSourceLabelKey } from './assistants/assistantUxHelpers';
import {
  consumePendingWorkbenchIntent,
  WORKBENCH_DRAWER_INTENT_EVENT,
  type OpenWorkbenchAppDetail,
} from './workbenchBridgeEvents';
import { applyAtMentionSelection, filterMentionableTabs, findAtMentionTrigger } from './mentionUtils';
import { useDeveloperModeEnabled } from '../developerMode';
import {
  formatWorkbenchDiagnosticCode,
  formatWorkbenchSessionDiagnosticCode,
  shouldOfferUserDiagnosticCopy,
} from './workbenchDiagnostics';
import { FEATURE_WORKBENCH_GENERAL_AGENT_GROUPS } from '../../featureFlags';
import { getApiBase } from '../../utils/env';
import {
  DEFAULT_WORKBENCH_BROWSER_SKILL_ID,
  DEFAULT_WORKBENCH_OFFICE_SKILL_ID,
  launchCapabilityHubForWorkbenchExpert,
} from './workbenchExpertBridge';
import type { LocalFilePick } from '../../features/workspace/localFilePicker';
import type {
  WorkbenchApp,
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchExplicitSkillSelection,
  WorkbenchObservedRecipe,
  WorkbenchOpenTab,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchSessionDeliverableItem,
  WorkbenchSessionSummary,
  WorkbenchSkillDraft,
  WorkbenchSkillRefineProgress,
  WorkbenchSkillRefineStage,
  WorkbenchStepChannel,
  WorkbenchStepTraceItem,
  WorkbenchTurnOutcome,
} from './types';
import { resolveWorkbenchTraceDisplayChannel } from './stepChannel';
import {
  collectionResumeOptions,
  resolveActiveMicroStep,
  resolvePendingAttachmentStatusText,
  resolveWorkbenchReviewNotice,
  resolveWorkbenchTurnOutcome,
  resolveReadyAttachmentMetaText,
  resolveThinkingStatusLabel,
  shouldShowAutomationTimeline,
} from './workbenchUxHelpers';
import {
  desktopOccupied,
  getLiveRunSession,
  isElectronWorkbenchAvailable,
  resolveEffectiveAgentId,
  resolveEffectiveExecMode,
  useWorkbenchStore,
} from './useWorkbenchStore';
import {
  appendInlinePreviewParam,
  prepareSkillCreatorHandoffApi,
  streamRefineAutomationSkillApi,
  verifiedHistoryArtifactUrl,
} from './workbenchApi';
import { toast } from '../../components/ui/Toast/toastStore';

interface WorkbenchAiDrawerProps {
  tab: WorkbenchOpenTab;
  app: WorkbenchApp | null;
  hidden?: boolean;
}

const DEFAULT_AGENT_ID = 'default-general';

function formatTraceStepTitle(item: WorkbenchStepTraceItem): string {
  const raw = (item.label || '').trim();
  const actionType = (item.type || '').toLowerCase();
  if (!raw) {
    if (actionType === 'click') return '点击页面控件';
    if (actionType === 'fill') return '填写表单字段';
    if (actionType === 'navigate') return '前往目标页面';
    if (actionType === 'read_api_data') return '读取接口数据';
    if (actionType === 'fetch_paginated') return '分页拉取接口数据';
    if (actionType === 'list_apis') return '识别页面数据接口';
    if (actionType === 'export_excel') return '生成 Excel 统计报表';
    if (actionType === 'capture_screenshot') return '截取当前页面';
    if (actionType === 'scroll') return '滚动浏览页面';
    if (actionType === 'wait') return '等待页面加载';
    if (actionType === 'go_back') return '返回上一页';
    return '执行页面动作';
  }
  if (/^(点击|进入|打开|切换|填写|输入|选择|滚动|等待|返回|读取|获取|拉取|导出|生成|嗅探|前往|截取)/.test(raw)) {
    return raw;
  }
  if (actionType === 'click') return `点击「${raw}」`;
  if (actionType === 'fill') return `填写「${raw}」`;
  if (actionType === 'navigate') return `前往 ${raw}`;
  return raw;
}

function formatDurationBadge(ms?: number): string {
  if (!ms || ms <= 0) return '';
  if (ms < 1000) return `${Math.max(100, Math.round(ms / 100) * 100)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function formatRelativeSessionTime(tsMs: number): string {
  if (!tsMs || tsMs <= 0) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - tsMs) / 1000));
  if (diffSec < 60) return '刚刚';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}分钟前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}小时前`;
  const days = Math.floor(diffSec / 86400);
  if (days < 7) return `${days}天前`;
  const dt = new Date(tsMs);
  return `${dt.getMonth() + 1}/${dt.getDate()}`;
}

function resolveSessionMediaUrl(rawUrl: string): string {
  const val = (rawUrl || '').trim();
  if (!val) return '';
  if (val.startsWith('/api/')) {
    return `${getApiBase()}${val}`;
  }
  return val;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  // Prefer native Electron main-process clipboard to avoid WebContentsView focus stalls & Win32 clipboard lock delays.
  try {
    const desktopWrite = window.jiuwenDesktop?.writeClipboardText;
    if (typeof desktopWrite === 'function') {
      const ok = await desktopWrite(text);
      if (ok) return true;
    }
  } catch {
    // Fall through to browser clipboard APIs.
  }
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      const raced = await Promise.race([
        navigator.clipboard.writeText(text).then(() => true),
        new Promise<boolean>((resolve) => window.setTimeout(() => resolve(false), 350)),
      ]);
      if (raced) return true;
    }
  } catch {
    // Fall back to execCommand when clipboard API is restricted or timed out.
  }
  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.top = '-9999px';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

/** Isolated copy button so clicking never re-renders the full WorkbenchAiDrawer or relies on occluded top toasts. */
function WorkbenchDiagCopyButton({
  payload,
  variant,
  onFailed,
}: {
  payload: string;
  variant: 'user' | 'debug' | 'subtle';
  onFailed: () => void;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
  }, []);

  const handleClick = async () => {
    if (!payload) return;
    // Optimistic local visual feedback; rollback & show error if clipboard write actually fails.
    setCopied(true);
    const ok = await copyTextToClipboard(payload);
    if (!ok) {
      setCopied(false);
      onFailed();
      return;
    }
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
      timerRef.current = null;
    }, 1800);
  };

  if (variant === 'debug' || variant === 'subtle') {
    const labelKey = variant === 'debug' ? 'workbenchDiag.copyDebugId' : 'workbenchDiag.copyTurnDiagCode';
    return (
      <button
        type="button"
        className={`gwb-ai-msg-copy-btn gwb-ai-msg-copy-btn--inline${variant === 'subtle' ? ' gwb-ai-msg-copy-btn--hover-only' : ''}${copied ? ' is-copied' : ''}`}
        data-testid={variant === 'debug' ? 'workbench-msg-diag-copy' : 'workbench-msg-diag-copy-subtle'}
        title={t(copied ? 'workbenchDiag.copied' : labelKey)}
        aria-label={t(copied ? 'workbenchDiag.copied' : labelKey)}
        onClick={() => void handleClick()}
      >
        {copied ? <Check size={11} /> : <Terminal size={11} />}
      </button>
    );
  }

  return (
    <button
      type="button"
      className={`gwb-ai-diag-btn${copied ? ' is-copied' : ''}`}
      data-testid="workbench-user-diag-copy"
      aria-label={t(copied ? 'workbenchDiag.copied' : 'workbenchDiag.copyDiagnosticCode')}
      onClick={() => void handleClick()}
    >
      {copied ? <Check size={11} aria-hidden="true" /> : <Copy size={11} aria-hidden="true" />}
      <span>{t(copied ? 'workbenchDiag.copied' : 'workbenchDiag.copyDiagnosticCode')}</span>
    </button>
  );
}

function formatRefineElapsedClock(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function resolveRefineStageSummary(stage: WorkbenchSkillRefineStage, issueCount?: number): {
  title: string;
  detail: string;
  percent: number;
} {
  if (stage === 'cleaning') {
    return {
      title: '正在清洗轨迹与 5 维定位器',
      detail: '过滤冗余试错步骤并保真提取定位器与接口元数据',
      percent: 16,
    };
  }
  if (stage === 'validating') {
    return {
      title: '正在执行技能质量门禁校验',
      detail: '核验 SKILL.md 结构、触发边界与原语合法性',
      percent: 82,
    };
  }
  if (stage === 'repairing') {
    return {
      title: '正在执行 AI 质检自动精修',
      detail: `发现 ${issueCount ?? 1} 项可优化点，正在自动修复以达标`,
      percent: 91,
    };
  }
  return {
    title: 'AI 正在按 Skill Creator 规范提纯',
    detail: '实时连接正常 · 正在生成 SKILL.md、触发边界与动态参数',
    percent: 54,
  };
}

const CHANNEL_PILL_TITLE: Record<WorkbenchStepChannel, string> = {
  UI: '浏览器 UI 操作',
  API: '业务接口操作',
  Python: '本地数据处理',
};

function StepTimelineRow({
  status,
  title,
  subtitle,
  explanation,
  channel,
  durationMs,
  isLast,
}: {
  status: 'running' | 'done' | 'waiting_approval' | 'skipped' | 'error' | 'upcoming';
  title: string;
  subtitle?: string;
  explanation?: string;
  channel?: WorkbenchStepChannel;
  durationMs?: number;
  isLast: boolean;
}) {
  const { t } = useTranslation();
  const dur = formatDurationBadge(durationMs);
  return (
    <div className={`gwb-step-node gwb-step-node--${status}${isLast ? ' gwb-step-node--last' : ''}`}>
      <div className="gwb-step-node__rail" aria-hidden="true">
        <span className="gwb-step-node__dot">
          {status === 'running' ? (
            <Loader2 size={11} className="gwb-spin" />
          ) : status === 'waiting_approval' ? (
            <ShieldAlert size={11} />
          ) : status === 'error' ? (
            <AlertTriangle size={11} />
          ) : status === 'skipped' ? (
            <Circle size={9} />
          ) : status === 'upcoming' ? (
            <Circle size={9} />
          ) : (
            <Check size={10} strokeWidth={2.6} />
          )}
        </span>
        {!isLast ? <span className="gwb-step-node__line" /> : null}
      </div>
      <div className="gwb-step-node__content">
        <div className="gwb-step-node__head">
          <span className="gwb-step-node__title">{title}</span>
          <span className="gwb-step-node__meta">
            {channel ? (
              <span
                className={`gwb-ai-channel-pill gwb-ai-channel-pill--${channel.toLowerCase()}`}
                title={CHANNEL_PILL_TITLE[channel]}
              >
                {channel}
              </span>
            ) : null}
            {dur ? <span className="gwb-step-node__dur">{dur}</span> : null}
          </span>
        </div>
        {explanation && explanation !== subtitle ? (
          <div className="gwb-step-node__sub" data-testid="workbench-step-explanation">
            <strong>{t('workbenchTrace.explanation')}</strong> · {explanation}
          </div>
        ) : null}
        {subtitle ? <div className="gwb-step-node__sub" data-testid="workbench-step-result">{subtitle}</div> : null}
      </div>
    </div>
  );
}

function StepTraceCard({
  steps,
  outcome,
  historyExecution,
  defaultExpanded = false,
}: {
  steps: WorkbenchStepTraceItem[];
  outcome: WorkbenchTurnOutcome;
  historyExecution?: WorkbenchAssistantMessage['historyExecution'];
  defaultExpanded?: boolean;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(defaultExpanded);
  if (!steps.length) return null;
  const totalMs = steps.reduce((acc, s) => acc + (s.durationMs || 0), 0);

  return (
    <div className={`gwb-exec-card gwb-exec-card--done${expanded ? ' gwb-exec-card--open' : ''}`}
      data-testid="workbench-execution-details">
      <button
        type="button"
        className="gwb-exec-card__head"
        data-testid="workbench-execution-details-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="gwb-exec-card__head-left">
          <WorkbenchTurnStatus outcome={outcome} historyExecution={historyExecution} />
          <span className="gwb-exec-card__title">
            {t('workbenchTrace.stepCount', { count: steps.length })}
            {totalMs > 0 ? ` · ${(totalMs / 1000).toFixed(1)}s` : ''}
          </span>
        </span>
        <span className="gwb-exec-card__toggle-hint">
          <span>{t(expanded ? 'workbenchTrace.collapse' : 'workbenchTrace.expand')}</span>
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
      </button>
      {expanded ? (
        <div className="gwb-exec-card__timeline">
          {steps.map((item, idx) => (
            <StepTimelineRow
              key={`${item.step}-${idx}-${item.label}`}
              status={item.status}
              title={formatTraceStepTitle(item)}
              subtitle={item.result}
              explanation={item.thought}
              channel={resolveWorkbenchTraceDisplayChannel(item)}
              durationMs={item.durationMs}
              isLast={idx === steps.length - 1}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function LiveAutomationCard({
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

  const completedCount = run.trace.filter((item) => item.status === 'done').length;
  const activeMicroStep = resolveActiveMicroStep(run);

  // Show remaining planned steps from model outline as subtle upcoming roadmap nodes.
  const remainingOutline =
    run.planOutline && run.planOutline.length > run.trace.length
      ? run.planOutline.slice(run.trace.length)
      : [];

  const totalNodes =
    run.trace.length + (activeMicroStep ? 1 : 0) + remainingOutline.length;

  const headerTitle = run.status === 'waiting_approval'
    ? `等待确认「${run.pendingApproval?.targetText || '高危操作'}」`
    : run.currentLabel || '正在协同执行任务';

  return (
    <div
      className={`gwb-exec-card gwb-exec-card--live gwb-exec-card--${run.status}${expanded ? ' gwb-exec-card--open' : ''}`}
      data-testid="workbench-live-automation-card"
    >
      <button
        type="button"
        className="gwb-exec-card__head"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        <span className="gwb-exec-card__head-left">
          {run.status === 'running' ? (
            <span className="gwb-live-pulse" aria-hidden="true" />
          ) : run.status === 'waiting_approval' ? (
            <span className="gwb-exec-card__badge gwb-exec-card__badge--amber">
              <ShieldAlert size={11} />
            </span>
          ) : (
            <span className="gwb-exec-card__badge gwb-exec-card__badge--paused">
              <Loader2 size={11} className="gwb-spin" />
            </span>
          )}
          <span className="gwb-exec-card__title">{headerTitle}</span>
        </span>
        <span className="gwb-exec-card__head-right">
          {completedCount > 0 ? (
            <span className="gwb-exec-card__count">已执行 {completedCount} 步</span>
          ) : null}
          {elapsedSec > 0 ? (
            <span className="gwb-exec-card__timer">{elapsedSec.toFixed(1)}s</span>
          ) : null}
          <span className="gwb-exec-card__toggle-hint">
            {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </span>
        </span>
      </button>

      {expanded ? (
        <div className="gwb-exec-card__timeline">
          {run.trace.map((item, idx) => (
            <StepTimelineRow
              key={`${item.step}-${idx}-${item.label}`}
              status={item.status}
              title={formatTraceStepTitle(item)}
              subtitle={item.result}
              explanation={item.thought}
              channel={resolveWorkbenchTraceDisplayChannel(item)}
              durationMs={item.durationMs}
              isLast={idx === totalNodes - 1}
            />
          ))}
          {activeMicroStep ? (
            <StepTimelineRow
              status="running"
              title={activeMicroStep.title}
              subtitle={activeMicroStep.detail}
              isLast={run.trace.length === totalNodes - 1}
            />
          ) : null}
          {remainingOutline.map((planText, idx) => {
            const nodeIdx = run.trace.length + (activeMicroStep ? 1 : 0) + idx;
            return (
              <StepTimelineRow
                key={`plan-${idx}-${planText}`}
                status="upcoming"
                title={planText}
                isLast={nodeIdx === totalNodes - 1}
              />
            );
          })}
        </div>
      ) : null}

      {/* High-Risk Human Approval Card */}
      {run.status === 'waiting_approval' && run.pendingApproval && !run.pendingApproval.handoff ? (
        <WorkbenchApprovalCard
          approval={run.pendingApproval}
          tabUrl={tabUrl}
          onResolve={onResolveApproval}
        />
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

function LiveThinkingCard({
  run,
  onAbort,
}: {
  run: WorkbenchAutomationRunState;
  onAbort: () => void;
}) {
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    const start = run.startedAt || Date.now();
    const update = () => setElapsedSec(Math.max(0, (Date.now() - start) / 1000));
    update();
    if (run.status !== 'running') return;
    const timer = window.setInterval(update, 250);
    return () => window.clearInterval(timer);
  }, [run.startedAt, run.status]);

  const statusText =
    run.status === 'stopping'
      ? '正在停止…'
      : resolveThinkingStatusLabel(elapsedSec);

  return (
    <div
      className={`gwb-thinking-card${run.status === 'stopping' ? ' gwb-thinking-card--stopping' : ''}`}
      role="status"
      data-testid="workbench-thinking-card"
    >
      <div className="gwb-thinking-card__left">
        {run.status === 'stopping' ? (
          <Loader2 size={13} className="gwb-spin gwb-thinking-card__spinner" />
        ) : (
          <span className="gwb-thinking-dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
        )}
        <span className="gwb-thinking-card__label">{statusText}</span>
      </div>
      <div className="gwb-thinking-card__right">
        {elapsedSec >= 0.5 ? (
          <span className="gwb-thinking-card__timer">{elapsedSec.toFixed(1)}s</span>
        ) : null}
        <button
          type="button"
          className="gwb-thinking-card__stop"
          data-testid="workbench-thinking-stop"
          onClick={onAbort}
          disabled={run.status === 'stopping'}
        >
          <Square size={9} />
          <span>停止</span>
        </button>
      </div>
    </div>
  );
}

function WorkbenchAttachmentTray({
  attachments,
  pendingAttachments,
  previewUrlById,
  onRemoveReady,
  onCancelPending,
  onRetryPending,
}: {
  attachments: WorkbenchParsedAttachment[];
  pendingAttachments: WorkbenchPendingAttachment[];
  previewUrlById: Record<string, string>;
  onRemoveReady: (attachmentId: string) => void;
  onCancelPending: (tempId: string) => void;
  onRetryPending: (tempId: string) => void;
}) {
  const { t } = useTranslation();
  const hasActiveUploads = pendingAttachments.some(
    (item) => item.status === 'reading' || item.status === 'parsing',
  );
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!hasActiveUploads) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, [hasActiveUploads]);

  if (attachments.length === 0 && pendingAttachments.length === 0) return null;

  return (
    <div className="gwb-att-tray" data-testid="workbench-attachment-tray">
      {attachments.map((att) => {
        const previewUrl = previewUrlById[att.attachment_id];
        const details = resolveReadyAttachmentMetaText(att);
        const metaText = att.image_ocr_pending && att.size_bytes > 0
          ? `${t('workbenchAttachments.readyImage')} · ${details}`
          : details;
        const tooltip = `${att.filename}\n${metaText}${att.char_count ? ` · 已提取 ${att.char_count} 字符` : ''}`;
        return (
          <div
            key={att.attachment_id}
            className="gwb-att-card gwb-att-card--ready"
            title={tooltip}
            data-testid="workbench-attachment-ready"
            data-variant={att.attachment_id}
          >
            <div className={`gwb-att-card__media${previewUrl ? ' gwb-att-card__media--thumb' : ''}`}>
              {previewUrl ? (
                <img src={previewUrl} alt={att.filename} className="gwb-att-card__img" />
              ) : att.ocr_used ? (
                <ImageIcon size={15} className="gwb-att-card__img-icon" />
              ) : (
                <FileIcon iconType={resolveFileIconType(att.filename)} size={18} />
              )}
              <span className="gwb-att-card__ready-dot" aria-hidden="true">
                <Check size={8} strokeWidth={3} />
              </span>
            </div>
            <div className="gwb-att-card__info">
              <span className="gwb-att-card__name">{att.filename}</span>
              <span className="gwb-att-card__meta">{metaText}</span>
            </div>
            <button
              type="button"
              className="gwb-att-card__action"
              data-testid="workbench-attachment-remove"
              aria-label={`移除 ${att.filename}`}
              title="移除附件"
              onClick={() => onRemoveReady(att.attachment_id)}
            >
              <X size={12} />
            </button>
          </div>
        );
      })}

      {pendingAttachments.map((item) => {
        const elapsedSec = Math.max(0, (nowMs - item.startedAt) / 1000);
        const statusText = item.isImage && item.status === 'parsing'
          ? t('workbenchAttachments.addingImage')
          : resolvePendingAttachmentStatusText(item, elapsedSec);
        const isError = item.status === 'error';
        return (
          <div
            key={item.tempId}
            className={`gwb-att-card${isError ? ' gwb-att-card--error' : ' gwb-att-card--pending'}`}
            title={isError ? `${item.filename}\n${item.errorMessage || '解析失败'}` : `${item.filename}\n${statusText}`}
            role="status"
            data-testid="workbench-attachment-pending"
            data-variant={item.status}
          >
            <div className={`gwb-att-card__media${item.previewUrl ? ' gwb-att-card__media--thumb' : ''}`}>
              {item.previewUrl ? (
                <img src={item.previewUrl} alt={item.filename} className="gwb-att-card__img" />
              ) : (
                <FileIcon iconType={resolveFileIconType(item.filename)} size={18} />
              )}
              <span className={`gwb-att-card__overlay${isError ? ' gwb-att-card__overlay--error' : ''}`} aria-hidden="true">
                {isError ? (
                  <AlertTriangle size={12} />
                ) : (
                  <Loader2 size={13} className="gwb-spin" />
                )}
              </span>
            </div>
            <div className="gwb-att-card__info">
              <span className="gwb-att-card__name">{item.filename}</span>
              <span className={`gwb-att-card__meta${isError ? ' gwb-att-card__meta--error' : ' gwb-att-card__meta--loading'}`}>
                {statusText}
              </span>
            </div>
            <div className="gwb-att-card__actions">
              {isError ? (
                <button
                  type="button"
                  className="gwb-att-card__action gwb-att-card__action--retry"
                  data-testid="workbench-attachment-retry"
                  aria-label={`重新解析 ${item.filename}`}
                  title="重新解析"
                  onClick={() => onRetryPending(item.tempId)}
                >
                  <RefreshCw size={11} />
                </button>
              ) : null}
              <button
                type="button"
                className="gwb-att-card__action"
                data-testid="workbench-attachment-cancel"
                aria-label={isError ? `移除 ${item.filename}` : `取消上传 ${item.filename}`}
                title={isError ? '移除' : '取消上传'}
                onClick={() => onCancelPending(item.tempId)}
              >
                <X size={12} />
              </button>
            </div>
            {!isError ? <span className="gwb-att-card__progress" aria-hidden="true" /> : null}
          </div>
        );
      })}
    </div>
  );
}

const EMPTY_SESSION_HISTORY: WorkbenchSessionSummary[] = [];
const EMPTY_MESSAGES: WorkbenchAssistantMessage[] = [];
const EMPTY_ATTACHMENTS: WorkbenchParsedAttachment[] = [];
const EMPTY_PENDING_ATTACHMENTS: WorkbenchPendingAttachment[] = [];
const EMPTY_REFERENCED_TABS: string[] = [];

export function WorkbenchAiDrawer({ tab, app, hidden = false, apps }: WorkbenchAiDrawerProps & {
  apps: Map<string, WorkbenchApp>;
}) {
  const { t } = useTranslation();
  const agents = useWorkbenchStore((s) => s.agents);
  const defaultExpertSkillIds = useWorkbenchStore((s) => s.defaultExpertSkillIds);
  const loadAgents = useWorkbenchStore((s) => s.loadAgents);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const aiDrawerLayoutMode = useWorkbenchStore((s) => s.aiDrawerLayoutMode);
  const aiDrawerSpaceMode = useWorkbenchStore((s) => s.aiDrawerSpaceMode);
  const aiDrawerLastNonFocusMode = useWorkbenchStore((s) => s.aiDrawerLastNonFocusMode);
  const aiDrawerWidth = useWorkbenchStore((s) => s.aiDrawerWidth);
  const aiDrawerSplitPct = useWorkbenchStore((s) => s.aiDrawerSplitPct);
  const focusHistoryRailCollapsed = useWorkbenchStore((s) => s.focusHistoryRailCollapsed);
  const aiDrawerAutoHide = useWorkbenchStore((s) => s.aiDrawerAutoHide);
  const aiDrawerAutoYieldOnRun = useWorkbenchStore((s) => s.aiDrawerAutoYieldOnRun);
  const setAiDrawerSpaceMode = useWorkbenchStore((s) => s.setAiDrawerSpaceMode);
  const exitFocusModeIfActive = useWorkbenchStore((s) => s.exitFocusModeIfActive);
  const setAiDrawerWidth = useWorkbenchStore((s) => s.setAiDrawerWidth);
  const setAiDrawerSplitPct = useWorkbenchStore((s) => s.setAiDrawerSplitPct);
  const resetAiDrawerWidth = useWorkbenchStore((s) => s.resetAiDrawerWidth);
  const toggleFocusHistoryRail = useWorkbenchStore((s) => s.toggleFocusHistoryRail);
  const toggleAiDrawerAutoHide = useWorkbenchStore((s) => s.toggleAiDrawerAutoHide);
  const setAiDrawerAutoHide = useWorkbenchStore((s) => s.setAiDrawerAutoHide);
  const toggleAiDrawerPeek = useWorkbenchStore((s) => s.toggleAiDrawerPeek);
  const setAiDrawerAutoYieldOnRun = useWorkbenchStore((s) => s.setAiDrawerAutoYieldOnRun);
  const setAiDrawerOpen = useWorkbenchStore((s) => s.setAiDrawerOpen);
  const [resizingWidth, setResizingWidth] = useState(false);
  const [showWidthBadge, setShowWidthBadge] = useState(false);
  const [widthBadgeLabel, setWidthBadgeLabel] = useState('');
  const widthBadgeTimerRef = useRef<number | null>(null);
  const execMode = useWorkbenchStore((s) => resolveEffectiveExecMode(tab.tabId, app, s));
  const setTabExecMode = useWorkbenchStore((s) => s.setTabExecMode);
  const selectedAgentOverride = useWorkbenchStore((s) => s.selectedAgentByTab[tab.tabId]);
  const setTabAgent = useWorkbenchStore((s) => s.setTabAgent);
  const bindDefaultAgentForApp = useWorkbenchStore((s) => s.bindDefaultAgentForApp);
  const activeBindingMeta = useWorkbenchStore((s) => s.activeBindingMetaByTab[tab.tabId]);
  const activeSessionId = useWorkbenchStore((s) => s.activeSessionIdByTab[tab.tabId] ?? null);
  const sessionHistory = useWorkbenchStore((s) => s.sessionHistoryByApp[tab.tabId] ?? EMPTY_SESSION_HISTORY);
  const sessionHistoryTotal = useWorkbenchStore(
    (s) => s.sessionHistoryTotalByApp[tab.tabId] ?? s.sessionHistoryByApp[tab.tabId]?.length ?? 0,
  );
  const sessionHistoryHasMore = useWorkbenchStore((s) => Boolean(s.sessionHistoryHasMoreByApp[tab.tabId]));
  const sessionHistoryStorage = useWorkbenchStore((s) => s.sessionHistoryStorageByApp[tab.tabId]);
  const sessionHistoryLoading = useWorkbenchStore((s) => Boolean(s.sessionHistoryLoadingByApp[tab.tabId]));
  const sessionDetailLoading = useWorkbenchStore((s) => Boolean(s.sessionDetailLoadingByTab[tab.tabId]));
  const sessionDetailError = useWorkbenchStore((s) => s.sessionDetailErrorByTab[tab.tabId] ?? null);
  const failedSessionDetailId = useWorkbenchStore((s) => s.failedSessionDetailIdByTab[tab.tabId] ?? null);
  const previewHistory = useWorkbenchStore((s) => s.previewHistorySessionByTab[tab.tabId] ?? null);
  const loadAppSessionHistory = useWorkbenchStore((s) => s.loadAppSessionHistory);
  const patchAppSessionMeta = useWorkbenchStore((s) => s.patchAppSessionMeta);
  const selectAppSession = useWorkbenchStore((s) => s.selectAppSession);
  const retryAppSessionLoad = useWorkbenchStore((s) => s.retryAppSessionLoad);
  const clearHistoryPreview = useWorkbenchStore((s) => s.clearHistoryPreview);
  const clearSessionDetailError = useWorkbenchStore((s) => s.clearSessionDetailError);
  const startNewAppSession = useWorkbenchStore((s) => s.startNewAppSession);
  const deleteAppSession = useWorkbenchStore((s) => s.deleteAppSession);
  const messages = useWorkbenchStore((s) => s.messagesByTab[tab.tabId] ?? EMPTY_MESSAGES);
  const hideAllEmbeddedViews = useWorkbenchStore((s) => s.hideAllEmbeddedViews);
  const attachments = useWorkbenchStore((s) => s.attachmentsByTab[tab.tabId] ?? EMPTY_ATTACHMENTS);
  const pendingAttachments = useWorkbenchStore((s) => s.pendingAttachmentsByTab[tab.tabId] ?? EMPTY_PENDING_ATTACHMENTS);
  const attachmentPreviewUrlById = useWorkbenchStore((s) => s.attachmentPreviewUrlById);
  const undoAvailableByTab = useWorkbenchStore((s) => s.undoAvailableByTab);
  const undoAvailable = Boolean(undoAvailableByTab[tab.tabId]);
  const analyzing = useWorkbenchStore((s) => Boolean(s.analyzingByTab[tab.tabId]));
  const occupied = useWorkbenchStore(s => desktopOccupied(s, tab.tabId));
  const position = useWorkbenchStore(s => s.desktopQueue.indexOf(tab.tabId));
  const reserve = useWorkbenchStore(s => s.waitForDesktop);
  const automationRun = useWorkbenchStore((s) => s.automationRunByTab[tab.tabId] ?? null);
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const setActiveTabId = useWorkbenchStore((s) => s.setActiveTabId);
  const closeTab = useWorkbenchStore((s) => s.closeTab);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const referencedTabIds = useWorkbenchStore((s) => s.referencedTabsByTab[tab.tabId] ?? EMPTY_REFERENCED_TABS);
  const editor = useWorkbenchStore((s) => s.recordingByTab[tab.tabId]);
  const isRecording = Boolean(editor?.live);

  const attachUploadedFiles = useWorkbenchStore((s) => s.attachUploadedFiles);
  const attachLocalFile = useWorkbenchStore((s) => s.attachLocalFile);
  const cancelPendingAttachment = useWorkbenchStore((s) => s.cancelPendingAttachment);
  const retryPendingAttachment = useWorkbenchStore((s) => s.retryPendingAttachment);
  const removeAttachment = useWorkbenchStore((s) => s.removeAttachment);
  const clearTabMessages = useWorkbenchStore((s) => s.clearTabMessages);
  const runAiAnalysis = useWorkbenchStore((s) => s.runAiAnalysis);
  const abortTabAutomation = useWorkbenchStore((s) => s.abortTabAutomation);
  const resolveTabApproval = useWorkbenchStore((s) => s.resolveTabApproval);
  const applyFillPlanToTab = useWorkbenchStore((s) => s.applyFillPlanToTab);
  const undoTabLastFill = useWorkbenchStore((s) => s.undoTabLastFill);
  const toggleReferencedTab = useWorkbenchStore((s) => s.toggleReferencedTab);
  const saveCompiledSkillFromPreview = useWorkbenchStore((s) => s.saveCompiledSkillFromPreview);
  const handoffArtifactToTaskSpace = useWorkbenchStore((s) => s.handoffArtifactToTaskSpace);
  const handoffFileToTaskSpace = useWorkbenchStore((s) => s.handoffFileToTaskSpace);
  const pushOverlay = useWorkbenchStore((s) => s.pushOverlay);
  const popOverlay = useWorkbenchStore((s) => s.popOverlay);

  const [inputText, setInputText] = useState('');
  const [selectedExplicitSkill, setSelectedExplicitSkill] = useState<WorkbenchExplicitSkillSelection | null>(null);
  const [slashMenuOpen, setSlashMenuOpen] = useState(false);
  const [slashQuery, setSlashQuery] = useState('');
  const [slashTriggerStart, setSlashTriggerStart] = useState<number | null>(null);
  const [mentionMenuOpen, setMentionMenuOpen] = useState(false);
  const [mentionQuery, setMentionQuery] = useState('');
  const [mentionTriggerStart, setMentionTriggerStart] = useState<number | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const [cdpTargetId, setCdpTargetId] = useState<string | null>(null);
  const [libraryPickerOpen, setLibraryPickerOpen] = useState(false);
  const [libraryOverlayReady, setLibraryOverlayReady] = useState(false);
  const [inspectedRun, setInspectedRun] = useState<{
    taskId: string; sessionId: string; instanceId: string; runId: string; tabId: string;
  } | null>(null);
  const [drawerTabMode, setDrawerTabMode] = useState<DrawerTabMode>('chat');
  const [flowTypeFilter, setFlowTypeFilter] = useState<'all' | 'data' | 'action'>('all');
  const [unifiedRecipeCount, setUnifiedRecipeCount] = useState(0);
  const [unifiedDraftCount, setUnifiedDraftCount] = useState(0);
  const [unifiedRefreshNonce, setUnifiedRefreshNonce] = useState(0);
  useEffect(() => {
    setFlowTypeFilter('all');
    setUnifiedRecipeCount(0);
    setUnifiedDraftCount(0);
  }, [tab.tabId, tab.appId]);
  useEffect(() => {
    if (flowTypeFilter === 'data' && unifiedRecipeCount === 0) {
      setFlowTypeFilter('all');
    } else if (flowTypeFilter === 'action' && unifiedDraftCount === 0) {
      setFlowTypeFilter('all');
    }
  }, [flowTypeFilter, unifiedRecipeCount, unifiedDraftCount]);
  const [openPopover, setOpenPopover] = useState<DrawerPopoverKind>('none');
  const [lightboxContent, setLightboxContent] = useState<{
    title: string;
    subtitle?: string;
    kind: 'trend' | 'collection' | 'file';
    recovered?: boolean;
    payload: unknown;
    historical?: boolean;
    turnId?: string;
    diagCode?: string;
  } | null>(null);
  const [lightboxOverlayReady, setLightboxOverlayReady] = useState(false);

  const openFilePreview = useCallback((target: WorkbenchFilePreviewTarget) => {
    if (isElectronWorkbenchAvailable()) {
      void window.jiuwenDesktop?.workbench?.hideAll?.().catch(() => {});
    }
    setLightboxContent({
      title: target.filename,
      subtitle: target.subtitle,
      kind: 'file',
      payload: target,
    });
  }, []);
  const [skillPreviewState, setSkillPreviewState] = useState<{
    sourceMessageId: string | null;
    userIntent: string;
    pageTitle: string;
    pageUrl: string;
    assistantSummary: string;
    artifactSummary: string;
    steps: Array<Record<string, unknown>>;
    exportConfig?: Record<string, unknown>;
    loading: boolean;
    modalVisible: boolean;
    startedAt: number;
    progress: WorkbenchSkillRefineProgress;
    draft: WorkbenchSkillDraft | null;
    fallbackDraft: WorkbenchSkillDraft | null;
    refinedBy: 'llm' | 'fallback' | 'failed';
    repaired: boolean;
    errorMessage: string | null;
  } | null>(null);
  const [skillRefineElapsedSec, setSkillRefineElapsedSec] = useState(0);
  const [copiedMessageId, setCopiedMessageId] = useState<string | null>(null);
  const copyResetTimerRef = useRef<number | null>(null);
  const developerModeEnabled = useDeveloperModeEnabled();
  const effectiveSessionId = previewHistory?.session.wb_session_id ?? activeSessionId;
  const [savingSkill, setSavingSkill] = useState(false);
  const [handoffSkillBusy, setHandoffSkillBusy] = useState(false);
  const refineAbortRef = useRef<AbortController | null>(null);
  const deletingSessionIds = useWorkbenchStore((s) => s.deletingSessionIds);

  const [draftMentions, setDraftMentions] = useState<WorkbenchMentionItem[]>([]);
  const otherTabs = useMemo(() => {
    const options: WorkbenchMentionItem[] = openTabs
      .filter((item) => item.tabId !== tab.tabId && item.appId !== null)
      .map((item) => ({ kind: 'tab', id: item.tabId, title: item.title, url: item.url }));
    if (execMode === 'guided_auto' && window.jiuwenDesktop?.workbench) {
      const available = new Set(openTabs.filter((item) => item.authStatus !== 'sandbox').map((item) => item.appId));
      for (const item of [...personalApps, ...orgApps]) {
        if (!available.has(item.app_id)) {
          available.add(item.app_id);
          options.push({ kind: 'app', id: item.app_id, title: item.name, url: item.url });
        }
      }
    }
    return options;
  }, [openTabs, tab.tabId, execMode, personalApps, orgApps]);
  const otherOpenedTabs = useMemo(
    () => otherTabs.filter((ot) => ot.kind === 'tab'),
    [otherTabs],
  );
  const filteredMentionTabs = useMemo(
    () => filterMentionableTabs(otherTabs, mentionQuery),
    [otherTabs, mentionQuery],
  );

  const drawerRef = useRef<HTMLElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const messagesRef = useRef<HTMLDivElement | null>(null);
  const followMessagesRef = useRef(true);
  const dragDepthRef = useRef(0);

  const boundDefaultAgentId = app ? resolveEffectiveAgentId(app, preferences) : null;
  const activeAgentId = selectedAgentOverride || boundDefaultAgentId || DEFAULT_AGENT_ID;
  const activeAgent = useMemo(
    () => agents.find((a) => a.agent_id === activeAgentId) ?? agents[0] ?? null,
    [agents, activeAgentId],
  );
  const currentAppName = app?.name || tab.title || '当前页面';

  const resolveDeliverableDownloadUrl = useCallback((item: WorkbenchSessionDeliverableItem): string => {
    return item.download_url ? resolveSessionMediaUrl(item.download_url) : '';
  }, []);

  const handlePreviewDeliverable = useCallback(
    (item: WorkbenchSessionDeliverableItem) => {
      const resolved = resolveDeliverableDownloadUrl(item);
      if (!resolved) return;
      openFilePreview({
        filename: item.filename,
        filePath: item.file_path || '',
        downloadUrl: resolved,
        previewUrl: appendInlinePreviewParam(resolved),
        sizeBytes: item.size_bytes,
        subtitle: [item.agent_name, currentAppName].filter(Boolean).join(' · ') || undefined,
        historyOnly: !item.file_path,
        wbSessionId: item.wb_session_id,
      });
    },
    [currentAppName, openFilePreview, resolveDeliverableDownloadUrl],
  );

  const handleOpenDeliverableLocal = useCallback(
    (item: WorkbenchSessionDeliverableItem) => {
      const resolved = resolveDeliverableDownloadUrl(item);
      void openWorkbenchLocalFile(item.file_path || '', resolved, {
        wbSessionId: item.wb_session_id,
        onError: () => {
          toast.open({ content: t('workbenchHistory.openLocalFailed'), variant: 'error' });
        },
      });
    },
    [resolveDeliverableDownloadUrl, t],
  );
  const [selectedRead, setSelectedRead] = useState<string>();
  const [catalog, setCatalog] = useState<TaskCatalog | null>();
  const [observedRecipes, setObservedRecipes] = useState<WorkbenchObservedRecipe[]>([]);
  const appMatchedSkillSlugs = catalog?.methods.map((m) => m.slug) ?? [];
  useEffect(() => {
    let current = true;
    setCatalog(undefined);
    if (slashMenuOpen || openPopover === 'guardrail' || openPopover === 'agent') {
      readDirectory({ app_id: tab.appId ?? 'default', agent_id: activeAgentId, mode: execMode })
        .then((data) => { if (current) setCatalog(data); })
        .catch(() => { if (current) setCatalog(null); });
    }
    return () => { current = false; };
  }, [tab.tabId, tab.appId, activeAgentId, execMode, slashMenuOpen, openPopover]);

  useEffect(() => {
    let current = true;
    const appId = tab.appId ?? '';
    const loadRecipes = () => {
      if (!appId || appId === 'default') {
        if (current) setObservedRecipes([]);
        return;
      }
      fetchObservedRecipes(appId)
        .then((res) => { if (current) setObservedRecipes(Array.isArray(res.recipes) ? res.recipes : []); })
        .catch(() => { if (current) setObservedRecipes([]); });
    };
    if (slashMenuOpen || drawerTabMode === 'skills') {
      loadRecipes();
    }
    const unsub = subscribeObservedRecipesChanged(loadRecipes);
    return () => {
      current = false;
      unsub();
    };
  }, [tab.tabId, tab.appId, slashMenuOpen, drawerTabMode]);

  const openCapabilityHubExpertCreator = (initialSkillSlug: string | null = null) => {
    const ok = launchCapabilityHubForWorkbenchExpert({
      mode: 'create',
      returnTabId: tab.tabId,
      app,
      currentTabUrl: tab.url,
      initialSkillSlug,
      appSkillSlugs: appMatchedSkillSlugs,
      defaultSkillIds: defaultExpertSkillIds,
      bindAsDefault: true,
    });
    if (!ok) {
      toast.open({ content: '未能打开能力中心专家编辑器，请稍后重试', variant: 'error' });
    }
  };

  const openCapabilityHubExpertEditor = (agentId: string) => {
    const pkgId = agentId.startsWith('expert:') ? agentId.slice('expert:'.length) : agentId;
    if (!pkgId) return;
    const ok = launchCapabilityHubForWorkbenchExpert({
      mode: 'edit',
      editPkgId: pkgId,
      returnTabId: tab.tabId,
      app,
      currentTabUrl: tab.url,
      initialSkillSlug: null,
      appSkillSlugs: appMatchedSkillSlugs,
      bindAsDefault: Boolean(app && boundDefaultAgentId === agentId),
    });
    if (!ok) {
      toast.open({ content: '未能打开能力中心专家编辑器，请稍后重试', variant: 'error' });
    }
  };

  useEffect(() => {
    void loadAgents();
  }, [loadAgents]);

  // Reset inline skill runner, slash & mention state when switching tabs, and hydrate latest history.
  useEffect(() => {
    setOpenPopover('none');
    setLightboxContent(null);
    setSlashMenuOpen(false);
    setSlashQuery('');
    setSlashTriggerStart(null);
    setMentionMenuOpen(false);
    setMentionQuery('');
    setMentionTriggerStart(null);
    setSelectedExplicitSkill(null);
    void loadAppSessionHistory(tab.tabId, { autoLoadLatest: false });
  }, [tab.tabId, loadAppSessionHistory]);

  useEffect(() => {
    if (aiDrawerSpaceMode === 'focus' && drawerTabMode === 'history') {
      setDrawerTabMode('chat');
    }
  }, [aiDrawerSpaceMode, drawerTabMode]);

  useEffect(() => {
    const applyDrawerIntent = (detail: OpenWorkbenchAppDetail | null | undefined) => {
      if (!detail?.drawerIntent) return;
      if (detail.appId && detail.appId !== tab.appId) return;
      if (detail.drawerIntent === 'chat') {
        setDrawerTabMode('chat');
      } else if (detail.drawerIntent === 'tasks') {
        setDrawerTabMode('skills');
      } else if (detail.drawerIntent === 'teach' || detail.drawerIntent === 'pick') {
        setDrawerTabMode('skills');
        useWorkbenchStore.setState((state) => {
          if (state.recordingByTab[tab.tabId]) return state;
          return { recordingByTab: { ...state.recordingByTab, [tab.tabId]: newTeaching() } };
        });
        if (aiDrawerSpaceMode === 'focus') {
          setAiDrawerSpaceMode('split');
        }
      }
    };
    applyDrawerIntent(consumePendingWorkbenchIntent(tab.appId));
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<OpenWorkbenchAppDetail | undefined>).detail;
      consumePendingWorkbenchIntent(tab.appId);
      applyDrawerIntent(detail);
    };
    window.addEventListener(WORKBENCH_DRAWER_INTENT_EVENT, handler);
    return () => window.removeEventListener(WORKBENCH_DRAWER_INTENT_EVENT, handler);
  }, [tab.tabId, tab.appId, aiDrawerSpaceMode, setAiDrawerSpaceMode]);

  useEffect(() => {
    if (aiDrawerSpaceMode !== 'focus' || hidden) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (lightboxContent || openPopover !== 'none' || slashMenuOpen || mentionMenuOpen) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('.gwb-hist-rename-input, .gwb-hist-search__input')) return;
      exitFocusModeIfActive();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [aiDrawerSpaceMode, hidden, lightboxContent, openPopover, slashMenuOpen, mentionMenuOpen, exitFocusModeIfActive]);

  useEffect(() => {
    if (!mentionMenuOpen) return;
    const handleOutside = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target || target.closest('[data-gwb-mention-zone="true"]')) return;
      setMentionMenuOpen(false);
      setMentionQuery('');
      setMentionTriggerStart(null);
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [mentionMenuOpen]);

  useEffect(() => {
    if (openPopover === 'none') return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (target.closest('[data-gwb-popover="true"]')) return;
      setOpenPopover('none');
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenPopover('none');
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKey);
    };
  }, [openPopover]);

  useEffect(() => {
    let cancelled = false;
    const probeCdp = async () => {
      const wb = window.jiuwenDesktop?.workbench;
      if (!wb?.getCdpTarget) {
        setCdpTargetId(null);
        return;
      }
      try {
        const res = await wb.getCdpTarget(tab.tabId);
        if (!cancelled) {
          setCdpTargetId(res?.targetId || null);
        }
      } catch {
        if (!cancelled) setCdpTargetId(null);
      }
    };
    void probeCdp();
    return () => {
      cancelled = true;
    };
  }, [tab.tabId, tab.url, tab.loading]);

  const hasUploadingAttachments = pendingAttachments.some(
    (item) => item.status === 'reading' || item.status === 'parsing',
  );

  useEffect(() => {
    followMessagesRef.current = true;
  }, [tab.tabId, activeSessionId, previewHistory?.session.wb_session_id, drawerTabMode]);

  useEffect(() => {
    const list = messagesRef.current;
    if (list && followMessagesRef.current) list.scrollTop = list.scrollHeight;
  }, [
    tab.tabId,
    activeSessionId,
    previewHistory?.session.wb_session_id,
    drawerTabMode,
    messages.length,
    analyzing,
    automationRun?.trace.length,
    automationRun?.timeline,
    automationRun?.status,
    automationRun?.streamingText,
  ]);

  useEffect(() => {
    if (!libraryPickerOpen) {
      setLibraryOverlayReady(false);
      return;
    }
    let cancelled = false;
    setLibraryOverlayReady(false);
    void pushOverlay().finally(() => {
      if (!cancelled) setLibraryOverlayReady(true);
    });
    return () => {
      cancelled = true;
      setLibraryOverlayReady(false);
      popOverlay();
    };
  }, [libraryPickerOpen, pushOverlay, popOverlay]);

  const lightboxOpen = Boolean(lightboxContent);
  useEffect(() => {
    if (!lightboxOpen) {
      setLightboxOverlayReady(false);
      return;
    }
    let cancelled = false;
    setLightboxOverlayReady(false);
    void pushOverlay({ skipThumbnail: true }).finally(() => {
      if (!cancelled) setLightboxOverlayReady(true);
    });
    return () => {
      cancelled = true;
      setLightboxOverlayReady(false);
      popOverlay();
    };
  }, [lightboxOpen, pushOverlay, popOverlay]);

  const handleSend = async (overridePrompt?: string) => {
    if (editor?.live || editor?.busy) {
      toast.open({ content: t('workbenchTeaching.stopFirst'), variant: 'warning' });
      return;
    }
    const prompt = (overridePrompt ?? inputText).trim();
    const chosenSkill = overridePrompt ? null : selectedExplicitSkill;
    const workbench = useWorkbenchStore.getState();
    if (
      (!prompt && !chosenSkill) ||
      desktopOccupied(workbench, tab.tabId) || workbench.analyzingByTab[tab.tabId] ||
      workbench.sessionDetailLoadingByTab[tab.tabId] ||
      workbench.sessionDetailErrorByTab[tab.tabId]
    ) return;
    if (hasUploadingAttachments) {
      toast.open({ content: '附件仍在解析中，请稍候完成后再发送', variant: 'info' });
      return;
    }

    setSlashMenuOpen(false);
    setSlashQuery('');
    setSlashTriggerStart(null);
    setMentionMenuOpen(false);
    setMentionQuery('');
    setMentionTriggerStart(null);

    if (drawerTabMode === 'skills') {
      setDrawerTabMode('chat');
    }
    if (!overridePrompt) {
      setInputText('');
      setSelectedExplicitSkill(null);
      setDraftMentions([]);
    }
    const mentions = overridePrompt ? [] : draftMentions.filter((item) => prompt.includes('@' + item.title));
    const mentionTabIds = mentions.filter((item) => item.kind === 'tab').map((item) => item.id);
    const mentionAppIdSet = new Set(mentions.filter((item) => item.kind === 'app').map((item) => item.id));
    if (prompt.includes('@')) {
      const appCandidates = otherTabs.filter((item) => item.kind === 'app');
      for (const candidate of appCandidates) {
        const cleanTitle = candidate.title.trim();
        if (!cleanTitle || mentionAppIdSet.has(candidate.id)) continue;
        const duplicates = appCandidates.filter(
          (item) => item.title.trim().toLowerCase() === cleanTitle.toLowerCase(),
        ).length;
        if (duplicates === 1 && prompt.toLowerCase().includes('@' + cleanTitle.toLowerCase())) {
          mentionAppIdSet.add(candidate.id);
        }
      }
    }
    followMessagesRef.current = true;
    const latestMsg = messages[messages.length - 1];
    const activeClarification =
      !previewHistory &&
      latestMsg &&
      latestMsg.role === 'assistant' &&
      !latestMsg.continuedFromSessionId &&
      latestMsg.clarification &&
      latestMsg.clarification.options.length > 0 &&
      (!latestMsg.clarification.expires_at || Date.parse(latestMsg.clarification.expires_at) > Date.now())
        ? latestMsg.clarification
        : null;
    const shouldAttachClarificationReply = Boolean(
      activeClarification &&
        !chosenSkill &&
        mentionTabIds.length === 0 &&
        mentionAppIdSet.size === 0 &&
        attachments.length === 0,
    );
    await runAiAnalysis(tab.tabId, app, prompt, {
      explicitSkill: chosenSkill,
      mentionTabIds,
      mentionAppIds: Array.from(mentionAppIdSet),
      ...(shouldAttachClarificationReply && activeClarification
        ? { clarificationReply: { question_id: activeClarification.question_id } }
        : {}),
    });
  };

  const handleComposerChange = (value: string, selectionStart: number) => {
    setInputText(value);
    setDraftMentions((mentions) => mentions.filter((item) => value.includes('@' + item.title)));
    const beforeCursor = value.slice(0, selectionStart);
    const slashMatch = beforeCursor.match(/(?:^|\s)\/([^\s]*)$/);
    if (slashMatch) {
      const slashPos = beforeCursor.lastIndexOf('/');
      setSlashTriggerStart(slashPos);
      setSlashQuery(slashMatch[1] || '');
      setSlashMenuOpen(true);
      setMentionMenuOpen(false);
      setMentionQuery('');
      setMentionTriggerStart(null);
      return;
    }
    if (slashMenuOpen && slashTriggerStart !== null) {
      setSlashMenuOpen(false);
      setSlashQuery('');
      setSlashTriggerStart(null);
    }

    const mentionTrigger = findAtMentionTrigger(value, selectionStart);
    if (mentionTrigger) {
      setMentionTriggerStart(mentionTrigger.triggerStart);
      setMentionQuery(mentionTrigger.query);
      setMentionMenuOpen(true);
    } else if (mentionMenuOpen && mentionTriggerStart !== null) {
      setMentionMenuOpen(false);
      setMentionQuery('');
      setMentionTriggerStart(null);
    }
  };

  const handleSelectMentionTab = (chosenTab: WorkbenchMentionItem) => {
    const cursorPos = textareaRef.current?.selectionStart ?? inputText.length;
    const triggerStart = mentionTriggerStart !== null ? mentionTriggerStart : cursorPos;
    const { nextValue, nextCursor } = applyAtMentionSelection(
      inputText,
      triggerStart,
      cursorPos,
      chosenTab.title,
    );
    setInputText(nextValue);
    setMentionMenuOpen(false);
    setMentionQuery('');
    setMentionTriggerStart(null);
    setDraftMentions((mentions) => [
      ...mentions.filter((item) => item.kind !== chosenTab.kind || item.id !== chosenTab.id), chosenTab,
    ]);
    window.requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(nextCursor, nextCursor);
    });
  };

  const handleRunObservedRecipe = (
    recipe: Pick<WorkbenchObservedRecipe, 'recipe_id' | 'name' | 'original_prompt'> & {
      menu_path?: string[];
      metric_labels?: string[];
    },
  ) => {
    setDrawerTabMode('chat');
    void runAiAnalysis(tab.tabId, app, recipe.original_prompt || recipe.name, {
      observedRecipeId: recipe.recipe_id,
      observedRecipeMeta: {
        name: recipe.name,
        menuPath: recipe.menu_path,
        metricLabels: recipe.metric_labels,
      },
    });
  };

  const handleSelectSlashSkill = (item: WorkbenchSlashMenuItem) => {
    if (item.kind === 'recipe') {
      handleRunObservedRecipe({
        recipe_id: item.recipeId,
        name: item.name,
        original_prompt: item.originalPrompt,
        menu_path: item.menuPath,
        metric_labels: item.metricLabels,
      });
    } else if (item.kind === 'read') {
      setSelectedRead(item.slug);
      setDrawerTabMode('skills');
    } else {
      setSelectedExplicitSkill(item);
      setDrawerTabMode('chat');
    }
    if (slashMenuOpen && slashTriggerStart !== null) {
      setInputText(removeSlashQuery(inputText, slashTriggerStart, slashQuery));
    }
    setSlashMenuOpen(false);
    setSlashQuery('');
    setSlashTriggerStart(null);
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    dragDepthRef.current = 0;
    setDragActive(false);
    const files = Array.from(event.dataTransfer.files || []);
    if (files.length > 0) {
      void attachUploadedFiles(tab.tabId, files);
    }
  };

  const handleLibraryConfirm = (picks: LocalFilePick[]) => {
    setLibraryPickerOpen(false);
    for (const pick of picks.slice(0, 5)) {
      if (pick.path) {
        void attachLocalFile(tab.tabId, pick.path, 'library');
      }
    }
  };

  const handleComposerPaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(event.clipboardData?.files || []);
    if (files.length === 0) return;
    event.preventDefault();
    void attachUploadedFiles(tab.tabId, files);
  };

  useEffect(() => {
    return () => {
      refineAbortRef.current?.abort();
      refineAbortRef.current = null;
      if (copyResetTimerRef.current !== null) {
        window.clearTimeout(copyResetTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!skillPreviewState?.loading) {
      setSkillRefineElapsedSec(0);
      return;
    }
    const anchor = skillPreviewState.startedAt || Date.now();
    const update = () => setSkillRefineElapsedSec(Math.max(0, Math.floor((Date.now() - anchor) / 1000)));
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [skillPreviewState?.loading, skillPreviewState?.startedAt]);

  const handleCopyMessage = async (messageId: string, content: string) => {
    const ok = await copyTextToClipboard(content);
    if (!ok) {
      toast.open({ content: '复制失败，请手动选中文本复制', variant: 'error' });
      return;
    }
    setCopiedMessageId(messageId);
    if (copyResetTimerRef.current !== null) {
      window.clearTimeout(copyResetTimerRef.current);
    }
    copyResetTimerRef.current = window.setTimeout(() => {
      setCopiedMessageId((prev) => (prev === messageId ? null : prev));
      copyResetTimerRef.current = null;
    }, 1800);
  };

  useEffect(() => {
    return () => {
      if (copyResetTimerRef.current !== null) {
        window.clearTimeout(copyResetTimerRef.current);
      }
    };
  }, []);

  const handleCopyDiagnostic = async (_key: string, payload: string) => {
    if (!payload) return;
    const ok = await copyTextToClipboard(payload);
    if (!ok) {
      toast.open({ content: t('workbenchDiag.copyFailed'), variant: 'error' });
      return;
    }
    toast.open({ content: t('workbenchDiag.copiedToast'), variant: 'success', duration: 2.0 });
  };

  const runSkillRefineRequest = async (params: {
    sourceMessageId: string | null;
    userIntent: string;
    pageTitle: string;
    pageUrl: string;
    assistantSummary: string;
    artifactSummary: string;
    customInstruction?: string;
    previousDraft?: Partial<WorkbenchSkillDraft>;
    steps: Array<Record<string, unknown>>;
    exportConfig?: Record<string, unknown>;
  }) => {
    if (params.steps.length === 0 && !params.exportConfig) {
      toast.open({ content: '当前没有可沉淀的有效操作步骤', variant: 'warning' });
      return;
    }
    refineAbortRef.current?.abort();
    const controller = new AbortController();
    refineAbortRef.current = controller;
    const startedAt = Date.now();

    setSkillPreviewState((prev) => ({
      sourceMessageId: params.sourceMessageId,
      userIntent: params.userIntent,
      pageTitle: params.pageTitle,
      pageUrl: params.pageUrl,
      assistantSummary: params.assistantSummary,
      artifactSummary: params.artifactSummary,
      steps: params.steps,
      exportConfig: params.exportConfig,
      loading: true,
      modalVisible: true,
      startedAt,
      progress: {
        stage: 'cleaning',
        elapsedSeconds: 0,
        lastHeartbeatAt: startedAt,
        rawStepCount: params.steps.length,
      },
      draft: null,
      fallbackDraft: prev?.fallbackDraft ?? null,
      refinedBy: 'llm',
      repaired: false,
      errorMessage: null,
    }));
    try {
      const refined = await streamRefineAutomationSkillApi(
        {
          source_type: 'chat_trace',
          user_intent: params.userIntent,
          app_id: tab.appId ?? '',
          app_name: currentAppName,
          page_title: params.pageTitle || undefined,
          page_url: params.pageUrl,
          assistant_summary: params.assistantSummary || undefined,
          artifact_summary: params.artifactSummary || undefined,
          custom_instruction: params.customInstruction || undefined,
          previous_draft: params.previousDraft || undefined,
          steps: params.steps,
          ...(params.exportConfig ? { export_config: params.exportConfig } : {}),
        },
        {
          signal: controller.signal,
          onEvent: (evt) => {
            if (controller.signal.aborted) return;
            setSkillPreviewState((prev) =>
              prev
                ? {
                    ...prev,
                    progress: {
                      stage: evt.stage,
                      elapsedSeconds: evt.elapsed_s,
                      lastHeartbeatAt: Date.now(),
                      rawStepCount: evt.raw_step_count ?? prev.progress.rawStepCount,
                      cleanedStepCount: evt.cleaned_step_count ?? prev.progress.cleanedStepCount,
                      issueCount: evt.issue_count ?? prev.progress.issueCount,
                      modelUsed: evt.model_used ?? prev.progress.modelUsed,
                    },
                  }
                : null,
            );
          },
        },
      );
      if (controller.signal.aborted) return;
      setSkillPreviewState((prev) =>
        prev
          ? {
              ...prev,
              loading: false,
              draft: refined.draft,
              fallbackDraft: refined.fallback_draft ?? null,
              refinedBy: refined.refined_by,
              repaired: Boolean(refined.repaired),
              errorMessage: refined.error_message || null,
            }
          : null,
      );
    } catch (error) {
      if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
        return;
      }
      const message = error instanceof Error ? error.message : '提纯技能草稿失败';
      setSkillPreviewState((prev) =>
        prev
          ? {
              ...prev,
              loading: false,
              draft: null,
              refinedBy: 'failed',
              repaired: false,
              errorMessage: message,
            }
          : null,
      );
    } finally {
      if (refineAbortRef.current === controller) {
        refineAbortRef.current = null;
      }
    }
  };

  const openSkillRefinePreview = async (params: {
    sourceMessageId: string | null;
    userIntent: string;
    pageTitle?: string;
    pageUrl: string;
    assistantSummary?: string;
    artifactSummary?: string;
    steps: Array<Record<string, unknown>>;
    exportConfig?: Record<string, unknown>;
  }) => {
    await runSkillRefineRequest({
      sourceMessageId: params.sourceMessageId,
      userIntent: params.userIntent,
      pageTitle: params.pageTitle || tab.title || '',
      pageUrl: params.pageUrl,
      assistantSummary: params.assistantSummary || '',
      artifactSummary: params.artifactSummary || '',
      steps: params.steps,
      exportConfig: params.exportConfig,
    });
  };

  const handleCancelSkillPreview = () => {
    refineAbortRef.current?.abort();
    refineAbortRef.current = null;
    setSkillPreviewState(null);
  };

  const handleRetrySkillRefine = (
    customInstruction?: string,
    previousDraft?: Partial<WorkbenchSkillDraft>,
  ) => {
    if (!skillPreviewState) return;
    void runSkillRefineRequest({
      sourceMessageId: skillPreviewState.sourceMessageId,
      userIntent: skillPreviewState.userIntent,
      pageTitle: skillPreviewState.pageTitle,
      pageUrl: skillPreviewState.pageUrl,
      assistantSummary: skillPreviewState.assistantSummary,
      artifactSummary: skillPreviewState.artifactSummary,
      customInstruction,
      previousDraft,
      steps: skillPreviewState.steps,
      exportConfig: skillPreviewState.exportConfig,
    });
  };

  const handleUseFallbackSkillDraft = () => {
    setSkillPreviewState((prev) => {
      if (!prev || !prev.fallbackDraft) return prev;
      return {
        ...prev,
        draft: prev.fallbackDraft,
        refinedBy: 'fallback',
        errorMessage: null,
      };
    });
  };

  const handleHandoffToSkillCreator = async (
    payload: Partial<SkillSaveConfirmPayload> & { custom_instruction?: string },
  ) => {
    if (!skillPreviewState || handoffSkillBusy) return;
    const stepsToExport =
      Array.isArray(payload.steps) && payload.steps.length > 0 ? payload.steps : skillPreviewState.steps;
    if (stepsToExport.length === 0) {
      toast.open({ content: '至少需要 1 个有效执行步骤才能移交 Skill Creator', variant: 'warning' });
      return;
    }
    setHandoffSkillBusy(true);
    try {
      const res = await prepareSkillCreatorHandoffApi({
        source_type: 'chat_trace',
        app_id: tab.appId ?? '',
        app_name: currentAppName,
        page_title: skillPreviewState.pageTitle,
        page_url: skillPreviewState.pageUrl,
        user_intent: skillPreviewState.userIntent,
        assistant_summary: skillPreviewState.assistantSummary,
        artifact_summary: skillPreviewState.artifactSummary,
        custom_instruction: payload.custom_instruction,
        name: payload.name,
        display_name_zh: payload.display_name_zh,
        description: payload.description,
        description_zh: payload.description_zh,
        display_name_en: payload.display_name_en,
        description_en: payload.description_en,
        agent_description: payload.agent_description,
        skill_md_body: payload.skill_md_body,
        trigger_policy: payload.trigger_policy,
        params_schema: payload.params_schema,
        steps: stepsToExport,
        ...(skillPreviewState.exportConfig ? { export_config: skillPreviewState.exportConfig } : {}),
      });
      handleCancelSkillPreview();
      void hideAllEmbeddedViews().catch(() => {});
      window.dispatchEvent(
        new CustomEvent('jiuwen:new-conversation', {
          detail: {
            skillName: 'workswarm-builtin',
            suffixText: res.prompt_text,
            mode: 'agent' as const,
            metadata: {
              scene: 'create_skill',
              source: 'workbench_skill_handoff',
              handoff_id: res.handoff_id,
              handoff_dir: res.handoff_dir,
            },
          },
        }),
      );
      toast.open({ content: t('workbenchSkillSave.handoffReadyToast'), variant: 'info' });
    } catch (error) {
      toast.open({
        content: error instanceof Error ? error.message : t('workbenchSkillSave.handoffFailedToast'),
        variant: 'error',
      });
    } finally {
      setHandoffSkillBusy(false);
    }
  };

  const changeTeaching = (next?: TeachingEditor) => {
    useWorkbenchStore.setState((state) => {
      if (!state.openTabs.some((item) => item.tabId === tab.tabId) ||
          (editor && state.recordingByTab[tab.tabId]?.session !== editor.session)) return state;
      return { recordingByTab: { ...state.recordingByTab, [tab.tabId]: next } };
    });
  };
  const handleToggleRecord = (note?: TeachingNote) => {
    setOpenPopover('none');
    exitFocusModeIfActive('split');
    setDrawerTabMode('skills');
    if (!editor) changeTeaching(newTeaching(note));
  };

  const handleConfirmSkillPreview = async (payload: SkillSaveConfirmPayload) => {
    if (!skillPreviewState || savingSkill) return;
    setSavingSkill(true);
    try {
      const savedSlug = await saveCompiledSkillFromPreview(
        tab.tabId,
        app,
        {
          ...payload,
          source_type: 'chat_trace',
          page_url: skillPreviewState.pageUrl,
          export_config: skillPreviewState.exportConfig,
        },
        skillPreviewState.sourceMessageId,
      );
      if (savedSlug) {
        setSkillPreviewState(null);
      }
    } finally {
      setSavingSkill(false);
    }
  };

  const isBoundDefault =
    Boolean(app) && ((boundDefaultAgentId || DEFAULT_AGENT_ID) === activeAgentId);

  const cdpTooltip = cdpTargetId
    ? `已连接当前页面 (${cdpTargetId.slice(0, 8)})`
    : isElectronWorkbenchAvailable()
      ? '等待页面就绪'
      : '浏览器预览模式（完整操控需桌面端）';

  const agentGroups = useMemo(() => {
    if (!FEATURE_WORKBENCH_GENERAL_AGENT_GROUPS) return [];
    const groups: Array<{ label: string; items: typeof agents }> = [];
    const experts = agents.filter((a) => a.kind === 'expert');
    const expertGroups = agents.filter((a) => a.kind === 'group');
    const colleagues = agents.filter((a) => a.kind === 'colleague');
    if (experts.length > 0) groups.push({ label: '能力中心 · 专家', items: experts });
    if (expertGroups.length > 0) groups.push({ label: '能力中心 · 专家团', items: expertGroups });
    if (colleagues.length > 0) groups.push({ label: '数字员工', items: colleagues });
    return groups;
  }, [agents]);

  const resolveSkillDisplayName = (rawSkill: string) => {
    const knownLabels: Record<string, string> = {
      [DEFAULT_WORKBENCH_BROWSER_SKILL_ID]: '应用中心浏览器协同自动化',
      [DEFAULT_WORKBENCH_OFFICE_SKILL_ID]: '内置办公与通用能力目录',
      'ppt-generator': 'PPT 智能生成',
      'pptx-generator': 'PPTX 演示文稿',
      'ppt-creation': 'PPT 版式创作',
      'official-doc-writer': '公文写作',
      xlsx: 'Excel 表格处理',
      'docx-pro': 'Word 文档处理',
      'pdf-extraction': 'PDF 文本表格提取',
      'local-doc-ocr': '文档与图片 OCR',
      'financial-document-parser': '财务文档解析',
      'weekly-report': '周报汇总',
      'meeting-minutes': '会议纪要',
      'openJiuwen-DeepSearch': '深度检索',
    };
    if (knownLabels[rawSkill]) return knownLabels[rawSkill];
    return rawSkill;
  };

  const activeAgentName =
    activeAgentId === DEFAULT_AGENT_ID
      ? '通用 AI 助手 · WorkPal'
      : activeAgent?.name || '通用 AI 助手 · WorkPal';

  const popoverAgentSkills = appMatchedSkillSlugs.slice(0, 4);
  const methodItem = (method: SkillMethod): WorkbenchSlashMenuItem => ({
    ...method, name: resolveSkillDisplayName(method.slug), description: t('workbenchSkills.model'),
    kind: 'method', badge: t('workbenchSkills.assist'),
  });
  const slashMenuItems: WorkbenchSlashMenuItem[] = [
    ...observedRecipes.map((recipe): WorkbenchSlashMenuItem => ({
      slug: recipe.recipe_id,
      recipeId: recipe.recipe_id,
      name: recipe.name,
      originalPrompt: recipe.original_prompt,
      description: [recipe.menu_path.join(' → '), recipe.metric_labels.join(' · ')].filter(Boolean).join(' · '),
      menuPath: recipe.menu_path,
      metricLabels: recipe.metric_labels,
      kind: 'recipe',
      badge: t('workbenchRecipe.fastBadge'),
    })),
    ...(catalog?.drafts.filter(enabledRead).map((draft): WorkbenchSlashMenuItem => ({
      slug: draft.draft_id, name: draft.summary.name,
      description: t('workbenchSkills.check'), kind: 'read', badge: t('workbenchSkills.direct'),
    })) ?? []),
    ...(catalog?.methods.map(methodItem) ?? []),
  ];

  const flashWidthBadge = (label?: string) => {
    if (label) setWidthBadgeLabel(label);
    setShowWidthBadge(true);
    if (widthBadgeTimerRef.current !== null) {
      window.clearTimeout(widthBadgeTimerRef.current);
    }
    widthBadgeTimerRef.current = window.setTimeout(() => {
      setShowWidthBadge(false);
      widthBadgeTimerRef.current = null;
    }, 900);
  };

  useEffect(() => {
    return () => {
      if (widthBadgeTimerRef.current !== null) {
        window.clearTimeout(widthBadgeTimerRef.current);
      }
    };
  }, []);

  const handleResizeMouseDown = (event: React.MouseEvent<HTMLDivElement>) => {
    if (event.button !== 0 || aiDrawerSpaceMode === 'focus') return;
    event.preventDefault();
    const startX = event.clientX;
    const parentEl = drawerRef.current?.parentElement;
    const stageWidth = parentEl?.getBoundingClientRect().width || window.innerWidth || 1280;
    const startWidthPx = drawerRef.current?.getBoundingClientRect().width || aiDrawerWidth;
    let shouldSnapToSplit = false;
    setResizingWidth(true);
    setShowWidthBadge(true);
    if (widthBadgeTimerRef.current !== null) {
      window.clearTimeout(widthBadgeTimerRef.current);
      widthBadgeTimerRef.current = null;
    }

    const onMouseMove = (moveEvent: MouseEvent) => {
      const nextPx = startWidthPx + (startX - moveEvent.clientX);
      const pct = Math.round((nextPx / Math.max(stageWidth, 400)) * 100);
      if (aiDrawerSpaceMode === 'sidecar') {
        if (pct >= 46) {
          shouldSnapToSplit = true;
          setWidthBadgeLabel(t('workbenchSpace.snapSplitHint'));
        } else {
          shouldSnapToSplit = false;
          const clamped = Math.max(340, Math.min(540, Math.round(nextPx)));
          setAiDrawerWidth(clamped);
          setWidthBadgeLabel(`${clamped}px`);
        }
      } else {
        const clampedPct = Math.max(36, Math.min(66, pct));
        setAiDrawerSplitPct(clampedPct);
        setWidthBadgeLabel(`${clampedPct}%`);
      }
    };

    const onMouseUp = () => {
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
      setResizingWidth(false);
      if (shouldSnapToSplit) {
        setAiDrawerSplitPct(50);
        setAiDrawerSpaceMode('split');
        flashWidthBadge('50%');
      } else {
        flashWidthBadge();
      }
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  };

  const isFocusMode = aiDrawerSpaceMode === 'focus';
  const isOverlayMode = aiDrawerLayoutMode === 'overlay' && !isFocusMode;
  const effectiveBindingSource =
    activeBindingMeta?.binding_source ||
    (activeAgent?.source === 'org' ? 'official' : 'personal');
  const drawerInlineStyle = isFocusMode
    ? undefined
    : aiDrawerSpaceMode === 'split'
      ? { width: `${aiDrawerSplitPct}%` }
      : { width: `${aiDrawerWidth}px` };

  const handleReloadHistory = useCallback(
    (opts: { q?: string; bindingSource?: '' | 'official' | 'shared' | 'personal'; hasFiles?: boolean; append?: boolean }) => {
      void loadAppSessionHistory(tab.tabId, { ...opts, autoLoadLatest: false });
    },
    [tab.tabId, loadAppSessionHistory],
  );

  return (
    <>
      <aside
        ref={drawerRef}
        className={`gwb-ai-drawer${isOverlayMode ? ' gwb-ai-drawer--overlay' : ' gwb-ai-drawer--split'}${isFocusMode ? ' gwb-ai-drawer--focus gwb-ai-drawer--wide' : ''}${resizingWidth ? ' gwb-ai-drawer--resizing' : ''}${dragActive ? ' gwb-ai-drawer--drag' : ''}${hidden ? ' gwb-ai-drawer--hidden' : ''}`}
        style={drawerInlineStyle}
        aria-label={t('workbenchSpace.drawerAria')}
        aria-hidden={hidden || undefined}
        data-space-mode={aiDrawerSpaceMode}
        onDragEnter={(e) => {
          e.preventDefault();
          dragDepthRef.current += 1;
          setDragActive(true);
        }}
        onDragOver={(e) => {
          e.preventDefault();
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
          if (dragDepthRef.current === 0) {
            setDragActive(false);
          }
        }}
        onDrop={handleDrop}
      >
        {!isFocusMode ? (
          <div
            className={`gwb-ai-drawer__resizer${resizingWidth ? ' gwb-ai-drawer__resizer--active' : ''}`}
            role="separator"
            aria-orientation="vertical"
            aria-label={t('workbenchSpace.resizeAria')}
            title={t('workbenchSpace.resizeTip')}
            onMouseDown={handleResizeMouseDown}
            onDoubleClick={() => {
              resetAiDrawerWidth();
              flashWidthBadge(aiDrawerSpaceMode === 'split' ? '50%' : '410px');
            }}
          >
            <span className="gwb-ai-drawer__resizer-grip" aria-hidden="true" />
          </div>
        ) : null}

        {dragActive ? (
          <div className="gwb-ai-drop-mask">
            <Paperclip size={26} />
            <div className="gwb-ai-drop-mask__title">松开即可载入文件</div>
            <div className="gwb-ai-drop-mask__sub">支持 PDF / DOCX / XLSX / CSV / TXT / MD / JSON / 图片（最大 8MB）</div>
          </div>
        ) : null}

        <WorkbenchDrawerHeader
          app={app}
          currentAppName={currentAppName}
          activeAgentId={activeAgentId}
          activeAgentName={activeAgentName}
          defaultAgentId={DEFAULT_AGENT_ID}
          boundDefaultAgentId={boundDefaultAgentId}
          isBoundDefault={isBoundDefault}
          bindingSource={effectiveBindingSource}
          agentGroups={agentGroups}
          cdpConnected={Boolean(cdpTargetId)}
          cdpTooltip={cdpTooltip}
          execMode={execMode}
          popoverAgentSkills={popoverAgentSkills}
          resolveSkillDisplayName={resolveSkillDisplayName}
          spaceMode={aiDrawerSpaceMode}
          lastNonFocusMode={aiDrawerLastNonFocusMode}
          focusRailCollapsed={focusHistoryRailCollapsed}
          aiDrawerAutoHide={aiDrawerAutoHide}
          aiDrawerAutoYieldOnRun={aiDrawerAutoYieldOnRun}
          showWidthBadge={showWidthBadge}
          widthBadgeText={widthBadgeLabel || (aiDrawerSpaceMode === 'split' ? `${aiDrawerSplitPct}%` : `${aiDrawerWidth}px`)}
          drawerTabMode={drawerTabMode}
          historyTotal={sessionHistoryTotal}
          analyzing={analyzing}
          hasMessages={messages.length > 0}
          openPopover={openPopover}
          onSetOpenPopover={setOpenPopover}
          onSetDrawerTabMode={(nextMode) => {
            setDrawerTabMode(nextMode);
            if (nextMode === 'skills') setSelectedRead(undefined);
          }}
          onSelectAgent={(id) => setTabAgent(tab.tabId, id)}
          onBindDefaultAgent={() => {
            if (app) void bindDefaultAgentForApp(app, activeAgentId);
          }}
          onOpenExpertCreator={() => openCapabilityHubExpertCreator(null)}
          onOpenExpertEditor={(id) => openCapabilityHubExpertEditor(id)}
          onStartNewSession={() => {
            setDrawerTabMode('chat');
            startNewAppSession(tab.tabId);
          }}
          onSetSpaceMode={setAiDrawerSpaceMode}
          onToggleFocusRail={toggleFocusHistoryRail}
          onToggleAutoHide={toggleAiDrawerAutoHide}
          onToggleAutoYield={() => setAiDrawerAutoYieldOnRun(!aiDrawerAutoYieldOnRun)}
          onTogglePeek={toggleAiDrawerPeek}
          onClearMessages={() => clearTabMessages(tab.tabId)}
          onCloseDrawer={() => setAiDrawerOpen(false)}
          onOpenHistoryTab={() => {
            setDrawerTabMode('history');
            void loadAppSessionHistory(tab.tabId, { autoLoadLatest: false });
          }}
          developerModeEnabled={developerModeEnabled}
          activeSessionId={effectiveSessionId}
          onCopySessionId={() => {
            const payload = formatWorkbenchSessionDiagnosticCode(effectiveSessionId);
            if (payload) void handleCopyDiagnostic('session', payload);
          }}
        />

        {isOverlayMode && aiDrawerAutoHide ? (
          <div className="gwb-ai-autohide-bar" role="status">
            <span>{t('workbenchSpace.autoHideNotice')}</span>
            <button
              type="button"
              className="gwb-ai-autohide-bar__btn"
              onClick={() => setAiDrawerAutoHide(false)}
            >
              {t('workbenchSpace.pinDrawer')}
            </button>
          </div>
        ) : null}

        {/* Inline Zero-Occlusion Skill Runner View */}
        {inspectedRun && inspectedRun.tabId === tab.tabId ? (
          <WorkbenchSkillRunnerView
            slug={inspectedRun.taskId}
            execMode={execMode}
            tabId={tab.tabId}
            appId={tab.appId ?? 'default'}
            agentId={activeAgentId}
            existingRun={inspectedRun}
            onBack={() => { setInspectedRun(null); }}
          />
        ) : (
          <div className="gwb-ai-workspace-body">
            {isFocusMode && !focusHistoryRailCollapsed ? (
              <aside className="gwb-ai-focus-rail" aria-label={t('workbenchHistory.tabTitle')}>
                <WorkbenchHistoryView
                  key={`focus-${tab.tabId}`}
                  compact
                  tabId={tab.tabId}
                  appId={tab.appId ?? 'default'}
                  sessions={sessionHistory}
                  total={sessionHistoryTotal}
                  hasMore={sessionHistoryHasMore}
                  loading={sessionHistoryLoading}
                  storageSummary={sessionHistoryStorage}
                  activeSessionId={activeSessionId}
                  previewSessionId={previewHistory?.session.wb_session_id ?? null}
                  analyzing={analyzing}
                  deletingSessionIds={deletingSessionIds}
                  onSelectSession={(sid) => {
                    setDrawerTabMode('chat');
                    void selectAppSession(tab.tabId, sid);
                  }}
                  onDeleteSession={(sid) => void deleteAppSession(tab.tabId, sid)}
                  onPatchSession={(sid, payload) => patchAppSessionMeta(tab.tabId, sid, payload)}
                  onReload={handleReloadHistory}
                  onPreviewDeliverable={handlePreviewDeliverable}
                  onOpenDeliverableLocal={handleOpenDeliverableLocal}
                  formatTime={formatRelativeSessionTime}
                />
              </aside>
            ) : null}

            <div className="gwb-ai-main-col">

            {/* Unified Skill Precipitation & Recording Preview Modal */}
            {skillPreviewState ? (
              <SkillSavePreviewCard
                open={skillPreviewState.modalVisible}
                appName={currentAppName}
                loading={skillPreviewState.loading}
                saving={savingSkill}
                handoffBusy={handoffSkillBusy}
                draft={skillPreviewState.draft}
                refinedBy={skillPreviewState.refinedBy}
                repaired={skillPreviewState.repaired}
                errorMessage={skillPreviewState.errorMessage}
                hasFallbackDraft={Boolean(skillPreviewState.fallbackDraft)}
                refineProgress={skillPreviewState.progress}
                refineStartedAt={skillPreviewState.startedAt}
                onConfirm={handleConfirmSkillPreview}
                onCancel={handleCancelSkillPreview}
                onMinimizeLoading={() =>
                  setSkillPreviewState((prev) => (prev ? { ...prev, modalVisible: false } : null))
                }
                onRetryRefine={handleRetrySkillRefine}
                onUseFallbackDraft={handleUseFallbackSkillDraft}
                onHandoffToSkillCreator={handleHandoffToSkillCreator}
              />
            ) : null}

            {/* Cross-Tab Transfer Bar (@已打开标签页) */}
            {otherOpenedTabs.length > 0 && drawerTabMode === 'chat' ? (
              <div className="gwb-ai-crosstab-bar">
                <span className="gwb-ai-crosstab-label">
                  <AtSign size={12} />
                  跨标签联动：
                </span>
                <div className="gwb-ai-crosstab-chips">
                  {otherOpenedTabs.map((ot) => {
                      const selected = referencedTabIds.includes(ot.id);
                      return (
                        <button
                          key={ot.id}
                          type="button"
                          className={`gwb-ai-crosstab-chip${selected ? ' gwb-ai-crosstab-chip--active' : ''}`}
                          title={selected ? '点击取消跨标签联动' : `点击授权与「${ot.title}」跨标签协同操作`}
                          onClick={() => toggleReferencedTab(tab.tabId, ot.id)}
                        >
                          @{ot.title}
                        </button>
                      );
                    })}
                </div>
              </div>
            ) : null}

            {drawerTabMode === 'chat' ? (
              <WorkbenchReportHandoff
                key={tab.tabId}
                artifacts={messages.flatMap((message) => message.artifacts || [])}
                hideWorkbench={hideAllEmbeddedViews}
              />
            ) : null}

            {/* One-click Undo Banner */}
            {undoAvailable && drawerTabMode === 'chat' ? (
              <div className="gwb-ai-undo-banner">
                <span>已高亮填入左侧表单，可随时还原</span>
                <button
                  type="button"
                  className="gwb-ai-undo-btn"
                  onClick={() => void undoTabLastFill(tab.tabId, app)}
                >
                  <RotateCcw size={12} />
                  一键撤销
                </button>
              </div>
            ) : null}

            {/* Full History View (In-drawer flat tab for Sidecar & Split modes) */}
            {drawerTabMode === 'history' && !isFocusMode ? (
              <WorkbenchHistoryView
                key={`inline-${tab.tabId}`}
                tabId={tab.tabId}
                appId={tab.appId ?? 'default'}
                sessions={sessionHistory}
                total={sessionHistoryTotal}
                hasMore={sessionHistoryHasMore}
                loading={sessionHistoryLoading}
                storageSummary={sessionHistoryStorage}
                activeSessionId={activeSessionId}
                previewSessionId={previewHistory?.session.wb_session_id ?? null}
                analyzing={analyzing}
                deletingSessionIds={deletingSessionIds}
                onSelectSession={(sid) => {
                  setDrawerTabMode('chat');
                  void selectAppSession(tab.tabId, sid);
                }}
                onDeleteSession={(sid) => void deleteAppSession(tab.tabId, sid)}
                onPatchSession={(sid, payload) => patchAppSessionMeta(tab.tabId, sid, payload)}
                onReload={handleReloadHistory}
                onPreviewDeliverable={handlePreviewDeliverable}
                onOpenDeliverableLocal={handleOpenDeliverableLocal}
                formatTime={formatRelativeSessionTime}
              />
            ) : editor && drawerTabMode === 'skills' ? (
              <div className="gwb-ai-messages">
                <TeachingPanel tabId={tab.tabId} tabUrl={tab.url} appId={tab.appId ?? 'default'} agentId={activeAgentId}
                  mode={execMode} editor={editor} change={changeTeaching} disabled={Boolean(previewHistory || analyzing || occupied)} />
              </div>
            ) : drawerTabMode === 'skills' ? (
              <div className="gwb-ai-messages">
                <div className="gwb-ai-skills-panel gwb-unified-flows" data-testid="workbench-unified-flows-panel">
                  <div className="gwb-unified-flows__head">
                    <div className="gwb-unified-flows__title-wrap">
                      <strong>{t('workbenchSkills.unifiedTitle')}</strong>
                      {unifiedRecipeCount + unifiedDraftCount > 0 && (
                        <span className="gwb-recipe-list__count">{unifiedRecipeCount + unifiedDraftCount}</span>
                      )}
                    </div>
                    <div className="gwb-skill-heading__ops">
                      <button
                        type="button"
                        className="gwb-portal-jump-btn"
                        data-testid="workbench-open-flow-studio-btn"
                        onClick={() => dispatchOpenWorkflowsStudio({ appId: tab.appId ?? 'default' })}
                      >
                        <span>{t('workbenchSkills.openStudio')}</span>
                        <ArrowUpRight size={12.5} strokeWidth={2.2} className="gwb-portal-jump-btn__arrow" aria-hidden />
                      </button>
                      <button
                        type="button"
                        className="gwb-btn-secondary gwb-btn-sm"
                        data-testid="skill-refresh"
                        onClick={() => {
                          notifyObservedRecipesChanged();
                          setUnifiedRefreshNonce((n) => n + 1);
                        }}
                      >
                        {t('workbenchSkills.refresh')}
                      </button>
                    </div>
                  </div>

                  {unifiedRecipeCount > 0 && unifiedDraftCount > 0 && (
                    <div className="gwb-flow-filter-bar" role="tablist" aria-label={t('workbenchSkills.unifiedTitle')}>
                      {(['all', 'data', 'action'] as const).map((kind) => (
                        <button
                          key={kind}
                          type="button"
                          role="tab"
                          aria-selected={flowTypeFilter === kind}
                          className={`gwb-flow-filter-bar__btn${flowTypeFilter === kind ? ' is-active' : ''}`}
                          onClick={() => setFlowTypeFilter(kind)}
                        >
                          {t(
                            kind === 'all'
                              ? 'workbenchSkills.filterAll'
                              : kind === 'data'
                                ? 'workbenchSkills.typeBadgeData'
                                : 'workbenchSkills.typeBadgeAction',
                          )}
                        </button>
                      ))}
                    </div>
                  )}

                  {!previewHistory && tab.appId && flowTypeFilter !== 'action' ? (
                    <ObservedRecipeList
                      appId={tab.appId}
                      disabled={Boolean(occupied || analyzing)}
                      unified
                      onRun={handleRunObservedRecipe}
                      onCountChange={setUnifiedRecipeCount}
                      pushOverlay={pushOverlay}
                      popOverlay={popOverlay}
                    />
                  ) : null}
                  {!previewHistory && flowTypeFilter !== 'data' && <TaskDraftList key={[tab.tabId, tab.appId, activeAgentId, execMode].join('/')}
                    appId={tab.appId ?? 'default'} agentId={activeAgentId} mode={execMode}
                    tabId={tab.tabId} tabUrl={tab.url}
                    selectedId={selectedRead}
                    unified
                    refreshNonce={unifiedRefreshNonce}
                    onCountChange={setUnifiedDraftCount}
                    automationDisabled={Boolean(occupied || analyzing)}
                    disabled={Boolean(occupied || analyzing || inputText.trim() || attachments.length || pendingAttachments.length ||
                      draftMentions.length || selectedExplicitSkill)}
                    onEditTeaching={handleToggleRecord}
                    onTrial={(prompt, draftTrial) => {
                      setDrawerTabMode('chat');
                      void runAiAnalysis(tab.tabId, app, prompt, { draftTrial });
                    }} />}
                  {!previewHistory && unifiedRecipeCount === 0 && unifiedDraftCount === 0 && (
                    <div className="gwb-unified-flows__empty">
                      <span>{t('workbenchSkills.unifiedEmpty')}</span>
                    </div>
                  )}
                  <div className="gwb-ai-skills-panel__head">
                    <span>{t('workbenchSkills.record')}</span>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      onClick={() => void handleToggleRecord()}
                    >
                      {t('workbenchTeaching.title')}
                    </button>
                  </div>
                  <p className="gwb-ai-skills-panel__guide">{t('workbenchRecipe.tabGuide')}</p>
                </div>
              </div>
            ) : (
              /* Messages Stream */
              <div
                className="gwb-ai-messages"
                data-testid="workbench-drawer-messages"
                ref={messagesRef}
                onScroll={({ currentTarget: list }) => {
                  followMessagesRef.current = list.scrollHeight - list.clientHeight - list.scrollTop < 32;
                }}
              >
                {previewHistory ? (
                  <div className="gwb-ai-history-preview-banner" role="status" data-testid="workbench-history-preview-banner">
                    <div className="gwb-ai-history-preview-banner__info">
                      <History size={13} className="gwb-ai-history-preview-banner__icon" />
                      <div className="gwb-ai-history-preview-banner__copy">
                        <span className="gwb-ai-history-preview-banner__title">
                          正在查看历史：{previewHistory.session.title || '应用中心协同记录'}
                        </span>
                        {previewHistory.session.binding_identity?.binding_source ? (
                          <span
                            className="gwb-ai-history-preview-banner__sub"
                            data-testid="workbench-history-binding-badge"
                          >
                            {t(resolveBindingSourceLabelKey(previewHistory.session.binding_identity.binding_source))}
                            {' · '}
                            {t('workbenchAssistants.bindingSource.readOnlyHistory')}
                          </span>
                        ) : null}
                        {analyzing ? (
                          <span className="gwb-ai-history-preview-banner__sub">
                            <span className="gwb-live-pulse gwb-live-pulse--sm" aria-hidden="true" />
                            当前任务仍在后台执行中
                          </span>
                        ) : null}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="gwb-ai-history-preview-banner__back"
                      onClick={() => clearHistoryPreview(tab.tabId)}
                    >
                      <ArrowLeft size={12} />
                      <span>返回当前对话</span>
                    </button>
                  </div>
                ) : null}

                {(previewHistory ? previewHistory.messages : messages).length === 0 && !sessionDetailLoading ? (
                  <div className="gwb-ai-welcome-clean">
                    <div className="gwb-ai-welcome-clean__hero">
                      <div className="gwb-ai-welcome-clean__title">
                        正在协同「{currentAppName}」
                      </div>
                      <p className="gwb-ai-welcome-clean__desc">
                        {activeAgent?.description ||
                          '可直接围绕当前页面提问，或让我帮你点击导航、汇总数据与预填表单。高危操作会自动暂停交由你确认。'}
                      </p>
                    </div>

                    {/* Real User-Configured Suggested Prompts from Capability Hub Expert */}
                    {activeAgent?.suggested_prompts && activeAgent.suggested_prompts.length > 0 ? (
                      <div className="gwb-ai-welcome-section">
                        <div className="gwb-ai-welcome-section__title">快捷指令</div>
                        <div className="gwb-ai-prompt-list">
                          {activeAgent.suggested_prompts.slice(0, 4).map((promptText, idx) => (
                            <button
                              key={`${idx}-${promptText}`}
                              type="button"
                              className="gwb-ai-prompt-chip"
                              onClick={() => void handleSend(promptText)}
                            >
                              <Sparkles size={12} className="gwb-ai-prompt-chip__icon" />
                              <span>{promptText}</span>
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {(() => {
                  const displayedMessages = previewHistory ? previewHistory.messages : messages;
                  return displayedMessages.map((msg, msgIdx) => {
                  const prevDisplayedMsg = msgIdx > 0 ? displayedMessages[msgIdx - 1] : null;
                  const showContinuationDivider =
                    !msg.continuedFromSessionId &&
                    Boolean(prevDisplayedMsg?.continuedFromSessionId);
                  const isHistoricalMsg = Boolean(
                    previewHistory || msg.historyVerification || msg.continuedFromSessionId,
                  );
                  const continuationDividerEl = showContinuationDivider ? (
                    <div
                      className="gwb-history-continue-divider"
                      role="separator"
                      data-testid="workbench-history-continuation-divider"
                    >
                      <span>{t('workbenchHistory.continuationDivider')}</span>
                    </div>
                  ) : null;
                  const isCopied = copiedMessageId === msg.id;
                  const isRefiningThisMsg =
                    Boolean(skillPreviewState?.loading && skillPreviewState.sourceMessageId === msg.id);
                  const isBackgroundReadyThisMsg =
                    Boolean(
                      skillPreviewState &&
                        !skillPreviewState.loading &&
                        !skillPreviewState.modalVisible &&
                        skillPreviewState.draft &&
                        skillPreviewState.sourceMessageId === msg.id,
                    );
                  const isBackgroundFailedThisMsg =
                    Boolean(
                      skillPreviewState &&
                        !skillPreviewState.loading &&
                        !skillPreviewState.modalVisible &&
                        (skillPreviewState.refinedBy === 'failed' || !skillPreviewState.draft) &&
                        skillPreviewState.sourceMessageId === msg.id,
                    );
                  const refineStageSummary = skillPreviewState
                    ? resolveRefineStageSummary(
                        skillPreviewState.progress.stage,
                        skillPreviewState.progress.issueCount,
                      )
                    : null;

                  if (msg.role === 'user') {
                    return (
                      <Fragment key={msg.id}>
                        {continuationDividerEl}
                        <div className="gwb-ai-msg-user-group">
                        <div className="gwb-ai-msg gwb-ai-msg--user">
                          {msg.explicitSkill ? (
                            <div className="gwb-ai-msg__atts">
                              <span className="gwb-ai-explicit-skill-chip">
                                <Zap size={10} />
                                <span>{msg.explicitSkill.name}</span>
                              </span>
                            </div>
                          ) : null}

                          {msg.attachments && msg.attachments.length > 0 ? (
                            <div className="gwb-ai-msg__atts">
                              {msg.attachments.map((att, idx) => {
                                const missing = att.file_exists === false;
                                const canOpen = !missing && Boolean(att.local_path || att.download_url);
                                return canOpen ? (
                                  <button
                                    key={`${att.attachment_id || att.filename}-${idx}`}
                                    type="button"
                                    className="gwb-ai-att-pill gwb-ai-att-pill--clickable"
                                    title={att.download_url ? t('workbenchLightbox.clickToPreview', { filename: att.filename }) : t('workbenchLightbox.clickToOpen', { filename: att.filename })}
                                    onClick={() => {
                                      if (att.download_url) {
                                        const resolved = resolveSessionMediaUrl(att.download_url);
                                        openFilePreview({
                                          filename: att.filename,
                                          filePath: att.local_path || '',
                                          downloadUrl: resolved,
                                          previewUrl: appendInlinePreviewParam(resolved),
                                          sizeBytes: att.size_bytes,
                                          subtitle: currentAppName,
                                          historyOnly: !att.local_path,
                                        });
                                      } else if (att.local_path && window.jiuwenDesktop?.openLocalFile) {
                                        void window.jiuwenDesktop.openLocalFile(att.local_path);
                                      }
                                    }}
                                  >
                                    <FileIcon iconType={resolveFileIconType(att.filename)} size={14} />
                                    <span>{att.filename}</span>
                                  </button>
                                ) : (
                                  <span
                                    key={`${att.attachment_id || att.filename}-${idx}`}
                                    className={`gwb-ai-att-pill gwb-ai-att-pill--readonly${missing ? ' gwb-ai-att-pill--missing' : ''}`}
                                    title={missing ? '原文件已移动或删除' : att.filename}
                                  >
                                    <FileIcon iconType={resolveFileIconType(att.filename)} size={14} />
                                    <span>{att.filename}{missing ? '（已移动）' : ''}</span>
                                  </span>
                                );
                              })}
                            </div>
                          ) : null}

                          {msg.observedRecipeRun ? (
                            <div className="gwb-ai-recipe-run-bubble" data-testid="workbench-recipe-run-bubble">
                              <div className="gwb-ai-recipe-run-bubble__head">
                                <Zap size={12} aria-hidden="true" />
                                <span className="gwb-ai-recipe-run-bubble__tag">{t('workbenchRecipe.runTag')}</span>
                                <strong className="gwb-ai-recipe-run-bubble__name">{msg.observedRecipeRun.name}</strong>
                              </div>
                              {(msg.observedRecipeRun.menuPath?.length || msg.observedRecipeRun.metricLabels?.length) ? (
                                <div className="gwb-ai-recipe-run-bubble__meta">
                                  {[
                                    msg.observedRecipeRun.menuPath?.length ? msg.observedRecipeRun.menuPath.join(' → ') : '',
                                    msg.observedRecipeRun.metricLabels?.length ? msg.observedRecipeRun.metricLabels.join(' · ') : '',
                                  ].filter(Boolean).join(' · ')}
                                </div>
                              ) : null}
                            </div>
                          ) : (
                            <div className="gwb-ai-msg__text">{msg.content}</div>
                          )}
                        </div>

                        <div className="gwb-ai-msg-user-actions">
                          <button
                            type="button"
                            className={`gwb-ai-msg-copy-btn${isCopied ? ' is-copied' : ''}`}
                            title={isCopied ? '已复制' : '复制消息'}
                            aria-label={isCopied ? '已复制' : '复制消息'}
                            data-testid="workbench-user-msg-copy"
                            onClick={() => void handleCopyMessage(msg.id, msg.content)}
                          >
                            {isCopied ? <Check size={12} /> : <Copy size={12} />}
                            {isCopied ? <span>已复制</span> : null}
                          </button>
                        </div>
                        </div>
                      </Fragment>
                    );
                  }

                  const turnOutcome = resolveWorkbenchTurnOutcome(msg);
                  const rawReviewNotice = resolveWorkbenchReviewNotice(msg);
                  const hasVisibleVerdict = !isHistoricalMsg;
                  const reviewNotice =
                    rawReviewNotice &&
                    hasVisibleVerdict &&
                    turnOutcome === 'incomplete' &&
                    rawReviewNotice.reasons.every((reason) => reason === 'incomplete_turn')
                      ? null
                      : rawReviewNotice;
                  const { cards: collections, pending, recovered, rows, view } = collectionPresentation(msg, isHistoricalMsg);
                  const evidenceSummary = collections.length
                    ? (() => {
                        const isHistorical = isHistoricalMsg;
                        const unverifiedCount = pending.filter(
                          (entry) => !isCollectionItemVerified(entry, isHistorical),
                        ).length;
                        const issueCount = pending.filter(
                          (entry) => !isCollectionItemVerified(entry, isHistorical) && (!isCollectionItemCleanObserved(entry, isHistorical) ||
                            (entry.coverage.fields && entry.coverage.fields.status !== 'complete')),
                        ).length;
                        return {
                          count: collections.length,
                          rows,
                          isHistorical,
                          unverifiedCount,
                          issueCount,
                          observed: !isHistorical && !issueCount && unverifiedCount > 0 &&
                            (turnOutcome === 'observed' || turnOutcome === 'completed'),
                        };
                      })()
                    : null;
                  const diagCode = formatWorkbenchDiagnosticCode({
                    sessionId: msg.continuedFromSessionId || effectiveSessionId,
                    turnId: msg.runtimeTurnId,
                    requestId: msg.runtimeRequestId,
                    runId: msg.runtimeRun?.runId,
                    code: msg.errorCode,
                    detailKey: msg.errorDetailKey,
                    outcome: turnOutcome,
                  });
                  const showUserDiagCopy = Boolean(
                    !developerModeEnabled && diagCode && shouldOfferUserDiagnosticCopy(msg, turnOutcome),
                  );
                  return (
                  <Fragment key={msg.id}>
                  {continuationDividerEl}
                  <div
                    className={`gwb-ai-msg gwb-ai-msg--${msg.role}${turnOutcome === 'failed' ? ' gwb-ai-msg--error' : ''}`}
                  >
                    <div className="gwb-ai-msg__meta">
                      <span className="gwb-ai-inline-label">
                        <span>{msg.agentName || '应用助理'}</span>
                        {msg.usedVisualFallback ? (
                          <span className="gwb-ai-vision-tag" title={t('workbenchCollection.visionHint')}>
                            <Eye size={10} />
                            {t('workbenchCollection.visionBadge')}
                          </span>
                        ) : null}
                      </span>
                      <span className="gwb-ai-msg__meta-right">
                        {msg.modelUsed ? <span className="gwb-ai-msg__model">{msg.modelUsed}</span> : null}
                        {diagCode ? (
                          <WorkbenchDiagCopyButton
                            payload={diagCode}
                            variant={developerModeEnabled ? 'debug' : 'subtle'}
                            onFailed={() => toast.open({ content: t('workbenchDiag.copyFailed'), variant: 'error' })}
                          />
                        ) : null}
                        {msg.content && !msg.historyVerification && turnOutcome !== 'reply' && turnOutcome !== 'blocked' ? (
                          <button
                            type="button"
                            className={`gwb-ai-msg-copy-btn gwb-ai-msg-copy-btn--inline${isCopied ? ' is-copied' : ''}`}
                            title={isCopied ? '已复制' : '复制回复'}
                            aria-label={isCopied ? '已复制' : '复制回复'}
                            onClick={() => void handleCopyMessage(msg.id, msg.content)}
                          >
                            {isCopied ? <Check size={11} /> : <Copy size={11} />}
                          </button>
                        ) : null}
                      </span>
                    </div>
                    {msg.explicitSkill ? (
                      <div className="gwb-ai-msg__atts">
                        <span className="gwb-ai-explicit-skill-chip">
                          <Zap size={10} />
                          <span>{msg.explicitSkill.name}</span>
                        </span>
                      </div>
                    ) : null}

                    {msg.attachments && msg.attachments.length > 0 ? (
                      <div className="gwb-ai-msg__atts">
                        {msg.attachments.map((att, idx) => {
                          const missing = att.file_exists === false;
                          const canOpen = !missing && Boolean(att.local_path || att.download_url);
                          return canOpen ? (
                            <button
                              key={`${att.attachment_id || att.filename}-${idx}`}
                              type="button"
                              className="gwb-ai-att-pill gwb-ai-att-pill--clickable"
                              title={att.download_url ? t('workbenchLightbox.clickToPreview', { filename: att.filename }) : t('workbenchLightbox.clickToOpen', { filename: att.filename })}
                              onClick={() => {
                                if (att.download_url) {
                                  const resolved = resolveSessionMediaUrl(att.download_url);
                                  openFilePreview({
                                    filename: att.filename,
                                    filePath: att.local_path || '',
                                    downloadUrl: resolved,
                                    previewUrl: appendInlinePreviewParam(resolved),
                                    sizeBytes: att.size_bytes,
                                    subtitle: currentAppName,
                                    historyOnly: !att.local_path,
                                  });
                                } else if (att.local_path && window.jiuwenDesktop?.openLocalFile) {
                                  void window.jiuwenDesktop.openLocalFile(att.local_path);
                                }
                              }}
                            >
                              <FileIcon iconType={resolveFileIconType(att.filename)} size={14} />
                              <span>{att.filename}</span>
                            </button>
                          ) : (
                            <span
                              key={`${att.attachment_id || att.filename}-${idx}`}
                              className={`gwb-ai-att-pill gwb-ai-att-pill--readonly${missing ? ' gwb-ai-att-pill--missing' : ''}`}
                              title={missing ? '原文件已移动或删除' : att.filename}
                            >
                              <FileIcon iconType={resolveFileIconType(att.filename)} size={14} />
                              <span>{att.filename}{missing ? '（已移动）' : ''}</span>
                            </span>
                          );
                        })}
                      </div>
                    ) : null}

                    {/* 1. Execution Process Timeline (First: what steps ran & where it stopped) */}
                    {msg.timeline && msg.timeline.length > 0 ? (
                      <CompletedSpanTimelineCard
                        spans={msg.timeline}
                        outcome={turnOutcome}
                        historyExecution={msg.historyExecution}
                      />
                    ) : msg.stepTrace && msg.stepTrace.length > 0 ? (
                      <StepTraceCard
                        steps={msg.stepTrace}
                        outcome={turnOutcome}
                        historyExecution={msg.historyExecution}
                      />
                    ) : null}

                    {/* 2. Outcome Verdict, Explanation & Primary Recovery Actions (Below steps) */}
                    {msg.historyVerification === 'unknown' ? (
                      <div className="gwb-ai-risk-card gwb-collection-card gwb-collection-card--caution" role="note">
                        {t('workbenchRuntime.historyUnverified')}
                      </div>
                    ) : null}
                    {hasVisibleVerdict && (
                      <div
                        className={'gwb-verdict gwb-verdict--' + turnOutcome}
                        role={turnOutcome === 'failed' ? 'alert' : 'status'}
                        data-testid={'workbench-verdict-' + msg.id}
                      >
                        <div className="gwb-verdict__head">
                          <span className="gwb-verdict__icon" aria-hidden="true">
                            {turnOutcome === 'completed' || turnOutcome === 'observed' ? (
                              <CheckCircle2 size={14} />
                            ) : turnOutcome === 'failed' ? (
                              <ShieldAlert size={14} />
                            ) : turnOutcome === 'blocked' ? (
                              <Compass size={14} />
                            ) : turnOutcome === 'incomplete' ? (
                              <AlertTriangle size={14} />
                            ) : (
                              <Circle size={12} />
                            )}
                          </span>
                          <div className="gwb-verdict__copy">
                            {(() => {
                              const isPendingPlan = Boolean(
                                msg.taskPlan?.draft_id || msg.taskPlan?.intent.sources[0]?.kind === 'mcp',
                              );
                              const isDataObserved =
                                turnOutcome === 'observed' &&
                                (
                                  Boolean(msg.collections?.length) ||
                                  Boolean(msg.analysisCharts?.length) ||
                                  Boolean(msg.pageTrend) ||
                                  Boolean(msg.verificationCandidate) ||
                                  Boolean(msg.recipeCandidate) ||
                                  Boolean(msg.excelArtifact) ||
                                  Boolean(msg.artifacts?.length)
                                );
                              const outcomeTitleKey = isPendingPlan
                                ? 'workbenchPlan.pending'
                                : turnOutcome === 'observed' && !isDataObserved
                                  ? 'workbenchVerification.outcome.actionObserved'
                                  : 'workbenchVerification.outcome.' + turnOutcome;
                              return (
                                <div className="gwb-verdict__title-row">
                                  <strong>{t(outcomeTitleKey)}</strong>
                                  {isDataObserved && !isPendingPlan && !evidenceSummary?.observed ? (
                                    <span className="gwb-verdict__badge gwb-verdict__badge--advisory">
                                      {t('workbenchVerification.outcome.observedBadge')}
                                    </span>
                                  ) : null}
                                </div>
                              );
                            })()}
                            {(msg.excelArtifact || msg.artifacts?.length) ? (
                              <div className="gwb-verdict__sub">
                                {t(turnOutcome === 'completed' ? 'workbenchVerification.filesVerified' : 'workbenchVerification.reviewOnly')}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      </div>
                    )}

                    {turnOutcome === 'reply' || msg.historyVerification ? (
                      <details className="gwb-verdict-detail" data-testid={'workbench-advice-' + msg.id}>
                        <summary>{t(msg.historyVerification ? 'workbenchVerification.past' : 'workbenchVerification.advice')}</summary>
                        <div className="gwb-ai-msg__text">{msg.content}</div>
                      </details>
                    ) : turnOutcome === 'incomplete' || turnOutcome === 'blocked' ? (
                      msg.content ? <div className="gwb-ai-msg__text">{msg.content}</div> : null
                    ) : msg.role === 'assistant' && !['observed', 'completed'].includes(turnOutcome) ? (
                      <MarkdownRenderer
                        content={msg.content}
                        className="gwb-ai-msg__markdown chat-markdown"
                        testId="workbench-ai-msg-markdown"
                      />
                    ) : msg.role === 'assistant' && msg.content && /^(?:### |#### |- |> |\|)/m.test(msg.content) ? (
                      <MarkdownRenderer
                        content={msg.content}
                        className="gwb-ai-msg__markdown chat-markdown"
                        testId="workbench-ai-msg-markdown"
                      />
                    ) : (
                      msg.content ? <div className="gwb-ai-msg__text">{msg.content}</div> : null
                    )}
                    {!isHistoricalMsg &&
                    !analyzing &&
                    messages[messages.length - 1] === msg &&
                    !msg.continuedFromSessionId &&
                    msg.clarification &&
                    msg.clarification.options.length > 0 &&
                    (!msg.clarification.expires_at || Date.parse(msg.clarification.expires_at) > Date.now()) ? (
                      <div className="gwb-recovery-actions" data-testid="workbench-field-clarification-card">
                        <div className="gwb-clarify-hint">{t('workbenchPlan.clarifyOptionHint')}</div>
                        {msg.clarification.options.map((opt, idx) => (
                          <button
                            key={opt.option_id}
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            disabled={analyzing}
                            data-testid={`workbench-clarify-opt-${idx + 1}`}
                            onClick={() => {
                              const clar = msg.clarification;
                              if (!clar) return;
                              void runAiAnalysis(tab.tabId, app, opt.label, {
                                clarificationReply: {
                                  question_id: clar.question_id,
                                  option_id: opt.option_id,
                                },
                              });
                            }}
                          >
                            {`${idx + 1}. ${opt.label}`}
                          </button>
                        ))}
                      </div>
                    ) : null}
                    {!isHistoricalMsg && !analyzing && messages[messages.length - 1] === msg && msg.recovery ? (
                      <div className="gwb-recovery-actions" data-testid="workbench-recovery-actions">
                        {msg.recovery.action === 'choose_tab' &&
                        msg.recovery.original_prompt &&
                        msg.recovery.tab_token &&
                        msg.recovery.tab_options &&
                        msg.recovery.tab_options.length > 0 ? (
                          <WorkbenchTabChoiceCard
                            key={msg.recovery.tab_token}
                            recovery={msg.recovery}
                            disabled={analyzing}
                            t={t}
                            onSelect={(tabChoice) => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, { tabChoice });
                            }}
                          />
                        ) : null}
                        {(msg.recovery.action === 'choose_menu' || msg.recovery.action === 'confirm_menu') &&
                        msg.recovery.original_prompt &&
                        msg.recovery.nav_token &&
                        msg.recovery.options &&
                        msg.recovery.options.length > 0 ? (
                          <WorkbenchNavChoiceCard
                            key={msg.recovery.nav_token}
                            recovery={msg.recovery}
                            targetAppLabel={
                              msg.recovery.target_tab_id && msg.recovery.target_tab_id !== tab.tabId
                                ? msg.recovery.target_app_name ||
                                  openTabs.find((item) => item.tabId === msg.recovery?.target_tab_id)?.title ||
                                  ''
                                : undefined
                            }
                            disabled={analyzing}
                            t={t}
                            onSelect={(navChoice) => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              const mentionTabIds =
                                rec.target_tab_id && rec.target_tab_id !== tab.tabId
                                  ? [rec.target_tab_id]
                                  : undefined;
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, {
                                navChoice,
                                ...(rec.resume_ticket_id ? { resumeTicketId: rec.resume_ticket_id } : {}),
                                ...(mentionTabIds ? { mentionTabIds } : {}),
                              });
                            }}
                            onContinueManual={() => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              const mentionTabIds =
                                rec.target_tab_id && rec.target_tab_id !== tab.tabId
                                  ? [rec.target_tab_id]
                                  : undefined;
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, {
                                resumeOnCurrentPage: true,
                                ...(rec.resume_ticket_id ? { resumeTicketId: rec.resume_ticket_id } : {}),
                                ...(mentionTabIds ? { mentionTabIds } : {}),
                              });
                            }}
                          />
                        ) : null}
                        {msg.recovery.action === 'resume_collection' && msg.recovery.original_prompt ? (
                          <button
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            data-testid={`genesis-resume-collection-${msg.id}`}
                            disabled={analyzing}
                            title={
                              msg.recovery.captured_pages && msg.recovery.captured_rows
                                ? t('workbenchPlan.resumeCollectionHint', {
                                    pages: msg.recovery.captured_pages,
                                    rows: msg.recovery.captured_rows,
                                  })
                                : undefined
                            }
                            onClick={() => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              const options = collectionResumeOptions(rec, tab.tabId, openTabs);
                              if (!options) {
                                toast.open({ content: t('workbenchPlan.resumeSourceUnavailable'), variant: 'warning' });
                                return;
                              }
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, options);
                            }}
                          >
                            {msg.recovery.captured_pages && msg.recovery.captured_rows
                              ? t('workbenchPlan.resumeCollectionWithCount', {
                                  pages: msg.recovery.captured_pages,
                                  rows: msg.recovery.captured_rows,
                                })
                              : t('workbenchPlan.resumeCollection')}
                          </button>
                        ) : null}
                        {msg.recovery.action === 'continue_on_current_page' && msg.recovery.original_prompt ? (
                          <button
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            onClick={() => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, {
                                resumeOnCurrentPage: true,
                                ...(rec.resume_ticket_id ? { resumeTicketId: rec.resume_ticket_id } : {}),
                              });
                            }}
                          >
                            {t('workbenchPlan.continueOnCurrentPage')}
                          </button>
                        ) : null}
                        {msg.recovery.action === 'switch_guided_mode' && msg.recovery.original_prompt ? (
                          <button
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            onClick={() => {
                              const rec = msg.recovery;
                              if (!rec?.original_prompt) return;
                              setTabExecMode(tab.tabId, 'guided_auto', app);
                              void runAiAnalysis(tab.tabId, app, rec.original_prompt, { resumeOnCurrentPage: true });
                            }}
                          >
                            {t('workbenchPlan.switchGuidedMode')}
                          </button>
                        ) : null}
                        {msg.recovery.action === 'retry' && msg.recovery.original_prompt ? (
                          <button
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            onClick={() => {
                              if (msg.recovery?.original_prompt) {
                                void runAiAnalysis(tab.tabId, app, msg.recovery.original_prompt);
                              }
                            }}
                          >
                            {t('workbenchPlan.retry')}
                          </button>
                        ) : null}
                        {msg.recovery.quick_options && msg.recovery.quick_options.length > 0 ? (
                          <div
                            className="gwb-nav-choice__chips"
                            role="group"
                            aria-label={t('workbenchPlan.quickOptionsLabel')}
                            data-testid="workbench-clarify-quick-options"
                          >
                            {msg.recovery.quick_options.map((optText, qIdx) => (
                              <button
                                key={`${optText}-${qIdx}`}
                                type="button"
                                className="gwb-nav-choice__chip"
                                data-testid={`workbench-quick-option-${qIdx + 1}`}
                                disabled={analyzing}
                                onClick={() => void runAiAnalysis(tab.tabId, app, optText)}
                              >
                                <span className="gwb-nav-choice__chip-label">{optText}</span>
                              </button>
                            ))}
                          </div>
                        ) : null}
                        {msg.recovery.original_prompt ? (
                          <button
                            type="button"
                            className="gwb-btn-secondary gwb-btn-sm"
                            onClick={() => {
                              const prompt = msg.recovery?.original_prompt || '';
                              if (!prompt) return;
                              handleComposerChange(prompt, prompt.length);
                              textareaRef.current?.focus();
                            }}
                          >
                            {t('workbenchPlan.edit')}
                          </button>
                        ) : null}
                      </div>
                    ) : null}

                    {!isHistoricalMsg && !analyzing && messages[messages.length - 1] === msg && msg.taskPlan && (
                      <TaskPlanCard plan={msg.taskPlan} t={t}
                        disabled={Boolean(inputText || attachments.length || pendingAttachments.length)}
                        onConfirm={(plan) => void runAiAnalysis(tab.tabId, app, plan.original, { taskPlan: plan, taskContract: plan.read_contract })}
                        onEdit={(prompt) => {
                          if (msg.taskPlan?.draft_id) {
                            setSelectedRead(msg.taskPlan.draft_id);
                            setDrawerTabMode('skills');
                            return;
                          }
                          handleComposerChange(prompt, prompt.length);
                          textareaRef.current?.focus();
                        }}
                      />
                    )}
                    {!isHistoricalMsg && !analyzing && messages[messages.length - 1] === msg &&
                      msg.taskPlan?.draft_id && msg.taskPlan.intent.sources[0]?.kind === 'api' && msg.taskPlan.read_contract && (
                      <WorkbenchScopeCard plan={msg.taskPlan.read_contract} t={t}
                        tabName={(id) => openTabs.find((item) => item.tabId === id)?.title}
                        disabled={Boolean(inputText || attachments.length || pendingAttachments.length)}
                        onConfirm={() => {
                          const plan = msg.taskPlan;
                          if (!plan?.read_contract) return;
                          void runAiAnalysis(tab.tabId, app, plan.original, { taskPlan: plan, taskContract: plan.read_contract,
                            mentionTabIds: plan.read_contract.sources.map((s) => s.tab_id).filter((id) => id !== tab.tabId) });
                        }}
                      />
                    )}
                    {!isHistoricalMsg && !analyzing && messages[messages.length - 1] === msg && msg.verificationCandidate && (
                      <WorkbenchScopeCard plan={msg.verificationCandidate} t={t}
                        tabName={(id) => openTabs.find((item) => item.tabId === id)?.title}
                        disabled={Boolean(inputText || attachments.length || pendingAttachments.length)}
                        onConfirm={() => {
                              const plan = msg.verificationCandidate;
                              if (!plan) return;
                              void runAiAnalysis(tab.tabId, app, msg.taskPlan?.original || t('workbenchVerification.repeatPrompt'), {
                                taskPlan: msg.taskPlan,
                                taskContract: plan,
                                mentionTabIds: plan.sources.map((source) => source.tab_id).filter((id) => id !== tab.tabId),
                              });
                        }}
                      />
                    )}
                    {!isHistoricalMsg && msg.runtimeRun && getLiveRunSession(tab.tabId, msg.runtimeRun.sessionId) ? (
                      <button
                        type="button"
                        className="gwb-btn-secondary gwb-btn-sm"
                        onClick={() => {
                          const run = msg.runtimeRun;
                          const instanceId = run && getLiveRunSession(tab.tabId, run.sessionId);
                          if (run && instanceId) setInspectedRun({ ...run, instanceId, tabId: tab.tabId });
                        }}
                      >
                        {t('workbenchRuntime.viewRun')}
                      </button>
                    ) : null}

                    {/* 3. Primary Deliverables: Charts & Delivered Files */}
                    {msg.pageTrend ? (
                      <WorkbenchPageTrendCard
                        chart={msg.pageTrend}
                        headerAction={(
                          <button
                            type="button"
                            className="gwb-card-expand-icon"
                            data-testid="workbench-artifact-expand"
                            title={t('workbenchLightbox.expandCard')}
                            aria-label={t('workbenchLightbox.expandCard')}
                            onClick={() =>
                              setLightboxContent({
                                title: msg.pageTrend?.title || t('workbenchLightbox.chartTitle'),
                                subtitle: currentAppName,
                                kind: 'trend',
                                payload: msg.pageTrend,
                              })
                            }
                          >
                            <Maximize2 size={12} />
                          </button>
                        )}
                      />
                    ) : null}
                    {msg.analysisCharts?.map(({ datasetId, chart }) => (
                      <WorkbenchPageTrendCard
                        key={datasetId}
                        chart={chart}
                        headerAction={(
                          <button
                            type="button"
                            className="gwb-card-expand-icon"
                            data-testid="workbench-artifact-expand"
                            title={t('workbenchLightbox.expandCard')}
                            aria-label={t('workbenchLightbox.expandCard')}
                            onClick={() =>
                              setLightboxContent({
                                title: chart.title || t('workbenchLightbox.chartTitle'),
                                subtitle: currentAppName,
                                kind: 'trend',
                                payload: chart,
                              })
                            }
                          >
                            <Maximize2 size={12} />
                          </button>
                        )}
                      />
                    ))}

                    {/* Delivered Generic Office / Script Artifacts (Unified Library-Style File Cards) */}
                    {msg.artifacts && msg.artifacts.length > 0 ? (
                      <div className="gwb-ai-generic-artifacts" data-testid="workbench-ai-drawer-delivery-files">
                        {Array.from(
                          new Map(
                            msg.artifacts.map((art) => [
                              (art.file_path || art.filename).toLowerCase(),
                              art,
                            ]),
                          ).values(),
                        ).map((art, aIdx) => (
                          <WorkbenchFileCard
                            key={`${art.file_path}-${aIdx}`}
                            filename={art.filename}
                            filePath={art.file_path}
                            sizeBytes={art.size_bytes}
                            fileExists={art.file_exists}
                            subtitle={art.summary}
                            appName={currentAppName}
                            historicalDownloadUrl={isHistoricalMsg || art.receiptSessionId
                              ? verifiedHistoryArtifactUrl(art.receiptSessionId || msg.continuedFromSessionId || previewHistory?.session.wb_session_id || '', msg.runtimeTurnId || '', art.historyArtifactRef)
                              : undefined}
                            canArchive={!isHistoricalMsg && !art.receiptSessionId && art.can_archive !== false}
                            onPreview={openFilePreview}
                            onHandoffToTaskSpace={isHistoricalMsg || art.receiptSessionId ? undefined : () =>
                              handoffFileToTaskSpace(
                                {
                                  file_path: art.file_path,
                                  filename: art.filename,
                                  size_bytes: art.size_bytes,
                                  summary: art.summary,
                                },
                                currentAppName,
                              )
                            }
                          />
                        ))}
                      </div>
                    ) : null}

                    {/* Opened Temporary / Linked Tabs Control Strip */}
                    {!isHistoricalMsg && msg.openedTabs && msg.openedTabs.length > 0 ? (() => {
                      const liveOpened = msg.openedTabs.filter((ref) =>
                        openTabs.some((t) => t.tabId === ref.tabId),
                      );
                      if (liveOpened.length === 0) return null;
                      return (
                        <div className="gwb-nav-choice__chips" data-testid="workbench-opened-tabs-bar">
                          {liveOpened.map((ref) => {
                            const liveTab = openTabs.find((t) => t.tabId === ref.tabId);
                            const label = liveTab?.title || ref.title;
                            const isViewingThis = activeTabId === ref.tabId;
                            return (
                              <div key={ref.tabId} className="gwb-nav-choice__chip" style={{ gap: 6 }}>
                                <span className="gwb-nav-choice__chip-label">
                                  {ref.sandbox ? `${t('workbenchTabs.tempSessionBadge')} · ` : ''}
                                  {label}
                                </span>
                                {isViewingThis && tab.tabId !== ref.tabId ? (
                                  <button
                                    type="button"
                                    className="gwb-btn-secondary gwb-btn-sm"
                                    onClick={() => setActiveTabId(tab.tabId)}
                                  >
                                    {t('workbenchTabs.returnToOriginTab', { app: currentAppName })}
                                  </button>
                                ) : !isViewingThis ? (
                                  <button
                                    type="button"
                                    className="gwb-btn-secondary gwb-btn-sm"
                                    onClick={() => setActiveTabId(ref.tabId)}
                                  >
                                    {t('workbenchTabs.viewOpenedTab')}
                                  </button>
                                ) : null}
                                <button
                                  type="button"
                                  className="gwb-btn-secondary gwb-btn-sm"
                                  aria-label={t('workbenchTabs.closeOpenedTab')}
                                  title={t('workbenchTabs.closeOpenedTab')}
                                  onClick={() => void closeTab(ref.tabId)}
                                >
                                  <X size={11} aria-hidden="true" />
                                </button>
                              </div>
                            );
                          })}
                        </div>
                      );
                    })() : null}

                    {/* 4. Data & Verification Evidence Group (Collapsible below steps, verdict & deliverables) */}
                    {evidenceSummary ? (
                      <details className="gwb-evidence-group" data-testid="workbench-evidence-group">
                        <summary className="gwb-evidence-group__summary">
                          <span className="gwb-evidence-group__left">
                            <Database size={13} aria-hidden="true" />
                            <span className="gwb-evidence-group__title">
                              {t('workbenchCollection.evidenceGroupTitle')}
                            </span>
                            <span className="gwb-evidence-group__count">
                              {t('workbenchCollection.evidenceGroupCount', { count: evidenceSummary.count })}
                            </span>
                          </span>
                          <span className="gwb-evidence-group__right">
                            {recovered.size > 0 && (
                              <span role="status" data-testid="genesis-collection-recovered-count"
                                className="gwb-evidence-group__pill gwb-evidence-group__pill--neutral">
                                {t('workbenchCollection.recoveredCount', { count: recovered.size })}
                              </span>
                            )}
                            {evidenceSummary.rows !== undefined ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--neutral">
                                {t('workbenchCollection.evidenceRowsShort', { rows: evidenceSummary.rows })}
                              </span>
                            ) : null}
                            {evidenceSummary.isHistorical ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--neutral">
                                {t('workbenchCollection.evidenceHistorySummary')}
                              </span>
                            ) : evidenceSummary.issueCount > 0 ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--caution">
                                {t('workbenchCollection.evidencePendingCount', { count: evidenceSummary.issueCount })}
                              </span>
                            ) : turnOutcome !== 'completed' && turnOutcome !== 'observed' ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--neutral">
                                {t('workbenchCollection.evidenceLiveSummary')}
                              </span>
                            ) : evidenceSummary.observed ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--verified">
                                {t('workbenchCollection.processed')}
                              </span>
                            ) : evidenceSummary.unverifiedCount > 0 ? (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--neutral">
                                {t('workbenchCollection.evidenceLiveSummary')}
                              </span>
                            ) : (
                              <span className="gwb-evidence-group__pill gwb-evidence-group__pill--verified">
                                {t('workbenchCollection.evidenceAllVerified')}
                              </span>
                            )}
                            <ChevronDown size={13} className="gwb-evidence-group__chevron" aria-hidden="true" />
                          </span>
                        </summary>
                        <div className="gwb-evidence-group__list">
                          {collections.map((item, index) => (
                            <WorkbenchCollectionCard
                              key={item.dataset_id || `collection-${index}`}
                              item={item}
                              t={t}
                              history={isHistoricalMsg}
                              recovered={!!item.dataset_id && recovered.has(item.dataset_id)}
                              turnId={index === 0 ? msg.runtimeTurnId : undefined}
                              diagCopyAction={
                                index === 0 && diagCode ? (
                                  <WorkbenchDiagCopyButton
                                    payload={diagCode}
                                    variant="debug"
                                    onFailed={() => toast.open({ content: t('workbenchDiag.copyFailed'), variant: 'error' })}
                                  />
                                ) : undefined
                              }
                              onPage={!analyzing ? () => setAiDrawerOpen(false) : undefined}
                              onDraft={!analyzing && !inputText && displayedMessages[displayedMessages.length - 1] === msg &&
                                (!view || item.coverage.recovery !== 'retry' ||
                                  view.sources.some((source) => source.id === item.dataset_id))
                                ? (draft) => {
                                    handleComposerChange(draft, draft.length);
                                    textareaRef.current?.focus();
                                  }
                                : undefined}
                              headerAction={(
                                <button
                                  type="button"
                                  className="gwb-card-expand-icon"
                                  data-testid="workbench-artifact-expand"
                                  title={t('workbenchLightbox.expandCard')}
                                  aria-label={t('workbenchLightbox.expandCard')}
                                  onClick={() =>
                                    setLightboxContent({
                                      title: item.name || t('workbenchLightbox.collectionTitle'),
                                      subtitle: currentAppName,
                                      kind: 'collection',
                                      payload: item,
                                      historical: isHistoricalMsg,
                                      recovered: !!item.dataset_id && recovered.has(item.dataset_id),
                                      turnId: index === 0 ? msg.runtimeTurnId : undefined,
                                      diagCode: index === 0 ? diagCode : undefined,
                                    })
                                  }
                                >
                                  <Maximize2 size={12} />
                                </button>
                              )}
                            />
                          ))}
                        </div>
                      </details>
                    ) : null}

                    {/* Delivered Page Screenshots */}
                    {msg.screenshots && msg.screenshots.length > 0 ? (
                      <div className="gwb-ai-screenshots">
                        {msg.screenshots.map((shot, sIdx) => {
                          const shotSrc = resolveSessionMediaUrl(shot.dataUrl);
                          return (
                            <div key={`${shot.capturedAt}-${sIdx}`} className="gwb-ai-shot-card">
                              <div className="gwb-ai-shot-card__head">
                                <span className="gwb-ai-inline-label">
                                  <ImageIcon size={12} />
                                  <span>{shot.title || '页面截图'}</span>
                                </span>
                                <a
                                  href={shotSrc}
                                  download={`${(shot.title || 'workbench-screenshot').replace(/[\\/:*?"<>|]/g, '_')}.png`}
                                  className="gwb-ai-shot-card__dl"
                                >
                                  下载图片
                                </a>
                              </div>
                              <img
                                src={shotSrc}
                                alt={shot.title || '应用中心页面截图'}
                                className="gwb-ai-shot-card__img"
                              />
                            </div>
                          );
                        })}
                      </div>
                    ) : null}

                    {/* Trusted Excel Data Artifact Card (Unified Library-Style File Card + Compact Preview) */}
                    {msg.excelArtifact ? (
                      <WorkbenchFileCard
                        filename={msg.excelArtifact.filename}
                        filePath={msg.excelArtifact.file_path}
                        sizeBytes={msg.excelArtifact.size_bytes}
                        fileExists={msg.excelArtifact.file_exists}
                        badgeText={
                          isHistoricalMsg ? t('workbenchRuntime.historyFile')
                            : msg.excelArtifact.source_channel === 'api'
                            ? t('workbenchRuntime.observedRows', { count: msg.excelArtifact.summary.total_records })
                            : `页面提取 · ${msg.excelArtifact.pages_fetched}页`
                        }
                        badgeVariant={msg.excelArtifact.source_channel}
                        appName={currentAppName}
                        historicalDownloadUrl={isHistoricalMsg || msg.excelArtifact.receiptSessionId
                          ? verifiedHistoryArtifactUrl(msg.excelArtifact.receiptSessionId || msg.continuedFromSessionId || previewHistory?.session.wb_session_id || '', msg.runtimeTurnId || '', msg.excelArtifact.historyArtifactRef)
                          : undefined}
                        canArchive={!isHistoricalMsg && !msg.excelArtifact.receiptSessionId}
                        onPreview={openFilePreview}
                        onHandoffToTaskSpace={isHistoricalMsg || msg.excelArtifact.receiptSessionId ? undefined : () => handoffArtifactToTaskSpace(msg.excelArtifact!, currentAppName)}
                      >
                        <div className="gwb-ai-artifact-card__kpi">
                          <span>总计：{msg.excelArtifact.summary.total_records} 条</span>
                          <span>校验指纹：{msg.excelArtifact.checksum}</span>
                        </div>
                        {msg.excelArtifact.preview_rows.length > 0 ? (
                          <div className="gwb-ai-artifact-table-wrap">
                            <table className="gwb-ai-artifact-table">
                              <thead>
                                <tr>
                                  {msg.excelArtifact.columns.slice(0, 4).map((col) => (
                                    <th key={col}>{col}</th>
                                  ))}
                                </tr>
                              </thead>
                              <tbody>
                                {msg.excelArtifact.preview_rows.slice(0, 4).map((row, rIdx) => (
                                  <tr key={rIdx}>
                                    {msg.excelArtifact!.columns.slice(0, 4).map((col) => (
                                      <td key={col}>{String(row[col] ?? '')}</td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        ) : null}
                      </WorkbenchFileCard>
                    ) : null}

                    {msg.flowProposals && msg.flowProposals.length > 0 ? (
                      msg.flowProposals.map((proposal) => {
                        let targetOrigin: string | undefined;
                        try {
                          const targetTab = openTabs.find((x) => x.tabId === proposal.tab_id);
                          const rawUrl = targetTab?.url || (proposal.tab_id === tab.tabId ? tab.url : '');
                          if (rawUrl && (targetTab ?? tab).appId === proposal.app_id) {
                            const url = new URL(rawUrl);
                            if (['http:', 'https:'].includes(url.protocol)) targetOrigin = url.origin;
                          }
                        } catch {}
                        return (
                          <FlowProposalCard
                            key={JSON.stringify([effectiveSessionId, activeAgentId, execMode, targetOrigin, isHistoricalMsg, proposal])}
                            historical={isHistoricalMsg}
                            proposal={proposal}
                            sessionId={effectiveSessionId || ''}
                            agentId={activeAgentId}
                            mode={execMode}
                            disabled={Boolean(analyzing || occupied)}
                            expectedOrigin={targetOrigin}
                          />
                        );
                      })
                    ) : null}

                    {((!isHistoricalMsg && turnOutcome === 'observed') ||
                      (isHistoricalMsg && msg.historyExecution === 'ended' && !msg.continuedFromSessionId)) &&
                    msg.recipeCandidate ? (
                      <SaveObservedRecipeBar
                        key={`recipe-${msg.id}`}
                        candidate={msg.recipeCandidate}
                        disabled={analyzing}
                      />
                    ) : null}
                    {!isHistoricalMsg && turnOutcome === 'completed' && msg.verifiedInput &&
                      msg.verifiedInput.session_instance_id === getLiveRunSession(tab.tabId, msg.verifiedInput.wb_session_id) && (
                        <>
                          <VerifiedDraftCard key={msg.verifiedInput.run_id} source={msg.verifiedInput} disabled={analyzing} />
                          <WorkbenchExtensionSupplementCard
                            key={`ext-${msg.verifiedInput.run_id}`}
                            sourceSessionId={msg.verifiedInput.wb_session_id}
                            sourceRunId={msg.verifiedInput.run_id}
                            disabled={analyzing}
                          />
                        </>
                      )}
                    {!isHistoricalMsg && !msg.verifiedInput && msg.role === 'assistant' &&
                    turnOutcome === 'completed' && (msg.canCompileSkill === true || Boolean(msg.compiledSkillSlug)) ? (
                      <div className="gwb-ai-skillize-bar" data-testid="workbench-ai-skill-save">
                        {msg.compiledSkillSlug ? (
                          <div className="gwb-ai-skillize-done">
                            <span className="gwb-ai-inline-label">
                              <CheckCircle2 size={13} />
                              {t('workbenchSkills.trace')}
                            </span>
                          </div>
                        ) : isRefiningThisMsg && refineStageSummary ? (
                          <div className="gwb-ai-skillize-live" role="status" data-testid="workbench-skillize-live-card">
                            <div className="gwb-ai-skillize-live__head">
                              <span className="gwb-ai-skillize-live__title-wrap">
                                <span className="gwb-ai-skillize-live__dot" aria-hidden="true" />
                                <Loader2 size={12} className="gwb-spin gwb-ai-skillize-live__spin" />
                                <span className="gwb-ai-skillize-live__title">{refineStageSummary.title}</span>
                              </span>
                              <span className="gwb-ai-skillize-live__timer">
                                {formatRefineElapsedClock(skillRefineElapsedSec)}
                              </span>
                            </div>
                            <div className="gwb-ai-skillize-live__bar" aria-hidden="true">
                              <div
                                className="gwb-ai-skillize-live__bar-fill"
                                style={{
                                  width: `${
                                    skillPreviewState?.progress.stage === 'authoring'
                                      ? Math.min(76, Math.round(24 + (1 - Math.exp(-skillRefineElapsedSec / 38)) * 52))
                                      : refineStageSummary.percent
                                  }%`,
                                }}
                              />
                            </div>
                            <div className="gwb-ai-skillize-live__desc">
                              {skillRefineElapsedSec >= 45
                                ? '复杂流程或推理模型通常需要 30–90 秒，服务连接持续活跃中…'
                                : refineStageSummary.detail}
                            </div>
                            <div className="gwb-ai-skillize-live__actions">
                              <button
                                type="button"
                                className="gwb-ai-skillize-live__btn gwb-ai-skillize-live__btn--primary"
                                onClick={() =>
                                  setSkillPreviewState((prev) => (prev ? { ...prev, modalVisible: true } : null))
                                }
                              >
                                <Maximize2 size={11} />
                                <span>查看详情</span>
                              </button>
                              <button
                                type="button"
                                className="gwb-ai-skillize-live__btn"
                                onClick={handleCancelSkillPreview}
                              >
                                <X size={11} />
                                <span>取消</span>
                              </button>
                            </div>
                          </div>
                        ) : isBackgroundReadyThisMsg ? (
                          <div className="gwb-ai-skillize-ready" role="status">
                            <div className="gwb-ai-skillize-ready__copy">
                              <CheckCircle2 size={14} className="gwb-ai-skillize-ready__icon" />
                              <div className="gwb-ai-skillize-ready__text">
                                <span className="gwb-ai-skillize-ready__title">
                                  技能草稿已提纯完成
                                </span>
                                <span className="gwb-ai-skillize-ready__sub">
                                  {skillPreviewState?.draft?.display_name_zh || '点击确认名称与步骤后保存'}
                                </span>
                              </div>
                            </div>
                            <div className="gwb-ai-skillize-ready__actions">
                              <button
                                type="button"
                                className="gwb-btn-primary gwb-btn-sm"
                                onClick={() =>
                                  setSkillPreviewState((prev) => (prev ? { ...prev, modalVisible: true } : null))
                                }
                              >
                                <Sparkles size={11} />
                                预览保存
                              </button>
                              <button
                                type="button"
                                className="gwb-icon-btn gwb-icon-btn--xs"
                                title="放弃本次草稿"
                                aria-label="放弃本次草稿"
                                onClick={handleCancelSkillPreview}
                              >
                                <X size={12} />
                              </button>
                            </div>
                          </div>
                        ) : isBackgroundFailedThisMsg ? (
                          <div className="gwb-ai-skillize-error" role="alert">
                            <div className="gwb-ai-skillize-error__head">
                              <AlertTriangle size={13} />
                              <span>AI 技能提纯未完成</span>
                            </div>
                            <div className="gwb-ai-skillize-error__desc">
                              {skillPreviewState?.errorMessage || '模型响应超时或失败，可重试提纯或查看恢复选项。'}
                            </div>
                            <div className="gwb-ai-skillize-live__actions">
                              <button
                                type="button"
                                className="gwb-ai-skillize-live__btn gwb-ai-skillize-live__btn--primary"
                                onClick={() => handleRetrySkillRefine()}
                              >
                                <RefreshCw size={11} />
                                <span>重新提纯</span>
                              </button>
                              <button
                                type="button"
                                className="gwb-ai-skillize-live__btn"
                                onClick={() =>
                                  setSkillPreviewState((prev) => (prev ? { ...prev, modalVisible: true } : null))
                                }
                              >
                                <span>查看详情</span>
                              </button>
                            </div>
                          </div>
                        ) : (
                          <button
                            type="button"
                            className="gwb-ai-skillize-btn"
                            disabled={Boolean(skillPreviewState?.loading)}
                            onClick={() => {
                              const currentMsgs = messages;
                              const msgIdx = currentMsgs.findIndex((m) => m.id === msg.id);
                              let prevUserPrompt = '';
                              for (let i = msgIdx - 1; i >= 0; i -= 1) {
                                if (currentMsgs[i]?.role === 'user') {
                                  prevUserPrompt = currentMsgs[i].content;
                                  break;
                                }
                              }
                              const rawSteps: Array<Record<string, unknown>> = (msg.stepTrace || [])
                                .filter((s) => s.status === 'done')
                                .map((s) => ({
                                  op:
                                    s.type === 'export_excel'
                                      ? 'run_transform'
                                      : s.type === 'list_apis'
                                        ? 'capture_api'
                                        : s.type,
                                  label: s.label,
                                  ...(s.locator?.role ? { role: s.locator.role } : {}),
                                  ...(s.locator?.test_id ? { test_id: s.locator.test_id } : {}),
                                  ...(s.locator?.css_hint ? { css_hint: s.locator.css_hint } : {}),
                                  ...(s.locator?.aria_label ? { aria_label: s.locator.aria_label } : {}),
                                  ...(s.locator?.text ? { text: s.locator.text } : {}),
                                  ...(s.locator?.href ? { href: s.locator.href } : {}),
                                  ...(s.locator?.container_text ? { container_text: s.locator.container_text } : {}),
                                  ...(s.locator?.element_id ? { element_id: s.locator.element_id } : {}),
                                  ...(s.locator?.url ? { url: s.locator.url } : {}),
                                  ...(s.apiMeta?.method ? { method: s.apiMeta.method } : {}),
                                  ...(s.apiMeta?.url_path ? { api_url_pattern: s.apiMeta.url_path } : {}),
                                  ...(s.apiMeta?.items_path ? { items_path: s.apiMeta.items_path } : {}),
                                  ...(s.apiMeta?.page_param ? { page_param: s.apiMeta.page_param } : {}),
                                  ...(s.result ? { result_summary: s.result.slice(0, 240) } : {}),
                                }));
                              if (rawSteps.length === 0 && tab.url) {
                                rawSteps.push({
                                  op: 'navigate',
                                  label: `打开「${currentAppName}」目标页面`,
                                  url: tab.url,
                                });
                              }
                              const exportConfig = msg.excelArtifact
                                ? {
                                    filename: msg.excelArtifact.filename,
                                    group_by: msg.excelArtifact.summary.group_by || '',
                                    sum_fields: Object.keys(msg.excelArtifact.summary.sums || {}),
                                  }
                                : undefined;
                              const artifactParts: string[] = [];
                              if (msg.excelArtifact) {
                                artifactParts.push(
                                  `Excel 报表: ${msg.excelArtifact.filename}（共 ${msg.excelArtifact.summary.total_records} 条，列：${msg.excelArtifact.columns.slice(0, 12).join('、')}）`,
                                );
                              }
                              if (msg.artifacts && msg.artifacts.length > 0) {
                                artifactParts.push(
                                  `产出文件: ${msg.artifacts.map((a) => a.filename).slice(0, 6).join('、')}`,
                                );
                              }
                              void openSkillRefinePreview({
                                sourceMessageId: msg.id,
                                userIntent: prevUserPrompt || msg.content.slice(0, 200),
                                pageTitle: tab.title || currentAppName,
                                pageUrl: tab.url,
                                assistantSummary: msg.content.slice(0, 1600),
                                artifactSummary: artifactParts.join('；'),
                                steps: rawSteps,
                                exportConfig,
                              });
                            }}
                          >
                            <Sparkles size={12} />
                            {t('workbenchSkills.prepareTrace')}
                          </button>
                        )}
                      </div>
                    ) : null}

                    {/* Risk Findings Cards */}
                    {msg.riskFindings && msg.riskFindings.length > 0 ? (
                      <div className="gwb-ai-risks">
                        {msg.riskFindings.map((risk, idx) => (
                          <div key={idx} className={`gwb-ai-risk-card gwb-ai-risk-card--${risk.severity}`}>
                            <div className="gwb-ai-risk-card__head">
                              <AlertTriangle size={13} />
                              <span>{risk.title}</span>
                            </div>
                            {risk.detail ? <div className="gwb-ai-risk-card__detail">{risk.detail}</div> : null}
                          </div>
                        ))}
                      </div>
                    ) : null}

                    {msg.oaReview && <OaDraftPrefillReviewCard review={msg.oaReview} />}
                    {/* Structured Fill Plan Preview Card */}
                    {msg.fillPlan && msg.fillPlan.length > 0 ? (
                      <div className="gwb-ai-plan-card">
                        <div className="gwb-ai-plan-card__head">
                          <span className="gwb-ai-plan-card__title">
                            <Zap size={13} />
                            智能填报方案（{msg.fillPlan.length} 项）
                          </span>
                          {msg.fillAppliedCount != null ? (
                            <span className="gwb-ai-plan-card__done">
                              <CheckCircle2 size={12} />
                              已填入 {msg.fillAppliedCount} 项
                            </span>
                          ) : null}
                        </div>

                        {msg.fillPlanTargetTabId && msg.fillPlanTargetTabId !== tab.tabId ? (
                          <div className="gwb-ai-plan-card__meta" data-testid="workbench-fill-cross-tab-meta">
                            <span className="gwb-ai-plan-card__badge">
                              {t('workbenchPlan.crossTabFillTarget', {
                                app: msg.fillPlanTargetAppName || msg.fillPlanTargetTabId,
                              })}
                              {msg.fillPlanTargetUrlPath ? `（${msg.fillPlanTargetUrlPath}）` : ''}
                            </span>
                            {msg.fillPlanSourceAppName ? (
                              <span className="gwb-ai-plan-card__source">
                                {t('workbenchPlan.crossTabFillSource', { app: msg.fillPlanSourceAppName })}
                              </span>
                            ) : null}
                          </div>
                        ) : null}

                        <div className="gwb-ai-plan-list">
                          {msg.fillPlan.map((item) => (
                            <div key={item.field_id} className="gwb-ai-plan-row">
                              <div className="gwb-ai-plan-row__label">{item.label}</div>
                              <div className="gwb-ai-plan-row__val">{item.value}</div>
                              <div className="gwb-ai-plan-row__src">
                                来源：{item.source_reason}
                                {item.provenance === 'ai_inferred' ? (
                                  <span className="gwb-span-item__inline-arg" title={t('workbenchVerification.fillProvenanceAiInferred')}>
                                    {' · '}
                                    {t('workbenchVerification.fillProvenanceAiInferred')}
                                  </span>
                                ) : item.provenance === 'dataset_matched' ? (
                                  <span className="gwb-span-item__inline-arg">
                                    {' · '}
                                    {t('workbenchVerification.fillProvenanceMatched')}
                                  </span>
                                ) : null}
                              </div>
                            </div>
                          ))}
                        </div>

                        {msg.requiresHumanSubmit ? (
                          <div className="gwb-ai-guard-note">
                            <ShieldAlert size={13} />
                            <span>已启用高危提交拦截：AI 仅负责填报并高亮表单，最终提交/审批请由您复核后手动点击。</span>
                          </div>
                        ) : msg.fillAppliedCount != null && msg.fillAppliedCount > 0 ? (
                          <div className="gwb-ai-plan-review-note">
                            <ShieldCheck size={12} aria-hidden="true" />
                            <span>{t('workbenchReview.fillAppliedNote')}</span>
                          </div>
                        ) : null}

                        {!isHistoricalMsg ? (() => {
                          const isCrossTabFill = Boolean(
                            msg.fillPlanTargetTabId && msg.fillPlanTargetTabId !== tab.tabId,
                          );
                          const fillUndoTabId = isCrossTabFill && msg.fillPlanTargetTabId ? msg.fillPlanTargetTabId : tab.tabId;
                          const canUndoFill = Boolean(undoAvailableByTab[fillUndoTabId]);
                          const targetTabApp = isCrossTabFill
                            ? [...orgApps, ...personalApps].find(
                                (item) => item.app_id === msg.fillPlanTargetAppId,
                              ) || null
                            : app;
                          const targetLabel = msg.fillPlanTargetAppName || targetTabApp?.name || '';
                          return (
                            <div className="gwb-ai-plan-actions">
                              <button
                                type="button"
                                className="gwb-btn-primary gwb-btn-sm"
                                data-testid="workbench-apply-fill-plan"
                                disabled={analyzing || (isCrossTabFill && msg.fillAppliedCount != null)}
                                onClick={() => void applyFillPlanToTab(tab.tabId, app, msg.id, msg.fillPlan || [])}
                              >
                                <Zap size={13} />
                                {isCrossTabFill
                                  ? t('workbenchPlan.switchAndFillTarget', { app: targetLabel })
                                  : msg.fillAppliedCount != null
                                    ? '重新高亮填入'
                                    : '一键填入左侧表单'}
                              </button>
                              {canUndoFill ? (
                                <button
                                  type="button"
                                  className="gwb-btn-secondary gwb-btn-sm"
                                  onClick={() => void undoTabLastFill(fillUndoTabId, targetTabApp)}
                                >
                                  <RotateCcw size={12} />
                                  {t('workbenchPlan.crossTabFillUndo')}
                                </button>
                              ) : null}
                            </div>
                          );
                        })() : null}
                      </div>
                    ) : null}

                    {reviewNotice ? (
                      <WorkbenchReviewNotice
                        notice={reviewNotice}
                        historical={isHistoricalMsg}
                      />
                    ) : null}
                    {showUserDiagCopy ? (
                      <div className="gwb-ai-diag-row">
                        <WorkbenchDiagCopyButton
                          payload={diagCode}
                          variant="user"
                          onFailed={() => toast.open({ content: t('workbenchDiag.copyFailed'), variant: 'error' })}
                        />
                      </div>
                    ) : null}
                  </div>
                  </Fragment>
                  );
                });
                })()}

                {/* Live Turn Feedback: automation timeline only on real page/tool steps; otherwise lightweight thinking & streaming */}
                {!previewHistory && automationRun && automationRun.status !== 'idle' ? (
                  <>
                    {shouldShowAutomationTimeline(automationRun) ? (
                      (automationRun.timeline && automationRun.timeline.length > 0) || automationRun.trace.length === 0 ? (
                        <LiveSpanTimelineCard
                          run={automationRun}
                          tabUrl={tab.url}
                          onAbort={() => abortTabAutomation(tab.tabId)}
                          onResolveApproval={(decision) => void resolveTabApproval(tab.tabId, decision, automationRun.pendingApproval?.runtimeApprovalId)}
                        />
                      ) : (
                        <LiveAutomationCard
                          run={automationRun}
                          tabUrl={tab.url}
                          onAbort={() => abortTabAutomation(tab.tabId)}
                          onResolveApproval={(decision) => void resolveTabApproval(tab.tabId, decision, automationRun.pendingApproval?.runtimeApprovalId)}
                        />
                      )
                    ) : !(automationRun.streamingText || '').trim() ? (
                      <LiveThinkingCard
                        run={automationRun}
                        onAbort={() => abortTabAutomation(tab.tabId)}
                      />
                    ) : null}

                    {(automationRun.streamingText || '').trim() ? (
                      <div
                        className="gwb-ai-msg gwb-ai-msg--assistant gwb-ai-msg--streaming"
                        data-testid="workbench-streaming-reply"
                      >
                        <div className="gwb-ai-msg__meta">
                          <span className="gwb-ai-inline-label">
                            <span>{activeAgentName}</span>
                            <span className="gwb-streaming-badge">
                              <span className="gwb-live-pulse gwb-live-pulse--sm" aria-hidden="true" />
                              <span>{automationRun.status === 'stopping' ? '正在停止' : '生成中'}</span>
                            </span>
                          </span>
                          {!shouldShowAutomationTimeline(automationRun) ? (
                            <button
                              type="button"
                              className="gwb-streaming-stop-btn"
                              data-testid="workbench-streaming-stop"
                              disabled={automationRun.status === 'stopping'}
                              onClick={() => abortTabAutomation(tab.tabId)}
                            >
                              <Square size={9} />
                              <span>停止</span>
                            </button>
                          ) : null}
                        </div>
                        <MarkdownRenderer
                          content={automationRun.streamingText || ''}
                          className="gwb-ai-msg__markdown chat-markdown"
                          testId="workbench-streaming-markdown"
                        />
                      </div>
                    ) : null}
                  </>
                ) : !previewHistory && analyzing ? (
                  <div className="gwb-thinking-card" role="status" data-testid="workbench-thinking-card">
                    <div className="gwb-thinking-card__left">
                      <span className="gwb-thinking-dots" aria-hidden="true">
                        <span />
                        <span />
                        <span />
                      </span>
                      <span className="gwb-thinking-card__label">正在思考…</span>
                    </div>
                  </div>
                ) : null}

              </div>
            )}

            {/* Unified Modern Rounded Card Composer with Inline Attachment Tray & / Explicit Skill Invocation */}
            {sessionDetailLoading ? (
              <div className="gwb-ai-history-status-bar" role="status" data-testid="workbench-history-loading">
                <Loader2 size={13} className="gwb-spin" aria-hidden="true" />
                <span>{t('chat.historyLoading')}</span>
              </div>
            ) : sessionDetailError ? (
              <div className="gwb-ai-history-status-bar gwb-ai-history-status-bar--error" role="alert" data-testid="workbench-history-error">
                <AlertTriangle size={13} aria-hidden="true" />
                <span>{sessionDetailError}</span>
                {failedSessionDetailId ? (
                  <button
                    type="button"
                    className="gwb-ai-history-retry-btn"
                    data-testid="workbench-history-retry"
                    onClick={() => void retryAppSessionLoad(tab.tabId)}
                  >
                    <RotateCcw size={11} aria-hidden="true" />
                    <span>{t('common.retry')}</span>
                  </button>
                ) : null}
                <button
                  type="button"
                  className="gwb-icon-btn gwb-icon-btn--xs"
                  data-testid="workbench-history-error-close"
                  aria-label={t('common.close')}
                  onClick={() => clearSessionDetailError(tab.tabId)}
                >
                  <X size={12} />
                </button>
              </div>
            ) : null}
            {!hidden && <WorkbenchHandoffSlot apps={apps} />}
            {drawerTabMode === 'chat' ? (
              <div className="gwb-ai-composer" data-gwb-mention-zone="true">
                    <WorkbenchSlashMenu
                      open={slashMenuOpen}
                      query={slashQuery}
                      items={slashMenuItems}
                      state={catalog === null ? 'error' : catalog ? 'ready' : 'loading'}
                      onSelect={handleSelectSlashSkill}
                      onClose={() => {
                        setSlashMenuOpen(false);
                        setSlashQuery('');
                        setSlashTriggerStart(null);
                      }}
                    />

                    <WorkbenchMentionMenu
                      open={mentionMenuOpen}
                      query={mentionQuery}
                      tabs={otherTabs}
                      referencedTabIds={referencedTabIds}
                      onSelect={handleSelectMentionTab}
                      onClose={() => {
                        setMentionMenuOpen(false);
                        setMentionQuery('');
                        setMentionTriggerStart(null);
                      }}
                    />

                    {!analyzing && (occupied || position >= 0) && (
                      <div className="gwb-ai-risk-card" role="status" data-testid="workbench-desktop-slot">
                        <p>{t(!occupied ? 'workbenchStorage.ready' : position >= 0
                          ? 'workbenchStorage.waiting' : 'workbenchStorage.busy', { position: position + 1 })}</p>
                        <button type="button" className="gwb-btn-secondary" data-testid="workbench-wait"
                          onClick={() => reserve(tab.tabId, position < 0)}>
                          {t(position < 0 ? 'workbenchStorage.wait' : 'workbenchStorage.leave')}
                        </button>
                      </div>
                    )}
                    <div className="gwb-ai-composer-card">
                <WorkbenchAttachmentTray
                  attachments={attachments}
                  pendingAttachments={pendingAttachments}
                  previewUrlById={attachmentPreviewUrlById}
                  onRemoveReady={(attachmentId) => removeAttachment(tab.tabId, attachmentId)}
                  onCancelPending={(tempId) => cancelPendingAttachment(tab.tabId, tempId)}
                  onRetryPending={(tempId) => void retryPendingAttachment(tab.tabId, tempId)}
                />
                {selectedExplicitSkill ? (
                  <div className="gwb-ai-explicit-skill-bar">
                    <span className="gwb-ai-explicit-skill-chip">
                      <Zap size={11} />
                      <span>{selectedExplicitSkill.name}</span>
                      <button
                        type="button"
                        className="gwb-ai-explicit-skill-chip__del"
                        aria-label={t('workbenchSkills.deselect')}
                        onClick={() => setSelectedExplicitSkill(null)}
                      >
                        <X size={11} />
                      </button>
                    </span>
                    <span className="gwb-ai-explicit-skill-hint">{t('workbenchSkills.model')}</span>
                  </div>
                ) : null}

                <textarea
                  ref={textareaRef}
                  className="gwb-ai-textarea"
                  rows={2}
                  value={inputText}
                  onPaste={handleComposerPaste}
                  onChange={(e) => handleComposerChange(e.target.value, e.target.selectionStart ?? e.target.value.length)}
                  onKeyDown={(e) => {
                    const mentionHasOptions = mentionMenuOpen && filteredMentionTabs.length > 0;
                    if (
                      (slashMenuOpen || mentionHasOptions) &&
                      (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === 'Tab' || e.key === 'Escape')
                    ) {
                      return;
                    }
                    if (mentionMenuOpen && e.key === 'Escape') {
                      return;
                    }
                    if (e.key === 'Backspace' && !inputText && selectedExplicitSkill) {
                      e.preventDefault();
                      setSelectedExplicitSkill(null);
                      return;
                    }
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      void handleSend();
                    }
                  }}
                  placeholder={
                    previewHistory
                      ? t('workbenchHistory.continuePlaceholder')
                      : selectedExplicitSkill
                        ? t('workbenchSkills.prompt', { name: selectedExplicitSkill.name })
                        : execMode === 'guided_auto'
                          ? `输入 / 调用技能、@ 选择应用/标签，或直接让助手打开网页及在「${currentAppName}」协同操作…`
                          : `输入 / 调用技能、@ 引用已打开标签，或针对「${currentAppName}」当前页面提问…`
                  }
                />

                <div className="gwb-ai-composer-card__bar">
                  <div className="gwb-ai-composer-card__left">
                    <button
                      type="button"
                      className={`gwb-ai-ghost-tool${slashMenuOpen || selectedExplicitSkill ? ' is-active' : ''}`}
                      title={t('workbenchSkills.pick')}
                      onClick={() => {
                        setMentionMenuOpen(false);
                        setMentionQuery('');
                        setMentionTriggerStart(null);
                        setSlashTriggerStart(null);
                        setSlashQuery('');
                        setSlashMenuOpen((prev) => !prev);
                      }}
                    >
                      <Zap size={13} />
                      <span>技能</span>
                    </button>
                    <button
                      type="button"
                      className={`gwb-ai-ghost-tool${hasUploadingAttachments ? ' is-busy' : ''}`}
                      data-testid="workbench-upload-local-btn"
                      title="上传本地文件（支持拖拽或粘贴图片）"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      {hasUploadingAttachments ? (
                        <Loader2 size={13} className="gwb-spin" />
                      ) : (
                        <Paperclip size={13} />
                      )}
                      <span>本地</span>
                    </button>
                    <button
                      type="button"
                      className="gwb-ai-ghost-tool"
                      title="从启元资料库选取文件"
                      onClick={() => setLibraryPickerOpen(true)}
                    >
                      <FolderOpen size={13} />
                      <span>资料库</span>
                    </button>
                  </div>

                  <div className="gwb-ai-composer-card__right">
                    <div className="gwb-popover-anchor" data-gwb-popover="true">
                      <button
                        type="button"
                        className={`gwb-icon-btn gwb-icon-btn--xs gwb-composer-shield-btn${openPopover === 'guardrail-composer' ? ' gwb-icon-btn--active' : ''}`}
                        data-testid="workbench-composer-guardrail-btn"
                        title={t('workbenchSpace.viewGuardrail')}
                        aria-label={t('workbenchSpace.viewGuardrail')}
                        aria-expanded={openPopover === 'guardrail-composer'}
                        onClick={() =>
                          setOpenPopover((p) => (p === 'guardrail-composer' ? 'none' : 'guardrail-composer'))
                        }
                      >
                        <ShieldCheck size={13} />
                      </button>
                      {openPopover === 'guardrail-composer' ? (
                        <div className="gwb-ai-popover gwb-ai-popover--guardrail gwb-ai-popover--guardrail-up">
                          <div className="gwb-ai-popover__head">
                            <ShieldCheck size={13} />
                            <span>
                              {execMode === 'guided_auto'
                                ? t('workbenchSpace.guardrailGuidedTitle')
                                : t('workbenchSpace.guardrailReadOnlyTitle')}
                            </span>
                          </div>
                          <div className="gwb-ai-popover__list">
                            <div className="gwb-ai-popover__item">
                              <Lock size={12} />
                              <span>{t('workbenchSpace.guardrailSecrets')}</span>
                            </div>
                            {execMode === 'guided_auto' ? (
                              <div className="gwb-ai-popover__item gwb-ai-popover__item--amber">
                                <ShieldAlert size={12} />
                                <span>{t('workbenchSpace.guardrailHighRisk')}</span>
                              </div>
                            ) : (
                              <div className="gwb-ai-popover__item">
                                <Eye size={12} />
                                <span>{t('workbenchSpace.guardrailReadOnlyDesc')}</span>
                              </div>
                            )}
                            <div className="gwb-ai-popover__item">
                              <Square size={11} />
                              <span>{t('workbenchSpace.guardrailEscStop')}</span>
                            </div>
                          </div>
                          {popoverAgentSkills.length > 0 ? (
                            <div className="gwb-ai-popover__skills">
                              {popoverAgentSkills.map((skill) => (
                                <span key={skill} className="gwb-ai-cap-chip">
                                  <Puzzle size={10} />
                                  {resolveSkillDisplayName(skill)}
                                </span>
                              ))}
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                    </div>

                    <button
                      type="button"
                      className="gwb-ai-send-btn"
                      data-testid="workbench-send-btn"
                      disabled={
                        occupied || analyzing || sessionDetailLoading || Boolean(sessionDetailError) ||
                        isRecording || hasUploadingAttachments || (!inputText.trim() && !selectedExplicitSkill)
                      }
                      title={hasUploadingAttachments ? '附件解析完成后即可发送' : '发送指令'}
                      aria-label={hasUploadingAttachments ? '附件解析中' : '发送指令'}
                      onClick={() => void handleSend()}
                    >
                      {hasUploadingAttachments ? (
                        <Loader2 size={14} className="gwb-spin" />
                      ) : (
                        <ArrowUp size={15} />
                      )}
                    </button>
                  </div>
                </div>
              </div>

              <div className="gwb-ai-composer-disclaimer" data-testid="workbench-composer-disclaimer">
                {t('workbenchReview.composerDisclaimer')}
              </div>

              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".txt,.md,.csv,.json,.docx,.xlsx,.pdf,.png,.jpg,.jpeg,.webp,.bmp,.xml,.html,.yaml,.yml,.log"
                style={{ display: 'none' }}
                onChange={(e) => {
                  const list = Array.from(e.target.files || []);
                  e.target.value = '';
                  if (list.length > 0) {
                    void attachUploadedFiles(tab.tabId, list);
                  }
                }}
              />
              </div>
            ) : null}
            </div>
          </div>
        )}
      </aside>

      {(() => {
        const previewFile =
          lightboxContent?.kind === 'file'
            ? (lightboxContent.payload as WorkbenchFilePreviewTarget)
            : null;
        return (
          <WorkbenchArtifactLightbox
            open={Boolean(lightboxContent)}
            overlayReady={lightboxOverlayReady}
            title={lightboxContent?.title || ''}
            subtitle={lightboxContent?.subtitle}
            variant={previewFile ? 'file' : 'default'}
            allowFullscreen={Boolean(previewFile)}
            leadingIcon={
              previewFile ? (
                <FileIcon iconType={resolveFileIconType(previewFile.filename || previewFile.filePath)} size={20} />
              ) : undefined
            }
            headerActions={
              previewFile ? (
                <>
                  {!previewFile.historyOnly && previewFile.filePath ? (
                    <button
                      type="button"
                      className="gwb-lightbox-action-btn"
                      data-testid="workbench-file-preview-open-local"
                      title={t('workbenchLightbox.openLocally')}
                      onClick={() =>
                        void openWorkbenchLocalFile(previewFile.filePath, previewFile.downloadUrl, {
                          wbSessionId: previewFile.wbSessionId,
                          onError: () => {
                            toast.open({ content: t('workbenchHistory.openLocalFailed'), variant: 'error' });
                          },
                        })
                      }
                    >
                      <ExternalLink size={13} />
                      <span>{t('workbenchLightbox.openLocally')}</span>
                    </button>
                  ) : null}
                  {previewFile.downloadUrl ? (
                    <button
                      type="button"
                      className="gwb-lightbox-action-btn"
                      data-testid="workbench-file-preview-download"
                      title={t('workbenchLightbox.downloadFile')}
                      onClick={() => triggerWorkbenchFileDownload(previewFile.downloadUrl, previewFile.filename)}
                    >
                      <Download size={13} />
                      <span>{t('workbenchLightbox.downloadFile')}</span>
                    </button>
                  ) : null}
                </>
              ) : undefined
            }
            onClose={() => setLightboxContent(null)}
          >
            {lightboxContent?.kind === 'trend' ? (
              <WorkbenchPageTrendCard chart={lightboxContent.payload as Parameters<typeof WorkbenchPageTrendCard>[0]['chart']} />
            ) : lightboxContent?.kind === 'collection' ? (
              <WorkbenchCollectionCard
                item={lightboxContent.payload as Parameters<typeof WorkbenchCollectionCard>[0]['item']}
                t={t}
                history={Boolean(previewHistory || lightboxContent.historical)}
                recovered={lightboxContent.recovered}
                turnId={lightboxContent.turnId}
                diagCopyAction={
                  lightboxContent.diagCode ? (
                    <WorkbenchDiagCopyButton
                      payload={lightboxContent.diagCode}
                      variant="debug"
                      onFailed={() => toast.open({ content: t('workbenchDiag.copyFailed'), variant: 'error' })}
                    />
                  ) : undefined
                }
              />
            ) : previewFile ? (
              <div className="gwb-lightbox-file-stage" data-testid="workbench-file-preview-stage">
                <FilePreview
                  key={previewFile.previewUrl}
                  artifact={{
                    id: `wb-preview:${previewFile.previewUrl}`,
                    name: previewFile.filename,
                    downloadUrl: previewFile.previewUrl,
                    size: previewFile.sizeBytes,
                  }}
                />
              </div>
            ) : null}
          </WorkbenchArtifactLightbox>
        );
      })()}

      <LibraryPickerModal
        open={libraryPickerOpen && libraryOverlayReady}
        onClose={() => setLibraryPickerOpen(false)}
        onConfirm={handleLibraryConfirm}
      />
    </>
  );
}
