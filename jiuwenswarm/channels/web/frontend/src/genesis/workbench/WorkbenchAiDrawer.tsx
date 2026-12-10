import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUp,
  AtSign,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  Columns2,
  Copy,
  Eye,
  FolderOpen,
  History,
  Image as ImageIcon,
  Layers,
  Lock,
  Loader2,
  Maximize2,
  MessageSquare,
  MoreHorizontal,
  Paperclip,
  Pencil,
  Pin,
  Play,
  Plus,
  Puzzle,
  RefreshCw,
  Rocket,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import { LibraryPickerModal } from '../library/LibraryPickerModal';
import { FileIcon, resolveFileIconType } from '../../components/FileIcon';
import { MarkdownRenderer } from '../../components/MarkdownRenderer';
import { WorkbenchFileCard } from './WorkbenchFileCard';
import {
  SkillSavePreviewCard,
  type SkillSaveConfirmPayload,
} from './SkillSavePreviewCard';
import { WorkbenchSkillRunnerView } from './WorkbenchSkillRunnerView';
import { WorkbenchPageTrendCard } from './WorkbenchPageTrendCard';
import { WorkbenchReportHandoff } from './WorkbenchReportHandoff';
import { WorkbenchMentionMenu, type WorkbenchMentionItem } from './WorkbenchMentionMenu';
import { WorkbenchSlashMenu, type WorkbenchSlashMenuItem } from './WorkbenchSlashMenu';
import { CompletedSpanTimelineCard, LiveSpanTimelineCard, WorkbenchTurnStatus } from './WorkbenchSpanTimeline';
import { applyAtMentionSelection, filterMentionableTabs, findAtMentionTrigger } from './mentionUtils';
import { getApiBase } from '../../utils/env';
import {
  DEFAULT_WORKBENCH_BROWSER_SKILL_ID,
  DEFAULT_WORKBENCH_OFFICE_SKILL_ID,
  launchCapabilityHubForWorkbenchExpert,
} from './workbenchExpertBridge';
import type { LocalFilePick } from '../../features/workspace/localFilePicker';
import type {
  WorkbenchApp,
  WorkbenchAutomationRunState,
  WorkbenchCompiledSkill,
  WorkbenchDrawerTabMode,
  WorkbenchExecMode,
  WorkbenchExplicitSkillSelection,
  WorkbenchOpenTab,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchSkillDraft,
  WorkbenchSkillRefineProgress,
  WorkbenchSkillRefineStage,
  WorkbenchStepChannel,
  WorkbenchStepTraceItem,
  WorkbenchTurnOutcome,
} from './types';
import { resolveWorkbenchTraceDisplayChannel } from './stepChannel';
import {
  resolveActiveMicroStep,
  resolvePendingAttachmentStatusText,
  resolveWorkbenchTurnOutcome,
  resolveReadyAttachmentMetaText,
  resolveThinkingStatusLabel,
  shouldShowAutomationTimeline,
} from './workbenchUxHelpers';
import {
  isElectronWorkbenchAvailable,
  resolveEffectiveAgentId,
  resolveEffectiveExecMode,
  useWorkbenchStore,
  WORKBENCH_HISTORY_LIMIT,
} from './useWorkbenchStore';
import { prepareSkillCreatorHandoffApi, streamRefineAutomationSkillApi } from './workbenchApi';
import { toast } from '../../components/ui/Toast/toastStore';

interface WorkbenchAiDrawerProps {
  tab: WorkbenchOpenTab;
  app: WorkbenchApp | null;
  hidden?: boolean;
}

const DEFAULT_AGENT_ID = 'default-general';

function extractHostnameSafe(rawUrl?: string | null): string {
  const val = (rawUrl || '').trim();
  if (!val) return '';
  try {
    return new URL(val).hostname.trim().toLowerCase();
  } catch {
    return '';
  }
}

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
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall back to execCommand when clipboard API is restricted.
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
  defaultExpanded = false,
}: {
  steps: WorkbenchStepTraceItem[];
  outcome: WorkbenchTurnOutcome;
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
          <WorkbenchTurnStatus outcome={outcome} />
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

export function WorkbenchAiDrawer({ tab, app, hidden = false }: WorkbenchAiDrawerProps) {
  const { t } = useTranslation();
  const agents = useWorkbenchStore((s) => s.agents);
  const defaultExpertSkillIds = useWorkbenchStore((s) => s.defaultExpertSkillIds);
  const loadAgents = useWorkbenchStore((s) => s.loadAgents);
  const recordedSkills = useWorkbenchStore((s) => s.recordedSkills);
  const compiledSkills = useWorkbenchStore((s) => s.compiledSkills);
  const loadRecordedSkills = useWorkbenchStore((s) => s.loadRecordedSkills);
  const renameCompiledSkill = useWorkbenchStore((s) => s.renameCompiledSkill);
  const toggleCompiledSkillForChat = useWorkbenchStore((s) => s.toggleCompiledSkillForChat);
  const deleteCompiledSkill = useWorkbenchStore((s) => s.deleteCompiledSkill);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const aiDrawerWide = useWorkbenchStore((s) => s.aiDrawerWide);
  const aiDrawerLayoutMode = useWorkbenchStore((s) => s.aiDrawerLayoutMode);
  const aiDrawerWidth = useWorkbenchStore((s) => s.aiDrawerWidth);
  const aiDrawerAutoHide = useWorkbenchStore((s) => s.aiDrawerAutoHide);
  const aiDrawerAutoYieldOnRun = useWorkbenchStore((s) => s.aiDrawerAutoYieldOnRun);
  const toggleAiDrawerLayoutMode = useWorkbenchStore((s) => s.toggleAiDrawerLayoutMode);
  const setAiDrawerWidth = useWorkbenchStore((s) => s.setAiDrawerWidth);
  const resetAiDrawerWidth = useWorkbenchStore((s) => s.resetAiDrawerWidth);
  const toggleAiDrawerAutoHide = useWorkbenchStore((s) => s.toggleAiDrawerAutoHide);
  const setAiDrawerAutoHide = useWorkbenchStore((s) => s.setAiDrawerAutoHide);
  const toggleAiDrawerPeek = useWorkbenchStore((s) => s.toggleAiDrawerPeek);
  const setAiDrawerAutoYieldOnRun = useWorkbenchStore((s) => s.setAiDrawerAutoYieldOnRun);
  const setAiDrawerOpen = useWorkbenchStore((s) => s.setAiDrawerOpen);
  const [resizingWidth, setResizingWidth] = useState(false);
  const [showWidthBadge, setShowWidthBadge] = useState(false);
  const widthBadgeTimerRef = useRef<number | null>(null);
  const execMode = useWorkbenchStore((s) => resolveEffectiveExecMode(tab.tabId, app, s));
  const setTabExecMode = useWorkbenchStore((s) => s.setTabExecMode);
  const selectedAgentOverride = useWorkbenchStore((s) => s.selectedAgentByTab[tab.tabId]);
  const setTabAgent = useWorkbenchStore((s) => s.setTabAgent);
  const bindDefaultAgentForApp = useWorkbenchStore((s) => s.bindDefaultAgentForApp);
  const activeSessionId = useWorkbenchStore((s) => s.activeSessionIdByTab[tab.tabId] ?? null);
  const sessionHistory = useWorkbenchStore((s) => s.sessionHistoryByApp[tab.tabId] || []);
  const sessionHistoryLoading = useWorkbenchStore((s) => Boolean(s.sessionHistoryLoadingByApp[tab.tabId]));
  const sessionDetailLoading = useWorkbenchStore((s) => Boolean(s.sessionDetailLoadingByTab[tab.tabId]));
  const sessionDetailError = useWorkbenchStore((s) => s.sessionDetailErrorByTab[tab.tabId] ?? null);
  const previewHistory = useWorkbenchStore((s) => s.previewHistorySessionByTab[tab.tabId] ?? null);
  const loadAppSessionHistory = useWorkbenchStore((s) => s.loadAppSessionHistory);
  const selectAppSession = useWorkbenchStore((s) => s.selectAppSession);
  const clearHistoryPreview = useWorkbenchStore((s) => s.clearHistoryPreview);
  const clearSessionDetailError = useWorkbenchStore((s) => s.clearSessionDetailError);
  const startNewAppSession = useWorkbenchStore((s) => s.startNewAppSession);
  const deleteAppSession = useWorkbenchStore((s) => s.deleteAppSession);
  const messages = useWorkbenchStore((s) => s.messagesByTab[tab.tabId] || []);
  const hideAllEmbeddedViews = useWorkbenchStore((s) => s.hideAllEmbeddedViews);
  const attachments = useWorkbenchStore((s) => s.attachmentsByTab[tab.tabId] || []);
  const pendingAttachments = useWorkbenchStore((s) => s.pendingAttachmentsByTab[tab.tabId] || []);
  const attachmentPreviewUrlById = useWorkbenchStore((s) => s.attachmentPreviewUrlById);
  const undoAvailable = useWorkbenchStore((s) => Boolean(s.undoAvailableByTab[tab.tabId]));
  const analyzing = useWorkbenchStore((s) => Boolean(s.analyzingByTab[tab.tabId]));
  const automationRun = useWorkbenchStore((s) => s.automationRunByTab[tab.tabId] ?? null);
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const referencedTabIds = useWorkbenchStore((s) => s.referencedTabsByTab[tab.tabId] || []);
  const isRecording = useWorkbenchStore((s) => Boolean(s.recordingByTab[tab.tabId]));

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
  const startTabRecording = useWorkbenchStore((s) => s.startTabRecording);
  const stopTabRecording = useWorkbenchStore((s) => s.stopTabRecording);
  const saveCompiledSkillFromPreview = useWorkbenchStore((s) => s.saveCompiledSkillFromPreview);
  const escalateTabToFullTask = useWorkbenchStore((s) => s.escalateTabToFullTask);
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
  const [runnerSkillSlug, setRunnerSkillSlug] = useState<string | null>(null);
  const [drawerTabMode, setDrawerTabMode] = useState<WorkbenchDrawerTabMode>('chat');
  const [openPopover, setOpenPopover] = useState<'none' | 'agent' | 'guardrail' | 'more' | 'history'>('none');
  const [skillPreviewState, setSkillPreviewState] = useState<{
    sourceType: 'chat_trace' | 'recording';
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
  const [savingSkill, setSavingSkill] = useState(false);
  const [handoffSkillBusy, setHandoffSkillBusy] = useState(false);
  const refineAbortRef = useRef<AbortController | null>(null);
  const [renamingSlug, setRenamingSlug] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [confirmDeleteSlug, setConfirmDeleteSlug] = useState<string | null>(null);
  const [confirmDeleteSessionId, setConfirmDeleteSessionId] = useState<string | null>(null);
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
  const currentTabHost = useMemo(
    () => extractHostnameSafe(tab.url || app?.url),
    [tab.url, app?.url],
  );
  const totalSkillsCount = compiledSkills.length + recordedSkills.length;
  const { currentAppCompiledSkills, otherAppCompiledSkills, appMatchedSkillSlugs, activeChatCompiledSkills } =
    useMemo(() => {
      const appNameLower = currentAppName.trim().toLowerCase();
      const matched: WorkbenchCompiledSkill[] = [];
      const others: WorkbenchCompiledSkill[] = [];
      for (const sk of compiledSkills) {
        const byAppId = Boolean(app?.app_id && sk.app_id && sk.app_id === app.app_id);
        const skApp = (sk.app_name || '').trim().toLowerCase();
        const byName = Boolean(
          appNameLower && skApp && (skApp.includes(appNameLower) || appNameLower.includes(skApp)),
        );
        const skHost = extractHostnameSafe(sk.target_url);
        const byHost = Boolean(currentTabHost && skHost && currentTabHost === skHost);
        if (byAppId || byName || byHost) {
          matched.push(sk);
        } else {
          others.push(sk);
        }
      }
      return {
        currentAppCompiledSkills: matched,
        otherAppCompiledSkills: others,
        appMatchedSkillSlugs: matched.map((sk) => sk.slug),
        activeChatCompiledSkills: matched.filter((sk) => sk.enabled_for_chat !== false),
      };
    }, [app?.app_id, compiledSkills, currentAppName, currentTabHost]);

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
    void loadRecordedSkills();
  }, [loadAgents, loadRecordedSkills]);

  // Reset inline skill runner, slash & mention state when switching tabs, and hydrate latest history.
  useEffect(() => {
    setRunnerSkillSlug(null);
    setOpenPopover('none');
    setSlashMenuOpen(false);
    setSlashQuery('');
    setSlashTriggerStart(null);
    setMentionMenuOpen(false);
    setMentionQuery('');
    setMentionTriggerStart(null);
    setSelectedExplicitSkill(null);
    void loadAppSessionHistory(tab.tabId, { autoLoadLatest: true });
  }, [tab.tabId, loadAppSessionHistory]);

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

  const handleSend = async (overridePrompt?: string) => {
    const prompt = (overridePrompt ?? inputText).trim();
    const chosenSkill = overridePrompt ? null : selectedExplicitSkill;
    if ((!prompt && !chosenSkill) || analyzing) return;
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

    // M2 Rule A (0-Token Fast Lane): compiled skill selected with no extra free-text prompt.
    if (chosenSkill && chosenSkill.kind === 'compiled' && !prompt && attachments.length === 0) {
      setSelectedExplicitSkill(null);
      setRunnerSkillSlug(chosenSkill.slug);
      return;
    }

    setRunnerSkillSlug(null);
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
    await runAiAnalysis(tab.tabId, app, prompt, {
      explicitSkill: chosenSkill,
      mentionTabIds,
      mentionAppIds: Array.from(mentionAppIdSet),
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

  const handleSelectSlashSkill = (item: WorkbenchSlashMenuItem) => {
    setSelectedExplicitSkill(item);
    if (slashTriggerStart !== null) {
      const before = inputText.slice(0, slashTriggerStart);
      const afterSlash = inputText.slice(slashTriggerStart).replace(/^\/[^\s]*\s?/, '');
      setInputText(`${before}${afterSlash}`.trimStart());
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

  const handleExecModeToggle = (nextMode: WorkbenchExecMode) => {
    if (nextMode !== execMode) {
      setTabExecMode(tab.tabId, nextMode, app);
    }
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

  const runSkillRefineRequest = async (params: {
    sourceType: 'chat_trace' | 'recording';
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
      sourceType: params.sourceType,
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
          source_type: params.sourceType,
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
    sourceType: 'chat_trace' | 'recording';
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
      sourceType: params.sourceType,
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
      sourceType: skillPreviewState.sourceType,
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
        source_type: skillPreviewState.sourceType,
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

  const handleToggleRecord = async () => {
    setOpenPopover('none');
    if (!isRecording) {
      await startTabRecording(tab.tabId);
      return;
    }
    const stopped = await stopTabRecording(tab.tabId);
    if (stopped && stopped.steps.length > 0) {
      const rawSteps: Array<Record<string, unknown>> = [];
      for (const s of stopped.steps) {
        rawSteps.push({
          op: s.kind === 'input' ? 'fill' : s.kind,
          label: s.label,
          role: s.role || '',
          test_id: s.testId || '',
          css_hint: s.cssHint || '',
          aria_label: s.ariaLabel || '',
          text: s.text || '',
          href: s.href || '',
          container_text: s.containerText || '',
          value: s.valuePreview || '',
          url: s.frameUrl || '',
        });
      }
      await openSkillRefinePreview({
        sourceType: 'recording',
        sourceMessageId: null,
        userIntent: stopped.pageTitle ? `在「${stopped.pageTitle}」录制的操作流程` : '',
        pageTitle: stopped.pageTitle || tab.title || '',
        pageUrl: stopped.pageUrl || tab.url,
        steps: rawSteps,
      });
    }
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
          source_type: skillPreviewState.sourceType,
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
      [DEFAULT_WORKBENCH_BROWSER_SKILL_ID]: '工作台浏览器协同自动化',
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
    const compiled = compiledSkills.find((sk) => sk.slug === rawSkill);
    if (compiled) return compiled.name;
    const recorded = recordedSkills.find((sk) => sk.slug === rawSkill);
    if (recorded) return recorded.name;
    return rawSkill;
  };

  const activeAgentName =
    activeAgentId === DEFAULT_AGENT_ID
      ? '通用 AI 助手 · WorkPal'
      : activeAgent?.name || '通用 AI 助手 · WorkPal';

  const popoverAgentSkills = useMemo(() => {
    const liveSlugs = new Set(activeChatCompiledSkills.map((sk) => sk.slug));
    return (activeAgent?.skills || []).filter((skill) => !liveSlugs.has(skill)).slice(0, 4);
  }, [activeAgent?.skills, activeChatCompiledSkills]);

  const slashMenuItems = useMemo<WorkbenchSlashMenuItem[]>(() => {
    const list: WorkbenchSlashMenuItem[] = [];
    for (const sk of currentAppCompiledSkills) {
      list.push({
        slug: sk.slug,
        name: sk.display_name_zh || sk.name,
        description: sk.description_zh || sk.description || '',
        kind: 'compiled',
        app_name: sk.app_name,
        params_schema: sk.params_schema,
        group: 'current_app',
        badge: '确定性回放',
      });
    }
    const seenGeneral = new Set<string>(list.map((it) => it.slug));
    const generalSkills = activeAgent?.skills || [];
    for (const skillId of generalSkills) {
      if (!skillId || seenGeneral.has(skillId)) continue;
      seenGeneral.add(skillId);
      list.push({
        slug: skillId,
        name: resolveSkillDisplayName(skillId),
        description: `由当前助手「${activeAgentName}」装配的通用/办公技能`,
        kind: 'general',
        group: 'general',
        badge: '助手技能',
      });
    }
    for (const sk of otherAppCompiledSkills) {
      if (seenGeneral.has(sk.slug)) continue;
      list.push({
        slug: sk.slug,
        name: sk.display_name_zh || sk.name,
        description: sk.description_zh || sk.description || '',
        kind: 'compiled',
        app_name: sk.app_name,
        params_schema: sk.params_schema,
        group: 'other_app',
        badge: sk.app_name || '其他系统',
      });
    }
    for (const sk of recordedSkills) {
      if (seenGeneral.has(sk.slug)) continue;
      list.push({
        slug: sk.slug,
        name: sk.name,
        description: sk.description || '',
        kind: 'recorded',
        app_name: sk.app_name,
        group: 'other_app',
        badge: '录制技能',
      });
    }
    return list;
  }, [
    currentAppCompiledSkills,
    otherAppCompiledSkills,
    recordedSkills,
    activeAgent?.skills,
    activeAgentName,
  ]);

  const renderCompiledSkillCard = (sk: WorkbenchCompiledSkill, isMatchedCurrentApp: boolean) => {
    const isRenaming = renamingSlug === sk.slug;
    const isConfirmDel = confirmDeleteSlug === sk.slug;
    const enabledForChat = sk.enabled_for_chat !== false;
    const switchTitle = !enabledForChat
      ? '已关闭自动加入对话，点击开启以供助手自动调用'
      : isMatchedCurrentApp
        ? '已自动加入当前系统对话，点击关闭（仅保留手动运行）'
        : '已启用自动加入对应系统对话，点击关闭';

    return (
      <div
        key={`c-${sk.slug}`}
        className={`gwb-ai-skill-item${enabledForChat ? '' : ' gwb-ai-skill-item--muted'}`}
      >
        <div className="gwb-ai-skill-item__head">
          {isRenaming ? (
            <div className="gwb-ai-skill-rename-row">
              <input
                className="gwb-input gwb-input--xs"
                value={renameDraft}
                autoFocus
                onChange={(e) => setRenameDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && renameDraft.trim()) {
                    void renameCompiledSkill(sk.slug, renameDraft).then((ok) => {
                      if (ok) setRenamingSlug(null);
                    });
                  } else if (e.key === 'Escape') {
                    setRenamingSlug(null);
                  }
                }}
              />
              <button
                type="button"
                className="gwb-btn-primary gwb-btn-sm"
                disabled={!renameDraft.trim()}
                onClick={() => {
                  void renameCompiledSkill(sk.slug, renameDraft).then((ok) => {
                    if (ok) setRenamingSlug(null);
                  });
                }}
              >
                保存
              </button>
              <button
                type="button"
                className="gwb-icon-btn"
                aria-label="取消重命名"
                onClick={() => setRenamingSlug(null)}
              >
                <X size={12} />
              </button>
            </div>
          ) : (
            <>
              <div className="gwb-ai-skill-item__title">
                <Zap size={13} className="gwb-ai-skill-item__icon" />
                <span className="gwb-ai-skill-item__name">{sk.name}</span>
              </div>
              <div className="gwb-ai-skill-item__head-right">
                <div className="gwb-ai-skill-item__tools">
                  <button
                    type="button"
                    className="gwb-icon-btn gwb-icon-btn--xs"
                    title="重命名技能"
                    onClick={() => {
                      setConfirmDeleteSlug(null);
                      setRenamingSlug(sk.slug);
                      setRenameDraft(sk.name);
                    }}
                  >
                    <Pencil size={11} />
                  </button>
                  <button
                    type="button"
                    className="gwb-icon-btn gwb-icon-btn--xs"
                    title="删除技能"
                    onClick={() => {
                      setRenamingSlug(null);
                      setConfirmDeleteSlug(isConfirmDel ? null : sk.slug);
                    }}
                  >
                    <Trash2 size={11} />
                  </button>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={enabledForChat}
                  aria-label={`${enabledForChat ? '关闭' : '开启'}「${sk.name}」自动加入对话`}
                  title={switchTitle}
                  className={`gwb-mini-switch${enabledForChat ? ' gwb-mini-switch--on' : ''}`}
                  onClick={() => void toggleCompiledSkillForChat(sk.slug, !enabledForChat)}
                >
                  <span className="gwb-mini-switch__thumb" />
                </button>
              </div>
            </>
          )}
        </div>

        {isConfirmDel ? (
          <div className="gwb-ai-skill-confirm-del">
            <span>确认删除该技能？</span>
            <div className="gwb-ai-plan-actions">
              <button
                type="button"
                className="gwb-btn-danger-sm"
                onClick={() => {
                  setConfirmDeleteSlug(null);
                  void deleteCompiledSkill(sk.slug);
                }}
              >
                确认删除
              </button>
              <button
                type="button"
                className="gwb-btn-secondary gwb-btn-sm"
                onClick={() => setConfirmDeleteSlug(null)}
              >
                取消
              </button>
            </div>
          </div>
        ) : null}

        <div className="gwb-ai-skill-item__meta">
          <span>{sk.app_name || '通用系统'}</span>
          <span>· {sk.step_count} 步</span>
          {sk.has_transform_script ? <span>· 含报表导出</span> : null}
          {enabledForChat && isMatchedCurrentApp ? (
            <span className="gwb-ai-skill-status gwb-ai-skill-status--active" title="已自动附加到当前系统对话上下文">
              <span className="gwb-ai-skill-status__dot" />
              对话已生效
            </span>
          ) : !enabledForChat ? (
            <span className="gwb-ai-skill-status gwb-ai-skill-status--off" title="不会自动附加到对话，仍可点击运行或组装专属助手">
              仅手动运行
            </span>
          ) : null}
        </div>
        {sk.description ? (
          <div className="gwb-ai-skill-item__desc">{sk.description}</div>
        ) : null}
        <div className="gwb-ai-skill-item__actions">
          <button
            type="button"
            className="gwb-btn-secondary gwb-btn-sm"
            onClick={() => openCapabilityHubExpertCreator(sk.slug)}
          >
            组装专属助手
          </button>
          <button
            type="button"
            className="gwb-btn-primary gwb-btn-sm"
            onClick={() => setRunnerSkillSlug(sk.slug)}
          >
            <Play size={11} />
            运行技能
          </button>
        </div>
      </div>
    );
  };

  const flashWidthBadge = () => {
    setShowWidthBadge(true);
    if (widthBadgeTimerRef.current !== null) {
      window.clearTimeout(widthBadgeTimerRef.current);
    }
    widthBadgeTimerRef.current = window.setTimeout(() => {
      setShowWidthBadge(false);
      widthBadgeTimerRef.current = null;
    }, 800);
  };

  useEffect(() => {
    return () => {
      if (widthBadgeTimerRef.current !== null) {
        window.clearTimeout(widthBadgeTimerRef.current);
      }
    };
  }, []);

  const handleResizeMouseDown = (event: React.MouseEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = aiDrawerWidth;
    setResizingWidth(true);
    setShowWidthBadge(true);
    if (widthBadgeTimerRef.current !== null) {
      window.clearTimeout(widthBadgeTimerRef.current);
      widthBadgeTimerRef.current = null;
    }

    const onMouseMove = (moveEvent: MouseEvent) => {
      const delta = startX - moveEvent.clientX;
      setAiDrawerWidth(startWidth + delta);
    };

    const onMouseUp = () => {
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
      setResizingWidth(false);
      flashWidthBadge();
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  };

  const isOverlayMode = aiDrawerLayoutMode === 'overlay';

  return (
    <>
      <aside
        ref={drawerRef}
        className={`gwb-ai-drawer${isOverlayMode ? ' gwb-ai-drawer--overlay' : ' gwb-ai-drawer--split'}${aiDrawerWide ? ' gwb-ai-drawer--wide' : ''}${dragActive ? ' gwb-ai-drawer--drag' : ''}${hidden ? ' gwb-ai-drawer--hidden' : ''}`}
        style={aiDrawerWide ? undefined : { width: `${aiDrawerWidth}px` }}
        aria-label="工作台 AI 助手"
        aria-hidden={hidden || undefined}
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
        {/* Left-edge continuous width resize sash (340~560px, double-click resets to 390px) */}
        <div
          className={`gwb-ai-drawer__resizer${resizingWidth ? ' gwb-ai-drawer__resizer--active' : ''}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调节 AI 助手宽度，双击恢复默认 390px"
          title="左右拖动调节宽度（340~560px），双击恢复 390px"
          onMouseDown={handleResizeMouseDown}
          onDoubleClick={() => {
            resetAiDrawerWidth();
            flashWidthBadge();
          }}
        />

        {dragActive ? (
          <div className="gwb-ai-drop-mask">
            <Paperclip size={26} />
            <div className="gwb-ai-drop-mask__title">松开即可载入文件</div>
            <div className="gwb-ai-drop-mask__sub">支持 PDF / DOCX / XLSX / CSV / TXT / MD / JSON / 图片（最大 8MB）</div>
          </div>
        ) : null}

        {/* Slim Single-Row Top Header */}
        <div className="gwb-ai-drawer__head gwb-ai-drawer__head--slim">
          <div className="gwb-ai-drawer__brand">
            <span className="gwb-ai-drawer__spark">
              <Sparkles size={12} />
            </span>
            <span className="gwb-ai-drawer__title">AI 助手</span>
            <span
              className={`gwb-ai-status-dot${cdpTargetId ? ' gwb-ai-status-dot--live' : ''}`}
              title={cdpTooltip}
              aria-label={cdpTooltip}
            />
            {showWidthBadge ? (
              <span className="gwb-ai-width-badge">{aiDrawerWidth}px</span>
            ) : null}
          </div>

          <div className="gwb-ai-drawer__head-actions">
            {/* Compact Guardrail Shield Trigger */}
            <div className="gwb-popover-anchor gwb-popover-anchor--head" data-gwb-popover="true">
              <button
                type="button"
                className={`gwb-icon-btn${openPopover === 'guardrail' ? ' gwb-icon-btn--active' : ''}`}
                title={
                  execMode === 'guided_auto'
                    ? '安全护栏已开启（点击查看保护详情）'
                    : '只读护栏已开启（点击查看保护详情）'
                }
                onClick={() => setOpenPopover((p) => (p === 'guardrail' ? 'none' : 'guardrail'))}
              >
                <ShieldCheck size={14} />
              </button>
              {openPopover === 'guardrail' ? (
                <div className="gwb-ai-popover gwb-ai-popover--guardrail">
                  <div className="gwb-ai-popover__head">
                    <ShieldCheck size={13} />
                    <span>{execMode === 'guided_auto' ? '协同安全护栏已开启' : '只读安全护栏已开启'}</span>
                  </div>
                  <div className="gwb-ai-popover__list">
                    <div className="gwb-ai-popover__item">
                      <Lock size={12} />
                      <span>密码与口令字段自动脱敏，绝不读取或回传</span>
                    </div>
                    {execMode === 'guided_auto' ? (
                      <div className="gwb-ai-popover__item gwb-ai-popover__item--amber">
                        <ShieldAlert size={12} />
                        <span>提交、审批、付款与删除等高危动作强制拦截，交由人工确认</span>
                      </div>
                    ) : (
                      <div className="gwb-ai-popover__item">
                        <Eye size={12} />
                        <span>物理禁用页面点击与表单写入，仅安全阅读并给建议</span>
                      </div>
                    )}
                    <div className="gwb-ai-popover__item">
                      <Square size={11} />
                      <span>自动化运行期间按 Esc 可随时急停并收回页面控制权</span>
                    </div>
                  </div>
                  {activeChatCompiledSkills.length > 0 || popoverAgentSkills.length > 0 ? (
                    <div className="gwb-ai-popover__skills">
                      {activeChatCompiledSkills.slice(0, 4).map((sk) => (
                        <span
                          key={`live-${sk.slug}`}
                          className="gwb-ai-cap-chip gwb-ai-cap-chip--live"
                          title={`本系统已自动生效技能：${sk.name}`}
                        >
                          <Zap size={10} />
                          {sk.name}
                        </span>
                      ))}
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

            {/* Ghost Peek (Overlay mode only) */}
            {isOverlayMode ? (
              <button
                type="button"
                className="gwb-icon-btn"
                title="透视背后业务页面（长按 Alt 键亦可瞬时透视）"
                onClick={toggleAiDrawerPeek}
              >
                <Eye size={14} />
              </button>
            ) : null}

            {/* Auto-Hide / Pin Toggle (Overlay mode only) */}
            {isOverlayMode ? (
              <button
                type="button"
                className={`gwb-icon-btn${aiDrawerAutoHide ? ' gwb-icon-btn--active' : ''}`}
                title={
                  aiDrawerAutoHide
                    ? '当前：点击左侧页面自动收起（点击切换为钉住）'
                    : '当前：已钉住（点击开启失焦自动收起）'
                }
                onClick={toggleAiDrawerAutoHide}
              >
                <Pin size={13} />
              </button>
            ) : null}

            {/* Overlay vs Split Layout Mode Switch */}
            <button
              type="button"
              className={`gwb-icon-btn${!isOverlayMode ? ' gwb-icon-btn--active' : ''}`}
              title={
                isOverlayMode
                  ? '当前：浮层覆盖（不挤压页面）· 点击切换并排分屏'
                  : '当前：并排分屏 · 点击切回浮层覆盖（不挤压页面）'
              }
              onClick={toggleAiDrawerLayoutMode}
            >
              {isOverlayMode ? <Columns2 size={14} /> : <Layers size={14} />}
            </button>

            {/* Calm Neutral Record Button (Red only when actively recording) */}
            <button
              type="button"
              className={`gwb-ai-record-btn gwb-ai-record-btn--compact${isRecording ? ' gwb-ai-record-btn--live' : ''}`}
              title={isRecording ? '停止录制并沉淀为可复用技能' : '录制跨页操作并沉淀为可复用技能'}
              onClick={() => void handleToggleRecord()}
            >
              {isRecording ? <Square size={9} fill="currentColor" /> : <Circle size={9} />}
              <span>{isRecording ? '停止' : '录制'}</span>
            </button>

            {/* More Actions Popover (Auto-Yield / Escalate / Clear) */}
            <div className="gwb-popover-anchor" data-gwb-popover="true">
              <button
                type="button"
                className={`gwb-icon-btn${openPopover === 'more' ? ' gwb-icon-btn--active' : ''}`}
                title="更多操作"
                onClick={() => setOpenPopover((p) => (p === 'more' ? 'none' : 'more'))}
              >
                <MoreHorizontal size={15} />
              </button>
              {openPopover === 'more' ? (
                <div className="gwb-ai-popover gwb-ai-popover--menu">
                  <button
                    type="button"
                    className="gwb-ai-menu-item"
                    onClick={() => {
                      setAiDrawerAutoYieldOnRun(!aiDrawerAutoYieldOnRun);
                      setOpenPopover('none');
                    }}
                  >
                    <Eye size={13} />
                    <span>执行时自动避让页面</span>
                    {aiDrawerAutoYieldOnRun ? <Check size={13} className="gwb-ai-menu-item__check" /> : null}
                  </button>
                  <button
                    type="button"
                    className="gwb-ai-menu-item"
                    onClick={() => {
                      setOpenPopover('none');
                      escalateTabToFullTask(tab.tabId, app);
                    }}
                  >
                    <Rocket size={13} />
                    <span>升级为完整多智能体任务</span>
                  </button>
                  <button
                    type="button"
                    className="gwb-ai-menu-item"
                    disabled={messages.length === 0}
                    onClick={() => {
                      setOpenPopover('none');
                      clearTabMessages(tab.tabId);
                    }}
                  >
                    <Trash2 size={13} />
                    <span>清空当前页对话</span>
                  </button>
                </div>
              ) : null}
            </div>

            <button
              type="button"
              className="gwb-icon-btn"
              title="收起 AI 助手（快捷键 Alt+K）"
              onClick={() => setAiDrawerOpen(false)}
            >
              <X size={15} />
            </button>
          </div>
        </div>

        {isOverlayMode && aiDrawerAutoHide ? (
          <div className="gwb-ai-autohide-bar" role="status">
            <span>失焦自动收起已开启：点击左侧页面即自动滑回右缘</span>
            <button
              type="button"
              className="gwb-ai-autohide-bar__btn"
              onClick={() => setAiDrawerAutoHide(false)}
            >
              钉住
            </button>
          </div>
        ) : null}

        {/* Inline Zero-Occlusion Skill Runner View */}
        {runnerSkillSlug ? (
          <WorkbenchSkillRunnerView
            slug={runnerSkillSlug}
            tabId={tab.tabId}
            appName={currentAppName}
            onBack={() => setRunnerSkillSlug(null)}
            onHandoverToAi={(prompt) => {
              setRunnerSkillSlug(null);
              setDrawerTabMode('chat');
              if (execMode !== 'guided_auto') {
                setTabExecMode(tab.tabId, 'guided_auto', app);
              }
              void handleSend(prompt);
            }}
          />
        ) : (
          <>
            {/* Compact Agent Selector + Clean Underline View Tabs */}
            <div className="gwb-ai-subbar">
              <div className="gwb-popover-anchor gwb-ai-agent-anchor" data-gwb-popover="true">
                <button
                  type="button"
                  className={`gwb-ai-agent-trigger${openPopover === 'agent' ? ' gwb-ai-agent-trigger--open' : ''}`}
                  aria-label="选择协作智能体"
                  aria-expanded={openPopover === 'agent'}
                  onClick={() => setOpenPopover((p) => (p === 'agent' ? 'none' : 'agent'))}
                >
                  <Bot size={14} className="gwb-ai-agent-row__icon" />
                  <span className="gwb-ai-agent-trigger__name">{activeAgentName}</span>
                  {isBoundDefault ? <span className="gwb-ai-default-tag">默认</span> : null}
                  <ChevronDown size={13} className="gwb-ai-agent-trigger__caret" />
                </button>

                {openPopover === 'agent' ? (
                  <div className="gwb-ai-popover gwb-ai-popover--agent">
                    <div className="gwb-ai-agent-menu-scroll">
                      <div className="gwb-ai-agent-menu-group">
                        <button
                          type="button"
                          className={`gwb-ai-agent-option${activeAgentId === DEFAULT_AGENT_ID ? ' gwb-ai-agent-option--active' : ''}`}
                          disabled={analyzing}
                          onClick={() => {
                            setTabAgent(tab.tabId, DEFAULT_AGENT_ID);
                            setOpenPopover('none');
                          }}
                        >
                          <span className="gwb-ai-agent-option__name">通用 AI 助手 · WorkPal</span>
                          <span className="gwb-ai-agent-option__right">
                            {(boundDefaultAgentId || DEFAULT_AGENT_ID) === DEFAULT_AGENT_ID && app ? (
                              <span className="gwb-ai-default-tag">默认</span>
                            ) : null}
                            {activeAgentId === DEFAULT_AGENT_ID ? <Check size={13} /> : null}
                          </span>
                        </button>
                      </div>

                      {agentGroups.map((group) => (
                        <div key={group.label} className="gwb-ai-agent-menu-group">
                          <div className="gwb-ai-agent-menu-label">{group.label}</div>
                          {group.items.map((agentItem) => {
                            const selected = activeAgentId === agentItem.agent_id;
                            const isDefault = Boolean(app && boundDefaultAgentId === agentItem.agent_id);
                            return (
                              <div
                                key={agentItem.agent_id}
                                className={`gwb-ai-agent-option-row${selected ? ' gwb-ai-agent-option-row--active' : ''}`}
                              >
                                <button
                                  type="button"
                                  className={`gwb-ai-agent-option${selected ? ' gwb-ai-agent-option--active' : ''}`}
                                  disabled={analyzing}
                                  onClick={() => {
                                    setTabAgent(tab.tabId, agentItem.agent_id);
                                    setOpenPopover('none');
                                  }}
                                >
                                  <span className="gwb-ai-agent-option__name">{agentItem.name}</span>
                                  <span className="gwb-ai-agent-option__right">
                                    {isDefault ? <span className="gwb-ai-default-tag">默认</span> : null}
                                    {selected ? <Check size={13} /> : null}
                                  </span>
                                </button>
                                {agentItem.editable ? (
                                  <button
                                    type="button"
                                    className="gwb-ai-agent-edit-btn"
                                    title={`在能力中心编辑「${agentItem.name}」`}
                                    aria-label={`编辑 ${agentItem.name}`}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setOpenPopover('none');
                                      openCapabilityHubExpertEditor(agentItem.agent_id);
                                    }}
                                  >
                                    <Pencil size={11} />
                                  </button>
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      ))}
                    </div>

                    <div className="gwb-ai-agent-menu-foot">
                      {app && !isBoundDefault ? (
                        <button
                          type="button"
                          className="gwb-ai-menu-item"
                          onClick={() => {
                            void bindDefaultAgentForApp(app, activeAgentId);
                            setOpenPopover('none');
                          }}
                        >
                          <Pin size={13} />
                          <span>设为「{app.name}」默认助手</span>
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="gwb-ai-menu-item gwb-ai-menu-item--accent"
                        onClick={() => {
                          setOpenPopover('none');
                          openCapabilityHubExpertCreator(null);
                        }}
                      >
                        <Plus size={13} />
                        <span>创建本系统专属助手</span>
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>

              <div className="gwb-ai-view-tabs-bar">
                <div className="gwb-ai-view-tabs" role="tablist" aria-label="AI 助手视图">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTabMode === 'chat'}
                    className={`gwb-ai-view-tab${drawerTabMode === 'chat' ? ' gwb-ai-view-tab--active' : ''}`}
                    onClick={() => setDrawerTabMode('chat')}
                  >
                    <MessageSquare size={12} />
                    <span>对话</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTabMode === 'skills'}
                    className={`gwb-ai-view-tab${drawerTabMode === 'skills' ? ' gwb-ai-view-tab--active' : ''}`}
                    onClick={() => {
                      setDrawerTabMode('skills');
                      void loadRecordedSkills();
                    }}
                  >
                    <Layers size={12} />
                    <span>技能</span>
                    {totalSkillsCount > 0 ? <span className="gwb-ai-view-tab__count">{totalSkillsCount}</span> : null}
                  </button>
                </div>

                <div className="gwb-ai-history-controls" data-gwb-popover="true">
                  <button
                    type="button"
                    className={`gwb-ai-history-btn${openPopover === 'history' ? ' is-open' : ''}`}
                    title={`查看「${currentAppName}」最近 ${WORKBENCH_HISTORY_LIMIT} 条聊天记录与文件`}
                    aria-expanded={openPopover === 'history'}
                    data-testid="workbench-history-toggle"
                    onClick={() => {
                      const nextOpen = openPopover === 'history' ? 'none' : 'history';
                      setOpenPopover(nextOpen);
                      if (nextOpen === 'history') {
                        void loadAppSessionHistory(tab.tabId, { autoLoadLatest: false });
                      }
                    }}
                  >
                    <History size={12} />
                    <span>历史</span>
                    {sessionHistory.length > 0 ? (
                      <span className="gwb-ai-history-btn__count">
                        {sessionHistory.length}/{WORKBENCH_HISTORY_LIMIT}
                      </span>
                    ) : null}
                  </button>
                  <button
                    type="button"
                    className="gwb-ai-history-btn"
                    title="开启新对话（当前记录自动保留在历史中）"
                    disabled={analyzing}
                    data-testid="workbench-new-session-btn"
                    onClick={() => {
                      setOpenPopover('none');
                      setDrawerTabMode('chat');
                      startNewAppSession(tab.tabId);
                    }}
                  >
                    <Plus size={12} />
                    <span>新对话</span>
                  </button>

                  {openPopover === 'history' ? (
                    <div className="gwb-ai-history-popover" role="dialog" aria-label="系统历史聊天记录" data-testid="workbench-history-popover">
                      <div className="gwb-ai-history-popover__head">
                        <span className="gwb-ai-history-popover__title">「{currentAppName}」聊天记录</span>
                        <span className="gwb-ai-history-popover__limit">
                          {analyzing
                            ? '运行中点击可预览历史'
                            : `保留最近 ${WORKBENCH_HISTORY_LIMIT} 条及文件`}
                        </span>
                      </div>
                      {sessionHistoryLoading && sessionHistory.length === 0 ? (
                        <div className="gwb-ai-history-popover__empty">
                          <Loader2 size={13} className="gwb-spin" />
                          <span>正在加载历史记录…</span>
                        </div>
                      ) : sessionHistory.length === 0 ? (
                        <div className="gwb-ai-history-popover__empty">
                          暂无历史记录，发送对话后将自动保留最近 {WORKBENCH_HISTORY_LIMIT} 条及对应文件。
                        </div>
                      ) : (
                        <div className="gwb-ai-history-list">
                          {sessionHistory.map((item) => {
                            const isPreviewing = previewHistory?.session.wb_session_id === item.wb_session_id;
                            const isCurrent = !previewHistory && activeSessionId === item.wb_session_id;
                            const totalFiles =
                              (item.attachment_count || 0) +
                              (item.artifact_count || 0) +
                              (item.screenshot_count || 0);
                            return (
                              <div
                                key={item.wb_session_id}
                                className={`gwb-ai-history-item${isCurrent || isPreviewing ? ' is-active' : ''}`}
                              >
                                <button
                                  type="button"
                                  className="gwb-ai-history-item__main"
                                  onClick={() => {
                                    setOpenPopover('none');
                                    setDrawerTabMode('chat');
                                    void selectAppSession(tab.tabId, item.wb_session_id);
                                  }}
                                >
                                  <div className="gwb-ai-history-item__row">
                                    <span className="gwb-ai-history-item__title">{item.title || '工作台协同记录'}</span>
                                    <span className="gwb-ai-history-item__time">
                                      {formatRelativeSessionTime(item.updated_at)}
                                    </span>
                                  </div>
                                  <div className="gwb-ai-history-item__meta">
                                    {isPreviewing ? (
                                      <span className="gwb-ai-history-item__status">预览中</span>
                                    ) : isCurrent ? (
                                      <span className="gwb-ai-history-item__status">当前</span>
                                    ) : null}
                                    <span>{item.message_count} 条消息</span>
                                    {totalFiles > 0 ? (
                                      <span className="gwb-ai-history-item__tag">
                                        <Paperclip size={10} />
                                        {totalFiles} 文件
                                      </span>
                                    ) : null}
                                    {item.referenced_apps && item.referenced_apps.length > 0 ? (
                                      <span className="gwb-ai-history-item__tag">
                                        @{item.referenced_apps.map((r) => r.title).join('、')}
                                      </span>
                                    ) : null}
                                  </div>
                                </button>
                                {deletingSessionIds[item.wb_session_id] ? (
                                  <span className="gwb-ai-history-item__deleting" role="status">
                                    <Loader2 size={12} className="gwb-spin" />
                                    <span>删除中…</span>
                                  </span>
                                ) : confirmDeleteSessionId === item.wb_session_id ? (
                                  <span className="gwb-ai-history-item__confirm" role="alertdialog" aria-label="确认删除">
                                    <button
                                      type="button"
                                      className="gwb-ai-history-item__confirm-yes"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        setConfirmDeleteSessionId(null);
                                        void deleteAppSession(tab.tabId, item.wb_session_id);
                                      }}
                                    >
                                      确认删除
                                    </button>
                                    <button
                                      type="button"
                                      className="gwb-ai-history-item__confirm-no"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        setConfirmDeleteSessionId(null);
                                      }}
                                    >
                                      取消
                                    </button>
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    className="gwb-ai-history-item__del"
                                    title="删除该条记录及对应文件"
                                    aria-label={`删除「${item.title || '历史记录'}」`}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setConfirmDeleteSessionId(item.wb_session_id);
                                    }}
                                  >
                                    <Trash2 size={12} />
                                  </button>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              </div>
            </div>

            {/* Unified Skill Precipitation & Recording Preview Modal */}
            {skillPreviewState ? (
              <SkillSavePreviewCard
                open={skillPreviewState.modalVisible}
                appName={currentAppName}
                sourceType={skillPreviewState.sourceType}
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
                existingAppSkills={currentAppCompiledSkills}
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
            {otherOpenedTabs.length > 0 && drawerTabMode !== 'skills' ? (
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

            {drawerTabMode !== 'skills' ? (
              <WorkbenchReportHandoff
                key={tab.tabId}
                artifacts={messages.flatMap((message) => message.artifacts || [])}
                hideWorkbench={hideAllEmbeddedViews}
              />
            ) : null}

            {/* One-click Undo Banner */}
            {undoAvailable && drawerTabMode !== 'skills' ? (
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

            {/* Skills Panel View */}
            {drawerTabMode === 'skills' ? (
              <div className="gwb-ai-messages">
                <div className="gwb-ai-skills-panel">
                  <div className="gwb-ai-skills-panel__head">
                    <span>已沉淀技能</span>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      onClick={() => void handleToggleRecord()}
                    >
                      {isRecording ? '停止录制' : '+ 录制新技能'}
                    </button>
                  </div>
                  {compiledSkills.length === 0 && recordedSkills.length === 0 ? (
                    <div className="gwb-ai-skills-empty">
                      暂无已沉淀的工作台技能。在对话中跑通一次流程后可一键沉淀，或点击顶栏「录制」示范操作直接生成。
                    </div>
                  ) : (
                    <div className="gwb-ai-skills-list">
                      {currentAppCompiledSkills.map((sk) => renderCompiledSkillCard(sk, true))}
                      {currentAppCompiledSkills.length > 0 && otherAppCompiledSkills.length > 0 ? (
                        <div className="gwb-ai-skills-divider">
                          <span>其他系统技能</span>
                        </div>
                      ) : null}
                      {otherAppCompiledSkills.map((sk) => renderCompiledSkillCard(sk, false))}
                      {recordedSkills.map((sk) => (
                        <div key={sk.slug} className="gwb-ai-skill-item">
                          <div className="gwb-ai-skill-item__title">
                            <Layers size={13} className="gwb-ai-skill-item__icon" />
                            <span>{sk.name}</span>
                          </div>
                          <div className="gwb-ai-skill-item__meta">
                            <span>{sk.app_name || '通用系统'}</span>
                            <span>· {sk.step_count} 步</span>
                          </div>
                          {sk.description ? (
                            <div className="gwb-ai-skill-item__desc">{sk.description}</div>
                          ) : null}
                          <div className="gwb-ai-skill-item__actions">
                            <button
                              type="button"
                              className="gwb-btn-primary gwb-btn-sm"
                              onClick={() => {
                                if (execMode !== 'guided_auto') {
                                  setTabExecMode(tab.tabId, 'guided_auto', app);
                                }
                                setDrawerTabMode('chat');
                                void handleSend(`请按照已沉淀技能「${sk.name}」的步骤要求，在当前页面协同执行该流程。`);
                              }}
                            >
                              <Play size={11} />
                              协同运行
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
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
                          正在查看历史：{previewHistory.session.title || '工作台协同记录'}
                        </span>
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

                {sessionDetailLoading ? (
                  <div className="gwb-ai-history-status-bar" role="status">
                    <Loader2 size={13} className="gwb-spin" />
                    <span>正在加载历史聊天记录…</span>
                  </div>
                ) : null}

                {sessionDetailError ? (
                  <div className="gwb-ai-history-status-bar gwb-ai-history-status-bar--error" role="alert">
                    <AlertTriangle size={13} />
                    <span>{sessionDetailError}</span>
                    <button
                      type="button"
                      className="gwb-icon-btn gwb-icon-btn--xs"
                      aria-label="关闭提示"
                      onClick={() => clearSessionDetailError(tab.tabId)}
                    >
                      <X size={12} />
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

                {(previewHistory ? previewHistory.messages : messages).map((msg) => {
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
                      <div key={msg.id} className="gwb-ai-msg-user-group">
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
                                    title={`点击打开「${att.filename}」`}
                                    onClick={() => {
                                      if (att.local_path && window.jiuwenDesktop?.openLocalFile) {
                                        void window.jiuwenDesktop.openLocalFile(att.local_path);
                                      } else if (att.download_url) {
                                        window.open(resolveSessionMediaUrl(att.download_url), '_blank', 'noopener,noreferrer');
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

                          <div className="gwb-ai-msg__text">{msg.content}</div>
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
                    );
                  }

                  const turnOutcome = resolveWorkbenchTurnOutcome(msg);
                  return (
                  <div
                    key={msg.id}
                    className={`gwb-ai-msg gwb-ai-msg--${msg.role}${turnOutcome === 'failed' ? ' gwb-ai-msg--error' : ''}`}
                  >
                    <div className="gwb-ai-msg__meta">
                      <span className="gwb-ai-inline-label">
                        <span>{msg.agentName || 'AI 助手'}</span>
                        {msg.usedVisualFallback ? (
                          <span className="gwb-ai-vision-tag" title="本次回答自动结合了页面视觉识别">
                            <Eye size={10} />
                            视觉辅助
                          </span>
                        ) : null}
                      </span>
                      <span className="gwb-ai-msg__meta-right">
                        {msg.modelUsed ? <span className="gwb-ai-msg__model">{msg.modelUsed}</span> : null}
                        {msg.content ? (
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
                              title={`点击打开「${att.filename}」`}
                              onClick={() => {
                                if (att.local_path && window.jiuwenDesktop?.openLocalFile) {
                                  void window.jiuwenDesktop.openLocalFile(att.local_path);
                                } else if (att.download_url) {
                                  window.open(resolveSessionMediaUrl(att.download_url), '_blank', 'noopener,noreferrer');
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

                    {msg.timeline && msg.timeline.length > 0 ? (
                      <CompletedSpanTimelineCard spans={msg.timeline} outcome={turnOutcome} />
                    ) : msg.stepTrace && msg.stepTrace.length > 0 ? (
                      <StepTraceCard steps={msg.stepTrace} outcome={turnOutcome} />
                    ) : null}

                    {msg.role === 'assistant' ? (
                      <MarkdownRenderer
                        content={msg.content}
                        className="gwb-ai-msg__markdown chat-markdown"
                        testId="workbench-ai-msg-markdown"
                      />
                    ) : (
                      <div className="gwb-ai-msg__text">{msg.content}</div>
                    )}
                    {msg.pageTrend ? <WorkbenchPageTrendCard chart={msg.pageTrend} /> : null}
                    {msg.analysisCharts?.map(({ datasetId, chart }) => (
                      <WorkbenchPageTrendCard key={datasetId} chart={chart} />
                    ))}

                    {/* Delivered Generic Office / Script Artifacts (M3: PPTX/DOCX/PDF/XLSX) */}
                    {/* Delivered Generic Office / Script Artifacts (Unified Library-Style File Cards) */}
                    {msg.artifacts && msg.artifacts.length > 0 ? (
                      <div className="gwb-ai-generic-artifacts">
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
                            canArchive={art.can_archive !== false}
                            onHandoffToTaskSpace={() =>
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
                                alt={shot.title || '工作台页面截图'}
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
                          msg.excelArtifact.source_channel === 'api'
                            ? `精准抓取 · ${msg.excelArtifact.summary.total_records}条`
                            : `页面提取 · ${msg.excelArtifact.pages_fetched}页`
                        }
                        badgeVariant={msg.excelArtifact.source_channel}
                        appName={currentAppName}
                        canArchive={true}
                        onHandoffToTaskSpace={() => handoffArtifactToTaskSpace(msg.excelArtifact!, currentAppName)}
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

                    {/* Chat-to-Skill Conversion Bar */}
                    {msg.role === 'assistant' &&
                    turnOutcome === 'completed' &&
                    (msg.canCompileSkill === true ||
                      Boolean(msg.compiledSkillSlug) ||
                      (msg.stepTrace && msg.stepTrace.length > 0) ||
                      Boolean(msg.excelArtifact) ||
                      (msg.artifacts && msg.artifacts.length > 0)) ? (
                      <div className="gwb-ai-skillize-bar" data-testid="workbench-ai-skill-save">
                        {msg.compiledSkillSlug ? (
                          <div className="gwb-ai-skillize-done">
                            <span className="gwb-ai-inline-label">
                              <CheckCircle2 size={13} />
                              已沉淀为可复用技能
                            </span>
                            <button
                              type="button"
                              className="gwb-btn-secondary gwb-btn-sm"
                              onClick={() => openCapabilityHubExpertCreator(msg.compiledSkillSlug || null)}
                            >
                              <Bot size={12} />
                              组装专属助手
                            </button>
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
                              const currentMsgs = previewHistory ? previewHistory.messages : messages;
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
                                sourceType: 'chat_trace',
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
                            {msg.stepTrace && msg.stepTrace.length > 0
                              ? `将本次 ${msg.stepTrace.length} 步沉淀为标准技能`
                              : '将本轮流程沉淀为标准技能'}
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

                        <div className="gwb-ai-plan-list">
                          {msg.fillPlan.map((item) => (
                            <div key={item.field_id} className="gwb-ai-plan-row">
                              <div className="gwb-ai-plan-row__label">{item.label}</div>
                              <div className="gwb-ai-plan-row__val">{item.value}</div>
                              <div className="gwb-ai-plan-row__src">来源：{item.source_reason}</div>
                            </div>
                          ))}
                        </div>

                        {msg.requiresHumanSubmit ? (
                          <div className="gwb-ai-guard-note">
                            <ShieldAlert size={13} />
                            <span>已启用高危提交拦截：AI 仅负责填报并高亮表单，最终提交/审批请由您复核后手动点击。</span>
                          </div>
                        ) : null}

                        <div className="gwb-ai-plan-actions">
                          <button
                            type="button"
                            className="gwb-btn-primary gwb-btn-sm"
                            data-testid="workbench-apply-fill-plan"
                            disabled={analyzing}
                            onClick={() => void applyFillPlanToTab(tab.tabId, app, msg.id, msg.fillPlan || [])}
                          >
                            <Zap size={13} />
                            {msg.fillAppliedCount != null ? '重新高亮填入' : '一键填入左侧表单'}
                          </button>
                          {undoAvailable ? (
                            <button
                              type="button"
                              className="gwb-btn-secondary gwb-btn-sm"
                              onClick={() => void undoTabLastFill(tab.tabId, app)}
                            >
                              <RotateCcw size={12} />
                              一键撤销
                            </button>
                          ) : null}
                        </div>
                      </div>
                    ) : null}
                  </div>
                  );
                })}

                {/* Live Turn Feedback: automation timeline only on real page/tool steps; otherwise lightweight thinking & streaming */}
                {!previewHistory && automationRun && automationRun.status !== 'idle' ? (
                  <>
                    {shouldShowAutomationTimeline(automationRun) ? (
                      (automationRun.timeline && automationRun.timeline.length > 0) || automationRun.trace.length === 0 ? (
                        <LiveSpanTimelineCard
                          run={automationRun}
                          tabUrl={tab.url}
                          onAbort={() => abortTabAutomation(tab.tabId)}
                          onResolveApproval={(decision) => void resolveTabApproval(tab.tabId, decision)}
                        />
                      ) : (
                        <LiveAutomationCard
                          run={automationRun}
                          tabUrl={tab.url}
                          onAbort={() => abortTabAutomation(tab.tabId)}
                          onResolveApproval={(decision) => void resolveTabApproval(tab.tabId, decision)}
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
            <div className="gwb-ai-composer" data-gwb-mention-zone="true">
              <WorkbenchSlashMenu
                open={slashMenuOpen}
                query={slashQuery}
                items={slashMenuItems}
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
                        aria-label="取消选定技能"
                        onClick={() => setSelectedExplicitSkill(null)}
                      >
                        <X size={11} />
                      </button>
                    </span>
                    {selectedExplicitSkill.params_schema && selectedExplicitSkill.params_schema.length > 0 ? (
                      <span className="gwb-ai-explicit-skill-hint">
                        可补充参数：{selectedExplicitSkill.params_schema.map((p) => p.label).join('、')}
                      </span>
                    ) : selectedExplicitSkill.kind === 'compiled' ? (
                      <span className="gwb-ai-explicit-skill-hint">直接回车快速回放，或输入补充要求协同执行</span>
                    ) : null}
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
                    selectedExplicitSkill
                      ? `补充参数或要求（留空直接运行「${selectedExplicitSkill.name}」）…`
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
                      title="显式选择技能执行（快捷键：输入 /）"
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
                      {currentAppCompiledSkills.length > 0 ? (
                        <span className="gwb-ai-ghost-tool__badge">{currentAppCompiledSkills.length}</span>
                      ) : null}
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
                    {/* Execution Permission Switcher right beside Send */}
                    <div className="gwb-ai-exec-pill" role="radiogroup" aria-label="AI 执行权限模式">
                      <button
                        type="button"
                        role="radio"
                        aria-checked={execMode === 'read_only'}
                        disabled={analyzing}
                        className={`gwb-ai-exec-pill__btn${execMode === 'read_only' ? ' gwb-ai-exec-pill__btn--readonly' : ''}`}
                        title="仅查看：物理禁用点击与写入，仅安全阅读并回答"
                        onClick={() => handleExecModeToggle('read_only')}
                      >
                        <Eye size={11} />
                        <span>仅查看</span>
                      </button>
                      <button
                        type="button"
                        role="radio"
                        aria-checked={execMode === 'guided_auto'}
                        disabled={analyzing}
                        className={`gwb-ai-exec-pill__btn${execMode === 'guided_auto' ? ' gwb-ai-exec-pill__btn--auto' : ''}`}
                        title="协同操作：AI 可自主点击导航、取数与预填表单（高危操作强制确认）"
                        onClick={() => handleExecModeToggle('guided_auto')}
                      >
                        <Zap size={11} />
                        <span>协同</span>
                      </button>
                    </div>

                    <button
                      type="button"
                      className="gwb-ai-send-btn"
                      data-testid="workbench-send-btn"
                      disabled={analyzing || hasUploadingAttachments || (!inputText.trim() && !selectedExplicitSkill)}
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
          </>
        )}
      </aside>

      <LibraryPickerModal
        open={libraryPickerOpen && libraryOverlayReady}
        onClose={() => setLibraryPickerOpen(false)}
        onConfirm={handleLibraryConfirm}
      />
    </>
  );
}
