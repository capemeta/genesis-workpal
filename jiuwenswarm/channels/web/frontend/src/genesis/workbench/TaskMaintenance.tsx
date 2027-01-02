/**
 * 3-Zone Surgical Automation Flow Studio mounted as a top-level Capability Hub tab (#workflows).
 *
 * Keeps full compatibility with P5.10 TaskEditor / Definition v2 contracts while adding:
 * - Left rail: open business apps selector, flow & teaching note catalog, honest 3-path creation modal;
 * - Center stage: visual execution step spine, embedded TaskEditor, collapsible 44px verification dock;
 * - Right contextual inspector: selected step properties, bound data sources, read-only Definition v2 JSON;
 * - Bidirectional links: pin flow revision directly into an editable App Assistant, or jump to business page.
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BatchHistory, BatchRecovery, UnknownOutcome } from './BatchRecovery';
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Code2,
  Columns2,
  Crosshair,
  Download,
  ExternalLink,
  Eye,
  FileSpreadsheet,
  GitBranch,
  Hand,
  Layers,
  MoreHorizontal,
  MousePointerClick,
  PanelLeft,
  Pin,
  PinOff,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Store,
  Table2,
  Target,
  Trash2,
  Workflow,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../components/ui';
import { ConfirmDialog } from '../components';
import { fetchAssistantDetail, fetchAssistantsList, saveAssistantDraftApi } from './assistants/assistantsApi';
import { resolveLocalized, sanitizeKebabKey } from './assistants/assistantUxHelpers';
import type { AssistantSummary, CapabilityItem } from './assistants/types';
import type { ElectronWorkbenchPickTargetResult, RecordedControlHint, TargetLocatorStrategy } from '../../types/electron';
import {
  isElectronWorkbenchAvailable,
  resolveEffectiveAgentId,
  resolveEffectiveExecMode,
  useWorkbenchStore,
} from './useWorkbenchStore';
import {
  automationExtractedExportUrl,
  automationLedgerExportUrl,
  compileTeachingNote,
  confirmAutomationHeal,
  automationStopReason,
  deleteAutomationDraft,
  deleteTeachingNote,
  fetchTaskDrafts,
  getAutomationRunDetail,
  getAutomationRunLedger,
  getAutomationDraftHistory,
  getAutomationHistoricalRevision,
  WorkbenchApiError,
  type AutomationDatasetBinding,
  type AutomationLedgerQueryResult,
  type AutomationHistoryResult,
  type AutomationHistoryEntry,
  type AutomationPreview,
  preflightAutomationDraft,
  resolveAutomationUnknownRow,
  reviseAutomationDraft,
  runAutomationDraft,
  uploadAutomationDataset,
  type AutomationPreflightResult,
  type AutomationRunResult,
  type TaskCatalog,
  type TaskDraft,
  type TeachingNote,
} from './workbenchApi';
import { OrderCheckResult } from './OrderCheckResult';
import { ExperienceReview } from './ExperienceReview';
import {
  bindRuntimeUpload,
  buildExecutePayload,
  buildPreflightPayload,
  isReadOnlyAutomationDraft,
  canPreviewTableRead,
  readReceiptKey,
  runtimeInputs,
  missingRuntimeInput,
  clearPendingSubmission,
  createStableRequestId,
  describeLedgerRowState,
  extractDatasetIdFromDraft,
  formatOptionalInteger,
  isLegacyUnverifiedClientReceipt,
  isStrictlyCompletedReceipt,
  loadPendingSubmission,
  pendingAdmissionStorageKey,
  resolveRunOutcomeSummary,
  resolveRunTraversals,
  savePendingSubmission,
  type AutomationWriteParams,
  type PendingWriteSubmission,
} from './automationAdmission';
import { AutomationLocatorEditor } from './AutomationLocatorEditor';
import { LiveSplitViewport } from './LiveSplitViewport';
import {
  ExecuteConfirmModal,
  InsertExtractModal,
  InsertHumanPauseModal,
  InsertIfModal,
  UpgradeBatchModal,
  UpgradeDatasetModal,
} from './AutomationBatchModal';
import {
  consumePendingWorkflowsIntent,
  dispatchOpenAssistantsWorkbench,
  dispatchOpenWorkbenchApp,
  OPEN_WORKFLOWS_STUDIO_EVENT,
  type OpenWorkflowsStudioDetail,
} from './workbenchBridgeEvents';
import { FEATURE_APP_ASSISTANTS_UI } from '../../featureFlags';
import { proposalDraft } from './proposalPreview';
import { TaskEditor } from './TaskEditor';
import './assistants/assistantWorkbench.css';
import './workflowStudio.css';

type DefinitionStep = {
  dataset_ref?: string;
  key_column_ref?: string;
  id?: string;
  op?: string;
  source_ref?: string;
  target_ref?: string;
  table_ref?: string;
  row_ref?: string;
  mutating?: boolean;
  fields?: string[];
  format?: string;
  body?: DefinitionStep[];
  then?: DefinitionStep[];
  else?: DefinitionStep[];
  max_pages?: number;
  max_rows?: number;
  pagination?: { mode?: string; next_ref?: string };
  filter?: Record<string, unknown>;
  when?: Record<string, unknown>;
  value_binding?: { source?: 'input' | 'constant' | 'row_field'; ref?: string; value?: string; column?: string };
  option_binding?: { source?: 'input' | 'constant' | 'row_field'; ref?: string; value?: string; column?: string };
  mode?: 'custom' | 'native';
  option_by?: 'label' | 'value';
  checked?: boolean;
  [key: string]: unknown;
};

function flattenDefinitionSteps(list: DefinitionStep[]): DefinitionStep[] {
  const out: DefinitionStep[] = [];
  for (const s of list) {
    out.push(s);
    if (Array.isArray(s.body)) out.push(...flattenDefinitionSteps(s.body));
    if (Array.isArray(s.then)) out.push(...flattenDefinitionSteps(s.then));
    if (Array.isArray(s.else)) out.push(...flattenDefinitionSteps(s.else));
  }
  return out;
}

function strategiesFromHint(hint?: RecordedControlHint): TargetLocatorStrategy[] {
  if (!hint) return [];
  const list: TargetLocatorStrategy[] = [];
  if (hint.testId) list.push({ by: 'test_id', value: hint.testId });
  if (hint.dataAttrs?.['data-test']) {
    list.push({ by: 'attr', name: 'data-test', value: hint.dataAttrs['data-test'] });
  }
  if (hint.idAttr) list.push({ by: 'id', value: hint.idAttr });
  if (hint.role && /^[a-z][a-z0-9_]{0,62}$/.test(hint.role) && hint.accessibleName) {
    list.push({ by: 'role', role: hint.role, name: hint.accessibleName, exact: true });
  }
  if (hint.labelText) list.push({ by: 'label', value: hint.labelText });
  if (hint.textExact && list.length < 5) {
    list.push({ by: 'text', tag: hint.tag, value: hint.textExact, match: 'exact' });
  }
  if (hint.stableClasses?.length && list.length < 5) {
    list.push({ by: 'class_tokens', tag: hint.tag, tokens: hint.stableClasses.slice(0, 4) });
  }
  return list.slice(0, 5);
}

const HIGHLIGHT_SUPPORTED_BY = new Set([
  'id',
  'test_id',
  'role',
  'label',
  'alt',
  'text',
  'class_tokens',
  'attr',
  'css_safe',
]);

function summarizeStrategy(strat: TargetLocatorStrategy): string {
  switch (strat.by) {
    case 'role':
      return `role=${strat.role} "${strat.name}"`;
    case 'class_tokens':
      return `${strat.tag || '*'}.${strat.tokens.join('.')}`;
    case 'css_safe':
      return `css: ${strat.selector}`;
    case 'attr':
      return `[${strat.name}="${strat.value}"]`;
    case 'text':
      return `${strat.tag || '*'} text="${strat.value}"`;
    default:
      return `${strat.by}="${strat.value}"`;
  }
}

export function TaskMaintenance() {
  const { t, i18n } = useTranslation();
  const [selectedTabId, setSelectedTabId] = useState('');
  const [selectedDraftId, setSelectedDraftId] = useState('');
  const [selectedNoteId, setSelectedNoteId] = useState('');
  const [pendingTaskId, setPendingTaskId] = useState<string | null>(null);
  const [proposalTarget, setProposalTarget] = useState<OpenWorkflowsStudioDetail['proposalTarget']>();
  const [selectedStepIdx, setSelectedStepIdx] = useState(0);
  const [selectedStepId, setSelectedStepId] = useState<string>('');
  const [dockExpanded, setDockExpanded] = useState(false);
  const [version, refresh] = useState(0);
  const [result, setResult] = useState<{ key: string; catalog?: TaskCatalog }>();
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<
    { kind: 'teaching'; note: TeachingNote } | { kind: 'draft'; draft: TaskDraft } | null
  >(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyResult, setVerifyResult] = useState<ElectronWorkbenchPickTargetResult | null>(null);
  const [batchModalOpen, setBatchModalOpen] = useState(false);
  const [datasetModalOpen, setDatasetModalOpen] = useState(false);
  const [extractModalOpen, setExtractModalOpen] = useState(false);
  const [ifModalOpen, setIfModalOpen] = useState(false);
  const [humanPauseModalOpen, setHumanPauseModalOpen] = useState(false);
  const [preflightData, setPreflightData] = useState<AutomationPreflightResult | null>(null);
  const [preflightDraftSubmission, setPreflightDraftSubmission] = useState<PendingWriteSubmission | null>(null);
  const [pendingSubmission, setPendingSubmission] = useState<PendingWriteSubmission | null>(null);
  const [ledgerFilter, setLedgerFilter] = useState<'all' | 'issues' | 'pending'>('all');
  const [ledger, setLedger] = useState<AutomationLedgerQueryResult>();
  const [cursor, setCursor] = useState<string>();
  const [history, setHistory] = useState<AutomationHistoryResult>();
  const [original, setOriginal] = useState<AutomationHistoryEntry>();
  const [binding, setBinding] = useState<AutomationDatasetBinding>();
  const [impact, setImpact] = useState<{
    action: 'delete_step' | 'restore_revision';
    params: Record<string, string>;
    draftId: string;
    version: string;
    preview: AutomationPreview;
  }>();
  const [saveHealAsDraft, setSaveHealAsDraft] = useState(true);
  const [runBusy, setRunBusy] = useState(false);
  const [stepRunId, setStepRunId] = useState<string | null>(null);
  const [pickInsertBusy, setPickInsertBusy] = useState(false);
  const [runResult, setRunResult] = useState<AutomationRunResult | null>(null);
  const [orderRun, setOrderRun] = useState('');
  const [trialInputs, setTrialInputs] = useState<Record<string, string>>({});
  const [trialInputsOpen, setTrialInputsOpen] = useState(false);
  const [studioLayout, setStudioLayout] = useState<'split' | 'focus'>(() =>
    isElectronWorkbenchAvailable() ? 'split' : 'focus',
  );
  const [splitTab, setSplitTab] = useState<'steps' | 'inspector' | 'run'>('steps');
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const menuWrapRef = useRef<HTMLDivElement | null>(null);
  const [splitPct, setSplitPct] = useState<number>(() => {
    try {
      const saved = Number(window.localStorage.getItem('workpal_wfs_split_pct_v1'));
      if (Number.isFinite(saved) && saved >= 38 && saved <= 68) return saved;
    } catch {}
    return 56;
  });
  const [draggingSplit, setDraggingSplit] = useState(false);
  const shellRef = useRef<HTMLDivElement | null>(null);
  const verifySeqRef = useRef(0);
  const preserveRunDraftIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Modals: honest 3-path create guide, read-only Definition v2 viewer, pin-to-assistant picker
  const [createGuideOpen, setCreateGuideOpen] = useState(false);
  const [jsonModalOpen, setJsonModalOpen] = useState(false);
  const [pinModalOpen, setPinModalOpen] = useState(false);
  const [pinTargets, setPinTargets] = useState<AssistantSummary[]>([]);
  const [pinLoading, setPinLoading] = useState(false);
  const [pinFeedback, setPinFeedback] = useState<string | null>(null);
  const pinReqSeqRef = useRef(0);

  const tabs = useWorkbenchStore((s) => s.openTabs);
  const active = useWorkbenchStore((s) => s.activeTabId);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const popoutTab = useWorkbenchStore((s) => s.popoutTab);
  const dockTab = useWorkbenchStore((s) => s.dockTab);
  const setTabAlwaysOnTop = useWorkbenchStore((s) => s.setTabAlwaysOnTop);
  const openAppInWorkbench = useWorkbenchStore((s) => s.openApp);

  const tab = proposalTarget
    ? tabs.find((item) => item.tabId === proposalTarget.tab_id && item.appId === proposalTarget.app_id)
    : tabs.find((item) => item.tabId === (selectedTabId || active)) ?? tabs.find((item) => Boolean(item.appId));
  const app = useMemo(
    () => [...personalApps, ...orgApps].find((a) => a.app_id === tab?.appId),
    [personalApps, orgApps, tab?.appId],
  );
  const agent = useWorkbenchStore(
    (s) =>
      tab &&
      (s.selectedAgentByTab[tab.tabId] ||
        (app && resolveEffectiveAgentId(app, s.preferences)) ||
        'default-general'),
  );
  const mode = useWorkbenchStore((s) => tab && resolveEffectiveExecMode(tab.tabId, app ?? null, s));
  const appId = tab?.appId ?? undefined;
  const key = JSON.stringify([tab?.tabId, appId, agent, mode, version]);

  // Bind the pending revision before the first paint, including when the catalog is already cached.
  useLayoutEffect(() => {
    const applyIntent = (detail: OpenWorkflowsStudioDetail | null | undefined) => {
      if (!detail) return;
      setProposalTarget(detail.proposalTarget);
      setPendingTaskId(detail.proposalTarget ? null : (detail.taskId ?? null));
      if (detail.proposalTarget) {
        setSplitTab('steps');
        setSelectedTabId(detail.proposalTarget.tab_id);
        setSelectedDraftId('');
        setSelectedNoteId('');
      } else if (detail.appId) {
        const matchedTab = useWorkbenchStore.getState().openTabs.find((x) => x.appId === detail.appId);
        if (matchedTab) setSelectedTabId(matchedTab.tabId);
      }
      refresh((n) => n + 1);
    };
    applyIntent(consumePendingWorkflowsIntent());
    const handler = (event: Event) => {
      const evDetail = (event as CustomEvent<OpenWorkflowsStudioDetail | undefined>).detail;
      consumePendingWorkflowsIntent();
      applyIntent(evDetail);
    };
    window.addEventListener(OPEN_WORKFLOWS_STUDIO_EVENT, handler);
    return () => window.removeEventListener(OPEN_WORKFLOWS_STUDIO_EVENT, handler);
  }, []);

  // Close header dropdown popovers on outside click or Escape
  useEffect(() => {
    if (!addMenuOpen && !moreMenuOpen) return;
    const onPointerDown = (evt: MouseEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(evt.target as Node)) {
        setAddMenuOpen(false);
        setMoreMenuOpen(false);
      }
    };
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        setAddMenuOpen(false);
        setMoreMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [addMenuOpen, moreMenuOpen]);

  // Close open modals cleanly on Escape
  useEffect(() => {
    if (
      !createGuideOpen &&
      !jsonModalOpen &&
      !pinModalOpen &&
      !batchModalOpen &&
      !datasetModalOpen &&
      !extractModalOpen &&
      !ifModalOpen &&
      !humanPauseModalOpen &&
      !preflightData
    )
      return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        setCreateGuideOpen(false);
        setJsonModalOpen(false);
        setPinModalOpen(false);
        setBatchModalOpen(false);
        setDatasetModalOpen(false);
        setExtractModalOpen(false);
        setIfModalOpen(false);
        setHumanPauseModalOpen(false);
        setPreflightData(null);
        setPreflightDraftSubmission(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    createGuideOpen,
    jsonModalOpen,
    pinModalOpen,
    batchModalOpen,
    datasetModalOpen,
    extractModalOpen,
    ifModalOpen,
    humanPauseModalOpen,
    preflightData,
  ]);

  useEffect(() => {
    let live = true;
    if (appId && agent && mode) {
      fetchTaskDrafts(appId, agent, mode)
        .then((catalog) => {
          if (live) setResult({ key, catalog });
        })
        .catch(() => {
          if (live) setResult({ key });
        });
    }
    return () => {
      live = false;
    };
  }, [key, appId, agent, mode]);

  const catalog = result?.key === key ? result.catalog : undefined;
  const loading = Boolean(appId && agent && mode && result?.key !== key);
  const drafts = useMemo(
    () => (catalog?.drafts ?? []).filter((d): d is TaskDraft => d.status === 'draft'),
    [catalog],
  );
  const teachingNotes = useMemo(
    () => (catalog?.drafts ?? []).filter((d): d is TeachingNote => d.status === 'needs_review'),
    [catalog],
  );

  const activeNote = useMemo(() => {
    if (proposalTarget) return null;
    if (selectedNoteId) {
      return teachingNotes.find((n) => n.draft_id === selectedNoteId) ?? null;
    }
    if (!selectedDraftId && drafts.length === 0 && teachingNotes.length > 0) {
      return teachingNotes[0];
    }
    return null;
  }, [teachingNotes, selectedNoteId, selectedDraftId, drafts.length, proposalTarget]);

  const activeDraft = useMemo(() => {
    if (proposalTarget) return proposalDraft(proposalTarget, { appId, tabId: tab?.tabId, agent, mode }, drafts);
    return activeNote ? null : drafts.find((d) => d.draft_id === selectedDraftId) ?? drafts[0] ?? null;
  }, [proposalTarget, appId, tab?.tabId, agent, mode, drafts, selectedDraftId, activeNote]);

  useEffect(() => {
    if (proposalTarget && activeDraft) {
      setSelectedDraftId(activeDraft.draft_id);
      setProposalTarget(undefined);
    }
  }, [proposalTarget, activeDraft]);

  useEffect(() => {
    if (!pendingTaskId || drafts.length === 0) return;
    const matched = drafts.find((d) => d.flow_ref.task_id === pendingTaskId);
    if (matched) {
      setSelectedNoteId('');
      setSelectedDraftId(matched.draft_id);
      setPendingTaskId(null);
    }
  }, [pendingTaskId, drafts]);

  useEffect(() => {
    setSelectedStepIdx(0);
    setSelectedStepId('');
    setSplitTab('steps');
    setAddMenuOpen(false);
    setMoreMenuOpen(false);
    setDeleteTarget(null);
    setDeleteError(null);
    setActionError(null);
    setVerifyResult(null);
    if (preserveRunDraftIdRef.current && preserveRunDraftIdRef.current === activeDraft?.draft_id) {
      preserveRunDraftIdRef.current = null;
    } else {
      setRunResult(null);
    }
  }, [activeDraft?.draft_id, activeNote?.draft_id]);

  useEffect(() => {
    setVerifyResult(null);
  }, [selectedStepIdx, selectedStepId]);

  const activeDefinition = activeDraft ? (activeDraft.pending ?? activeDraft.definition) : null;
  const activeSummary = activeDraft ? (activeDraft.pending_summary ?? activeDraft.summary) : null;
  const recordingBlocked = Boolean(activeDraft?.catalog?.recording_blocked);
  const isAutomationDraft = activeDraft?.purpose === 'automation' || activeDefinition?.purpose === 'automation';
  const steps: DefinitionStep[] = useMemo(
    () => (Array.isArray(activeDefinition?.steps) ? (activeDefinition.steps as DefinitionStep[]) : []),
    [activeDefinition],
  );
  const flatSteps = useMemo(() => flattenDefinitionSteps(steps), [steps]);
  const noteSteps = activeNote?.summary.teaching.steps ?? [];
  const safeStepIdx = activeNote
    ? (noteSteps.length > 0 ? Math.min(selectedStepIdx, noteSteps.length - 1) : 0)
    : (flatSteps.length > 0 ? Math.min(selectedStepIdx, flatSteps.length - 1) : 0);
  const selectedStep = activeNote
    ? null
    : (selectedStepId ? flatSteps.find((s) => s.id === selectedStepId) : undefined) ?? flatSteps[safeStepIdx] ?? null;
  const selectedStepDisplayIdx = selectedStep ? Math.max(0, flatSteps.indexOf(selectedStep)) : safeStepIdx;
  const selectedNoteStep = activeNote ? (noteSteps[safeStepIdx] ?? null) : null;
  const selectedNoteHint = selectedNoteStep?.frame_origin === 'main' && selectedNoteStep.control_ref
    ? activeNote?.summary.teaching.controls?.[selectedNoteStep.control_ref]
    : undefined;
  const selectedTargetId = selectedStep?.target_ref || selectedStep?.row_ref || selectedStep?.table_ref || '';
  const selectedTargetSpec = selectedTargetId
    ? activeDraft?.catalog?.targets?.[selectedTargetId]
    : undefined;
  const activeStrategies: TargetLocatorStrategy[] = activeNote
    ? strategiesFromHint(selectedNoteHint)
    : (selectedTargetSpec?.strategies ?? []);
  const verifiableStrategies: TargetLocatorStrategy[] = useMemo(
    () => activeStrategies.filter((s) => HIGHLIGHT_SUPPORTED_BY.has(s.by)),
    [activeStrategies],
  );
  const firstLoopStep = useMemo(
    () => steps.find((s) => s.op === 'table.for_each_row' || s.op === 'dataset.for_each'),
    [steps],
  );
  const runtimeUpload = firstLoopStep?.dataset_ref === 'runtime_upload';
  const uploadFields = Object.entries(activeDraft?.catalog?.dataset_columns ?? {}).map(
    ([stepId, column]) => ({ stepId, label: column.header }),
  );
  const activeTaskId = activeDraft?.flow_ref?.task_id ?? '';
  useEffect(() => {
    setOrderRun('');
    setTrialInputs({});
    setTrialInputsOpen(false);
    setRunResult(prev => prev?.execution_mode === 'dry_run' ? null : prev);
  }, [activeDraft?.draft_id, activeDraft?.edit_version, tab?.tabId, tab?.url, appId, agent, mode]);

  const batchSteps = steps.map(step => ({
    id: step.id || '',
    label: (step.id && activeDraft?.catalog?.step_labels?.[step.id]) || step.id || step.op || '',
    op: step.op || '',
    parameter: step.value_binding ?? step.option_binding,
    blocked: ['table.for_each_row', 'dataset.for_each'].includes(step.op || '') ||
      String(step.reason_code ?? '').startsWith('recording_'),
  }));
  const dynamicInputEntries = useMemo(
    () => isAutomationDraft ? runtimeInputs(activeDraft).map(entry =>
      entry.ref === 'match_text' && activeDraft?.catalog?.experience
        ? { ...entry, label: t('workbenchFlow.studio.matchValue') }
        : entry
    ) : [],
    [activeDraft, isAutomationDraft, t],
  );
  const selectionHints = new Map(flatSteps.flatMap(step =>
    step.op === 'browser.select' && step.option_binding?.source === 'input' && step.option_binding.ref
      ? [[step.option_binding.ref, step.option_by === 'label' ? 'selectLabel' : 'selectCode'] as const] : [],
  ));
  const requiresRecovery = runResult?.status === 'waiting_human' ||
    Boolean(runResult?.counters.unknown_outcome || runResult?.interrupted_purchase);
  const manualCheckpoint = activeDraft?.catalog?.admission_category === 'manual_checkpoint';
  const previewOnly = Boolean(activeDraft?.catalog?.requires_batch);
  const readPage = Boolean(activeDraft?.catalog?.parameterized_page);
  const paging = activeDraft?.catalog?.read_paging;
  const experience = activeDraft?.catalog?.experience;
  const checkRole = activeDraft?.catalog?.check_role;
  const orderInput = checkRole === 'finance' ? { order_run_id: orderRun } : {};
  const pagingBlocked = Boolean(activeDraft && paging && !canPreviewTableRead(activeDraft, mode ?? ''));
  const pagePreview = readPage && runResult?.execution_mode === 'dry_run' &&
    runResult.status === 'completed' && runResult.read_page ? runResult.run_id : undefined;

  const filledTrialInputCount = useMemo(
    () => dynamicInputEntries.filter((entry) => Boolean((trialInputs[entry.ref] ?? '').trim())).length,
    [dynamicInputEntries, trialInputs],
  );

  const changeTrialInput = (ref: string, value: string) => {
    setTrialInputs(prev => ({ ...prev, [ref]: value }));
    setActionError(null);
    if (readPage || runResult?.execution_mode === 'dry_run') setRunResult(null);
  };

  const selectedStepInputBinding = useMemo(() => {
    if (!selectedStep || !isAutomationDraft) return null;
    const binding =
      selectedStep.op === 'browser.fill'
        ? selectedStep.value_binding
        : selectedStep.op === 'browser.select'
          ? selectedStep.option_binding
          : undefined;
    if (!binding || binding.source !== 'input' || !binding.ref) return null;
    const entry = dynamicInputEntries.find((e) => e.ref === binding.ref);
    return {
      ref: binding.ref,
      label: entry?.label || selectedTargetSpec?.label || binding.ref,
    };
  }, [selectedStep, isAutomationDraft, dynamicInputEntries, selectedTargetSpec?.label]);

  const handleReviseAutomation = async (
    action:
      | 'update_target'
      | 'upgrade_batch'
      | 'upgrade_dataset_batch'
      | 'insert_if'
      | 'insert_human_pause'
      | 'insert_extract_fields'
      | 'insert_download'
      | 'convert_pause_to_click'
      | 'insert_picked_click'
      | 'insert_picked_field'
      | 'restore_revision'
      | 'delete_step'
      | 'update_step',
    payload: Record<string, unknown>,
  ) => {
    if (!activeDraft || !appId || !agent || !mode || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      const next = await reviseAutomationDraft(
        { app_id: appId, agent_id: agent, mode },
        activeDraft.draft_id,
        activeDraft.edit_version,
        action,
        payload,
      );
      if (!isCurrent()) return;
      setSelectedDraftId(next.draft_id);
      refresh((n) => n + 1);
    } catch (err) {
      if (!isCurrent()) return;
      if (err instanceof WorkbenchApiError && err.status === 409) {
        setImpact(undefined);
        setPendingTaskId(activeTaskId);
        refresh(n => n + 1);
      }
      const msg = err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed');
      setActionError(msg);
      throw err;
    } finally {
      if (isCurrent()) setActionBusy(false);
    }
  };

  const resolveTabOrigin = (): string | undefined => {
    try {
      return tab?.url ? new URL(tab.url).origin : undefined;
    } catch {
      return undefined;
    }
  };

  const pendingStorageKey = useMemo(() => {
    if (!appId || !agent || !mode || !activeDraft?.draft_id || !tab?.tabId) return null;
    return pendingAdmissionStorageKey({
      app_id: appId,
      agent_id: agent,
      mode,
      draft_id: activeDraft.draft_id,
      tab_id: tab.tabId,
    });
  }, [appId, agent, mode, activeDraft?.draft_id, tab?.tabId]);

  useEffect(() => {
    setRunResult(null);
    if (!pendingStorageKey) {
      setPendingSubmission(null);
      return;
    }
    setPendingSubmission(loadPendingSubmission(pendingStorageKey));
  }, [pendingStorageKey]);

  useEffect(() => {
    setCursor(undefined);
    setLedgerFilter(runResult?.counters.unknown_outcome ? 'pending' : 'all');
  }, [runResult?.run_id]);

  const viewKey = JSON.stringify([pendingStorageKey, activeDraft?.edit_version, tab?.url]);
  const view = useMemo(() => ({ key: viewKey }), [viewKey]);
  const pageAbort = useRef<AbortController | null>(null);
  useEffect(() => () => pageAbort.current?.abort(), [view]);
  const liveView = useRef(view);
  liveView.current = view;
  const isCurrent = () => mountedRef.current && liveView.current === view;
  useEffect(() => {
    setHistory(undefined);
    setOriginal(undefined);
    setImpact(undefined);
    setBinding(undefined);
    setPreflightData(null);
    setPreflightDraftSubmission(null);
    setDatasetModalOpen(false);
    setRunBusy(false);
    setActionBusy(false);
    setActionError(null);
    setStepRunId(null);
    setPickInsertBusy(false);
    setCursor(undefined);
  }, [view]);

  const submissionLock = useRef(false);
  const ledgerRequest = useRef(0);
  useEffect(() => {
    const sequence = ++ledgerRequest.current;
    setLedger(undefined);
    if (!runResult?.run_id || runResult.single_step_id || !appId || !agent || !mode) return;
    getAutomationRunLedger({ app_id: appId, agent_id: agent, mode }, runResult.run_id, {
      view: ledgerFilter, cursor, limit: 50,
    }).then(page => {
      if (ledgerRequest.current === sequence) setLedger(page);
    }).catch(err => {
      if (ledgerRequest.current !== sequence) return;
      if (cursor) setCursor(undefined);
      setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    });
    return () => { ledgerRequest.current += 1; };
  }, [runResult, appId, agent, mode, ledgerFilter, cursor, t]);


  const handleOpenWriteConfirm = async (
    executionMode: 'sample_trial' | 'execute',
    resume?: AutomationRunResult,
  ) => {
    if (!activeDraft || !appId || !agent || !mode || !tab?.tabId || runBusy || recordingBlocked) return;
    if (submissionLock.current || actionBusy || (resume ? resume !== runResult : requiresRecovery)) return;
    if (pagingBlocked || (readPage && (!pagePreview || executionMode !== 'execute'))) return;
    if (previewOnly) {
      setActionError(t('workbenchFlow.studio.previewOnly'));
      return;
    }
    if (!resume && runtimeUpload && !binding) {
      setDatasetModalOpen(true);
      return;
    }
    if (pendingSubmission) {
      setActionError(t('workbenchFlow.studio.pendingAdmissionBlock'));
      setSplitTab('run');
      setDockExpanded(true);
      return;
    }
    if (dynamicInputEntries.length > 0) {
      const missing = missingRuntimeInput(dynamicInputEntries, trialInputs);
      if (missing) {
        setSplitTab('steps');
        setTrialInputsOpen(true);
        setActionError(
          t('workbenchFlow.studio.trialInputMissingWarn', {
            label: missing.label,
          }),
        );
        return;
      }
    }
    submissionLock.current = true;
    setRunBusy(true);
    setActionError(null);
    const params: AutomationWriteParams = {
      tab_id: tab.tabId,
      expected_origin: resolveTabOrigin(),
      execution_mode: executionMode,
      sample_limit: resume?.sample_limit ?? 3,
      dataset_id: runtimeUpload ? undefined : extractDatasetIdFromDraft(activeDraft),
      ...(!resume && runtimeUpload && binding ? { dataset_id: binding.dataset_id, dataset_binding: binding } : {}),
      inputs: { ...trialInputs },
      ...(resume ? { resume_run_id: resume.run_id } : {}),
      ...(resume?.checkpoint_id ? { checkpoint_id: resume.checkpoint_id } : {}),
    };
    try {
      const pre = readPage || isReadOnlyAutomationDraft(activeDraft)
        ? { admission_category: 'strict_readonly' as const }
        : await preflightAutomationDraft(
            { app_id: appId, agent_id: agent, mode },
            activeDraft.draft_id,
            buildPreflightPayload(params),
          );
      if ('admission_category' in pre) {
        if (!isCurrent()) return;
        if (readPage) setRunResult(null);
        pageAbort.current = paging ? new AbortController() : null;
        const result = await runAutomationDraft(
          { app_id: appId, agent_id: agent, mode }, activeDraft.draft_id, {
            ...buildPreflightPayload(params),
            ...orderInput,
            ...(pagePreview ? { preview_run_id: pagePreview, ...(paging ? { confirm_page_turns: true } : {}) } : {}),
          }, pageAbort.current?.signal,
        );
        if (isCurrent()) {
          setRunResult(result);
          setDockExpanded(true);
          setSplitTab('run');
        }
        return;
      }
      if (isCurrent()) {
        if (!pre.approved_keys?.length) {
          setActionError(t('workbenchFlow.studio.noRemainingRows'));
          return;
        }
        const submission: PendingWriteSubmission = {
          draft_id: activeDraft.draft_id,
          confirmation_token: pre.confirmation_token,
          request_id: createStableRequestId(),
          params,
          preflight: pre,
          created_at: Date.now(),
        };
        setPreflightDraftSubmission(submission);
        setPreflightData(pre);
      }
    } catch (err) {
      if (isCurrent()) {
        if (resume) {
          ledgerRequest.current += 1;
          setLedger(undefined);
          const latest = await getAutomationRunDetail({ app_id: appId, agent_id: agent, mode }, resume.run_id)
            .catch(() => undefined);
          if (!isCurrent()) return;
          if (latest) setRunResult(latest);
        }
        setActionError(pageAbort.current?.signal.aborted ? t('workbenchFlow.studio.pagingStopped')
          : err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      submissionLock.current = false;
      if (isCurrent()) {
        pageAbort.current = null;
        setRunBusy(false);
      }
    }
  };

  const handleSubmitApprovedWrite = async (submission: PendingWriteSubmission) => {
    if (!appId || !agent || !mode || runBusy || submissionLock.current) return;
    submissionLock.current = true;
    setRunBusy(true);
    setActionError(null);
    setDockExpanded(true);
    if (pendingStorageKey) {
      savePendingSubmission(pendingStorageKey, submission);
    }
    setPendingSubmission(submission);
    try {
      const res = await runAutomationDraft(
        { app_id: appId, agent_id: agent, mode },
        submission.draft_id,
        buildExecutePayload(submission),
      );
      if (isCurrent()) {
        setPreflightData(null);
        setPreflightDraftSubmission(null);
        if (res.stop_reason !== 'ADMISSION_UNKNOWN') {
          if (pendingStorageKey) clearPendingSubmission(pendingStorageKey);
          setPendingSubmission(null);
        }
        setRunResult(res);
        setSplitTab('run');
      }
    } catch (err) {
      if (isCurrent()) {
        setPreflightData(null);
        setPreflightDraftSubmission(null);
        setSplitTab('run');
        setActionError(
          err instanceof Error
            ? `${err.message} — ${t('workbenchFlow.studio.pendingAdmissionHint')}`
            : t('workbenchFlow.studio.pendingAdmissionHint'),
        );
      }
    } finally {
      submissionLock.current = false;
      if (isCurrent()) setRunBusy(false);
    }
  };

  const handleRunDryPreview = async () => {
    if (recordingBlocked || (experience && activeDraft?.summary.ai_callable)) return;
    const missing = missingRuntimeInput(dynamicInputEntries, trialInputs);
    if (missing) {
      setSplitTab('steps');
      setTrialInputsOpen(true);
      setActionError(t('workbenchFlow.studio.trialInputMissingWarn', { label: missing.label }));
      return;
    }
    if (runtimeUpload && !binding) {
      setDatasetModalOpen(true);
      return;
    }
    if (!activeDraft || !appId || !agent || !mode || !tab?.tabId || runBusy || pagingBlocked || requiresRecovery) return;
    setRunBusy(true);
    setActionError(null);
    setDockExpanded(true);
    if (readPage || experience) setRunResult(null);
    try {
      const res = await runAutomationDraft({ app_id: appId, agent_id: agent, mode }, activeDraft.draft_id, {
        tab_id: tab.tabId,
        expected_origin: resolveTabOrigin(),
        execution_mode: 'dry_run',
        ...orderInput,
        sample_limit: 3,
        dataset_id: runtimeUpload ? binding?.dataset_id : extractDatasetIdFromDraft(activeDraft),
        ...(runtimeUpload && binding ? { dataset_binding: binding } : {}),
        inputs: { ...trialInputs },
      });
      if (isCurrent()) {
        setRunResult(res);
        setSplitTab('run');
      }
    } catch (err) {
      if (isCurrent()) {
        setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      if (isCurrent()) setRunBusy(false);
    }
  };

  const handleRefreshRunDetail = async (
    resolution?: { rowKeyHash: string; expectedSeq: number; decision: 'mark_succeeded' | 'retry_once'; evidence: string },
  ) => {
    if (!runResult || !appId || !agent || !mode || runBusy || submissionLock.current) return;
    const scope = { app_id: appId, agent_id: agent, mode };
    submissionLock.current = true;
    setRunBusy(true);
    setActionError(null);
    ledgerRequest.current += 1;
    setLedger(undefined);
    try {
      if (resolution) {
        const { rowKeyHash, expectedSeq, decision, evidence } = resolution;
        try {
          await resolveAutomationUnknownRow(scope, runResult.run_id, rowKeyHash, expectedSeq, decision, evidence);
        } catch (err) {
          if (!isCurrent()) return;
          setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
        }
      }
      const latest = await getAutomationRunDetail(scope, runResult.run_id);
      if (!isCurrent()) return;
      setCursor(undefined);
      setLedgerFilter(latest.counters.unknown_outcome ? 'pending' : 'all');
      setRunResult(latest);
    } catch {
      if (isCurrent()) setActionError(t('workbenchFlow.studio.refreshBeforeResume'));
    } finally {
      submissionLock.current = false;
      if (isCurrent()) setRunBusy(false);
    }
  };

  const handleConfirmHeal = async (
    action: 'confirm_heal' | 'reject_heal' | 'reobserve',
    candidate?: { index: number; candidate_id?: string },
  ) => {
    if (!runResult || !activeDraft || !appId || !agent || !mode || runBusy) return;
    const activeHeal = runResult.active_heal;
    const ticket = activeHeal?.ticket;
    const failureBatchId = activeHeal?.failure_batch_id || runResult.failure_batch_id || undefined;
    if (action === 'confirm_heal' && (!ticket || !candidate?.candidate_id)) {
      setActionError(t('workbenchFlow.studio.healTicketMissingError'));
      return;
    }
    if (action === 'reject_heal' && !ticket) {
      setActionError(t('workbenchFlow.studio.healTicketMissingError'));
      return;
    }
    if (action === 'reobserve' && !ticket && !failureBatchId) {
      setActionError(t('workbenchFlow.studio.healTicketMissingError'));
      return;
    }
    setRunBusy(true);
    setActionError(null);
    try {
      const shouldSaveDraft = action === 'confirm_heal' && saveHealAsDraft;
      const out = await confirmAutomationHeal({ app_id: appId, agent_id: agent, mode }, runResult.run_id, {
        action,
        ...(ticket ? { ticket } : {}),
        ...(action === 'confirm_heal' && candidate?.candidate_id ? { candidate_id: candidate.candidate_id } : {}),
        ...(action === 'confirm_heal' && candidate ? { candidate_index: candidate.index } : {}),
        ...(action === 'reobserve' && !ticket && failureBatchId ? { failure_batch_id: failureBatchId } : {}),
        ...(shouldSaveDraft
          ? {
              save_patch_as_draft: true,
              draft_id: activeDraft.draft_id,
              expected_edit_version: activeDraft.edit_version,
            }
          : {}),
      });
      if (!isCurrent()) return;
      if (out.draft_save === 'saved' && out.saved_draft) {
        preserveRunDraftIdRef.current = out.saved_draft.draft_id;
        setSelectedDraftId(out.saved_draft.draft_id);
        refresh((n) => n + 1);
      }
      // Never auto-resume after healing; require explicit re-preflight and approval.
      setRunResult((prev) =>
        prev
          ? {
              ...prev,
              status: out.status,
              stop_reason: out.stop_reason ?? (action === 'confirm_heal' ? 'HEAL_CONFIRMED' : action === 'reject_heal' ? 'HEAL_REJECTED' : prev.stop_reason),
              active_heal: action === 'reobserve' ? (out.active_heal ?? null) : null,
              heal_expired: action === 'reobserve' ? false : prev.heal_expired,
              failure_batch_id: out.failure_batch_id ?? prev.failure_batch_id,
            }
          : prev,
      );
      if (action === 'confirm_heal') {
        if (out.draft_save === 'saved' && out.saved_draft) {
          toast.open({ content: t('workbenchFlow.studio.healSavedReapproveHint'), variant: 'info' });
        } else if (out.draft_save === 'conflict') {
          setPendingTaskId(activeTaskId);
          refresh(n => n + 1);
          toast.open({ content: t('workbenchFlow.studio.healConfirmedSaveConflictHint'), variant: 'warning' });
        } else if (out.draft_save === 'failed') {
          toast.open({ content: t('workbenchFlow.studio.healConfirmedSaveFailedHint'), variant: 'warning' });
        } else {
          toast.open({ content: t('workbenchFlow.studio.healConfirmedReapproveHint'), variant: 'info' });
        }
      }
    } catch (err) {
      if (isCurrent() && err instanceof WorkbenchApiError && err.status === 409) {
        const fresh = await getAutomationRunDetail({ app_id: appId, agent_id: agent, mode }, runResult.run_id).catch(() => null);
        if (isCurrent()) setRunResult(fresh);
      }
      if (isCurrent()) {
        setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      if (isCurrent()) setRunBusy(false);
    }
  };

  const handleCompileTeaching = async (note: TeachingNote) => {
    if (!appId || !agent || !mode || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      const compiled = await compileTeachingNote({ app_id: appId, agent_id: agent, mode }, note.draft_id, {
        compile_mode: 'direct',
      });
      setSelectedNoteId('');
      setSelectedDraftId(compiled.draft_id);
      setDeleteTarget(null);
      setDeleteError(null);
      refresh((n) => n + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      setActionBusy(false);
    }
  };

  const handleDeleteTeaching = async (note: TeachingNote) => {
    if (!appId || !agent || !mode || actionBusy) return;
    setActionBusy(true);
    setDeleteError(null);
    try {
      await deleteTeachingNote({ app_id: appId, agent_id: agent, mode }, note.draft_id);
      setSelectedNoteId('');
      setDeleteTarget(null);
      setDeleteError(null);
      refresh((n) => n + 1);
      toast.open({
        content: t('workbenchFlow.studio.deleteTeachingSuccess', { name: note.summary.name }),
        variant: 'success',
      });
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      setActionBusy(false);
    }
  };

  const handleDeleteAutomationDraft = async (draft: TaskDraft) => {
    if (!appId || !agent || !mode || actionBusy) return;
    setActionBusy(true);
    setDeleteError(null);
    try {
      await deleteAutomationDraft({ app_id: appId, agent_id: agent, mode }, draft.draft_id);
      setSelectedDraftId('');
      setDeleteTarget(null);
      setDeleteError(null);
      refresh((n) => n + 1);
      toast.open({
        content: t('workbenchFlow.studio.deleteDraftSuccess', { name: draft.summary.name }),
        variant: 'success',
      });
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      setActionBusy(false);
    }
  };

  const anyModalOpen =
    createGuideOpen ||
    jsonModalOpen ||
    pinModalOpen ||
    batchModalOpen ||
    datasetModalOpen ||
    extractModalOpen ||
    ifModalOpen ||
    humanPauseModalOpen ||
    Boolean(deleteTarget) ||
    Boolean(preflightData);

  const isPoppedOut = Boolean(tab?.tabId && !tab.embedded);
  const liveLinkedView = Boolean(
    tab?.tabId && ((studioLayout === 'split' && tab.embedded) || isPoppedOut),
  );

  const handleRunSingleStep = async (stepId: string) => {
    if (recordingBlocked || readPage) return;
    if (!activeDraft || !appId || !agent || !mode || !tab?.tabId || runBusy || stepRunId) return;
    const targetStep = flatSteps.find((s) => s.id === stepId);
    if (targetStep && (targetStep.op === 'browser.fill' || targetStep.op === 'browser.select')) {
      const binding = targetStep.op === 'browser.fill' ? targetStep.value_binding : targetStep.option_binding;
      if (binding?.source === 'input' && binding.ref && !(trialInputs[binding.ref] ?? '').trim()) {
        const entry = dynamicInputEntries.find((e) => e.ref === binding.ref);
        setTrialInputsOpen(true);
        setActionError(
          t('workbenchFlow.studio.trialInputMissingWarn', {
            label: entry?.label || binding.ref,
          }),
        );
        return;
      }
    }
    setStepRunId(stepId);
    setActionError(null);
    if (runResult?.execution_mode === 'dry_run') setRunResult(null);
    try {
      const res = await runAutomationDraft({ app_id: appId, agent_id: agent, mode }, activeDraft.draft_id, {
        tab_id: tab.tabId,
        expected_origin: resolveTabOrigin(),
        execution_mode: 'dry_run',
        single_step_id: stepId,
        inputs: trialInputs,
      });
      if (!isCurrent()) return;
      if (res.status !== 'completed' || res.execution_mode !== 'dry_run' || res.single_step_id !== stepId) {
        setActionError(
          t('workbenchFlow.studio.singleStepFailed', {
            reason: automationStopReason(res.stop_reason || 'FAILED'),
          }),
        );
      } else if (['browser.click', 'browser.fill', 'browser.check', 'browser.select'].includes(targetStep?.op ?? '')) {
        setActionError(null);
        setRunResult(res);
        setSplitTab('run');
        setDockExpanded(true);
      } else if (liveLinkedView && activeStrategies.length > 0) {
        window.setTimeout(() => {
          if (isCurrent()) void handleVerifyHighlight(false);
        }, 260);
      }
    } catch (err) {
      if (isCurrent()) {
        setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      if (isCurrent()) setStepRunId(null);
    }
  };

  const handleInsertPickedClickBefore = async (beforeStepId: string, field = false) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!tab?.tabId || !wb?.pickTargetElement || !activeDraft || pickInsertBusy || actionBusy) return;
    setPickInsertBusy(true);
    setActionError(null);
    try {
      if (!liveLinkedView && appId) {
        dispatchOpenWorkbenchApp({ appId });
        await new Promise((resolve) => setTimeout(resolve, 260));
      }
      if (!isCurrent()) return;
      const picked = await wb.pickTargetElement(tab.tabId, { kind: 'control' });
      if (!isCurrent()) return;
      if (picked.cancelled) return;
      if (!picked.ok || !picked.picked || !picked.strategies?.length) {
        setActionError(t('workbenchFlow.studio.verifyUnavailable'));
        return;
      }
      if (field && !picked.fieldKind) {
        setActionError(t('workbenchFlow.studio.stepFieldsHint'));
        return;
      }
      const operation = picked.fieldKind === 'text' ? { op: 'browser.fill' }
        : picked.fieldKind === 'checkbox' ? { op: 'browser.check', checked: true }
        : { op: 'browser.select', mode: picked.fieldKind, option_by: 'value' };
      await handleReviseAutomation(field ? 'insert_picked_field' : 'insert_picked_click', {
        ...(field ? operation : {}),
        before_step_id: beforeStepId,
        label: picked.label || t('workbenchFlow.studio.targetLocatorTitle'),
        strategies: picked.strategies,
      });
    } catch (err) {
      if (isCurrent()) {
        setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
      }
    } finally {
      if (isCurrent()) setPickInsertBusy(false);
    }
  };

  const inspectRun = async (runId: string, kind: 'read' | 'batch') => {
    if (!activeDraft || !appId || !agent || !mode || actionBusy || runBusy) return;
    setActionBusy(true);
    try {
      const result = await getAutomationRunDetail({ app_id: appId, agent_id: agent, mode }, runId);
      if (!isCurrent()) return;
      if (result.run_id !== runId || result.draft_id !== activeDraft.draft_id ||
          result.definition_digest !== activeDraft.flow_ref.definition_digest ||
          result.revision !== activeDraft.flow_ref.revision ||
          (kind === 'read' ? result.execution_mode !== 'execute' || result.status !== 'completed' || !result.read_page
            : result.execution_mode === 'dry_run' || result.single_step_id || result.read_page)) {
        setActionError(t('workbenchFlow.studio.actionFailed'));
        return;
      }
      setActionError(null);
      setRunResult(result);
      setHistory(undefined);
      setDockExpanded(true);
      setSplitTab('run');
    } catch (err) {
      if (isCurrent()) setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      if (isCurrent()) setActionBusy(false);
    }
  };

  const inspectRevision = async (target?: string, next?: string) => {
    if (!activeDraft || !appId || !agent || !mode || actionBusy || runBusy) return;
    setActionBusy(true);
    setActionError(null);
    const scope = { app_id: appId, agent_id: agent, mode };
    try {
      if (target) {
        const data = await getAutomationHistoricalRevision(scope, activeDraft.draft_id, target);
        if (isCurrent()) setOriginal(data);
      } else {
        const page = await getAutomationDraftHistory(scope, activeDraft.draft_id, { cursor: next, limit: 20 });
        if (isCurrent()) setHistory(page);
      }
    } catch (err) {
      if (isCurrent()) setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      if (isCurrent()) setActionBusy(false);
    }
  };

  const previewRevision = async (action: 'delete_step' | 'restore_revision', params: Record<string, string>) => {
    if (!activeDraft || !appId || !agent || !mode || actionBusy) return;
    setActionBusy(true);
    try {
      const preview = await reviseAutomationDraft(
        { app_id: appId, agent_id: agent, mode }, activeDraft.draft_id, activeDraft.edit_version,
        action, params, { preview_only: true },
      );
      if (!isCurrent()) return;
      if (preview.blocking_reasons?.length) {
        setActionError(t('workbenchFlow.studio.blockedEdit', {
          codes: preview.blocking_reasons.map(item => item.code).join(', '),
        }));
        return;
      }
      setImpact({ action, params, draftId: activeDraft.draft_id, version: activeDraft.edit_version, preview });
    } catch (err) {
      if (!isCurrent()) return;
      if (err instanceof WorkbenchApiError && err.status === 409) {
        setPendingTaskId(activeTaskId);
        refresh(n => n + 1);
      }
      setActionError(err instanceof Error ? err.message : t('workbenchFlow.studio.actionFailed'));
    } finally {
      if (isCurrent()) setActionBusy(false);
    }
  };

  const handleDeleteStep = (stepId: string) => previewRevision('delete_step', { step_id: stepId });

  const handleVerifyHighlight = async (jumpToPage = false) => {
    const wb = window.jiuwenDesktop?.workbench;
    if (!tab?.tabId || !wb?.pickTargetElement || verifiableStrategies.length === 0) {
      if (mountedRef.current) setVerifyResult({ ok: false, reason: 'PICKER_UNAVAILABLE' });
      return;
    }
    const seq = ++verifySeqRef.current;
    setVerifyBusy(true);
    try {
      if (jumpToPage && appId && !liveLinkedView) {
        dispatchOpenWorkbenchApp({ appId });
        await new Promise((resolve) => setTimeout(resolve, 260));
      }
      const withinStrat = selectedTargetSpec?.within_ref
        ? activeDraft?.catalog?.targets?.[selectedTargetSpec.within_ref]?.strategies?.find((s) =>
            HIGHLIGHT_SUPPORTED_BY.has(s.by),
          )
        : undefined;
      const res = await wb.pickTargetElement(tab.tabId, {
        kind: 'highlight_verify',
        strategies: verifiableStrategies,
        within: withinStrat,
        cardinality: selectedTargetSpec?.cardinality ?? 'one',
      });
      if (mountedRef.current && verifySeqRef.current === seq) {
        if (!res.ok && res.reason === 'PICKER_STALE') {
          setVerifyResult(null);
        } else {
          setVerifyResult(res);
        }
      }
    } catch {
      if (mountedRef.current && verifySeqRef.current === seq) {
        setVerifyResult({ ok: false, reason: 'PICKER_UNAVAILABLE' });
      }
    } finally {
      if (mountedRef.current && verifySeqRef.current === seq) setVerifyBusy(false);
    }
  };

  // Auto-highlight the selected step directly on the live side-by-side (or popped-out) page
  const verifiableStrategiesKey = useMemo(() => JSON.stringify(verifiableStrategies), [verifiableStrategies]);
  useEffect(() => {
    if (!liveLinkedView || anyModalOpen || runBusy || !tab?.tabId || verifiableStrategies.length === 0) return;
    const timer = window.setTimeout(() => {
      void handleVerifyHighlight(false);
    }, 220);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    liveLinkedView,
    anyModalOpen,
    runBusy,
    runResult?.run_id,
    tab?.tabId,
    tab?.url,
    selectedStepId,
    selectedStepIdx,
    verifiableStrategiesKey,
    activeDraft?.draft_id,
    activeNote?.draft_id,
  ]);

  // Persist draggable split ratio
  useEffect(() => {
    try {
      window.localStorage.setItem('workpal_wfs_split_pct_v1', String(splitPct));
    } catch {}
  }, [splitPct]);

  const startDragSplit = (e: React.PointerEvent<HTMLDivElement>) => {
    const shell = shellRef.current;
    if (!shell) return;
    e.preventDefault();
    setDraggingSplit(true);
    const rect = shell.getBoundingClientRect();
    const onMove = (ev: PointerEvent) => {
      const nextPct = Math.round(((ev.clientX - rect.left) / Math.max(rect.width, 1)) * 100);
      setSplitPct(Math.max(38, Math.min(68, nextPct)));
    };
    const onUp = () => {
      setDraggingSplit(false);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const liveHighlightBadge = useMemo<
    { tone: 'safe' | 'warn' | 'danger' | 'neutral'; text: string; tooltip?: string } | null
  >(() => {
    const stepNum = (activeNote ? safeStepIdx : selectedStepDisplayIdx) + 1;
    const tooltip = t('workbenchFlow.studio.badgeStepScopeTip', { index: stepNum });
    if (verifyBusy) {
      return { tone: 'neutral', text: t('workbenchFlow.studio.verifyingHighlightBtn'), tooltip };
    }
    if (!verifyResult) return null;
    if (!verifyResult.ok) {
      if (verifyResult.reason === 'PICKER_STALE') return null;
      if (verifyResult.reason === 'TAB_BUSY_WITH_AI') {
        return { tone: 'neutral', text: t('workbenchFlow.studio.badgeBusyShort'), tooltip };
      }
      return { tone: 'warn', text: t('workbenchFlow.studio.badgeUnavailableShort'), tooltip };
    }
    if (verifyResult.status === 'unique') {
      return { tone: 'safe', text: t('workbenchFlow.studio.badgeUniqueStepShort', { index: stepNum }), tooltip };
    }
    if (verifyResult.status === 'multiple') {
      return {
        tone: 'safe',
        text: t('workbenchFlow.studio.badgeMultipleStepShort', { index: stepNum, count: verifyResult.matchCount ?? 0 }),
        tooltip,
      };
    }
    if (verifyResult.status === 'ambiguous') {
      return {
        tone: 'warn',
        text: t('workbenchFlow.studio.badgeAmbiguousStepShort', { index: stepNum, count: verifyResult.matchCount ?? 0 }),
        tooltip,
      };
    }
    return { tone: 'neutral', text: t('workbenchFlow.studio.badgeNoneStepShort', { index: stepNum }), tooltip };
  }, [verifyBusy, verifyResult, activeNote, safeStepIdx, selectedStepDisplayIdx, t]);

  const openPinModal = async () => {
    const seq = ++pinReqSeqRef.current;
    setPinModalOpen(true);
    setPinLoading(true);
    setPinFeedback(null);
    try {
      const res = await fetchAssistantsList();
      if (pinReqSeqRef.current !== seq) return;
      const editable = (res.assistants || []).filter(
        (item) => (item.origin === 'mine' || item.origin === 'dev') && item.scope !== 'general',
      );
      setPinTargets(editable);
    } catch {
      if (pinReqSeqRef.current === seq) setPinTargets([]);
    } finally {
      if (pinReqSeqRef.current === seq) setPinLoading(false);
    }
  };

  const handlePinToAssistant = async (target: AssistantSummary) => {
    if (!activeDraft) return;
    setPinLoading(true);
    setPinFeedback(null);
    try {
      const detail = await fetchAssistantDetail(target.package_key);
      const capKey = sanitizeKebabKey(`flow-${activeDraft.flow_ref.task_id}`, 'flow-item');
      const flowUses = isAutomationDraft
        ? [activeSummary?.risk_tier === 'readonly' ? 'page.read' : 'page.interact']
        : ['page.api_read'];
      const newCap: CapabilityItem = {
        key: capKey,
        kind: 'embedded_flow',
        flow_ref: activeDraft.flow_ref,
        uses: flowUses,
      };
      const prevCaps = detail.workspace.draft_body.capabilities;
      const nextCaps = prevCaps.some((c) => c.key === capKey)
        ? prevCaps.map((c) => (c.key === capKey ? newCap : c))
        : [...prevCaps, newCap];
      await saveAssistantDraftApi(target.package_key, {
        expected_edit_version: detail.workspace.edit_version,
        draft_body: { ...detail.workspace.draft_body, capabilities: nextCaps },
        local_target_bindings: detail.workspace.local_target_bindings,
        local_slot_bindings: detail.workspace.local_slot_bindings,
      });
      setPinModalOpen(false);
      dispatchOpenAssistantsWorkbench({ packageKey: target.package_key, tab: 'assemble' });
    } catch (err) {
      setPinFeedback(err instanceof Error ? err.message : t('workbenchFlow.studio.pinFailed'));
    } finally {
      setPinLoading(false);
    }
  };

  const openTabsWithApp = tabs.filter((x) => Boolean(x.appId));

  const formatStepTitle = (step: DefinitionStep, index: number): string => {
    if (step.id && activeDraft?.catalog?.step_labels?.[step.id]) {
      return activeDraft.catalog.step_labels[step.id];
    }
    const rawOp = typeof step.op === 'string' ? step.op : '';
    const opKey = `workbenchFlow.ops.${rawOp.replace('.', '_')}`;
    const translated = rawOp ? t(opKey, { defaultValue: '' }) : '';
    return translated || step.id || t('workbenchFlow.studio.stepFallback', { index: index + 1 });
  };

  const activationStatus = activeDraft?.activation?.status ?? 'testing';
  const activationPassed = activeDraft?.activation?.passed ?? 0;
  const isSplitMode = studioLayout === 'split';
  const currentSelectorValue = activeNote
    ? `note:${activeNote.draft_id}`
    : activeDraft
      ? `draft:${activeDraft.draft_id}`
      : '';

  const handleSelectorChange = (value: string) => {
    setProposalTarget(undefined);
    if (value.startsWith('note:')) {
      setSelectedDraftId('');
      setSelectedNoteId(value.slice(5));
    } else if (value.startsWith('draft:')) {
      setSelectedNoteId('');
      setSelectedDraftId(value.slice(6));
    }
  };

  const showLiveSplitPane = isSplitMode && !isPoppedOut;
  const totalStepCount = activeNote ? noteSteps.length : flatSteps.length;
  const currentStepNum = (activeNote ? safeStepIdx : selectedStepDisplayIdx) + 1;

  const stepToIndex = (nextIdx: number) => {
    if (activeNote) {
      if (nextIdx >= 0 && nextIdx < noteSteps.length) {
        setSelectedStepIdx(nextIdx);
      }
      return;
    }
    if (nextIdx >= 0 && nextIdx < flatSteps.length) {
      const target = flatSteps[nextIdx];
      setSelectedStepId(target.id || '');
      setSelectedStepIdx(nextIdx);
    }
  };

  const renderRunActionButtons = (compact = false) => {
    if (!isAutomationDraft) {
      return (
        <button
          type="button"
          className="aw-btn aw-btn--secondary aw-btn--sm"
          onClick={() => dispatchOpenWorkbenchApp({ appId, drawerIntent: 'pick' })}
        >
          <Target size={13} aria-hidden />
          {t('workbenchFlow.studio.goPickBtn')}
        </button>
      );
    }
    return (
      <div className="aw-row-actions">
        <button className="aw-btn aw-btn--secondary aw-btn--sm" type="button" disabled={actionBusy || runBusy}
          onClick={() => void inspectRevision()}>{t('workbenchFlow.studio.history')}</button>
        <small className="aw-muted">
          {t(experience ? 'workbenchFlow.studio.experienceHint' : pagingBlocked ? 'workbenchFlow.studio.guidedPaging' : paging ? 'workbenchFlow.studio.pagingHint' :
            readPage ? 'workbenchFlow.studio.readHint' :
            previewOnly ? 'workbenchFlow.studio.previewOnly' : 'workbenchFlow.studio.stageHint')}
        </small>
        {compact && (experience || runResult?.learnable) && splitTab !== 'run' && (
          <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm" onClick={() => setSplitTab('run')}>
            {t('workbenchFlow.studio.reviewRead')}
          </button>
        )}
        {checkRole && <small>{t('workbenchFlow.studio.checkMonth')}</small>}
        {checkRole === 'finance' && <label className="wfs-field">
          {t('workbenchFlow.studio.checkLink')}
          <input className="aw-mono" disabled={runBusy} value={orderRun} maxLength={16} autoComplete="off"
            placeholder="run_0123456789ab" onChange={event => {
              setOrderRun(event.target.value.trim());
              setRunResult(null);
              setActionError(null);
            }} />
        </label>}
        {runtimeUpload && (
          <button className="aw-btn aw-btn--secondary aw-btn--sm" type="button" disabled={runBusy}
            onClick={() => setDatasetModalOpen(true)}>
            {t('workbenchFlow.studio.bindUpload')}{binding ? ' ✓' : ''}
          </button>
        )}
        <button
          type="button"
          className="aw-btn aw-btn--secondary aw-btn--sm"
          disabled={requiresRecovery || pagingBlocked || recordingBlocked || runBusy || !tab?.tabId ||
            (Boolean(experience) && activeDraft?.summary.ai_callable === true) ||
            (checkRole === 'finance' && !/^run_[a-f0-9]{12}$/.test(orderRun))}
          data-testid="workbench-automation-dryrun-btn"
          onClick={() => void handleRunDryPreview()}
        >
          <Eye size={13} aria-hidden />
          {runBusy ? t('workbenchFlow.studio.runningBatchBtn') :
            t(experience ? 'workbenchFlow.studio.regressionRead' :
              readPage ? 'workbenchFlow.studio.previewPage' : 'workbenchFlow.studio.dryRunBtn')}
        </button>
        {!readPage && !experience && !manualCheckpoint && <button
          type="button"
          className="aw-btn aw-btn--secondary aw-btn--sm"
          disabled={requiresRecovery || previewOnly || recordingBlocked || runBusy || !tab?.tabId || Boolean(pendingSubmission)}
          data-testid="workbench-automation-trial-btn"
          onClick={() => void handleOpenWriteConfirm('sample_trial')}
        >
          <Play size={13} aria-hidden />
          {firstLoopStep
            ? t('workbenchFlow.studio.sampleTrialBtn')
            : t('workbenchFlow.studio.sampleTrialSingleBtn')}
        </button>}
        <button
          type="button"
          className="aw-btn aw-btn--primary aw-btn--sm"
          disabled={requiresRecovery || previewOnly || recordingBlocked || runBusy || !tab?.tabId || Boolean(pendingSubmission) ||
            pagingBlocked || (readPage && !pagePreview)}
          data-testid="workbench-automation-execute-btn"
          onClick={() => void handleOpenWriteConfirm('execute')}
        >
          <ShieldCheck size={13} aria-hidden />
          {t(paging ? 'workbenchFlow.studio.confirmPaging' : readPage ? 'workbenchFlow.studio.executePage' : 'workbenchFlow.studio.executeFullBtn')}
        </button>
        {runBusy && pageAbort.current && <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
          onClick={() => pageAbort.current?.abort()}>{t('workbenchFlow.studio.stopPaging')}</button>}
        {!compact && runResult && appId && agent && mode && (
          <a
            className="aw-btn aw-btn--secondary aw-btn--sm"
            href={automationLedgerExportUrl({ app_id: appId, agent_id: agent, mode }, runResult.run_id)}
            download={`workpal-ledger-${runResult.run_id}.xlsx`}
            data-testid="workbench-ledger-export-link"
          >
            <Download size={13} aria-hidden />
            {t('workbenchFlow.studio.exportLedgerBtn')}
          </a>
        )}
        {!compact && runResult && (!readPage || runResult.status === 'completed') && (runResult.counters.extracted ?? 0) > 0 && appId && agent && mode && (
          <a
            className="aw-btn aw-btn--secondary aw-btn--sm"
            href={automationExtractedExportUrl({ app_id: appId, agent_id: agent, mode }, runResult.run_id)}
            download={`workpal-extracted-${runResult.run_id}.xlsx`}
            data-testid="workbench-extracted-export-link"
          >
            <Table2 size={13} aria-hidden />
            {t('workbenchFlow.studio.exportExtractedBtn')}
          </a>
        )}
      </div>
    );
  };

  const renderRunLedgerBody = () => {
    if (!isAutomationDraft) {
      return (
        <>
          <div className="wfs-trial-row">
            <span className={`wfs-trial-chip${activationPassed >= 1 ? ' is-pass' : ''}`}>
              {activationPassed >= 1 ? <CheckCircle2 size={13} aria-hidden /> : <Clock size={13} aria-hidden />}
              <span>{t('workbenchFlow.studio.trialSample1')}</span>
            </span>
            <span className={`wfs-trial-chip${activationPassed >= 2 ? ' is-pass' : ''}`}>
              {activationPassed >= 2 ? <CheckCircle2 size={13} aria-hidden /> : <Clock size={13} aria-hidden />}
              <span>{t('workbenchFlow.studio.trialSample2')}</span>
            </span>
          </div>
          <p className="aw-muted" style={{ margin: 0, fontSize: '12px' }}>
            {t('workbenchFlow.studio.dockHint')}
          </p>
        </>
      );
    }
    if (!runResult && !pendingSubmission && !experience) {
      return (
        <p className="aw-muted" style={{ margin: 0, fontSize: '12.5px', lineHeight: 1.6 }}>
          {t('workbenchFlow.studio.upgradeBatchDesc')}
        </p>
      );
    }
    const outcomeSummary = runResult ? resolveRunOutcomeSummary(runResult) : null;
    const runTraversals = runResult ? resolveRunTraversals(runResult) : [];
    const legacyReceipt = runResult ? isLegacyUnverifiedClientReceipt(runResult) : false;
    const strictlyCompleted = runResult ? isStrictlyCompletedReceipt(runResult) : false;
    const unknownText = t('workbenchFlow.studio.unknownValue');
    const page = ledger && runResult && ledger.run_id === runResult.run_id && ledger.view === ledgerFilter &&
      ledger.snapshot_seq === runResult.ledger_total && !ledger.ledger_leads_state ? ledger : undefined;
    const visibleRows = page?.items ?? [];
    return (
      <>
        {activeDraft && appId && agent && mode && (
          <ExperienceReview key={JSON.stringify([viewKey, runResult?.run_id])} draft={activeDraft}
            scope={{ app_id: appId, agent_id: agent, mode }} result={runResult} busy={actionBusy || runBusy}
            onChange={next => {
              if (!isCurrent()) return;
              setRunResult(null);
              setSelectedDraftId(next.draft_id);
              setPendingTaskId(next.flow_ref.task_id);
              refresh(n => n + 1);
            }} />
        )}
        {pendingSubmission && (
          <div
            className="aw-banner aw-banner--warn"
            role="alert"
            data-testid="workbench-pending-admission-banner"
            style={{ marginBottom: '8px', justifyContent: 'space-between', gap: '8px' }}
          >
            <div>
              <strong>{t('workbenchFlow.studio.pendingAdmissionTitle')}</strong>
              <div style={{ fontSize: '12px', marginTop: '2px' }}>
                {t('workbenchFlow.studio.pendingAdmissionDesc', { requestId: pendingSubmission.request_id })}
              </div>
            </div>
            <div className="aw-row-actions">
              <button
                type="button"
                className="aw-btn aw-btn--primary aw-btn--sm"
                disabled={runBusy}
                data-testid="workbench-pending-admission-check-btn"
                onClick={() => void handleSubmitApprovedWrite(pendingSubmission)}
              >
                <RefreshCw size={12} aria-hidden />
                {t('workbenchFlow.studio.pendingAdmissionCheckBtn')}
              </button>
              <button
                type="button"
                className="aw-btn aw-btn--secondary aw-btn--sm"
                disabled={runBusy}
                onClick={() => {
                  if (pendingStorageKey) clearPendingSubmission(pendingStorageKey);
                  setPendingSubmission(null);
                }}
              >
                {t('workbenchFlow.studio.pendingAdmissionDismissBtn')}
              </button>
            </div>
          </div>
        )}
        {runResult && (
          <>
        {runResult.read_page ? (
          <p role="status">{t(readReceiptKey(runResult.read_page, runResult.execution_mode === 'dry_run'), runResult.read_page)}</p>
        ) : runResult.execution_mode === 'dry_run' && (
          <p className="aw-muted" role="status">{t('workbenchFlow.studio.previewReceipt')}</p>
        )}
        {runResult.read_page?.check && appId && agent && mode && (
          <OrderCheckResult key={JSON.stringify([viewKey, runResult.run_id])}
            result={runResult} scope={{ app_id: appId, agent_id: agent, mode }} />
        )}
        {strictlyCompleted && !runResult.single_step_id && runResult.execution_mode !== 'dry_run' && (
          <div className="wfs-next-steps" data-testid="workbench-automation-next-steps" role="status">
            <div className="wfs-next-steps__head">
              <CheckCircle2 size={14} aria-hidden />
              <span>{t('workbenchFlow.studio.nextStepsTitle')}</span>
            </div>
            <div className="wfs-next-steps__actions">
              {!firstLoopStep && (
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  onClick={() => setDatasetModalOpen(true)}
                >
                  <FileSpreadsheet size={12.5} aria-hidden />
                  <span>{t('workbenchFlow.studio.nextStepBatchExcel')}</span>
                </button>
              )}
              {appId && (
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  onClick={() => dispatchOpenWorkbenchApp({ appId })}
                >
                  <ExternalLink size={12.5} aria-hidden />
                  <span>{t('workbenchFlow.studio.nextStepUseInApp')}</span>
                </button>
              )}
              {FEATURE_APP_ASSISTANTS_UI && (
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  onClick={() => void openPinModal()}
                >
                  <Pin size={12.5} aria-hidden />
                  <span>{t('workbenchFlow.studio.pinToAssistantBtn')}</span>
                </button>
              )}
            </div>
          </div>
        )}
        {legacyReceipt && (
          <div className="wfs-banner wfs-banner--warn" role="status" data-testid="workbench-legacy-receipt-notice">
            {t('workbenchFlow.studio.legacyReceiptCoverageNotice')}
          </div>
        )}
        {runResult.stop_reason && runResult.status !== 'completed' && (
          <div className="wfs-banner wfs-banner--warn" role="alert" data-testid="workbench-automation-field-stop">
            {automationStopReason(runResult.stop_reason)}
          </div>
        )}
        {runResult.status === 'waiting_heal' && runResult.active_heal && (
          <div
            className="aw-banner aw-banner--warn"
            role="alert"
            data-testid="workbench-heal-panel"
            style={{ marginBottom: '8px', flexDirection: 'column', alignItems: 'stretch', gap: '8px' }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong>
                {t('workbenchFlow.studio.healBannerTitle', {
                  target: runResult.active_heal.target_label,
                })}
              </strong>
              <div style={{ display: 'flex', gap: '6px' }}>
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  disabled={runBusy}
                  data-testid="workbench-heal-reobserve-btn"
                  onClick={() => void handleConfirmHeal('reobserve')}
                >
                  {t('workbenchFlow.studio.healReobserveBtn')}
                </button>
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  disabled={runBusy}
                  data-testid="workbench-heal-reject-btn"
                  onClick={() => void handleConfirmHeal('reject_heal')}
                >
                  {t('workbenchFlow.studio.healRejectBtn')}
                </button>
              </div>
            </div>
            <p style={{ margin: 0, fontSize: '12px' }}>{t('workbenchFlow.studio.healBannerDesc')}</p>
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
              <input
                type="checkbox"
                checked={saveHealAsDraft}
                onChange={(e) => setSaveHealAsDraft(e.target.checked)}
              />
              <span>{t('workbenchFlow.studio.healSaveDraftCheckbox')}</span>
            </label>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {runResult.active_heal.candidates.map((cand) => (
                <div key={cand.candidate_id || cand.index} className="wfs-ledger-row">
                  <span>
                    #{cand.index + 1} · {cand.maskedText || cand.label}{' '}
                    <small className="aw-mono">
                      ({cand.tag}
                      {cand.role ? `/${cand.role}` : ''})
                    </small>
                  </span>
                  <button
                    type="button"
                    className="aw-btn aw-btn--primary aw-btn--sm"
                    disabled={runBusy || !cand.candidate_id}
                    data-testid={`workbench-heal-confirm-${cand.index}`}
                    onClick={() => void handleConfirmHeal('confirm_heal', cand)}
                  >
                    {t('workbenchFlow.studio.healConfirmBtn')}
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
        {runResult.status === 'paused' && (runResult.heal_expired || runResult.stop_reason === 'HEAL_EXPIRED') && runResult.failure_batch_id && (
          <div
            className="aw-banner aw-banner--warn"
            role="status"
            data-testid="workbench-heal-expired-banner"
            style={{ marginBottom: '8px', justifyContent: 'space-between' }}
          >
            <span>{t('workbenchFlow.studio.healExpiredHint')}</span>
            <div style={{ display: 'flex', gap: '6px' }}>
              <button
                type="button"
                className="aw-btn aw-btn--secondary aw-btn--sm"
                disabled={runBusy}
                onClick={() => void handleRefreshRunDetail()}
              >
                {t('workbenchFlow.studio.refreshRunBtn')}
              </button>
              <button
                type="button"
                className="aw-btn aw-btn--primary aw-btn--sm"
                disabled={runBusy}
                data-testid="workbench-heal-reobserve-expired-btn"
                onClick={() => void handleConfirmHeal('reobserve')}
              >
                {t('workbenchFlow.studio.healReobserveBtn')}
              </button>
            </div>
          </div>
        )}
        {!readPage && !experience && !runResult.single_step_id && runResult.execution_mode !== 'dry_run' && (
          <BatchRecovery result={runResult} ledger={page}
            disabled={runBusy || actionBusy || Boolean(pendingSubmission) || !tab?.tabId}
            onRefresh={() => void handleRefreshRunDetail()}
            onResume={() => void handleOpenWriteConfirm(
              runResult.execution_mode === 'execute' ? 'execute' : 'sample_trial', runResult,
            )}
          />
        )}
        <div className="wfs-run-counters">
          {outcomeSummary ? (
            <>
              <span className="aw-pill aw-pill--neutral aw-tabular">
                {t('workbenchFlow.studio.runCounterPriorConfirmed', { count: outcomeSummary.prior_confirmed })}
              </span>
              <span className="aw-pill aw-pill--safe aw-tabular">
                {t('workbenchFlow.studio.runCounterSucceeded', { count: outcomeSummary.succeeded })}
              </span>
              <span className="aw-pill aw-pill--neutral aw-tabular">
                {t('workbenchFlow.studio.runCounterSkipped', { count: outcomeSummary.skipped_condition })}
              </span>
              {outcomeSummary.failed > 0 && (
                <span className="aw-pill aw-pill--warn aw-tabular">
                  {t('workbenchFlow.studio.runCounterFailed', { count: outcomeSummary.failed })}
                </span>
              )}
              {outcomeSummary.uncertain > 0 && (
                <span className="aw-pill aw-pill--warn aw-tabular">
                  {t('workbenchFlow.studio.runCounterUncertain', { count: outcomeSummary.uncertain })}
                </span>
              )}
              {outcomeSummary.unknown_outcome > 0 && (
                <span className="aw-pill aw-pill--warn aw-tabular">
                  {t('workbenchFlow.studio.runCounterUnknown', { count: outcomeSummary.unknown_outcome })}
                </span>
              )}
              {(outcomeSummary.not_started === null || outcomeSummary.not_started > 0) && (
                <span className="aw-pill aw-pill--neutral aw-tabular">
                  {t('workbenchFlow.studio.runCounterNotStarted', {
                    count: formatOptionalInteger(outcomeSummary.not_started, unknownText),
                  })}
                </span>
              )}
            </>
          ) : (
            <>
              <span className="aw-pill aw-pill--neutral aw-tabular">
                {t('workbenchFlow.studio.runCounterPages', { count: runResult.counters.pages_scanned })}
              </span>
              <span className="aw-pill aw-pill--neutral aw-tabular">
                {t('workbenchFlow.studio.runCounterMatched', { count: runResult.counters.matched })}
              </span>
              <span className="aw-pill aw-pill--safe aw-tabular">
                {t('workbenchFlow.studio.runCounterSucceeded', { count: runResult.counters.succeeded })}
              </span>
              <span className="aw-pill aw-pill--neutral aw-tabular">
                {t('workbenchFlow.studio.runCounterSkipped', {
                  count: runResult.counters.skipped_condition + runResult.counters.skipped_already_done,
                })}
              </span>
              {(runResult.counters.failed +
                runResult.counters.uncertain +
                runResult.counters.unknown_outcome) > 0 && (
                <span className="aw-pill aw-pill--warn aw-tabular">
                  {t('workbenchFlow.studio.runCounterIssues', {
                    count:
                      runResult.counters.failed +
                      runResult.counters.uncertain +
                      runResult.counters.unknown_outcome,
                  })}
                </span>
              )}
            </>
          )}
        </div>
        {runTraversals.length > 0 && (
          <div className="wfs-run-counters" style={{ marginTop: '6px' }} data-testid="workbench-traversal-summary">
            {runTraversals.map(([stepId, trav]) => (
              <span
                key={stepId}
                className={`aw-pill ${trav.state === 'exhausted' ? 'aw-pill--safe' : 'aw-pill--warn'} aw-tabular`}
              >
                {t('workbenchFlow.studio.traversalSummary', {
                  pages: trav.confirmed_pages,
                  lastPage: formatOptionalInteger(trav.last_page, unknownText),
                  keys: formatOptionalInteger(trav.distinct_keys, unknownText),
                  expected: formatOptionalInteger(trav.expected_rows, unknownText),
                  reason: trav.reason ? automationStopReason(trav.reason) : trav.state,
                })}
              </span>
            ))}
          </div>
        )}
        {showLiveSplitPane && appId && agent && mode && (
          <div className="aw-row-actions" style={{ marginTop: '8px' }}>
            <a
              className="aw-btn aw-btn--secondary aw-btn--sm"
              href={automationLedgerExportUrl({ app_id: appId, agent_id: agent, mode }, runResult.run_id)}
              download={`workpal-ledger-${runResult.run_id}.xlsx`}
              data-testid="workbench-ledger-export-link"
            >
              <Download size={13} aria-hidden />
              {t('workbenchFlow.studio.exportLedgerBtn')}
            </a>
            {(runResult.counters.extracted ?? 0) > 0 && (
              <a
                className="aw-btn aw-btn--secondary aw-btn--sm"
                href={automationExtractedExportUrl({ app_id: appId, agent_id: agent, mode }, runResult.run_id)}
                download={`workpal-extracted-${runResult.run_id}.xlsx`}
                data-testid="workbench-extracted-export-link"
              >
                <Table2 size={13} aria-hidden />
                {t('workbenchFlow.studio.exportExtractedBtn')}
              </a>
            )}
          </div>
        )}
        {Object.entries(runResult.exports ?? {}).map(([step, info]) => (
          <p key={step} className="aw-banner aw-banner--warn">
            {t('workbenchFlow.studio.fileCoverage', { count: info.row_count })} · {info.coverage_reason}
          </p>
        ))}
        {page && page.counts.all > 0 && (
          <>
            <div className="aw-row-actions" style={{ marginTop: '8px' }}>
              <button
                type="button"
                className={`aw-btn aw-btn--sm ${ledgerFilter === 'all' ? 'aw-btn--primary' : 'aw-btn--secondary'}`}
                onClick={() => { setCursor(undefined); setLedgerFilter('all'); }}
              >
                {t('workbenchFlow.studio.ledgerFilterAll', { count: page.counts.all })}
              </button>
              <button
                type="button"
                className={`aw-btn aw-btn--sm ${ledgerFilter === 'issues' ? 'aw-btn--primary' : 'aw-btn--secondary'}`}
                onClick={() => { setCursor(undefined); setLedgerFilter('issues'); }}
              >
                {t('workbenchFlow.studio.ledgerFilterIssues', { count: page.counts.issues })}
              </button>
              <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => { setCursor(undefined); setLedgerFilter('pending'); }}>
                {t('workbenchFlow.studio.pendingRows', { count: page.counts.pending })}
              </button>
              {cursor && <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => setCursor(undefined)}>{t('workbenchFlow.studio.firstPage')}</button>}
              {page.next_cursor && <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => setCursor(page.next_cursor ?? undefined)}>{t('workbenchFlow.studio.nextPage')}</button>}
              {page.draft_id && <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => void inspectRevision(page.draft_id ?? undefined)}>
                {t('workbenchFlow.studio.runVersion')} r{page.revision}
              </button>}
            </div>
            <div className="wfs-ledger-list">
              {visibleRows.map((row) => {
                return (
                <div key={row.seq} className="wfs-ledger-row">
                  <span>
                    #{row.seq} {row.page_index != null ? `· P${row.page_index}` : ''} · {row.display_label}
                    <small>{[row.failed_step_id || row.step_id, row.error_category, row.dispatch, row.recovery]
                      .filter(Boolean).join(' · ')}</small>
                  </span>
                  <div className="aw-row-actions">
                    {row.can_resolve && row.outcome === 'unknown_outcome' && row.row_key_hash && (
                      <UnknownOutcome key={`${runResult.run_id}:${row.row_key_hash}:${row.seq}`}
                        disabled={runBusy || actionBusy || Boolean(pendingSubmission)}
                        onResolve={(decision, evidence) => void handleRefreshRunDetail({
                          rowKeyHash: row.row_key_hash!, expectedSeq: row.seq, decision, evidence,
                        })}
                      />
                    )}
                    <span
                      className={`aw-pill aw-pill--${
                        row.outcome === 'succeeded' || row.outcome === 'dry_run_matched'
                          ? 'safe'
                          : row.outcome === 'skipped_condition'
                            ? 'neutral'
                            : 'warn'
                      }`}
                    >
                      {t(`workbenchFlow.studio.rowState_${describeLedgerRowState(row)}`)}
                      {row.error_code ? ` · ${automationStopReason(row.error_code)}` : ''}
                    </span>
                  </div>
                </div>
                );
              })}
            </div>
          </>
        )}
          </>
        )}
      </>
    );
  };

  const renderLayoutSwitcher = () => (
    <div className="wfs-mode-switch" role="group" aria-label={t('workbenchFlow.studio.layoutModeAria')}>
      <button
        type="button"
        className={`wfs-mode-switch__btn${showLiveSplitPane ? ' is-active' : ''}`}
        data-testid="workbench-layout-split-btn"
        title={t('workbenchFlow.studio.layoutSplitTip')}
        onClick={() => {
          setStudioLayout('split');
          if (tab?.tabId && !tab.embedded) {
            void dockTab(tab.tabId);
          }
        }}
      >
        <Columns2 size={13} aria-hidden />
        <span>{t('workbenchFlow.studio.layoutSplitBtn')}</span>
      </button>
      <button
        type="button"
        className={`wfs-mode-switch__btn${!showLiveSplitPane ? ' is-active' : ''}`}
        data-testid="workbench-layout-focus-btn"
        title={t('workbenchFlow.studio.layoutFocusTip')}
        onClick={() => setStudioLayout('focus')}
      >
        <PanelLeft size={13} aria-hidden />
        <span>{t('workbenchFlow.studio.layoutFocusBtn')}</span>
      </button>
    </div>
  );

  return (
    <div className="wfs-root" data-testid="workbench-flow-studio">
      {isPoppedOut && tab && (
        <div className="wfs-popout-bar" data-testid="workbench-popout-linked-bar">
          <div className="wfs-popout-bar__left">
            <span className="wfs-live-dot" aria-hidden />
            <span className="wfs-popout-bar__text">
              {t('workbenchFlow.studio.popoutLinkedBanner', { title: tab.title || app?.name || '' })}
            </span>
            {liveHighlightBadge && (
              <span
                className={`aw-pill aw-pill--${liveHighlightBadge.tone}`}
                title={liveHighlightBadge.tooltip || liveHighlightBadge.text}
                data-testid="workbench-live-highlight-badge"
              >
                {liveHighlightBadge.text}
              </span>
            )}
          </div>
          <div className="wfs-popout-bar__actions">
            <button
              type="button"
              className={`aw-btn aw-btn--sm ${tab.alwaysOnTop ? 'aw-btn--primary' : 'aw-btn--secondary'}`}
              data-testid="workbench-popout-pin-toggle"
              title={t('workbenchFlow.studio.popoutPinTip')}
              onClick={() => void setTabAlwaysOnTop(tab.tabId, !tab.alwaysOnTop)}
            >
              {tab.alwaysOnTop ? <Pin size={12} aria-hidden /> : <PinOff size={12} aria-hidden />}
              <span>
                {tab.alwaysOnTop
                  ? t('workbenchFlow.studio.popoutPinActive')
                  : t('workbenchFlow.studio.popoutPinInactive')}
              </span>
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              onClick={() => void popoutTab(tab.tabId)}
            >
              <ExternalLink size={12} aria-hidden />
              <span>{t('workbenchFlow.studio.popoutBringFrontBtn')}</span>
            </button>
            <button
              type="button"
              className="aw-btn aw-btn--secondary aw-btn--sm"
              data-testid="workbench-popout-dock-btn"
              onClick={() => {
                void dockTab(tab.tabId);
                setStudioLayout('split');
              }}
            >
              <Columns2 size={12} aria-hidden />
              <span>{t('workbenchFlow.studio.dockBackSplitBtn')}</span>
            </button>
          </div>
        </div>
      )}

      <div
        ref={shellRef}
        className={`wfs-shell${showLiveSplitPane ? ' wfs-shell--split' : ''}${draggingSplit ? ' is-resizing' : ''}`}
      >
      {showLiveSplitPane ? (
        <>
          <div className="wfs-live-col" style={{ width: `${splitPct}%` }}>
            <LiveSplitViewport
              tab={tab}
              app={app}
              suspended={anyModalOpen || draggingSplit}
              highlightBadge={liveHighlightBadge}
              onPopout={async () => {
                if (tab?.tabId) {
                  setSelectedTabId(tab.tabId);
                  await popoutTab(tab.tabId);
                }
              }}
              onDock={async () => {
                if (tab?.tabId) await dockTab(tab.tabId);
              }}
              onOpenApp={() => {
                if (app) {
                  void openAppInWorkbench(app, { forceMode: 'embedded', navigateToPage: false });
                } else {
                  dispatchOpenWorkbenchApp();
                }
              }}
            />
          </div>
          <div
            className="wfs-resizer"
            role="separator"
            aria-orientation="vertical"
            aria-label={t('workbenchFlow.studio.resizeSplitAria')}
            onPointerDown={startDragSplit}
          />
        </>
      ) : (
        /* Left Rail: Business App Context & Flow Catalog (Focus 3-column mode) */
        <aside className="wfs-rail" aria-label={t('workbenchFlow.title')}>
          <div className="wfs-rail__head">
            <h2>{t('workbenchFlow.title')}</h2>
            <div className="aw-row-actions">
              {renderLayoutSwitcher()}
              <button
                type="button"
                className="aw-btn aw-btn--primary aw-btn--sm"
                data-testid="workbench-flow-new-guide"
                onClick={() => setCreateGuideOpen(true)}
              >
                <Plus size={13} aria-hidden />
                {t('workbenchFlow.studio.newBtn')}
              </button>
            </div>
          </div>

          <div className="wfs-rail__toolbar">
            <select
              data-testid="workbench-maintain-app"
              aria-label={t('workbenchFlow.app')}
              value={tab?.tabId ?? ''}
              onChange={(e) => {
                setProposalTarget(undefined);
                setSelectedTabId(e.target.value);
                setSelectedDraftId('');
                setSelectedNoteId('');
              }}
            >
              <option value="" disabled>
                {t('workbenchFlow.selectApp')}
              </option>
              {openTabsWithApp.map((x) => (
                <option value={x.tabId} key={x.tabId}>
                  {x.title}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="aw-icon-btn"
              data-testid="workbench-maintain-refresh"
              title={t('workbenchSkills.refresh')}
              aria-label={t('workbenchSkills.refresh')}
              onClick={() => refresh((n) => n + 1)}
            >
              <RefreshCw size={14} aria-hidden />
            </button>
          </div>

          <div className="wfs-rail__list">
          {!appId ? (
            <div className="aw-empty-inline">
              <p>{t('workbenchFlow.selectApp')}</p>
              <button
                type="button"
                className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => dispatchOpenWorkbenchApp()}
              >
                <Store size={13} aria-hidden />
                {t('workbenchFlow.studio.openAppCenter')}
              </button>
            </div>
          ) : loading ? (
            <p className="aw-muted aw-pad-sm">{t('workbenchSkills.loading')}</p>
          ) : !catalog ? (
            <div className="aw-banner aw-banner--warn" role="alert">
              <AlertTriangle size={14} aria-hidden />
              <span>{t('workbenchSkills.changed')}</span>
            </div>
          ) : (
            <>
              <div className="wfs-group-label">
                <span>{t('workbenchFlow.studio.groupWorkflows')}</span>
                <span className="aw-tabular">{drafts.length}</span>
              </div>
              {drafts.length === 0 ? (
                <p className="aw-muted aw-pad-sm">{t('workbenchDraft.noSkills')}</p>
              ) : (
                drafts.map((row) => {
                  const isActive = !activeNote && activeDraft?.draft_id === row.draft_id;
                  const actSt = row.activation?.status;
                  const riskTier = row.summary.risk_tier;
                  return (
                    <button
                      key={row.draft_id}
                      type="button"
                      className={`wfs-flow-item${isActive ? ' is-active' : ''}`}
                      onClick={() => {
                        setSelectedNoteId('');
                        setProposalTarget(undefined);
                        setSelectedDraftId(row.draft_id);
                      }}
                    >
                      <div className="wfs-flow-item__top">
                        <span className="wfs-flow-item__title">{row.summary.name}</span>
                        <span
                          className={`aw-pill aw-tabular aw-pill--${
                            actSt === 'active'
                              ? 'safe'
                              : row.pending || riskTier === 'write_batch'
                                ? 'warn'
                                : 'neutral'
                          }`}
                        >
                          {row.pending
                            ? t('workbenchFlow.studio.badgePending', { rev: row.flow_ref.revision })
                            : riskTier
                              ? t(`workbenchFlow.studio.riskTier_${riskTier}`)
                              : `r${row.flow_ref.revision}`}
                        </span>
                      </div>
                      <div className="wfs-flow-item__meta">
                        <span>{t('workbenchFlow.studio.stepCount', { count: row.definition.steps.length })}</span>
                        <span>·</span>
                        <span>
                          {actSt === 'active'
                            ? t('workbenchFlow.studio.statusActive')
                            : t('workbenchFlow.studio.trialRatio', { passed: row.activation?.passed ?? 0 })}
                        </span>
                      </div>
                    </button>
                  );
                })
              )}

              {teachingNotes.length > 0 && (
                <>
                  <div className="wfs-group-label">
                    <span>{t('workbenchFlow.studio.groupTeachingNotes')}</span>
                    <span className="aw-tabular">{teachingNotes.length}</span>
                  </div>
                  {teachingNotes.map((note) => {
                    const isNoteActive = activeNote?.draft_id === note.draft_id;
                    return (
                      <button
                        key={note.draft_id}
                        type="button"
                        data-testid={`workbench-teaching-note-${note.draft_id}`}
                        className={`wfs-flow-item${isNoteActive ? ' is-active' : ''}`}
                        onClick={() => {
                          setSelectedDraftId('');
                          setProposalTarget(undefined);
                          setSelectedNoteId(note.draft_id);
                        }}
                      >
                        <div className="wfs-flow-item__top">
                          <span className="wfs-flow-item__title">{note.summary.name}</span>
                          <span className="aw-pill aw-pill--warn">{t('workbenchFlow.studio.badgeNeedsReview')}</span>
                        </div>
                        <div className="wfs-flow-item__meta">
                          <span>
                            {t('workbenchFlow.studio.recordedSteps', {
                              count: note.summary.teaching.steps.length,
                            })}
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </>
              )}
            </>
          )}
        </div>

        <footer className="wfs-rail__foot">
          <strong>{t('workbenchFlow.studio.footTitle')}</strong>
          <span>{t('workbenchFlow.studio.footDesc')}</span>
        </footer>
      </aside>
      )}

      {/* Right / Center Workspace Wrapper */}
      <div className={showLiveSplitPane ? 'wfs-split-right' : 'wfs-focus-right'}>
        {showLiveSplitPane && (
          <>
            <div className="wfs-split-switcher">
              <select
                data-testid="workbench-maintain-app"
                aria-label={t('workbenchFlow.app')}
                value={tab?.tabId ?? ''}
                onChange={(e) => {
                  setProposalTarget(undefined);
                  setSelectedTabId(e.target.value);
                  setSelectedDraftId('');
                  setSelectedNoteId('');
                }}
              >
                <option value="" disabled>
                  {t('workbenchFlow.selectApp')}
                </option>
                {openTabsWithApp.map((x) => (
                  <option value={x.tabId} key={x.tabId}>
                    {x.title}
                  </option>
                ))}
              </select>

              <select
                data-testid="workbench-split-flow-select"
                aria-label={t('workbenchFlow.studio.groupWorkflows')}
                value={currentSelectorValue}
                onChange={(e) => handleSelectorChange(e.target.value)}
              >
                {proposalTarget && !activeDraft && <option disabled value="">{t('workbenchProposal.reselect')}</option>}
                {!proposalTarget && drafts.length === 0 && teachingNotes.length === 0 && (
                  <option value="">{t('workbenchDraft.noSkills')}</option>
                )}
                {drafts.length > 0 && (
                  <optgroup label={`${t('workbenchFlow.studio.groupWorkflows')} (${drafts.length})`}>
                    {drafts.map((row) => (
                      <option key={row.draft_id} value={`draft:${row.draft_id}`}>
                        {row.summary.name} · r{row.flow_ref.revision}
                      </option>
                    ))}
                  </optgroup>
                )}
                {teachingNotes.length > 0 && (
                  <optgroup label={`${t('workbenchFlow.studio.groupTeachingNotes')} (${teachingNotes.length})`}>
                    {teachingNotes.map((note) => (
                      <option key={note.draft_id} value={`note:${note.draft_id}`}>
                        [{t('workbenchFlow.studio.badgeNeedsReview')}] {note.summary.name} ({note.summary.teaching.steps.length})
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>

              <div className="wfs-split-head__ops" ref={menuWrapRef}>
                {activeDraft && isAutomationDraft && (
                  <div className="wfs-menu-anchor">
                    <button
                      type="button"
                      className={`aw-btn aw-btn--secondary aw-btn--sm${addMenuOpen ? ' is-open' : ''}`}
                      disabled={actionBusy}
                      data-testid="workbench-add-upgrade-menu"
                      aria-expanded={addMenuOpen}
                      onClick={() => {
                        setMoreMenuOpen(false);
                        setAddMenuOpen((v) => !v);
                      }}
                    >
                      <Plus size={13} aria-hidden />
                      <span>{t('workbenchFlow.studio.addUpgradeMenuBtn')}</span>
                      <ChevronDown size={12} aria-hidden />
                    </button>
                    {addMenuOpen && (
                      <div className="wfs-popover" role="menu">
                        {!firstLoopStep && (
                          <>
                            <button
                              type="button"
                              role="menuitem"
                              className="wfs-popover__item"
                              data-testid="workbench-upgrade-batch-btn"
                              onClick={() => {
                                setAddMenuOpen(false);
                                setBatchModalOpen(true);
                              }}
                            >
                              <Layers size={14} aria-hidden />
                              <div>
                                <strong>{t('workbenchFlow.studio.upgradeBatchBtn')}</strong>
                                <small>{t('workbenchFlow.studio.menuBatchDesc')}</small>
                              </div>
                            </button>
                            <button
                              type="button"
                              role="menuitem"
                              className="wfs-popover__item"
                              data-testid="workbench-upgrade-dataset-btn"
                              onClick={() => {
                                setAddMenuOpen(false);
                                setDatasetModalOpen(true);
                              }}
                            >
                              <FileSpreadsheet size={14} aria-hidden />
                              <div>
                                <strong>{t('workbenchFlow.studio.upgradeDatasetBtn')}</strong>
                                <small>{t('workbenchFlow.studio.menuDatasetDesc')}</small>
                              </div>
                            </button>
                          </>
                        )}
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item"
                          data-testid="workbench-insert-extract-btn"
                          onClick={() => {
                            setAddMenuOpen(false);
                            setExtractModalOpen(true);
                          }}
                        >
                          <Table2 size={14} aria-hidden />
                          <div>
                            <strong>{t('workbenchFlow.studio.insertExtractBtn')}</strong>
                            <small>{t('workbenchFlow.studio.menuExtractDesc')}</small>
                          </div>
                        </button>
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item"
                          data-testid="workbench-insert-if-btn"
                          onClick={() => {
                            setAddMenuOpen(false);
                            setIfModalOpen(true);
                          }}
                        >
                          <GitBranch size={14} aria-hidden />
                          <div>
                            <strong>{t('workbenchFlow.studio.insertIfBtn')}</strong>
                            <small>{t('workbenchFlow.studio.menuIfDesc')}</small>
                          </div>
                        </button>
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item"
                          data-testid="workbench-insert-human-pause-btn"
                          onClick={() => {
                            setAddMenuOpen(false);
                            setHumanPauseModalOpen(true);
                          }}
                        >
                          <Hand size={14} aria-hidden />
                          <div>
                            <strong>{t('workbenchFlow.studio.insertHumanPauseBtn')}</strong>
                            <small>{t('workbenchFlow.studio.menuPauseDesc')}</small>
                          </div>
                        </button>
                      </div>
                    )}
                  </div>
                )}

                <div className="wfs-menu-anchor">
                  <button
                    type="button"
                    className="aw-icon-btn"
                    data-testid="workbench-more-actions-menu"
                    title={t('workbenchFlow.studio.moreActionsAria')}
                    aria-label={t('workbenchFlow.studio.moreActionsAria')}
                    aria-expanded={moreMenuOpen}
                    onClick={() => {
                      setAddMenuOpen(false);
                      setMoreMenuOpen((v) => !v);
                    }}
                  >
                    <MoreHorizontal size={15} aria-hidden />
                  </button>
                  {moreMenuOpen && (
                    <div className="wfs-popover wfs-popover--compact" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        className="wfs-popover__item"
                        data-testid="workbench-flow-new-guide"
                        onClick={() => {
                          setMoreMenuOpen(false);
                          setCreateGuideOpen(true);
                        }}
                      >
                        <Plus size={14} aria-hidden />
                        <span>{t('workbenchFlow.studio.newBtn')}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="wfs-popover__item"
                        data-testid="workbench-maintain-refresh"
                        onClick={() => {
                          setMoreMenuOpen(false);
                          refresh((n) => n + 1);
                        }}
                      >
                        <RefreshCw size={14} aria-hidden />
                        <span>{t('workbenchSkills.refresh')}</span>
                      </button>
                      {activeDraft && (
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item"
                          onClick={() => {
                            setMoreMenuOpen(false);
                            setJsonModalOpen(true);
                          }}
                        >
                          <Code2 size={14} aria-hidden />
                          <span>{t('workbenchFlow.studio.viewDefinitionBtn')}</span>
                        </button>
                      )}
                      {FEATURE_APP_ASSISTANTS_UI && activeDraft && (
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item"
                          onClick={() => {
                            setMoreMenuOpen(false);
                            void openPinModal();
                          }}
                        >
                          <Pin size={14} aria-hidden />
                          <span>{t('workbenchFlow.studio.pinToAssistantBtn')}</span>
                        </button>
                      )}
                      {activeDraft && isAutomationDraft && (
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item is-danger"
                          data-testid="workbench-automation-delete-btn"
                          onClick={() => {
                            setMoreMenuOpen(false);
                            setDeleteError(null);
                            setDeleteTarget({ kind: 'draft', draft: activeDraft });
                          }}
                        >
                          <Trash2 size={14} aria-hidden />
                          <span>{t('workbenchFlow.studio.deleteDraftBtn')}</span>
                        </button>
                      )}
                      {activeNote && (
                        <button
                          type="button"
                          role="menuitem"
                          className="wfs-popover__item is-danger"
                          data-testid="workbench-teaching-delete-btn"
                          onClick={() => {
                            setMoreMenuOpen(false);
                            setDeleteError(null);
                            setDeleteTarget({ kind: 'teaching', note: activeNote });
                          }}
                        >
                          <Trash2 size={14} aria-hidden />
                          <span>{t('workbenchFlow.studio.deleteTeachingBtn')}</span>
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {renderLayoutSwitcher()}
              </div>
            </div>

            {(activeDraft || activeNote) && (
              <div className="wfs-split-tabs" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={splitTab === 'steps'}
                  data-testid="workbench-split-tab-steps"
                  className={`wfs-split-tabs__btn${splitTab === 'steps' ? ' is-active' : ''}`}
                  onClick={() => setSplitTab('steps')}
                >
                  <span>{t('workbenchFlow.studio.tabSteps')}</span>
                  <span className="wfs-split-tabs__count aw-tabular">{totalStepCount}</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={splitTab === 'inspector'}
                  data-testid="workbench-split-tab-inspector"
                  className={`wfs-split-tabs__btn${splitTab === 'inspector' ? ' is-active' : ''}`}
                  onClick={() => setSplitTab('inspector')}
                >
                  <span>{t('workbenchFlow.studio.tabInspector')}</span>
                  {(selectedStep || selectedNoteStep) && (
                    <span className="wfs-split-tabs__count aw-tabular">#{currentStepNum}</span>
                  )}
                </button>
                {activeDraft && (
                  <button
                    type="button"
                    role="tab"
                    aria-selected={splitTab === 'run'}
                    data-testid="workbench-split-tab-run"
                    className={`wfs-split-tabs__btn${splitTab === 'run' ? ' is-active' : ''}`}
                    onClick={() => setSplitTab('run')}
                  >
                    <span>{t('workbenchFlow.studio.tabRunLedger')}</span>
                    {runResult && (
                      <span
                        className={`aw-pill aw-pill--${runResult.status === 'completed' ? 'safe' : 'warn'}`}
                        style={{ padding: '0 5px', fontSize: '10.5px' }}
                      >
                        {runResult.execution_mode === 'dry_run' && runResult.status === 'completed'
                        ? t(readPage ? 'workbenchFlow.studio.previewPage' : 'workbenchFlow.studio.dryStage') : runResult.status}
                      </span>
                    )}
                  </button>
                )}
              </div>
            )}
          </>
        )}

      {/* Center Stage: Pipeline Spine + Embedded TaskEditor + Collapsible Verification Dock */}
      {(!showLiveSplitPane || splitTab !== 'inspector') && (
      <section className="wfs-center" aria-label={t('workbenchFlow.studio.canvasAria')}>
        {proposalTarget && !activeDraft ? (
          <div className="wfs-empty" role="alert">
            <Workflow size={24} aria-hidden />
            <p>{t(loading ? 'workbenchSkills.loading' : 'workbenchProposal.reselect')}</p>
          </div>
        ) : !appId ? (
          <div className="wfs-empty">
            <div className="wfs-empty__icon">
              <Workflow size={24} aria-hidden />
            </div>
            <h3>{t('workbenchFlow.studio.emptyNoAppTitle')}</h3>
            <p>{t('workbenchFlow.maintain')}</p>
            <div className="aw-row-actions">
              <button
                type="button"
                className="aw-btn aw-btn--primary"
                onClick={() => dispatchOpenWorkbenchApp()}
              >
                <Store size={14} aria-hidden />
                {t('workbenchFlow.studio.openAppCenter')}
              </button>
              <button
                type="button"
                className="aw-btn aw-btn--secondary"
                onClick={() => setCreateGuideOpen(true)}
              >
                <Plus size={14} aria-hidden />
                {t('workbenchFlow.studio.howToCreateBtn')}
              </button>
            </div>
          </div>
        ) : catalog && !catalog.access?.design ? (
          <div className="wfs-empty" data-testid="workbench-maintain-readonly">
            <div className="wfs-empty__icon">
              <ShieldCheck size={24} aria-hidden />
            </div>
            <h3>{t('workbenchFlow.studio.readonlyTitle')}</h3>
            <p>{t('workbenchFlow.readOnly')}</p>
            <button
              type="button"
              className="aw-btn aw-btn--secondary"
              onClick={() => dispatchOpenWorkbenchApp({ appId })}
            >
              <Store size={14} aria-hidden />
              {t('workbenchFlow.studio.backToPageTasks')}
            </button>
          </div>
        ) : activeNote ? (
          <>
            {!showLiveSplitPane ? (
            <header className="wfs-topbar">
              <div>
                <div className="wfs-topbar__title-row">
                  <h1>
                    <bdi>{activeNote.summary.name}</bdi>
                  </h1>
                  <span className="aw-pill aw-pill--warn">{t('workbenchFlow.studio.badgeNeedsReview')}</span>
                </div>
                <div className="wfs-topbar__sub">
                  {tab?.title} · {t('workbenchFlow.studio.teachingPreviewSub')}
                </div>
              </div>

              <div className="wfs-topbar__actions">
                <button
                  type="button"
                  className="aw-btn aw-btn--danger-subtle aw-btn--sm"
                  disabled={actionBusy}
                  data-testid="workbench-teaching-delete-btn"
                  onClick={() => {
                    setDeleteError(null);
                    setDeleteTarget({ kind: 'teaching', note: activeNote });
                  }}
                >
                  <Trash2 size={13} aria-hidden />
                  {t('workbenchFlow.studio.deleteTeachingBtn')}
                </button>
                <button
                  type="button"
                  className="aw-btn aw-btn--primary aw-btn--sm"
                  disabled={actionBusy || noteSteps.length === 0}
                  data-testid="workbench-teaching-compile-btn"
                  onClick={() => void handleCompileTeaching(activeNote)}
                >
                  <Sparkles size={13} aria-hidden />
                  {actionBusy ? t('workbenchFlow.studio.compilingBtn') : t('workbenchFlow.studio.compileDirectBtn')}
                </button>
              </div>
            </header>
            ) : (
              <div className="wfs-split-note-bar">
                <span className="aw-pill aw-pill--warn">{t('workbenchFlow.studio.badgeNeedsReview')}</span>
                <span className="aw-muted" style={{ fontSize: '12px', flex: '1 1 0%', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {t('workbenchFlow.studio.teachingPreviewSub')}
                </span>
                <button
                  type="button"
                  className="aw-btn aw-btn--primary aw-btn--sm"
                  disabled={actionBusy || noteSteps.length === 0}
                  data-testid="workbench-teaching-compile-btn"
                  onClick={() => void handleCompileTeaching(activeNote)}
                >
                  <Sparkles size={13} aria-hidden />
                  {actionBusy ? t('workbenchFlow.studio.compilingBtn') : t('workbenchFlow.studio.compileDirectBtn')}
                </button>
              </div>
            )}

            <div className="wfs-canvas">
              <div className="wfs-canvas__inner">
                {actionError && (
                  <div className="aw-banner aw-banner--danger" role="alert" style={{ marginBottom: '12px' }}>
                    <AlertTriangle size={14} aria-hidden />
                    <span>{actionError}</span>
                  </div>
                )}

                {(!activeNote.summary.teaching.controls ||
                  Object.keys(activeNote.summary.teaching.controls).length === 0) && (
                  <div className="aw-banner aw-banner--warn" role="status" style={{ marginBottom: '12px' }}>
                    <AlertTriangle size={14} aria-hidden />
                    <span>{t('workbenchFlow.studio.teachingNoHintsNotice')}</span>
                  </div>
                )}

                {activeNote.summary.teaching.gaps.length > 0 && (
                  <div className="aw-banner aw-banner--warn" role="status" style={{ marginBottom: '12px' }}>
                    <AlertTriangle size={14} aria-hidden />
                    <span>
                      {t('workbenchFlow.studio.teachingGapsTitle', {
                        count: activeNote.summary.teaching.gaps.length,
                      })}
                      ：
                      {activeNote.summary.teaching.gaps
                        .map((g) => t(`workbenchTeaching.reason.${g.reason}`))
                        .join(' / ')}
                    </span>
                  </div>
                )}

                <div className="wfs-spine" role="list" aria-label={t('workbenchFlow.studio.stepsAria')}>
                  {noteSteps.map((step, idx) => {
                    const selected = idx === safeStepIdx;
                    const hint = step.control_ref ? activeNote.summary.teaching.controls?.[step.control_ref] : undefined;
                    const label = hint?.accessibleName || hint?.labelText || hint?.textExact;
                    const hintMeta = hint
                      ? [
                          hint.tag,
                          hint.testId ? `testId=${hint.testId}` : null,
                          hint.idAttr ? `id=${hint.idAttr}` : null,
                          hint.tableContext?.columnHeader ? `列「${hint.tableContext.columnHeader}」` : null,
                        ]
                          .filter(Boolean)
                          .join(' · ')
                      : '';
                    return (
                      <div
                        key={idx}
                        className={`wfs-spine-node${selected ? ' is-selected' : ''}`}
                        role="listitem"
                      >
                        <span className="wfs-spine-badge">{idx + 1}</span>
                        <div className="wfs-step-card-wrap">
                          <button
                            type="button"
                            className="wfs-step-card"
                            onClick={() => setSelectedStepIdx(idx)}
                          >
                            <div className="wfs-step-card__main">
                              <div className="wfs-step-card__head">
                                <span
                                  className="wfs-step-card__title"
                                  title={`${t(`workbenchTeaching.kind.${step.kind}`)}${label ? `「${label}」` : ''}`}
                                >
                                  {t(`workbenchTeaching.kind.${step.kind}`)}
                                  {label ? `「${label}」` : ''}
                                </span>
                                <span className="wfs-step-card__op">{step.kind}</span>
                              </div>
                              <div className="wfs-step-card__meta">
                                {hintMeta
                                  ? t('workbenchFlow.studio.teachingStepWithHint', { hint: hintMeta })
                                  : t('workbenchFlow.studio.teachingStepNoHint', {
                                      frame: step.frame,
                                      control: step.control,
                                    })}
                              </div>
                            </div>
                            <ChevronRight size={14} aria-hidden />
                          </button>
                          {showLiveSplitPane && (
                            <button
                              type="button"
                              className="aw-icon-btn wfs-step-run-btn"
                              title={t('workbenchFlow.studio.editLocatorBtn')}
                              aria-label={t('workbenchFlow.studio.editLocatorBtn')}
                              onClick={() => {
                                setSelectedStepIdx(idx);
                                setSplitTab('inspector');
                              }}
                            >
                              <SlidersHorizontal size={12} aria-hidden />
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </>
        ) : !activeDraft || !activeSummary ? (
          <div className="wfs-empty">
            <div className="wfs-empty__icon">
              <Workflow size={24} aria-hidden />
            </div>
            <h3>{loading ? t('workbenchSkills.loading') : t('workbenchFlow.studio.emptyNoDraftTitle')}</h3>
            <p>{t('workbenchFlow.studio.emptyNoDraftDesc')}</p>
            {!loading && (
              <div className="aw-row-actions">
                <button
                  type="button"
                  className="aw-btn aw-btn--primary"
                  onClick={() => dispatchOpenWorkbenchApp({ appId, drawerIntent: 'teach' })}
                >
                  <Play size={14} aria-hidden />
                  {t('workbenchFlow.studio.goTeachBtn')}
                </button>
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary"
                  onClick={() => dispatchOpenWorkbenchApp({ appId, drawerIntent: 'pick' })}
                >
                  <Target size={14} aria-hidden />
                  {t('workbenchFlow.studio.goPickBtn')}
                </button>
              </div>
            )}
          </div>
        ) : (
          <>
            {!showLiveSplitPane && (
            <header className="wfs-topbar">
              <div>
                <div className="wfs-topbar__title-row">
                  <h1>
                    <bdi>{activeSummary.name}</bdi>
                  </h1>
                  <span
                    className={`aw-pill aw-tabular aw-pill--${
                      activationStatus === 'active'
                        ? 'safe'
                        : activeDraft.pending || activeSummary.risk_tier === 'write_batch'
                          ? 'warn'
                          : 'neutral'
                    }`}
                  >
                    {activationStatus === 'active'
                      ? t('workbenchFlow.studio.activeRevBadge', { rev: activeDraft.flow_ref.revision })
                      : activeDraft.pending
                        ? t('workbenchFlow.studio.pendingRevBadge', { rev: activeDraft.flow_ref.revision })
                        : activeSummary.risk_tier
                          ? `${t(`workbenchFlow.studio.riskTier_${activeSummary.risk_tier}`)} · r${activeDraft.flow_ref.revision}`
                          : `r${activeDraft.flow_ref.revision}`}
                  </span>
                </div>
                <div className="wfs-topbar__sub">
                  {tab?.title} · {t('workbenchFlow.studio.headerSub')}
                </div>
              </div>

              <div className="wfs-topbar__actions">
                {isAutomationDraft && (
                  <>
                    {!firstLoopStep && (
                      <>
                        <button
                          type="button"
                          className="aw-btn aw-btn--secondary aw-btn--sm"
                          disabled={actionBusy}
                          data-testid="workbench-upgrade-batch-btn"
                          onClick={() => setBatchModalOpen(true)}
                        >
                          <Layers size={13} aria-hidden />
                          {t('workbenchFlow.studio.upgradeBatchBtn')}
                        </button>
                        <button
                          type="button"
                          className="aw-btn aw-btn--secondary aw-btn--sm"
                          disabled={actionBusy}
                          data-testid="workbench-upgrade-dataset-btn"
                          onClick={() => setDatasetModalOpen(true)}
                        >
                          <FileSpreadsheet size={13} aria-hidden />
                          {t('workbenchFlow.studio.upgradeDatasetBtn')}
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      disabled={actionBusy}
                      data-testid="workbench-insert-extract-btn"
                      onClick={() => setExtractModalOpen(true)}
                    >
                      <Table2 size={13} aria-hidden />
                      {t('workbenchFlow.studio.insertExtractBtn')}
                    </button>
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      disabled={actionBusy}
                      data-testid="workbench-insert-if-btn"
                      onClick={() => setIfModalOpen(true)}
                    >
                      <GitBranch size={13} aria-hidden />
                      {t('workbenchFlow.studio.insertIfBtn')}
                    </button>
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      disabled={actionBusy}
                      data-testid="workbench-insert-human-pause-btn"
                      onClick={() => setHumanPauseModalOpen(true)}
                    >
                      <Hand size={13} aria-hidden />
                      {t('workbenchFlow.studio.insertHumanPauseBtn')}
                    </button>
                  </>
                )}
                {isAutomationDraft && (
                  <button
                    type="button"
                    className="aw-btn aw-btn--danger-subtle aw-btn--sm"
                    disabled={actionBusy}
                    data-testid="workbench-automation-delete-btn"
                    onClick={() => {
                      setDeleteError(null);
                      setDeleteTarget({ kind: 'draft', draft: activeDraft });
                    }}
                  >
                    <Trash2 size={13} aria-hidden />
                    {t('workbenchFlow.studio.deleteDraftBtn')}
                  </button>
                )}
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary aw-btn--sm"
                  onClick={() => setJsonModalOpen(true)}
                >
                  <Code2 size={13} aria-hidden />
                  {t('workbenchFlow.studio.viewDefinitionBtn')}
                </button>
                {FEATURE_APP_ASSISTANTS_UI && (
                  <button
                    type="button"
                    className="aw-btn aw-btn--secondary aw-btn--sm"
                    onClick={() => void openPinModal()}
                  >
                    <Pin size={13} aria-hidden />
                    {t('workbenchFlow.studio.pinToAssistantBtn')}
                  </button>
                )}
                {!liveLinkedView && (
                  <button
                    type="button"
                    className="aw-btn aw-btn--primary aw-btn--sm"
                    onClick={() => dispatchOpenWorkbenchApp({ appId, drawerIntent: 'tasks' })}
                  >
                    <Play size={13} aria-hidden />
                    {t('workbenchFlow.studio.trialOnPageBtn')}
                  </button>
                )}
              </div>
            </header>
            )}

            {showLiveSplitPane && splitTab === 'run' ? (
              <div className="wfs-canvas wfs-run-pane" data-testid="workbench-split-run-pane">
                <div className="wfs-canvas__inner">
                  {actionError && (
                    <div className="aw-banner aw-banner--danger" role="alert">
                      <AlertTriangle size={14} aria-hidden />
                      <span>{actionError}</span>
                    </div>
                  )}
                  {renderRunLedgerBody()}
                </div>
              </div>
            ) : (
            <div className="wfs-canvas">
              <div className="wfs-canvas__inner">
                {actionError && (
                  <div className="aw-banner aw-banner--danger" role="alert" style={{ marginBottom: '12px' }}>
                    <AlertTriangle size={14} aria-hidden />
                    <span>{actionError}</span>
                  </div>
                )}

                {isAutomationDraft && (activeDraft.catalog?.review_items?.length ?? 0) > 0 && (() => {
                  const reviewItems = activeDraft.catalog!.review_items;
                  const manualCount = reviewItems.filter((it) => it.code === 'MANUAL_STEP').length;
                  return (
                    <details className="wfs-review-fold" data-testid="workbench-review-items-fold">
                      <summary className="wfs-review-fold__summary">
                        <span className="wfs-review-fold__left">
                          <AlertTriangle size={14} aria-hidden />
                          <strong>{t('workbenchFlow.studio.reviewItemsTitle', { count: reviewItems.length })}</strong>
                          <span className="aw-muted">{t('workbenchFlow.studio.reviewItemsExpandHint')}</span>
                        </span>
                        {manualCount > 0 && (
                          <button
                            type="button"
                            className="aw-btn aw-btn--secondary aw-btn--sm"
                            disabled={actionBusy}
                            data-testid="workbench-convert-all-pauses-btn"
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              void handleReviseAutomation('convert_pause_to_click', { convert_all: true });
                            }}
                          >
                            <MousePointerClick size={12} aria-hidden />
                            {t('workbenchFlow.studio.convertAllPausesBtn', { count: manualCount })}
                          </button>
                        )}
                      </summary>
                      <ul className="wfs-review-fold__list">
                        {reviewItems.map((item, idx) => (
                          <li key={idx}>
                            <button
                              type="button"
                              className="wfs-review-fold__item"
                              onClick={() => {
                                const hitIdx = flatSteps.findIndex((s) => s.id === item.step_id);
                                if (hitIdx >= 0) {
                                  setSelectedStepId(item.step_id);
                                  setSelectedStepIdx(hitIdx);
                                }
                              }}
                            >
                              {item.code.startsWith('recording_')
                                ? t(`workbenchFlow.studio.${item.code}`)
                                : item.message}
                            </button>
                          </li>
                        ))}
                      </ul>
                    </details>
                  );
                })()}

                {isAutomationDraft && dynamicInputEntries.length > 0 && (
                  <details
                    className="wfs-trial-inputs"
                    open={trialInputsOpen}
                    onToggle={(ev) => setTrialInputsOpen((ev.currentTarget as HTMLDetailsElement).open)}
                    data-testid="workbench-trial-inputs-fold"
                  >
                    <summary className="wfs-trial-inputs__summary">
                      <span className="wfs-trial-inputs__title">
                        <strong>
                          {t('workbenchFlow.studio.trialInputsTitle', {
                            filled: filledTrialInputCount,
                            total: dynamicInputEntries.length,
                          })}
                        </strong>
                        <span className="aw-muted">{t('workbenchFlow.studio.trialInputsMemoryHint')}</span>
                      </span>
                    </summary>
                    <div className="wfs-trial-inputs__grid">
                      {dynamicInputEntries.map((entry) => (
                        <label key={entry.ref} className="wfs-trial-inputs__field">
                          <span>{entry.label} {selectionHints.has(entry.ref) &&
                            <small>{t('workbenchFlow.studio.' + selectionHints.get(entry.ref))}</small>}</span>
                          <input
                            type="text"
                            maxLength={readPage || experience ? 120 : 4096}
                          autoComplete="off"
                            value={trialInputs[entry.ref] ?? ''}
                            placeholder={t('workbenchFlow.studio.trialInputPlaceholder', { label: entry.label })}
                            data-testid={`workbench-trial-input-${entry.ref}`}
                            disabled={runBusy || Boolean(stepRunId) || Boolean(preflightData)}
                            onChange={event => changeTrialInput(entry.ref, event.currentTarget.value)}
                          />
                        </label>
                      ))}
                    </div>
                  </details>
                )}

                {/* Connected Visual Execution Spine (supports M3 indented blocks for table.for_each_row / flow.if) */}
                <div className="wfs-spine" role="list" aria-label={t('workbenchFlow.studio.stepsAria')}>
                  {(() => {
                    const executableSingleOps = new Set([
                      'browser.click',
                      'browser.fill',
                      'browser.select',
                      'browser.check',
                      'browser.wait_for',
                      'data.extract_fields',
                    ]);
                    const renderLeaf = (step: DefinitionStep, keyPrefix: string, badgeNum: number) => {
                      const selected = selectedStep === step;
                      const tref = step.target_ref || step.row_ref || step.table_ref;
                      const targetSpec = tref ? activeDraft.catalog?.targets?.[tref] : undefined;
                      const canStepOver = !recordingBlocked && !readPage && Boolean(
                        isAutomationDraft &&
                          step.id &&
                          step.op &&
                          executableSingleOps.has(step.op) &&
                          targetSpec?.within_ref !== '$current_row' &&
                          (step.value_binding ?? step.option_binding)?.source !== 'row_field' &&
                          tab?.tabId,
                      );
                      const stepTitleText = formatStepTitle(step, badgeNum - 1);
                      const hasVerifiableForStep = Boolean(
                        targetSpec?.strategies?.some((st) => HIGHLIGHT_SUPPORTED_BY.has(st.by)),
                      );
                      return (
                        <div
                          key={step.id ?? keyPrefix}
                          className={`wfs-spine-node${selected ? ' is-selected' : ''}`}
                          role="listitem"
                        >
                          <span className="wfs-spine-badge">{badgeNum}</span>
                          <div className="wfs-step-card-col">
                            <div className="wfs-step-card-wrap">
                              <button
                                type="button"
                                className="wfs-step-card"
                                onClick={() => {
                                  setSelectedStepId(step.id || '');
                                  setSelectedStepIdx(Math.max(0, flatSteps.indexOf(step)));
                                }}
                              >
                                <div className="wfs-step-card__main">
                                  <div className="wfs-step-card__head">
                                    <span className="wfs-step-card__title" title={stepTitleText}>
                                      {stepTitleText}
                                    </span>
                                    {step.mutating && (
                                      <span className="aw-pill aw-pill--warn">{t('workbenchFlow.studio.mutatingTag')}</span>
                                    )}
                                    {(step.op === 'browser.fill' || step.op === 'browser.select') && (() => {
                                      const b = step.op === 'browser.fill' ? step.value_binding : step.option_binding;
                                      if (b?.source !== 'input' || !b.ref) return null;
                                      const hasVal = Boolean((trialInputs[b.ref] ?? '').trim());
                                      return (
                                        <span className={`aw-pill ${hasVal ? 'aw-pill--safe' : 'aw-pill--neutral'}`}>
                                          {hasVal
                                            ? t('workbenchFlow.studio.trialInputFilledBadge')
                                            : t('workbenchFlow.studio.trialInputEmptyBadge')}
                                        </span>
                                      );
                                    })()}
                                    {step.op && <span className="wfs-step-card__op">{step.op}</span>}
                                  </div>
                                  <div className="wfs-step-card__meta" title={targetSpec?.label || undefined}>
                                    {[
                                      step.id ? `id: ${step.id}` : null,
                                      targetSpec ? `${t('workbenchFlow.studio.targetLocatorTitle')}: ${targetSpec.label}` : null,
                                      targetSpec?.within_ref ? `scope: ${targetSpec.within_ref}` : null,
                                      step.source_ref ? `${t('workbenchFlow.studio.sourceLabel')}: ${step.source_ref}` : null,
                                      step.format ? step.format.toUpperCase() : null,
                                      Array.isArray(step.fields) && step.fields.length > 0
                                        ? `${t('workbenchFlow.studio.fieldsLabel')}: ${step.fields.join(', ')}`
                                        : null,
                                    ]
                                      .filter(Boolean)
                                      .join(' · ') || t('workbenchFlow.studio.controlledStepHint')}
                                  </div>
                                </div>
                                {!showLiveSplitPane && <ChevronRight size={14} aria-hidden />}
                              </button>
                              {canStepOver && (
                                <button
                                  type="button"
                                  className="aw-icon-btn wfs-step-run-btn"
                                  disabled={runBusy || Boolean(stepRunId)}
                                  title={t('workbenchFlow.studio.runSingleStepBtn')}
                                  aria-label={t('workbenchFlow.studio.runSingleStepBtn')}
                                  data-testid={`workbench-single-step-run-${step.id}`}
                                  onClick={() => step.id && void handleRunSingleStep(step.id)}
                                >
                                  <Play size={12} aria-hidden />
                                </button>
                              )}
                              {showLiveSplitPane && !selected && (
                                <button
                                  type="button"
                                  className="aw-icon-btn wfs-step-run-btn"
                                  title={t('workbenchFlow.studio.editLocatorBtn')}
                                  aria-label={t('workbenchFlow.studio.editLocatorBtn')}
                                  data-testid={`workbench-step-inspect-${step.id ?? badgeNum}`}
                                  onClick={() => {
                                    setSelectedStepId(step.id || '');
                                    setSelectedStepIdx(Math.max(0, flatSteps.indexOf(step)));
                                    setSplitTab('inspector');
                                  }}
                                >
                                  <SlidersHorizontal size={12} aria-hidden />
                                </button>
                              )}
                            </div>
                            {showLiveSplitPane && selected && (
                              <div className="wfs-step-quickbar">
                                {hasVerifiableForStep && tab?.tabId && (
                                  <button
                                    type="button"
                                    className="wfs-quickbar-btn"
                                    disabled={verifyBusy}
                                    onClick={() => void handleVerifyHighlight(false)}
                                  >
                                    <Crosshair size={12} aria-hidden />
                                    <span>{t('workbenchFlow.studio.reHighlightLiveBtn')}</span>
                                  </button>
                                )}
                                {isAutomationDraft && step.op === 'human.pause' && step.reason_code === 'manual_step_review' && tref && (
                                  <button
                                    type="button"
                                    className="wfs-quickbar-btn is-primary"
                                    disabled={actionBusy}
                                    data-testid="workbench-inline-convert-pause-btn"
                                    onClick={() =>
                                      step.id &&
                                      void handleReviseAutomation('convert_pause_to_click', { step_id: step.id })
                                    }
                                  >
                                    <MousePointerClick size={12} aria-hidden />
                                    <span>{t('workbenchFlow.studio.convertPauseToClickBtn')}</span>
                                  </button>
                                )}
                                {isAutomationDraft && step.id && tab?.tabId && (
                                  <button
                                    type="button"
                                    className="wfs-quickbar-btn"
                                    disabled={actionBusy || pickInsertBusy}
                                    title={t('workbenchFlow.studio.insertPickedBeforeTip')}
                                    data-testid="workbench-inline-insert-picked-btn"
                                    onClick={() => step.id && void handleInsertPickedClickBefore(step.id)}
                                  >
                                    <Plus size={12} aria-hidden />
                                    <span>
                                      {pickInsertBusy
                                        ? t('workbenchFlow.studio.pickingInsertBusy')
                                        : t('workbenchFlow.studio.insertPickedBeforeBtn')}
                                    </span>
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="wfs-quickbar-btn"
                                  onClick={() => setSplitTab('inspector')}
                                >
                                  <SlidersHorizontal size={12} aria-hidden />
                                  <span>{t('workbenchFlow.studio.editLocatorBtn')}</span>
                                </button>
                                {isAutomationDraft && step.id && flatSteps.length > 1 && (
                                  <button
                                    type="button"
                                    className="wfs-quickbar-btn is-danger"
                                    disabled={actionBusy}
                                    title={t('workbenchFlow.studio.deleteStepTip')}
                                    data-testid="workbench-inline-delete-step-btn"
                                    onClick={() => step.id && void handleDeleteStep(step.id)}
                                  >
                                    <Trash2 size={12} aria-hidden />
                                    <span>{t('workbenchFlow.studio.deleteStepBtn')}</span>
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    };

                    const renderNode = (step: DefinitionStep, keyPrefix: string): React.ReactNode => {
                      const badgeNum = Math.max(1, flatSteps.indexOf(step) + 1);
                      const selected = selectedStep === step;
                      if (step.op === 'table.for_each_row') {
                        return (
                          <div
                            key={step.id ?? keyPrefix}
                            className={`wfs-block wfs-block--loop${selected ? ' is-selected' : ''}`}
                            role="listitem"
                          >
                            <button
                              type="button"
                              className="wfs-block__head"
                              onClick={() => {
                                setSelectedStepId(step.id || '');
                                setSelectedStepIdx(badgeNum - 1);
                              }}
                            >
                              <div className="wfs-step-card__main">
                                <div className="wfs-step-card__head">
                                  <Layers size={14} aria-hidden />
                                  <span className="wfs-step-card__title">{formatStepTitle(step, badgeNum - 1)}</span>
                                  <span className="aw-pill aw-pill--neutral">
                                    ≤ {step.max_pages ?? 500} 页 / {step.max_rows ?? 5000} 条
                                  </span>
                                  <span className="wfs-step-card__op">{step.op}</span>
                                </div>
                                <div className="wfs-step-card__meta">
                                  {t('workbenchFlow.studio.loopBodyLabel')}
                                  {step.pagination?.mode === 'next_button'
                                    ? ` · ${t('workbenchFlow.studio.paginationNextBtn')}`
                                    : ` · ${t('workbenchFlow.studio.paginationCurrentOnly')}`}
                                </div>
                              </div>
                              <ChevronRight size={14} aria-hidden />
                            </button>
                            <div className="wfs-block__children">
                              {(step.body ?? []).map((child, ci) => renderNode(child, `${keyPrefix}-b-${ci}`))}
                            </div>
                          </div>
                        );
                      }
                      if (step.op === 'flow.if') {
                        return (
                          <div
                            key={step.id ?? keyPrefix}
                            className={`wfs-block wfs-block--if${selected ? ' is-selected' : ''}`}
                            role="listitem"
                          >
                            <button
                              type="button"
                              className="wfs-block__head"
                              onClick={() => {
                                setSelectedStepId(step.id || '');
                                setSelectedStepIdx(badgeNum - 1);
                              }}
                            >
                              <div className="wfs-step-card__main">
                                <div className="wfs-step-card__head">
                                  <GitBranch size={14} aria-hidden />
                                  <span className="wfs-step-card__title">{formatStepTitle(step, badgeNum - 1)}</span>
                                  <span className="wfs-step-card__op">{step.op}</span>
                                </div>
                              </div>
                              <ChevronRight size={14} aria-hidden />
                            </button>
                            <div className="wfs-block__children">
                              <div className="wfs-block__branch-label">{t('workbenchFlow.studio.branchThenLabel')}</div>
                              {(step.then ?? []).map((child, ci) => renderNode(child, `${keyPrefix}-t-${ci}`))}
                              {Array.isArray(step.else) && step.else.length > 0 && (
                                <>
                                  <div className="wfs-block__branch-label">{t('workbenchFlow.studio.branchElseLabel')}</div>
                                  {step.else.map((child, ci) => renderNode(child, `${keyPrefix}-e-${ci}`))}
                                </>
                              )}
                            </div>
                          </div>
                        );
                      }
                      return renderLeaf(step, keyPrefix, badgeNum);
                    };

                    return steps.map((s, idx) => renderNode(s, `top-${idx}`));
                  })()}
                </div>

                {/* Real P5.10 TaskEditor for read-only ReadPlan drafts only */}
                {!isAutomationDraft && activeDraft.editable && appId && agent && mode && (
                  <section className="wfs-editor-section gwb-task-draft">
                    <div className="wfs-editor-section__head">
                      <h3>{t('workbenchFlow.studio.editorSectionTitle')}</h3>
                      <span className="aw-pill aw-pill--neutral">Definition v2</span>
                    </div>
                    <TaskEditor
                      key={activeDraft.edit_version}
                      professional
                      row={activeDraft}
                      scope={{ app_id: appId, agent_id: agent, mode }}
                      disabled={false}
                      onChange={() => refresh((n) => n + 1)}
                    />
                  </section>
                )}
              </div>
            </div>
            )}

            {/* Slim Sticky Run Bar in Live Split mode; Collapsible 44px Verification Dock in Focus 3-Col mode */}
            {showLiveSplitPane ? (
              <footer className="wfs-split-runbar" aria-label={t('workbenchFlow.studio.dockAria')}>
                {renderRunActionButtons(true)}
              </footer>
            ) : (
            <section className="wfs-dock" aria-label={t('workbenchFlow.studio.dockAria')}>
              <div className="wfs-dock__bar">
                <button
                  type="button"
                  className="wfs-dock__toggle"
                  aria-expanded={dockExpanded}
                  onClick={() => setDockExpanded((v) => !v)}
                >
                  {dockExpanded ? <ChevronDown size={15} aria-hidden /> : <ChevronUp size={15} aria-hidden />}
                  <span>
                    {isAutomationDraft ? t('workbenchFlow.studio.batchDockTitle') : t('workbenchFlow.studio.dockTitle')}
                  </span>
                  {!isAutomationDraft && (
                    <span
                      className={`aw-pill aw-tabular aw-pill--${
                        activationStatus === 'active' || activationPassed >= 2 ? 'safe' : 'neutral'
                      }`}
                    >
                      {t('workbenchFlow.studio.trialRatio', { passed: activationPassed })}
                    </span>
                  )}
                  {isAutomationDraft && runResult && (
                    <span
                      className={`aw-pill aw-tabular aw-pill--${
                        runResult.status === 'completed' ? 'safe' : 'warn'
                      }`}
                    >
                      {runResult.execution_mode === 'dry_run' && runResult.status === 'completed'
                        ? t(readPage ? 'workbenchFlow.studio.previewPage' : 'workbenchFlow.studio.dryStage') : runResult.status} · {t('workbenchFlow.studio.runCounterZeroLlm')}
                    </span>
                  )}
                </button>
                {renderRunActionButtons(false)}
              </div>
              {dockExpanded && (
                <div className="wfs-dock__body">
                  {renderRunLedgerBody()}
                </div>
              )}
            </section>
            )}
          </>
        )}
      </section>
      )}

      {/* Right Contextual Step Inspector (full-height tab in Live Split; 3rd column in Focus 3-Col) */}
      {(!showLiveSplitPane || splitTab === 'inspector') && (
      <aside className="wfs-inspector" aria-label={t('workbenchFlow.studio.inspectorAria')}>
        <div className="wfs-inspector__head">
          <div className="wfs-inspector__head-left">
            {showLiveSplitPane && (
              <button
                type="button"
                className="aw-btn aw-btn--secondary aw-btn--sm"
                data-testid="workbench-inspector-back-btn"
                onClick={() => setSplitTab('steps')}
              >
                <ArrowLeft size={12} aria-hidden />
                <span>{t('workbenchFlow.studio.backToStepsBtn')}</span>
              </button>
            )}
            <h3>
              {selectedStep || selectedNoteStep
                ? t('workbenchFlow.studio.inspectorStepTitle', {
                    index: currentStepNum,
                  })
                : t('workbenchFlow.studio.inspectorEmptyTitle')}
            </h3>
          </div>
          <div className="wfs-inspector__head-right">
            {showLiveSplitPane && totalStepCount > 1 && (
              <div className="wfs-step-nav">
                <button
                  type="button"
                  className="aw-icon-btn"
                  disabled={currentStepNum <= 1}
                  aria-label={t('workbenchFlow.studio.prevStepAria')}
                  title={t('workbenchFlow.studio.prevStepAria')}
                  onClick={() => stepToIndex(currentStepNum - 2)}
                >
                  <ChevronLeft size={13} aria-hidden />
                </button>
                <span className="aw-tabular wfs-step-nav__label">
                  {currentStepNum}/{totalStepCount}
                </span>
                <button
                  type="button"
                  className="aw-icon-btn"
                  disabled={currentStepNum >= totalStepCount}
                  aria-label={t('workbenchFlow.studio.nextStepAria')}
                  title={t('workbenchFlow.studio.nextStepAria')}
                  onClick={() => stepToIndex(currentStepNum)}
                >
                  <ChevronRight size={13} aria-hidden />
                </button>
              </div>
            )}
            {(selectedStep?.op || selectedNoteStep?.kind) && (
              <span className="wfs-step-card__op">{selectedStep?.op || selectedNoteStep?.kind}</span>
            )}
          </div>
        </div>

        <div className="wfs-inspector__body">
          {activeNote && selectedNoteStep ? (
            <>
              <div>
                <div className="wfs-kv">
                  <span className="wfs-kv__k">{t('workbenchFlow.studio.stepNameLabel')}</span>
                  <span
                    className="wfs-kv__v wfs-kv__v--clamp"
                    title={`${t(`workbenchTeaching.kind.${selectedNoteStep.kind}`)}${
                      selectedNoteHint?.accessibleName || selectedNoteHint?.labelText || selectedNoteHint?.textExact
                        ? `「${selectedNoteHint?.accessibleName || selectedNoteHint?.labelText || selectedNoteHint?.textExact}」`
                        : ''
                    }`}
                  >
                    {t(`workbenchTeaching.kind.${selectedNoteStep.kind}`)}
                    {selectedNoteHint?.accessibleName || selectedNoteHint?.labelText || selectedNoteHint?.textExact
                      ? `「${selectedNoteHint?.accessibleName || selectedNoteHint?.labelText || selectedNoteHint?.textExact}」`
                      : ''}
                  </span>
                </div>
                <div className="wfs-kv">
                  <span className="wfs-kv__k">{t('workbenchFlow.studio.targetLocatorTitle')}</span>
                  <span className="wfs-kv__v aw-mono">
                    {selectedNoteStep.control_ref || `f${selectedNoteStep.frame}:c${selectedNoteStep.control}`}
                  </span>
                </div>
              </div>

              {verifiableStrategies.length > 0 ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <div className="aw-row-actions">
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      disabled={verifyBusy || !tab?.tabId}
                      data-testid="workbench-highlight-verify-btn"
                      onClick={() => void handleVerifyHighlight(false)}
                    >
                      <Crosshair size={13} aria-hidden />
                      {verifyBusy
                        ? t('workbenchFlow.studio.verifyingHighlightBtn')
                        : liveLinkedView
                          ? t('workbenchFlow.studio.reHighlightLiveBtn')
                          : t('workbenchFlow.studio.verifyHighlightBtn')}
                    </button>
                    {!liveLinkedView && (
                      <button
                        type="button"
                        className="aw-btn aw-btn--secondary aw-btn--sm"
                        disabled={verifyBusy || !tab?.tabId}
                        onClick={() => void handleVerifyHighlight(true)}
                      >
                        <ExternalLink size={13} aria-hidden />
                        {t('workbenchFlow.studio.verifyOnPageBtn')}
                      </button>
                    )}
                  </div>
                  {verifyResult && (
                    <div
                      className={`aw-banner aw-banner--${
                        verifyResult.ok && (verifyResult.status === 'unique' || verifyResult.status === 'multiple')
                          ? 'info'
                          : verifyResult.ok && verifyResult.status === 'ambiguous'
                            ? 'warn'
                            : verifyResult.reason === 'TAB_BUSY_WITH_AI'
                              ? 'info'
                              : 'warn'
                      }`}
                      role="status"
                    >
                      <span>
                        {!verifyResult.ok
                          ? verifyResult.reason === 'TAB_BUSY_WITH_AI'
                            ? t('workbenchFlow.studio.badgeBusyShort')
                            : t('workbenchFlow.studio.verifyUnavailable')
                          : verifyResult.status === 'unique'
                            ? t('workbenchFlow.studio.verifyUnique')
                            : verifyResult.status === 'multiple'
                              ? t('workbenchFlow.studio.verifyMultiple', { count: verifyResult.matchCount ?? 0 })
                              : verifyResult.status === 'ambiguous'
                                ? t('workbenchFlow.studio.verifyAmbiguous', { count: verifyResult.matchCount ?? 0 })
                                : t('workbenchFlow.studio.verifyNone')}
                      </span>
                    </div>
                  )}
                  <details>
                    <summary style={{ cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}>
                      {t('workbenchFlow.studio.locatorStrategiesTitle', { count: activeStrategies.length })}
                    </summary>
                    <ul style={{ margin: '6px 0 0 16px', padding: 0, fontSize: '12px' }}>
                      {activeStrategies.map((st, i) => (
                        <li key={i} className="aw-mono">
                          {summarizeStrategy(st)}
                        </li>
                      ))}
                    </ul>
                  </details>
                </div>
              ) : (
                <p className="aw-muted" style={{ fontSize: '12px' }}>
                  {t('workbenchFlow.studio.noStrategiesHint')}
                </p>
              )}

              {selectedNoteHint && (
                <details>
                  <summary style={{ cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}>
                    {t('workbenchFlow.studio.stepJsonTitle')}
                  </summary>
                  <pre className="wfs-json-box">{JSON.stringify(selectedNoteHint, null, 2)}</pre>
                </details>
              )}
            </>
          ) : !activeDraft || !activeSummary || !selectedStep ? (
            <p className="aw-muted">{t('workbenchFlow.studio.inspectorEmptyDesc')}</p>
          ) : (
            <>
              <div>
                <div className="wfs-kv">
                  <span className="wfs-kv__k">{t('workbenchFlow.studio.stepNameLabel')}</span>
                  <span
                    className="wfs-kv__v wfs-kv__v--clamp"
                    title={formatStepTitle(selectedStep, safeStepIdx)}
                  >
                    {formatStepTitle(selectedStep, safeStepIdx)}
                  </span>
                </div>
                {selectedStep.id && (
                  <div className="wfs-kv">
                    <span className="wfs-kv__k">{t('workbenchFlow.studio.stepIdLabel')}</span>
                    <span className="wfs-kv__v aw-mono">{selectedStep.id}</span>
                  </div>
                )}
                {selectedStep.source_ref && (
                  <div className="wfs-kv">
                    <span className="wfs-kv__k">{t('workbenchFlow.studio.sourceLabel')}</span>
                    <span className="wfs-kv__v aw-mono">{selectedStep.source_ref}</span>
                  </div>
                )}
                {selectedTargetSpec && (
                  <div className="wfs-kv">
                    <span className="wfs-kv__k">{t('workbenchFlow.studio.batchTarget')}</span>
                    <span className="wfs-kv__v">
                      {selectedTargetSpec.within_ref === '$current_row' ? t('workbenchFlow.studio.rowScope')
                        : selectedTargetSpec.within_ref || t('workbenchFlow.studio.pageScope')}
                    </span>
                  </div>
                )}
                {['browser.fill', 'browser.check', 'browser.select'].includes(selectedStep.op || '') && (
                  <div className="wfs-field">
                    <strong>{t('workbenchFlow.studio.effectStage')}</strong>
                    <span>{t('workbenchFlow.studio.verifiedField')}</span>
                    {selectedStep.op === 'browser.select' && selectedStep.mode === 'custom' && (
                      <small>{t('workbenchFlow.studio.selectCustomCode')}</small>
                    )}
                    {(selectedStep.value_binding ?? selectedStep.option_binding)?.source === 'row_field' && (
                      <span>{t('workbenchFlow.studio.datasetMappingLabel')} · {
                        activeDraft.catalog?.dataset_columns?.[
                          (selectedStep.value_binding ?? selectedStep.option_binding)?.ref ?? ''
                        ]?.header
                      }</span>
                    )}
                    <small>{t('workbenchFlow.studio.waitField')}</small>
                    <small>{t('workbenchFlow.studio.stopField')}</small>
                  </div>
                )}
                {selectedTargetSpec && (
                  <div className="wfs-kv">
                    <span className="wfs-kv__k">{t('workbenchFlow.studio.targetLocatorTitle')}</span>
                    <span className="wfs-kv__v wfs-kv__v--clamp" title={selectedTargetSpec.label}>
                      {selectedTargetSpec.label}
                    </span>
                  </div>
                )}
                <div className="wfs-kv">
                  <span className="wfs-kv__k">{t('workbenchFlow.studio.revisionLabel')}</span>
                  <span className="wfs-kv__v aw-tabular">r{activeDraft.flow_ref.revision}</span>
                </div>
              </div>

              {isAutomationDraft && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {selectedStep.id && tab?.tabId && (
                    <div>
                      <button type="button" className="aw-btn aw-btn--secondary aw-btn--sm"
                        disabled={actionBusy || pickInsertBusy}
                        data-testid="workbench-pick-field"
                        onClick={() => selectedStep.id && void handleInsertPickedClickBefore(selectedStep.id, true)}>
                        {t('workbenchFlow.studio.stepField')}
                      </button>
                      <p className="aw-muted">{t('workbenchFlow.studio.stepFieldsHint')}</p>
                    </div>
                  )}
                  {selectedStep.op === 'browser.select' && (
                    <label className="wfs-trial-inputs__field">
                      <span>{t('workbenchFlow.studio.selectBy')}</span>
                      <select disabled={actionBusy || !selectedStep.id} value={selectedStep.option_by}
                        onChange={event => void handleReviseAutomation('update_step', {
                          step_id: selectedStep.id, option_by: event.currentTarget.value,
                        }).catch(() => undefined)}>
                        <option value="value">{t('workbenchFlow.studio.selectCode')}</option>
                        {selectedStep.mode === 'native' && <option value="label">{t('workbenchFlow.studio.selectLabel')}</option>}
                      </select>
                    </label>
                  )}
                  {selectedStep.op === 'browser.check' && (
                    <label className="wfs-trial-inputs__field">
                      <span>{t('workbenchFlow.studio.checkDesired')}</span>
                      <select disabled={actionBusy || !selectedStep.id} value={String(selectedStep.checked)}
                        onChange={event => void handleReviseAutomation('update_step', {
                          step_id: selectedStep.id, checked: event.currentTarget.value === 'true',
                        }).catch(() => undefined)}>
                        <option value="true">{t('workbenchTeaching.kind.check')}</option>
                        <option value="false">{t('workbenchTeaching.kind.uncheck')}</option>
                      </select>
                    </label>
                  )}
                  {selectedStepInputBinding && (
                    <div className="wfs-inspector-trial-box" data-testid="workbench-inspector-trial-input">
                      <form key={activeDraft?.draft_id + ':' + selectedStepInputBinding.ref}
                        className="wfs-trial-inputs__field" onSubmit={event => {
                          event.preventDefault();
                          const label = new FormData(event.currentTarget).get('parameter_label');
                          if (label && label !== selectedStepInputBinding.label) {
                            void handleReviseAutomation('update_step', {
                              step_id: selectedStep.id, parameter_label: label,
                            }).catch(() => undefined);
                          }
                        }}>
                        <label>{t('workbenchFlow.studio.parameterLabel')}
                          <input name="parameter_label" maxLength={60} required defaultValue={selectedStepInputBinding.label} />
                        </label>
                        <button className="aw-btn aw-btn--secondary aw-btn--sm" disabled={actionBusy} type="submit">
                          {t('common.save')}
                        </button>
                      </form>
                      <label className="wfs-trial-inputs__field">
                        <span>{t('workbenchFlow.studio.inspectorTrialInputLabel', { label: selectedStepInputBinding.label })}</span>
                        <input
                          type="text"
                          maxLength={4096}
                            autoComplete="off"
                          value={trialInputs[selectedStepInputBinding.ref] ?? ''}
                          placeholder={t('workbenchFlow.studio.trialInputPlaceholder', {
                            label: selectedStepInputBinding.label,
                          })}
                          disabled={runBusy || Boolean(stepRunId) || Boolean(preflightData)}
                          onChange={event => changeTrialInput(selectedStepInputBinding.ref, event.currentTarget.value)}
                        />
                      </label>
                      <div className="wfs-inspector-trial-box__foot">
                        <small className="aw-muted">{t('workbenchFlow.studio.trialInputsMemoryHint')}</small>
                        {!recordingBlocked && selectedStep.id && tab?.tabId && selectedTargetSpec?.within_ref !== '$current_row' && (
                          <button
                            type="button"
                            className="aw-btn aw-btn--primary aw-btn--sm"
                            disabled={runBusy || Boolean(stepRunId)}
                            onClick={() => selectedStep.id && void handleRunSingleStep(selectedStep.id)}
                          >
                            <Play size={12} aria-hidden />
                            {t('workbenchFlow.studio.runSingleStepBtn')}
                          </button>
                        )}
                      </div>
                    </div>
                  )}

                  {selectedStep.op === 'human.pause' && selectedStep.reason_code === 'manual_step_review' && selectedTargetId && (
                    <button
                      type="button"
                      className="aw-btn aw-btn--primary aw-btn--sm"
                      disabled={actionBusy}
                      data-testid="workbench-convert-pause-to-click-btn"
                      onClick={() =>
                        selectedStep.id &&
                        void handleReviseAutomation('convert_pause_to_click', { step_id: selectedStep.id })
                      }
                    >
                      <MousePointerClick size={13} aria-hidden />
                      {t('workbenchFlow.studio.convertPauseToClickBtn')}
                    </button>
                  )}

                  {selectedStep.id && (
                    <div className="aw-row-actions">
                      {tab?.tabId && (
                        <button
                          type="button"
                          className="aw-btn aw-btn--secondary aw-btn--sm"
                          disabled={actionBusy || pickInsertBusy}
                          title={t('workbenchFlow.studio.insertPickedBeforeTip')}
                          data-testid="workbench-inspector-insert-picked-btn"
                          onClick={() => selectedStep.id && void handleInsertPickedClickBefore(selectedStep.id)}
                        >
                          <Plus size={13} aria-hidden />
                          {pickInsertBusy
                            ? t('workbenchFlow.studio.pickingInsertBusy')
                            : t('workbenchFlow.studio.insertPickedBeforeBtn')}
                        </button>
                      )}
                      {flatSteps.length > 1 && (
                        <button
                          type="button"
                          className="aw-btn aw-btn--danger-subtle aw-btn--sm"
                          disabled={actionBusy}
                          title={t('workbenchFlow.studio.deleteStepTip')}
                          data-testid="workbench-inspector-delete-step-btn"
                          onClick={() => selectedStep.id && void handleDeleteStep(selectedStep.id)}
                        >
                          <Trash2 size={13} aria-hidden />
                          {t('workbenchFlow.studio.deleteStepBtn')}
                        </button>
                      )}
                    </div>
                  )}

                  {verifiableStrategies.length > 0 ? (
                    <>
                      <div className="aw-row-actions">
                        <button
                          type="button"
                          className="aw-btn aw-btn--secondary aw-btn--sm"
                          disabled={verifyBusy || !tab?.tabId}
                          data-testid="workbench-highlight-verify-btn"
                          onClick={() => void handleVerifyHighlight(false)}
                        >
                          <Crosshair size={13} aria-hidden />
                          {verifyBusy
                            ? t('workbenchFlow.studio.verifyingHighlightBtn')
                            : liveLinkedView
                              ? t('workbenchFlow.studio.reHighlightLiveBtn')
                              : t('workbenchFlow.studio.verifyHighlightBtn')}
                        </button>
                        {!liveLinkedView && (
                          <button
                            type="button"
                            className="aw-btn aw-btn--secondary aw-btn--sm"
                            disabled={verifyBusy || !tab?.tabId}
                            onClick={() => void handleVerifyHighlight(true)}
                          >
                            <ExternalLink size={13} aria-hidden />
                            {t('workbenchFlow.studio.verifyOnPageBtn')}
                          </button>
                        )}
                      </div>
                      {verifyResult && (
                        <div
                          className={`aw-banner aw-banner--${
                            verifyResult.ok && (verifyResult.status === 'unique' || verifyResult.status === 'multiple')
                              ? 'info'
                              : verifyResult.ok && verifyResult.status === 'ambiguous'
                                ? 'warn'
                                : verifyResult.reason === 'TAB_BUSY_WITH_AI'
                                  ? 'info'
                                  : 'warn'
                          }`}
                          role="status"
                        >
                          <span>
                            {!verifyResult.ok
                              ? verifyResult.reason === 'TAB_BUSY_WITH_AI'
                                ? t('workbenchFlow.studio.badgeBusyShort')
                                : t('workbenchFlow.studio.verifyUnavailable')
                              : verifyResult.status === 'unique'
                                ? t('workbenchFlow.studio.verifyUnique')
                                : verifyResult.status === 'multiple'
                                  ? t('workbenchFlow.studio.verifyMultiple', { count: verifyResult.matchCount ?? 0 })
                                  : verifyResult.status === 'ambiguous'
                                    ? t('workbenchFlow.studio.verifyAmbiguous', { count: verifyResult.matchCount ?? 0 })
                                    : t('workbenchFlow.studio.verifyNone')}
                          </span>
                        </div>
                      )}
                    </>
                  ) : (
                    <p className="aw-muted" style={{ fontSize: '12px' }}>
                      {t('workbenchFlow.studio.noStrategiesHint')}
                    </p>
                  )}

                  {selectedTargetId && selectedTargetSpec && (
                    <AutomationLocatorEditor
                      targetId={selectedTargetId}
                      spec={selectedTargetSpec}
                      allTargetIds={Object.keys(activeDraft.catalog?.targets ?? {})}
                      tabId={tab?.tabId}
                      appId={appId}
                      liveEmbedded={liveLinkedView}
                      busy={actionBusy}
                      onSave={(patch) => handleReviseAutomation('update_target', patch)}
                    />
                  )}
                </div>
              )}

              {activeSummary.sources.length > 0 && (
                <div>
                  <span className="aw-meta-label">{t('workbenchFlow.studio.boundSourcesTitle')}</span>
                  {activeSummary.sources.map((src, i) => (
                    <div key={i} className="wfs-kv">
                      <span className="wfs-kv__k">{src.app_id}</span>
                      <span className="wfs-kv__v">
                        {src.grain} · {src.key_path}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              <details open={!isAutomationDraft}>
                <summary style={{ cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}>
                  {t('workbenchFlow.studio.stepJsonTitle')}
                </summary>
                <pre className="wfs-json-box">{JSON.stringify(selectedStep, null, 2)}</pre>
              </details>
            </>
          )}
        </div>
      </aside>
      )}
      </div>
      </div>

      {/* Modal 1: Honest 3-Path Flow Creation Guide */}
      {createGuideOpen && (
        <div
          className="aw-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="wfs-create-guide-title"
          onClick={() => setCreateGuideOpen(false)}
        >
          <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
            <header className="aw-modal__header">
              <div>
                <h2 id="wfs-create-guide-title">{t('workbenchFlow.studio.createModalTitle')}</h2>
                <p className="aw-muted">{t('workbenchFlow.studio.createModalDesc')}</p>
              </div>
              <button
                type="button"
                className="aw-icon-btn"
                aria-label={t('common.close')}
                onClick={() => setCreateGuideOpen(false)}
              >
                <X size={16} aria-hidden />
              </button>
            </header>
            <div className="aw-modal__body">
              <button
                type="button"
                className="wfs-choice-card"
                onClick={() => {
                  setCreateGuideOpen(false);
                  dispatchOpenWorkbenchApp({ appId, drawerIntent: 'teach' });
                }}
              >
                <div>
                  <strong>{t('workbenchFlow.studio.pathTeachTitle')}</strong>
                  <small>{t('workbenchFlow.studio.pathTeachDesc')}</small>
                </div>
                <span className="aw-pill aw-pill--safe">{t('workbenchFlow.studio.tagRecommended')}</span>
              </button>

              <button
                type="button"
                className="wfs-choice-card"
                onClick={() => {
                  setCreateGuideOpen(false);
                  dispatchOpenWorkbenchApp({ appId, drawerIntent: 'pick' });
                }}
              >
                <div>
                  <strong>{t('workbenchFlow.studio.pathPickTitle')}</strong>
                  <small>{t('workbenchFlow.studio.pathPickDesc')}</small>
                </div>
                <span className="aw-pill aw-pill--neutral">{t('workbenchFlow.studio.tagVisual')}</span>
              </button>

              <button
                type="button"
                className="wfs-choice-card"
                onClick={() => {
                  setCreateGuideOpen(false);
                  dispatchOpenWorkbenchApp({ appId, drawerIntent: 'chat' });
                }}
              >
                <div>
                  <strong>{t('workbenchFlow.studio.pathChatTitle')}</strong>
                  <small>{t('workbenchFlow.studio.pathChatDesc')}</small>
                </div>
                <span className="aw-pill aw-pill--neutral">{t('workbenchFlow.studio.tagNoRecord')}</span>
              </button>

              <footer className="aw-modal__footer">
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary"
                  onClick={() => setCreateGuideOpen(false)}
                >
                  {t('common.close')}
                </button>
              </footer>
            </div>
          </div>
        </div>
      )}

      {/* Modal 2: Read-Only Full Definition v2 JSON */}
      {jsonModalOpen && activeDraft && activeDefinition && (
        <div
          className="aw-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="wfs-json-title"
          onClick={() => setJsonModalOpen(false)}
        >
          <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
            <header className="aw-modal__header">
              <div>
                <h2 id="wfs-json-title">{t('workbenchFlow.studio.definitionModalTitle')}</h2>
                <p className="aw-muted aw-mono">
                  {activeDraft.flow_ref.task_id} · r{activeDraft.flow_ref.revision}
                </p>
              </div>
              <button
                type="button"
                className="aw-icon-btn"
                aria-label={t('common.close')}
                onClick={() => setJsonModalOpen(false)}
              >
                <X size={16} aria-hidden />
              </button>
            </header>
            <div className="aw-modal__body">
              <pre className="wfs-json-box" style={{ maxHeight: '360px' }}>
                {JSON.stringify(activeDefinition, null, 2)}
              </pre>
              <footer className="aw-modal__footer">
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary"
                  onClick={() => setJsonModalOpen(false)}
                >
                  {t('common.close')}
                </button>
              </footer>
            </div>
          </div>
        </div>
      )}

      {/* Modal 3: Pin Flow Revision Directly Into an App Assistant */}
      {pinModalOpen && activeDraft && activeSummary && (
        <div
          className="aw-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="wfs-pin-title"
          onClick={() => setPinModalOpen(false)}
        >
          <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
            <header className="aw-modal__header">
              <div>
                <h2 id="wfs-pin-title">
                  {t('workbenchFlow.studio.pinModalTitle', {
                    name: activeSummary.name,
                    rev: activeDraft.flow_ref.revision,
                  })}
                </h2>
                <p className="aw-muted">{t('workbenchFlow.studio.pinModalDesc')}</p>
              </div>
              <button
                type="button"
                className="aw-icon-btn"
                aria-label={t('common.close')}
                onClick={() => setPinModalOpen(false)}
              >
                <X size={16} aria-hidden />
              </button>
            </header>
            <div className="aw-modal__body">
              {pinFeedback && (
                <div className="aw-banner aw-banner--danger" role="alert">
                  <AlertTriangle size={14} aria-hidden />
                  <span>{pinFeedback}</span>
                </div>
              )}
              {pinLoading ? (
                <p className="aw-muted">{t('common.loading')}</p>
              ) : pinTargets.length === 0 ? (
                <div className="aw-banner aw-banner--info">
                  <span>{t('workbenchFlow.studio.pinNoAssistants')}</span>
                </div>
              ) : (
                pinTargets.map((item) => (
                  <button
                    key={item.package_key}
                    type="button"
                    className="wfs-choice-card"
                    disabled={pinLoading}
                    onClick={() => void handlePinToAssistant(item)}
                  >
                    <div>
                      <strong>{resolveLocalized(item.name, i18n.language)}</strong>
                      <small className="aw-mono">{item.package_key}</small>
                    </div>
                    <span className="aw-pill aw-pill--safe">
                      {t('workbenchFlow.studio.pinActionTag', { rev: activeDraft.flow_ref.revision })}
                    </span>
                  </button>
                ))
              )}
              <footer className="aw-modal__footer">
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary"
                  onClick={() => setPinModalOpen(false)}
                >
                  {t('common.cancel')}
                </button>
              </footer>
            </div>
          </div>
        </div>
      )}
      <UpgradeBatchModal
        key={activeDraft?.draft_id}
        steps={batchSteps}
        open={batchModalOpen}
        busy={actionBusy}
        onClose={() => setBatchModalOpen(false)}
        onConfirm={(payload) => handleReviseAutomation('upgrade_batch', payload)}
      />

      <UpgradeDatasetModal
        key={`${activeDraft?.draft_id}:${viewKey}:${datasetModalOpen}`}
        runtime={runtimeUpload}
        open={datasetModalOpen}
        busy={actionBusy}
        steps={batchSteps}
        formFields={uploadFields}
        onClose={() => setDatasetModalOpen(false)}
        onUpload={(filePayload) => {
          if (!appId || !agent || !mode) return Promise.reject(new Error('No app selected'));
          return uploadAutomationDataset({ app_id: appId, agent_id: agent, mode }, filePayload);
        }}
        onConfirm={async (payload, meta) => {
          if (!runtimeUpload) return handleReviseAutomation('upgrade_dataset_batch', payload);
          if (!activeDraft || !isCurrent()) return;
          const mapped = bindRuntimeUpload(
            activeDraft.draft_id, meta, payload.field_mapping as Record<string, string>, String(payload.key_header),
            uploadFields.map(field => field.stepId), firstLoopStep?.key_column_ref,
          );
          if (!mapped) throw new Error(t('workbenchFlow.studio.datasetMappingInvalid'));
          setBinding(mapped);
          setRunResult(null);
          setPreflightData(null);
          setPreflightDraftSubmission(null);
        }}
      />

      <InsertExtractModal
        withinRow={firstLoopStep?.op === 'table.for_each_row'}
        open={extractModalOpen}
        busy={actionBusy}
        parentLoopId={firstLoopStep?.id}
        onClose={() => setExtractModalOpen(false)}
        onConfirm={(payload) => handleReviseAutomation('insert_extract_fields', payload)}
      />

      <InsertIfModal
        open={ifModalOpen}
        busy={actionBusy}
        parentLoopId={firstLoopStep?.id}
        onClose={() => setIfModalOpen(false)}
        onConfirm={(payload) => handleReviseAutomation('insert_if', payload)}
      />

      <InsertHumanPauseModal
        open={humanPauseModalOpen}
        busy={actionBusy}
        parentLoopId={firstLoopStep?.id}
        onClose={() => setHumanPauseModalOpen(false)}
        onConfirm={(payload) => handleReviseAutomation('insert_human_pause', payload)}
      />

      <ExecuteConfirmModal
        preflight={preflightData}
        tabTitle={tab?.title}
        isResume={Boolean(preflightDraftSubmission?.params.resume_run_id)}
        busy={runBusy}
        onClose={() => {
          setPreflightData(null);
          setPreflightDraftSubmission(null);
        }}
        onConfirm={() => {
          if (!preflightDraftSubmission) return Promise.resolve();
          return handleSubmitApprovedWrite(preflightDraftSubmission);
        }}
      />

      {(history || original) && !impact && (
        <div className="aw-modal-backdrop" role="dialog" aria-modal="true" aria-label={t('workbenchFlow.studio.history')}>
          <section className="aw-modal">
            <header className="aw-modal__header">
              <h2>{t('workbenchFlow.studio.history')}</h2>
              <button type="button" className="aw-btn aw-btn--secondary" onClick={() => {
                setHistory(undefined); setOriginal(undefined);
              }}>{t('common.close')}</button>
            </header>
            <div className="aw-modal__body">
              {!original && history?.batch_runs && (
                <BatchHistory runs={history.batch_runs} disabled={actionBusy || runBusy}
                  onOpen={id => void inspectRun(id, 'batch')} />
              )}
              {!original && actionError && <p role="alert">{actionError}</p>}
              {!original && Boolean(history?.read_runs?.length) && (
                <div className="wfs-field">
                  <strong>{t('workbenchFlow.studio.recentReads')}</strong>
                  {history?.read_runs?.map(item => (
                    <button key={item.run_id} type="button" className="aw-btn aw-btn--secondary"
                      disabled={actionBusy || runBusy} onClick={() => void inspectRun(item.run_id, 'read')}>
                      {new Date(item.completed_at).toLocaleString()} · {t(readReceiptKey(item, false), item)}
                    </button>
                  ))}
                </div>
              )}
              {original ? (
                <>
                  <strong>r{original.revision} · {original.name}</strong>
                  <ol>{original.step_ids.map(id => <li key={id}>{original.step_labels[id] || id}</li>)}</ol>
                  {history && <button type="button" className="aw-btn aw-btn--secondary"
                    onClick={() => setOriginal(undefined)}>{t('workbenchFlow.studio.history')}</button>}
                  {!original.is_current && <button type="button" className="aw-btn aw-btn--primary"
                    disabled={actionBusy || runBusy} onClick={() => void previewRevision('restore_revision', {
                      source_draft_id: original.draft_id,
                    })}>{t('workbenchFlow.studio.restore')}</button>}
                </>
              ) : history?.items.map(item => (
                <button key={item.draft_id} type="button" className="aw-btn aw-btn--secondary"
                  disabled={actionBusy} onClick={() => void inspectRevision(item.draft_id)}>
                  r{item.revision} · {item.name} · {t('workbenchFlow.studio.stepCount', { count: item.step_count })}
                </button>
              ))}
              {!original && history?.next_cursor && <button type="button" className="aw-btn aw-btn--secondary"
                onClick={() => void inspectRevision(undefined, history.next_cursor ?? undefined)}>
                {t('workbenchFlow.studio.nextPage')}
              </button>}
            </div>
          </section>
        </div>
      )}
      {impact && <ConfirmDialog
        open
        title={t('workbenchFlow.studio.reviewEdit')}
        targetName={impact.action === 'restore_revision' ? t('workbenchFlow.studio.restore') :
          activeDraft?.catalog?.step_labels?.[impact.params.step_id] || impact.params.step_id}
        description={impact.action === 'restore_revision'
          ? (impact.preview.restored_step_ids ?? []).map(id => impact.preview.step_labels?.[id] ?? id).join(' → ')
          : t('workbenchFlow.studio.inputImpact', {
              removed: impact.preview.removed_inputs?.map(x => x.label).join(', ') || '—',
              kept: impact.preview.still_required_inputs?.map(x => x.label).join(', ') || '—',
            })}
        note={t('workbenchFlow.studio.newRevision')}
        error={actionError}
        confirmLabel={t('workbenchFlow.studio.applyRevision')}
        confirmLoadingLabel={t('workbenchFlow.studio.applyRevision')}
        cancelLabel={t('common.cancel')}
        loading={actionBusy}
        onClose={() => setImpact(undefined)}
        onConfirm={async () => {
          if (activeDraft?.draft_id !== impact.draftId || activeDraft.edit_version !== impact.version) return;
          try {
            await handleReviseAutomation(impact.action, impact.params);
            if (isCurrent()) setImpact(undefined);
          } catch {
            // The revision handler exposes the error and refreshes stale versions.
          }
        }}
      />}
      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onClose={() => {
          if (actionBusy) return;
          setDeleteTarget(null);
          setDeleteError(null);
        }}
        onConfirm={() => {
          if (!deleteTarget) return;
          if (deleteTarget.kind === 'teaching') {
            return handleDeleteTeaching(deleteTarget.note);
          }
          return handleDeleteAutomationDraft(deleteTarget.draft);
        }}
        title={
          deleteTarget?.kind === 'teaching'
            ? t('workbenchFlow.studio.deleteTeachingTitle')
            : t('workbenchFlow.studio.deleteDraftTitle')
        }
        targetName={
          deleteTarget?.kind === 'teaching'
            ? deleteTarget.note.summary.name
            : deleteTarget?.draft.summary.name
        }
        targetBadge={
          deleteTarget?.kind === 'teaching'
            ? t('workbenchFlow.studio.badgeNeedsReview')
            : deleteTarget
              ? `r${deleteTarget.draft.flow_ref.revision}`
              : undefined
        }
        targetMeta={
          deleteTarget?.kind === 'teaching'
            ? t('workbenchFlow.studio.recordedSteps', {
                count: deleteTarget.note.summary.teaching.steps.length,
              })
            : deleteTarget
              ? t('workbenchFlow.studio.stepCount', {
                  count: deleteTarget.draft.definition.steps.length,
                })
              : undefined
        }
        description={
          deleteTarget?.kind === 'teaching'
            ? t('workbenchFlow.studio.deleteTeachingDesc')
            : t('workbenchFlow.studio.deleteDraftDesc')
        }
        note={t('workbenchFlow.studio.deleteSafeNote')}
        error={deleteError}
        confirmLabel={t('workbenchFlow.studio.confirmDeleteBtn')}
        confirmLoadingLabel={t('workbenchFlow.studio.deletingBtn')}
        cancelLabel={t('common.cancel')}
        loading={actionBusy}
        testId={
          deleteTarget?.kind === 'teaching'
            ? 'workbench-teaching-delete-dialog'
            : 'workbench-automation-delete-dialog'
        }
      />
    </div>
  );
}
