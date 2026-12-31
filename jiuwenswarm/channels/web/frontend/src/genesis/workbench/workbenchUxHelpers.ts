/**
 * Pure presentation and state-gating helpers for Genesis WorkPal Workbench AI Drawer.
 * Keeps attachment upload copy/formatting and live execution visibility deterministic and testable.
 */

import type {
  WorkbenchAssistantMessage,
  WorkbenchAutomationRunState,
  WorkbenchNavMenuOption,
  WorkbenchParsedAttachment,
  WorkbenchPendingAttachment,
  WorkbenchTabChoiceOption,
  WorkbenchTurnOutcome,
  WorkbenchTurnRecovery,
} from './types';

type CollectionCoverage = NonNullable<WorkbenchAssistantMessage['collections']>[number]['coverage'];

export function mergeCollectionCoverage(previous: CollectionCoverage, incoming: CollectionCoverage): CollectionCoverage {
  // Only keep preview content for a repeated receipt with the same verdict.
  if (previous.preview && !incoming.preview && incoming.status === previous.status &&
      incoming.reason === previous.reason && !incoming.issues?.length && !incoming.issue &&
      incoming.reason === 'CALCULATION_UNVERIFIED') {
    return { ...incoming, preview: previous.preview, unit: previous.unit, total: previous.total, metric: previous.metric };
  }
  return incoming;
}

export function resolveWorkbenchTurnOutcome(
  message: Pick<WorkbenchAssistantMessage, 'turnOutcome' | 'error' | 'errorCode'>,
): WorkbenchTurnOutcome {
  if (message.turnOutcome) return message.turnOutcome;
  if (message.errorCode === 'TURN_CANCELLED') return 'cancelled';
  return message.error ? 'failed' : 'reply';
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

export type WorkbenchStageRailKey = 'prepare' | 'plan' | 'execute' | 'deliver';

export interface WorkbenchStageRailState {
  segments: readonly WorkbenchStageRailKey[];
  activeIndex: number;
}

const STAGE_RAIL_SEGMENTS: readonly WorkbenchStageRailKey[] = ['prepare', 'plan', 'execute', 'deliver'];

const STAGE_ID_TO_RAIL_INDEX: Record<string, number> = {
  preparing: 0,
  planning: 1,
  navigating: 2,
  discovering: 2,
  binding: 2,
  collecting: 2,
  analyzing: 3,
  delivering: 3,
};

const DATA_PIPELINE_STAGE_IDS = new Set(['binding', 'collecting', 'analyzing', 'delivering']);

/**
 * Show the 4-segment data-pipeline macro rail ONLY when a turn has genuinely entered
 * structured data binding, collection, analysis, or delivery — never for initial thinking,
 * external web browsing, or free interactive actions.
 */
export function shouldShowLiveStageRail(
  spans: ReadonlyArray<{ kind: string; stageId?: string; status?: string }> | undefined,
): boolean {
  if (!spans || spans.length === 0) return false;
  return spans.some(
    (span) => span.kind === 'stage' && Boolean(span.stageId) && DATA_PIPELINE_STAGE_IDS.has(span.stageId!),
  );
}

/**
 * Map observed chronological execution spans to a 4-segment macro progress rail
 * (prepare -> plan -> execute -> deliver) so users always see where a long turn stands.
 */
export function resolveLiveStageRail(
  spans: ReadonlyArray<{ kind: string; stageId?: string; status?: string }> | undefined,
): WorkbenchStageRailState {
  if (!spans || spans.length === 0) {
    return { segments: STAGE_RAIL_SEGMENTS, activeIndex: 0 };
  }
  let highestIndex = 0;
  let runningIndex: number | null = null;
  for (const span of spans) {
    if (span.kind === 'stage' && span.stageId && span.stageId in STAGE_ID_TO_RAIL_INDEX) {
      const idx = STAGE_ID_TO_RAIL_INDEX[span.stageId];
      if (idx > highestIndex) highestIndex = idx;
      if (span.status === 'running') runningIndex = idx;
    } else if (span.kind === 'tool') {
      if (highestIndex < 2) highestIndex = 2;
      if (span.status === 'running' && runningIndex === null) runningIndex = 2;
    }
  }
  return {
    segments: STAGE_RAIL_SEGMENTS,
    activeIndex: runningIndex !== null ? runningIndex : highestIndex,
  };
}

export type WorkbenchReviewNoticeLevel = 'caution' | 'subtle';

export type WorkbenchReviewNoticeReason =
  | 'incomplete_turn'
  | 'partial_coverage'
  | 'visual_extract'
  | 'ui_table_extract'
  | 'form_written'
  | 'data_deliverable'
  | 'numeric_summary';

export interface WorkbenchReviewNotice {
  level: WorkbenchReviewNoticeLevel;
  primaryReason: WorkbenchReviewNoticeReason;
  reasons: WorkbenchReviewNoticeReason[];
  partialCoverage?: {
    capturedRows: number;
    expectedRows?: number;
  };
}

const WRITE_STEP_TYPE_RE =
  /^(?:fill|select|type|input|browser_fill|browser_select|browser_type|apply_fill_plan|fill_form)$/i;
const WRITE_TOOL_NAME_RE =
  /(?:^|_)(?:fill|select|type|input|fill_form|apply_fill_plan|set_field|edit_record|update_record)(?:$|_)/i;
const UI_TABLE_EXTRACT_CHANNELS = new Set(['ui_pagination', 'url_pagination', 'visible_table', 'ui']);
const CURRENCY_VALUE_RE = /(?:¥|￥|RMB|CNY|USD|\$)\s*\d[\d,]*(?:\.\d+)?/i;
const MONETARY_UNIT_RE = /\d[\d,]*(?:\.\d+)?\s*(?:万元|亿元|元|美元|港元|欧元)/;
const AGGREGATE_METRIC_RE =
  /(?:合计|总计|小计|总额|总金额|净额|税额|余额|应付|应收|同比|环比|增长率|毛利率|净利率|占比|汇总|统计结果|共计|均值|平均)[^\n。！？!?]{0,16}\d[\d,]*(?:\.\d+)?/;
const QUANT_TABLE_HEADER_RE =
  /(?:金额|数量|单价|合计|总计|占比|比例|税额|费用|收入|支出|成本|利润|条数|笔数|人数|均值|同比|环比|amount|total|sum|count|rate|ratio|price|cost|revenue)/i;

function hasKeyNumericSummary(content: string): boolean {
  const trimmed = (content || '').trim();
  if (trimmed.length < 16) return false;
  if (CURRENCY_VALUE_RE.test(trimmed)) return true;
  if (MONETARY_UNIT_RE.test(trimmed)) return true;
  if (AGGREGATE_METRIC_RE.test(trimmed)) return true;

  // Detect Markdown summary tables that contain quantitative headers and numeric rows.
  const tableLines = trimmed
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.startsWith('|') && line.endsWith('|'));
  if (tableLines.length >= 4 && QUANT_TABLE_HEADER_RE.test(tableLines[0])) {
    const numericRows = tableLines.slice(2).filter((row) => /\d/.test(row));
    if (numericRows.length >= 2) return true;
  }
  return false;
}

/**
 * Determine whether a completed assistant message warrants an inline human-review notice.
 * Returns null for ordinary chat, navigation, failed/cancelled turns, or already-guarded
 * fill plans so users never suffer from alert fatigue.
 */
export function resolveWorkbenchReviewNotice(
  message: Pick<
    WorkbenchAssistantMessage,
    | 'role'
    | 'content'
    | 'turnOutcome'
    | 'historyVerification'
    | 'historyExecution'
    | 'error'
    | 'errorCode'
    | 'usedVisualFallback'
    | 'fillPlan'
    | 'fillAppliedCount'
    | 'requiresHumanSubmit'
    | 'stepTrace'
    | 'timeline'
    | 'pageTrend'
    | 'analysisCharts'
    | 'collections'
    | 'excelArtifact'
    | 'artifacts'
  >,
): WorkbenchReviewNotice | null {
  if (message.role !== 'assistant') return null;

  const outcome = resolveWorkbenchTurnOutcome(message);
  if (outcome === 'failed' || outcome === 'cancelled' || outcome === 'blocked') return null;

  const charts = [
    ...(message.pageTrend ? [message.pageTrend] : []),
    ...(message.analysisCharts || []).map((entry) => entry.chart),
  ];

  const hasContent = Boolean((message.content || '').trim());
  const hasStructuredDeliverable =
    Boolean(message.excelArtifact) ||
    Boolean(message.artifacts && message.artifacts.some((a) => ['excel', 'docx', 'pptx', 'pdf'].includes(a.kind))) ||
    charts.length > 0 || Boolean(message.collections?.length);
  const hasFillPlan = Boolean(message.fillPlan && message.fillPlan.length > 0);

  if (!hasContent && !hasStructuredDeliverable && !hasFillPlan) return null;

  // Tier 1 (Caution): remaining coverage and extraction risks. Recovered tool attempts stay in the trace.
  const cautionReasons: WorkbenchReviewNoticeReason[] = [];
  let partialCoverage: WorkbenchReviewNotice['partialCoverage'];

  const isEndedHistory = message.historyVerification === 'unknown' && message.historyExecution === 'ended';
  if (outcome === 'incomplete' && !isEndedHistory) {
    cautionReasons.push('incomplete_turn');
  }

  const partialChart = charts.find((chart) => chart.coverage?.status === 'partial');
  if (partialChart?.coverage) {
    cautionReasons.push('partial_coverage');
    partialCoverage = {
      capturedRows: partialChart.coverage.capturedRows,
      expectedRows: partialChart.coverage.expectedRows,
    };
  } else {
    const partialCollection = message.collections?.find((entry) => entry.coverage?.status === 'partial');
    if (partialCollection?.coverage && typeof partialCollection.coverage.captured_rows === 'number') {
      cautionReasons.push('partial_coverage');
      partialCoverage = {
        capturedRows: partialCollection.coverage.captured_rows,
        ...(typeof partialCollection.coverage.expected_rows === 'number'
          ? { expectedRows: partialCollection.coverage.expected_rows }
          : {}),
      };
    }
  }

  const usedVision =
    message.usedVisualFallback === true ||
    charts.some((chart) => chart.coverage?.channel === 'vision_extract') ||
    Boolean(message.collections?.some((entry) => entry.coverage?.channel === 'vision_extract'));
  if (usedVision) {
    cautionReasons.push('visual_extract');
  }

  const usedUiTableExtract =
    message.excelArtifact?.source_channel === 'ui' ||
    charts.some((chart) => UI_TABLE_EXTRACT_CHANNELS.has(chart.coverage?.channel || '')) ||
    Boolean(message.collections?.some((entry) => UI_TABLE_EXTRACT_CHANNELS.has(entry.coverage?.channel || '')));
  if (usedUiTableExtract) {
    cautionReasons.push('ui_table_extract');
  }

  const hasFillPlanCardNotice = Boolean(
    hasFillPlan && (message.requiresHumanSubmit || (message.fillAppliedCount != null && message.fillAppliedCount > 0)),
  );
  const hasCompletedWriteStep =
    Boolean(message.stepTrace?.some((step) => step.status === 'done' && WRITE_STEP_TYPE_RE.test(step.type || ''))) ||
    Boolean(
      message.timeline?.some(
        (span) => span.kind === 'tool' && span.status === 'done' && WRITE_TOOL_NAME_RE.test(span.toolName || ''),
      ),
    );
  const hasUnguardedWriteStep = hasCompletedWriteStep && !hasFillPlanCardNotice;

  if (cautionReasons.length > 0) {
    return {
      level: 'caution',
      primaryReason: cautionReasons[0],
      reasons: cautionReasons.slice(0, 2),
      ...(partialCoverage ? { partialCoverage } : {}),
    };
  }

  // Tier 2 (Caution): data deliverables, form writes, or key numeric summaries all warrant a clear amber review notice.
  // Prioritize data deliverables over incidental write steps (e.g. login/filter typing during data collection).
  if (hasStructuredDeliverable) {
    return {
      level: 'caution',
      primaryReason: 'data_deliverable',
      reasons: hasUnguardedWriteStep ? ['data_deliverable', 'form_written'] : ['data_deliverable'],
    };
  }

  if (hasUnguardedWriteStep) {
    return {
      level: 'caution',
      primaryReason: 'form_written',
      reasons: ['form_written'],
    };
  }

  if (!hasFillPlan && hasKeyNumericSummary(message.content || '')) {
    return {
      level: 'caution',
      primaryReason: 'numeric_summary',
      reasons: ['numeric_summary'],
    };
  }

  return null;
}

const VALID_RECOVERY_ACTIONS = new Set<WorkbenchTurnRecovery['action']>([
  'continue_on_current_page',
  'resume_collection',
  'switch_guided_mode',
  'edit_prompt',
  'retry',
  'choose_menu',
  'confirm_menu',
  'choose_tab',
]);

const EXTRA_HINT_DETAIL_KEYS = new Set([
  'workbenchPlan.clarify',
  'workbenchPlan.clarifyCancelled',
  'workbenchPlan.clarifyInvalidated',
  'workbenchPlan.clarifyConsumed',
  'workbenchPlan.clarifySourceChanged',
  'workbenchPlan.policyBlocked',
  'workbenchPlan.navigationRequired',
  'workbenchPlan.navigationBlocked',
  'workbenchPlan.identityChanged',
  'workbenchPlan.chooseMenu',
  'workbenchPlan.confirmMenu',
  'workbenchPlan.ambiguousTab',
  'workbenchPlan.tabUnavailable',
  'workbenchPlan.sourceNotFound',
  'workbenchPlan.sourceMultiple',
  'workbenchPlan.sourceFieldUnresolved',
  'workbenchPlan.sourceMissing',
]);

const RESUME_TICKET_ID_RE = /^ctrt_[a-f0-9]{24}$/;
const RESUME_DATASET_ID_RE = /^ds_[a-f0-9]{32}$/;

export function collectionResumeOptions(
  recovery: WorkbenchTurnRecovery,
  contextTabId: string,
  tabs: readonly { tabId: string }[],
) {
  const { target_tab_id: target, resume_dataset_id: dataset } = recovery;
  if (recovery.action !== 'resume_collection' || !dataset || !RESUME_DATASET_ID_RE.test(dataset)) return null;
  if (!target || !tabs.some((item) => item.tabId === target)) return null;
  // Keep the owning session on the original tab and reference the live source separately.
  return {
    resumeOnCurrentPage: true,
    resumeDatasetId: dataset,
    mentionTabIds: target === contextTabId ? [] : [target],
  };
}

const RESUME_TICKET_ALLOWED_ACTIONS = new Set<WorkbenchTurnRecovery['action']>([
  'choose_menu',
  'confirm_menu',
  'continue_on_current_page',
]);

/**
 * Parse a ``turn.incomplete`` SSE ``recovery`` object into a validated ``WorkbenchTurnRecovery``.
 * Pure helper shared by the runtime store and unit tests so new recovery actions cannot silently drop.
 */
export function parseWorkbenchTurnRecovery(rawRec: unknown): WorkbenchTurnRecovery | undefined {
  if (!rawRec || typeof rawRec !== 'object' || Array.isArray(rawRec)) return undefined;
  const rec = rawRec as Record<string, unknown>;
  const action = String(rec.action || '') as WorkbenchTurnRecovery['action'];
  if (!VALID_RECOVERY_ACTIONS.has(action)) return undefined;

  const parseMenuOptions = (rawList: unknown): WorkbenchNavMenuOption[] =>
    Array.isArray(rawList)
      ? rawList
          .filter(
            (item): item is Record<string, unknown> =>
              Boolean(
                item &&
                  typeof item === 'object' &&
                  typeof (item as Record<string, unknown>).id === 'string' &&
                  typeof (item as Record<string, unknown>).label === 'string',
              ),
          )
          .slice(0, 12)
          .map((item) => ({
            id: String(item.id),
            label: String(item.label),
            ...(Array.isArray(item.path)
              ? { path: item.path.filter((p): p is string => typeof p === 'string').slice(0, 4) }
              : {}),
          }))
      : [];

  const parseTabOptions = (rawList: unknown): WorkbenchTabChoiceOption[] =>
    Array.isArray(rawList)
      ? rawList
          .filter(
            (item): item is Record<string, unknown> =>
              Boolean(
                item &&
                  typeof item === 'object' &&
                  typeof (item as Record<string, unknown>).id === 'string' &&
                  typeof (item as Record<string, unknown>).app_id === 'string' &&
                  typeof (item as Record<string, unknown>).title === 'string',
              ),
          )
          .slice(0, 12)
          .map((item) => ({
            id: String(item.id),
            app_id: String(item.app_id),
            app_name: typeof item.app_name === 'string' ? item.app_name : String(item.app_id),
            title: String(item.title),
            url_path: typeof item.url_path === 'string' ? item.url_path : '',
          }))
      : [];

  const parsedOptions = parseMenuOptions(rec.options);
  const parsedAlternatives = parseMenuOptions(rec.alternatives);
  const parsedTabOptions = parseTabOptions(rec.tab_options);
  const rawResumeTicket =
    typeof rec.resume_ticket_id === 'string' &&
    RESUME_TICKET_ALLOWED_ACTIONS.has(action) &&
    RESUME_TICKET_ID_RE.test(rec.resume_ticket_id)
      ? rec.resume_ticket_id
      : undefined;
  const rawResumeDataset =
    action === 'resume_collection' &&
    typeof rec.resume_dataset_id === 'string' &&
    RESUME_DATASET_ID_RE.test(rec.resume_dataset_id)
      ? rec.resume_dataset_id
      : undefined;
  const capturedPages =
    typeof rec.captured_pages === 'number' && Number.isInteger(rec.captured_pages) && rec.captured_pages >= 1
      ? rec.captured_pages
      : undefined;
  const capturedRows =
    typeof rec.captured_rows === 'number' && Number.isInteger(rec.captured_rows) && rec.captured_rows >= 1
      ? rec.captured_rows
      : undefined;
  const expectedRows =
    typeof rec.expected_rows === 'number' && Number.isInteger(rec.expected_rows) && rec.expected_rows >= 1
      ? rec.expected_rows
      : undefined;

  const rawQuickOptions = Array.isArray(rec.quick_options) ? rec.quick_options : [];
  const quickOptions: string[] = [];
  const seenQuick = new Set<string>();
  for (const rawOpt of rawQuickOptions) {
    if (typeof rawOpt !== 'string') continue;
    const cleaned = rawOpt.replace(/\s+/g, ' ').trim().slice(0, 120);
    if (!cleaned || seenQuick.has(cleaned)) continue;
    seenQuick.add(cleaned);
    quickOptions.push(cleaned);
    if (quickOptions.length >= 4) break;
  }

  return {
    action,
    ...(typeof rec.question_key === 'string' && rec.question_key ? { question_key: rec.question_key } : {}),
    ...(typeof rec.nav_token === 'string' && rec.nav_token ? { nav_token: rec.nav_token } : {}),
    ...(parsedOptions.length > 0 ? { options: parsedOptions } : {}),
    ...(parsedAlternatives.length > 0 ? { alternatives: parsedAlternatives } : {}),
    ...(Array.isArray(rec.target_menu)
      ? { target_menu: rec.target_menu.filter((v): v is string => typeof v === 'string').slice(0, 5) }
      : {}),
    ...(typeof rec.original_prompt === 'string' ? { original_prompt: rec.original_prompt } : {}),
    ...(typeof rec.blocked_url === 'string' ? { blocked_url: rec.blocked_url } : {}),
    ...(typeof rec.target_tab_id === 'string' && rec.target_tab_id ? { target_tab_id: rec.target_tab_id } : {}),
    ...(typeof rec.target_app_id === 'string' && rec.target_app_id ? { target_app_id: rec.target_app_id } : {}),
    ...(typeof rec.target_app_name === 'string' && rec.target_app_name ? { target_app_name: rec.target_app_name } : {}),
    ...(typeof rec.tab_token === 'string' && rec.tab_token ? { tab_token: rec.tab_token } : {}),
    ...(parsedTabOptions.length > 0 ? { tab_options: parsedTabOptions } : {}),
    ...(quickOptions.length > 0 ? { quick_options: quickOptions } : {}),
    ...(rawResumeTicket ? { resume_ticket_id: rawResumeTicket } : {}),
    ...(rawResumeDataset ? { resume_dataset_id: rawResumeDataset } : {}),
    ...(capturedPages !== undefined ? { captured_pages: capturedPages } : {}),
    ...(capturedRows !== undefined ? { captured_rows: capturedRows } : {}),
    ...(expectedRows !== undefined ? { expected_rows: expectedRows } : {}),
  };
}

const CLARIFICATION_QID_RE = /^q_[0-9a-f]{16,32}$/;
const CLARIFICATION_OID_RE = /^o_[0-9a-f]{12,32}$/;

/**
 * Parse a ``turn.incomplete`` SSE ``clarification`` object into a validated ``WorkbenchFieldClarification``.
 */
export function parseWorkbenchFieldClarification(
  raw: unknown,
): import('./types').WorkbenchFieldClarification | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const obj = raw as Record<string, unknown>;
  const qid = typeof obj.question_id === 'string' ? obj.question_id.trim() : '';
  if (!CLARIFICATION_QID_RE.test(qid)) return undefined;
  const rawOptions = Array.isArray(obj.options) ? obj.options : [];
  const options = rawOptions
    .filter(
      (item): item is Record<string, unknown> =>
        Boolean(
          item &&
            typeof item === 'object' &&
            typeof (item as Record<string, unknown>).option_id === 'string' &&
            CLARIFICATION_OID_RE.test(String((item as Record<string, unknown>).option_id)) &&
            typeof (item as Record<string, unknown>).label === 'string' &&
            String((item as Record<string, unknown>).label).trim().length > 0,
        ),
    )
    .slice(0, 6)
    .map((item) => ({
      option_id: String(item.option_id),
      label: String(item.label).trim(),
    }));
  if (options.length < 2) return undefined;
  return {
    question_id: qid,
    kind: typeof obj.kind === 'string' && obj.kind ? obj.kind : 'metric_field',
    ...(typeof obj.question === 'string' && obj.question.trim() ? { question: obj.question.trim() } : {}),
    ...(typeof obj.expires_at === 'string' && obj.expires_at.trim() ? { expires_at: obj.expires_at.trim() } : {}),
    options,
  };
}

export function shouldAppendRecoveryExtraHint(detailKey: unknown): boolean {
  return typeof detailKey === 'string' && EXTRA_HINT_DETAIL_KEYS.has(detailKey);
}

/**
 * Match Electron ``isCompatiblePinnedOrigin`` semantics for temporary sandbox tabs:
 * same host ignoring optional ``www.`` prefix, same effective port (or http:80 -> https:443 upgrade),
 * and no https -> http downgrade.
 */
export function isCompatibleTabOrigin(targetUrl: string, pinnedOrCurrentUrl: string): boolean {
  if (!targetUrl || !pinnedOrCurrentUrl) return false;
  try {
    const target = new URL(targetUrl);
    const pinned = new URL(pinnedOrCurrentUrl);
    if (!['http:', 'https:'].includes(target.protocol) || !['http:', 'https:'].includes(pinned.protocol)) {
      return false;
    }
    if (target.origin === pinned.origin) return true;
    if (target.protocol === 'http:' && pinned.protocol === 'https:') return false;
    const targetPort = target.port || (target.protocol === 'https:' ? '443' : '80');
    const pinnedPort = pinned.port || (pinned.protocol === 'https:' ? '443' : '80');
    const defaultPortUpgrade =
      target.protocol === 'https:' && pinned.protocol === 'http:' && targetPort === '443' && pinnedPort === '80';
    if (targetPort !== pinnedPort && !defaultPortUpgrade) return false;
    const stripWww = (host: string) => (host.startsWith('www.') ? host.slice(4) : host);
    return stripWww(target.hostname.toLowerCase()) === stripWww(pinned.hostname.toLowerCase());
  } catch {
    return false;
  }
}
