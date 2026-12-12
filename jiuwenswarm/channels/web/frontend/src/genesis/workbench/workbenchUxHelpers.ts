/**
 * Pure presentation and state-gating helpers for Genesis WorkPal Workbench AI Drawer.
 * Keeps attachment upload copy/formatting and live execution visibility deterministic and testable.
 */

import type {
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchTurnOutcome,
} from './types';

export function resolveWorkbenchTurnOutcome(
  message: Pick<WorkbenchAssistantMessage, 'turnOutcome' | 'error' | 'errorCode'>,
): WorkbenchTurnOutcome {
  if (message.turnOutcome) return message.turnOutcome;
  if (message.errorCode === 'TURN_CANCELLED') return 'cancelled';
  return message.error ? 'failed' : 'completed';
}

const IMAGE_EXT_RE = /\.(png|jpe?g|webp|bmp|gif)$/i;
const PDF_EXT_RE = /\.pdf$/i;

export function isImageFilename(filename: string, mimeType?: string): boolean {
  const cleanMime = (mimeType || '').trim().toLowerCase();
  if (cleanMime.startsWith('image/')) return true;
  return IMAGE_EXT_RE.test((filename || '').trim());
}

export function isPdfFilename(filename: string, mimeType?: string): boolean {
  const cleanMime = (mimeType || '').trim().toLowerCase();
  if (cleanMime === 'application/pdf') return true;
  return PDF_EXT_RE.test((filename || '').trim());
}

export function extractFilenameFromPath(rawPath: string): string {
  const normalized = (rawPath || '').trim().replace(/\\/g, '/');
  if (!normalized) return '未命名文件';
  const parts = normalized.split('/').filter(Boolean);
  return parts[parts.length - 1] || '未命名文件';
}

export function formatAttachmentSize(bytes?: number): string {
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatAttachmentCharCount(chars?: number): string {
  if (!chars || !Number.isFinite(chars) || chars <= 0) return '';
  if (chars >= 1000) return `${(chars / 1000).toFixed(1)}k 字`;
  return `${Math.round(chars)} 字`;
}

export function resolvePendingAttachmentStatusText(
  item: Pick<WorkbenchPendingAttachment, 'status' | 'isImage' | 'isPdf' | 'source' | 'errorMessage'>,
  elapsedSec: number,
): string {
  if (item.status === 'error') {
    return item.errorMessage?.trim() || '解析失败';
  }
  if (item.status === 'reading') {
    return '读取文件中…';
  }
  const safeSec = Math.max(0, Math.floor(elapsedSec));
  const baseLabel = item.isPdf ? '解析文档中' : item.source === 'library' ? '载入文件中' : '解析文件中';
  return safeSec >= 2 ? `${baseLabel} · ${safeSec}s` : `${baseLabel}…`;
}

export function resolveReadyAttachmentMetaText(
  att: Pick<WorkbenchParsedAttachment, 'size_bytes' | 'char_count' | 'ocr_used'>,
): string {
  const parts: string[] = [];
  if (att.ocr_used) {
    parts.push('OCR 已识别');
  }
  const sizeText = formatAttachmentSize(att.size_bytes);
  if (sizeText) {
    parts.push(sizeText);
  }
  if (!att.ocr_used) {
    const charText = formatAttachmentCharCount(att.char_count);
    if (charText) parts.push(charText);
  }
  return parts.length > 0 ? parts.join(' · ') : '已就绪';
}

/**
 * Show the expanded multi-step automation timeline card ONLY when actual tool/page steps,
 * high-risk approval, explicit skill execution, or verified page activity is underway.
 * Pure chat / local-file turns use the lightweight thinking & live streaming view instead.
 */
export function shouldShowAutomationTimeline(
  run: WorkbenchAutomationRunState | null | undefined,
): boolean {
  if (!run || run.status === 'idle') return false;
  if (run.status === 'waiting_approval') return true;
  if (run.trace.length > 0) return true;
  if (run.timeline && run.timeline.length > 0) return true;
  if (run.explicitSkillName) return true;
  if (run.hasPageActivity === true) return true;
  return false;
}

/**
 * Show the top live bar over the embedded browser viewport only when the AI is actually
 * interacting with the page/approval flow, or when the drawer is collapsed/yielded so the user
 * retains visibility into a background turn.
 */
export function shouldShowEmbeddedLiveBar(
  run: WorkbenchAutomationRunState | null | undefined,
  options: { drawerVisible: boolean; drawerYielded: boolean },
): boolean {
  if (!run || run.status === 'idle') return false;
  if (run.status === 'waiting_approval') return true;
  if (run.hasPageActivity === true) return true;
  if (options.drawerYielded || !options.drawerVisible) return true;
  return false;
}

/**
 * Resolve an honest synthetic micro-step inside LiveAutomationCard when between real trace steps.
 * Never fabricates "读取当前页面结构与控件" for non-page turns.
 */
export function resolveActiveMicroStep(
  run: WorkbenchAutomationRunState,
): { title: string; detail: string } | null {
  if (run.status !== 'running') return null;
  if (run.trace.some((item) => item.status === 'running')) return null;
  if (run.timeline && run.timeline.some((item) => item.status === 'running')) return null;
  if ((run.streamingText || '').trim().length > 0) return null;

  if (run.explicitSkillName && run.trace.length === 0) {
    return {
      title: `准备执行技能「${run.explicitSkillName}」`,
      detail: '正在加载技能步骤与运行上下文',
    };
  }
  if (run.trace.length > 0) {
    return {
      title: '正在处理下一步',
      detail: '正在分析上一步执行结果',
    };
  }
  if (run.hasPageActivity) {
    return {
      title: run.currentLabel || '正在协同执行任务',
      detail: run.phaseDetail || '正在与应用中心页面协同处理',
    };
  }
  return null;
}

export function resolveThinkingStatusLabel(elapsedSec: number): string {
  if (elapsedSec >= 8) return '仍在深度处理中…';
  if (elapsedSec >= 3) return '正在思考与处理…';
  return '正在思考…';
}
