/**
 * WorkPal Online XLSX Studio ("启元全态协同工作室" — Flagship Edition).
 *
 * Features:
 * - Seamless right-panel & maximized fullscreen single-instance handoff
 * - Drag & Ctrl/Cmd multi-range selection + floating pill & right-click AI comment popover
 * - Full spreadsheet formatting bar (Bold, Italic, Font Size, Text/Fill Color, Align, Number Format)
 *   persisted losslessly into real xl/styles.xml
 * - View Original toggle + All Changes drawer (vertical zero-overflow diff, single revert, revert all,
 *   formula dependency highlighting)
 * - Versions & Recovery drawer + Unified Single-Version Preview & Side-by-Side Compare Modal
 * - Strong ETag / If-Match atomic differential save + Save Copy conflict recovery + A20 Draft Recovery
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  AlignCenter,
  AlignLeft,
  AlignRight,
  Bold,
  Check,
  Clock,
  Columns2,
  Eye,
  GitCompare,
  History,
  Italic,
  LoaderCircle,
  Lock,
  MessageSquarePlus,
  PaintBucket,
  Redo2,
  RotateCcw,
  Save,
  ShieldCheck,
  Type,
  Undo2,
  WrapText,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../../components/ui/Toast/toastStore';
import { useChatStore } from '../../../stores';
import type { OfficeBinding, OfficeChange, OfficeRect } from '../core/contract';
import { indexToColLetters, parseA1Cell, toA1Ref } from '../core/formulaEval';
import {
  ackOfficeApply,
  advanceOfficeRevision,
  clearOfficeDraft,
  exportOfficeWorkbookBytes,
  getOfficeProposal,
  grantOfficeApply,
  listOfficeProposals,
  loadLatestOfficeDraft,
  OfficeApiError,
  openOfficeSession,
  rejectOfficeProposal,
  renewOfficeLease,
  restoreOfficeVersion,
  saveOfficeDocument,
  saveOfficeDraft,
  updateOfficeScopes,
  type CellStylePatch,
  type OfficeDocumentSource,
  type OfficeVersionItem,
  type WorkbookPackageReport,
} from '../core/officeApi';
import {
  applyBatchCellInputs,
  applyCellStylePatch,
  applyGrantedAiChanges,
  applyManualCellEdit,
  buildDifferentialSaveChanges,
  buildDifferentialStyleUpdates,
  buildPendingProposalOverlay,
  cellInputString,
  createInitialStudioState,
  extractRangeClipboardData,
  isCellProtected,
  parseClipboardTsv,
  redoStudioEdit,
  revertAllStudioChanges,
  revertSingleCellChange,
  undoStudioEdit,
  type CellRangeRect,
  type ClipboardCellPayload,
  type StudioWorkbookState,
} from '../core/officeEditorModel';
import { writeClipboard } from '../../../utils/writeClipboard';
import { sendOfficePrompt } from '../officeChatBridge';
import { formatRangeLabel, SelectionCommentPopover } from './SelectionCommentPopover';
import { VersionCompareModal, type VersionModalMode } from './VersionCompareModal';
import { saveBinaryFileWithDialog } from '../localFileActions';
import './XlsxStudioWorkspace.css';

type InspectorTab = 'changes' | 'versions' | null;

// Excel document cell swatches (document content colors, not product UI chrome).
const DOC_TEXT_COLORS = [
  '#0F172A',
  '#DC2626',
  '#2563EB',
  '#15803D',
  '#D97706',
  '#7C3AED',
  '#0E7490',
  '#64748B',
] as const;

const DOC_FILL_COLORS = [
  '#FEF2F2',
  '#EFF6FF',
  '#ECFDF5',
  '#FFFBEB',
  '#F5F3FF',
  '#F1F5F9',
  '#FEF08A',
  '#DBEAFE',
] as const;

const FONT_SIZE_OPTIONS = [10, 11, 12, 14, 16, 18] as const;

const FONT_FAMILY_OPTIONS = [
  'Microsoft YaHei',
  'SimSun',
  'SimHei',
  'KaiTi',
  'Calibri',
  'Arial',
] as const;

interface DraftNoticeState {
  revision: number;
  savedAt: string;
  drifted: boolean;
  changes: OfficeChange[];
}

interface LiveStudioSnapshot {
  binding: OfficeBinding;
  etag: string;
  fileVersion: string;
  report: WorkbookPackageReport;
  versions: OfficeVersionItem[];
  studio: StudioWorkbookState;
  selectedCell: { row: number; col: number };
  selectedRanges: CellRangeRect[];
  viewOriginal: boolean;
  inspectorTab: InspectorTab;
  authorizedScopeLabel: string | null;
  draftNotice: DraftNoticeState | null;
}

const LIVE_STUDIO_CACHE = new Map<string, LiveStudioSnapshot>();

export function clearLiveStudioCache(artifactPath?: string, source?: OfficeDocumentSource): void {
  if (artifactPath) {
    LIVE_STUDIO_CACHE.delete(`${source ?? 'workspace'}:${artifactPath}`);
    LIVE_STUDIO_CACHE.delete(artifactPath);
  } else {
    LIVE_STUDIO_CACHE.clear();
  }
}

export function hasUnsavedLiveStudioChanges(
  artifactPath: string,
  source: OfficeDocumentSource = 'workspace',
): boolean {
  const cached = LIVE_STUDIO_CACHE.get(`${source}:${artifactPath}`);
  if (!cached) return false;
  return (
    cached.studio.changeLog.length > 0 ||
    buildDifferentialStyleUpdates(cached.studio).length > 0
  );
}

export interface XlsxStudioWorkspaceProps {
  artifactName: string;
  artifactPath: string;
  source?: OfficeDocumentSource;
  isFullscreen: boolean;
  reloadSignal?: number;
  onFallbackToPreview?: () => void;
  onSaved?: () => void;
}

function makeOpId(prefix: string): string {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().replace(/-/g, '').slice(0, 12)
      : Math.random().toString(36).slice(2, 14);
  return `${prefix}_${rand}`;
}

function makeRect(a: { row: number; col: number }, b: { row: number; col: number }): CellRangeRect {
  return {
    rowStart: Math.min(a.row, b.row),
    rowEnd: Math.max(a.row, b.row) + 1,
    colStart: Math.min(a.col, b.col),
    colEnd: Math.max(a.col, b.col) + 1,
  };
}

function isCellInRanges(row: number, col: number, ranges: CellRangeRect[]): boolean {
  return ranges.some(
    (rng) => row >= rng.rowStart && row < rng.rowEnd && col >= rng.colStart && col < rng.colEnd,
  );
}

function isTextInputTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || target.isContentEditable;
}

const VIRTUAL_ROW_THRESHOLD = 120;
const VIRTUAL_ROW_HEIGHT = 28;
const VIRTUAL_OVERSCAN = 12;

export function XlsxStudioWorkspace({
  artifactName,
  artifactPath,
  source = 'workspace',
  isFullscreen,
  reloadSignal = 0,
  onFallbackToPreview,
  onSaved,
}: XlsxStudioWorkspaceProps) {
  const { t } = useTranslation();
  const activeChatSessionId = useChatStore((s) => s.activeSessionId);

  const cacheKey = `${source}:${artifactPath}`;
  const cachedInitial = LIVE_STUDIO_CACHE.get(cacheKey) ?? null;

  const [loading, setLoading] = useState(!cachedInitial);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [binding, setBinding] = useState<OfficeBinding | null>(cachedInitial?.binding ?? null);
  const [etag, setEtag] = useState<string>(cachedInitial?.etag ?? '');
  const [fileVersion, setFileVersion] = useState<string>(cachedInitial?.fileVersion ?? 'v1');
  const [report, setReport] = useState<WorkbookPackageReport | null>(cachedInitial?.report ?? null);
  const [versions, setVersions] = useState<OfficeVersionItem[]>(cachedInitial?.versions ?? []);
  const [studio, setStudio] = useState<StudioWorkbookState | null>(cachedInitial?.studio ?? null);

  const [selectedCell, setSelectedCell] = useState<{ row: number; col: number }>(
    cachedInitial?.selectedCell ?? { row: 0, col: 0 },
  );
  const [selectedRanges, setSelectedRanges] = useState<CellRangeRect[]>(
    cachedInitial?.selectedRanges ?? [{ rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 1 }],
  );
  const [editingCell, setEditingCell] = useState<{ row: number; col: number } | null>(null);
  const [editorDraft, setEditorDraft] = useState<string>('');
  const [formulaDraft, setFormulaDraft] = useState<string>('');

  const [viewOriginal, setViewOriginal] = useState(cachedInitial?.viewOriginal ?? false);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>(cachedInitial?.inspectorTab ?? null);
  const [highlightedDeps, setHighlightedDeps] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [applyingProposal, setApplyingProposal] = useState(false);
  const [conflictActive, setConflictActive] = useState(false);
  const [leaseLost, setLeaseLost] = useState(false);
  const [windingDown, setWindingDown] = useState(false);
  const [aiEditEnabled, setAiEditEnabled] = useState(true);
  const [authorizedScopeLabel, setAuthorizedScopeLabel] = useState<string | null>(
    cachedInitial?.authorizedScopeLabel ?? null,
  );
  const [draftNotice, setDraftNotice] = useState<DraftNoticeState | null>(cachedInitial?.draftNotice ?? null);

  // Row virtualization viewport state for 10,000+ row tables
  const gridWrapRef = useRef<HTMLDivElement>(null);
  const scrollRafRef = useRef<number | null>(null);
  const [gridViewport, setGridViewport] = useState<{ scrollTop: number; clientHeight: number }>({
    scrollTop: 0,
    clientHeight: 560,
  });

  // Track proposals already applied/rejected/dismissed so live poller never re-opens them
  const dismissedProposalIdsRef = useRef<Set<string>>(new Set());
  const studioRef = useRef<StudioWorkbookState | null>(studio);
  useEffect(() => {
    studioRef.current = studio;
  }, [studio]);

  // Collapsible formatting bar (clean QwenWork-like canvas by default; 1-click "Aa" to expand)
  const [formatBarOpen, setFormatBarOpen] = useState(false);
  const [openPalette, setOpenPalette] = useState<'text' | 'fill' | null>(null);

  // Drag multi-range selection & click-triggered floating comment capsule
  const dragStateRef = useRef<{
    active: boolean;
    anchor: { row: number; col: number };
    baseRanges: CellRangeRect[];
  } | null>(null);
  const studioRootRef = useRef<HTMLDivElement>(null);
  const gridTableRef = useRef<HTMLTableElement>(null);
  const clipboardRef = useRef<{
    sheetId: string;
    range: CellRangeRect;
    matrix: ClipboardCellPayload[][];
    tsv: string;
  } | null>(null);
  const [copiedOverlay, setCopiedOverlay] = useState<{ sheetId: string; range: CellRangeRect } | null>(null);
  const [floatPill, setFloatPill] = useState<{ x: number; y: number } | null>(null);
  const [aiPopover, setAiPopover] = useState<{ x: number; y: number } | null>(null);
  const [aiSubmitting, setAiSubmitting] = useState(false);

  // Unified version viewer & side-by-side compare modal
  const [versionModal, setVersionModal] = useState<{
    leftVersion: string;
    mode: VersionModalMode;
  } | null>(null);

  const inlineInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!binding || !report || !studio) return;
    LIVE_STUDIO_CACHE.set(cacheKey, {
      binding,
      etag,
      fileVersion,
      report,
      versions,
      studio,
      selectedCell,
      selectedRanges,
      viewOriginal,
      inspectorTab,
      authorizedScopeLabel,
      draftNotice,
    });
  }, [
    cacheKey,
    binding,
    etag,
    fileVersion,
    report,
    versions,
    studio,
    selectedCell,
    selectedRanges,
    viewOriginal,
    inspectorTab,
    authorizedScopeLabel,
    draftNotice,
  ]);

  const hydrateFromServer = useCallback(
    async (forceReload = false) => {
      if (!forceReload && LIVE_STUDIO_CACHE.has(cacheKey)) {
        setLoading(false);
        return;
      }
      if (forceReload) {
        LIVE_STUDIO_CACHE.delete(cacheKey);
      }
      setLoading(true);
      setLoadError(null);
      setConflictActive(false);
      setLeaseLost(false);
      setWindingDown(false);
      try {
        const res = await openOfficeSession({
          path: artifactPath,
          source,
          associationId: activeChatSessionId || 'chat_default',
        });
        setBinding(res.session.binding);
        setEtag(res.etag);
        setFileVersion(res.session.fileVersion);
        setReport(res.workbook.report);
        setVersions(res.versions);
        if (res.flags) {
          setAiEditEnabled(Boolean(res.flags['office.aiEdit']));
        }
        const nextStudio = createInitialStudioState(res.workbook, res.session.savedRevision);
        setStudio(nextStudio);
        window.dispatchEvent(new CustomEvent('workpal:office-session-changed'));
        if (gridWrapRef.current) {
          gridWrapRef.current.scrollTop = 0;
        }
        setGridViewport((cur) => ({ ...cur, scrollTop: 0 }));

        const firstSheet = nextStudio.sheets[0];
        const firstCellKey = firstSheet ? Object.keys(firstSheet.cells)[0] : undefined;
        if (firstSheet && firstCellKey) {
          const firstCell = firstSheet.cells[firstCellKey];
          setSelectedCell({ row: firstCell.row, col: firstCell.col });
          setSelectedRanges([makeRect(firstCell, firstCell)]);
          setFormulaDraft(cellInputString(firstCell));
        } else {
          setSelectedCell({ row: 0, col: 0 });
          setSelectedRanges([{ rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 1 }]);
          setFormulaDraft('');
        }

        try {
          const draftRes = await loadLatestOfficeDraft(res.session.binding.documentId);
          const rawChanges = draftRes.draft?.draftState?.changes;
          if (
            draftRes.draft &&
            Array.isArray(rawChanges) &&
            rawChanges.length > 0 &&
            draftRes.draft.revision > res.session.savedRevision
          ) {
            setDraftNotice({
              revision: draftRes.draft.revision,
              savedAt: draftRes.draft.savedAt,
              drifted: Boolean(draftRes.draft.sourceDrifted),
              changes: rawChanges as OfficeChange[],
            });
          } else {
            setDraftNotice(null);
          }
        } catch {
          setDraftNotice(null);
        }
      } catch (err) {
        const msgKey = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.openFailed';
        setLoadError(t(msgKey, { defaultValue: t('office.error.openFailed') }));
      } finally {
        setLoading(false);
      }
    },
    [artifactPath, cacheKey, source, activeChatSessionId, t],
  );

  // Measure grid scroll viewport for row virtualization on large tables
  useEffect(() => {
    const el = gridWrapRef.current;
    if (!el) return;
    const syncSize = () => {
      setGridViewport((cur) =>
        cur.clientHeight === el.clientHeight ? cur : { ...cur, clientHeight: el.clientHeight },
      );
    };
    syncSize();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(syncSize);
    ro.observe(el);
    return () => ro.disconnect();
  }, [loading, isFullscreen]);

  useEffect(
    () => () => {
      if (scrollRafRef.current !== null) cancelAnimationFrame(scrollRafRef.current);
    },
    [],
  );

  // Background write-lease renewal heartbeat (§6.2) & winding-down mode detection (§9)
  useEffect(() => {
    if (!binding || !report?.editable) return;
    let cancelled = false;
    let timerId: number | null = null;

    const scheduleNext = (delayMs: number) => {
      if (cancelled) return;
      timerId = window.setTimeout(async () => {
        if (cancelled) return;
        try {
          const res = await renewOfficeLease(binding.editSessionId, binding);
          if (cancelled) return;
          setLeaseLost(false);
          setWindingDown(Boolean(res.windingDown));
          setAiEditEnabled(Boolean(res.flags['office.aiEdit']));
          const nextMs = Math.max(15_000, Math.min(120_000, (res.lease.renewIntervalSeconds || 30) * 1000));
          scheduleNext(nextMs);
        } catch (err) {
          if (cancelled) return;
          if (err instanceof OfficeApiError && err.problem.code === 'STALE_BINDING') {
            setLeaseLost(true);
          } else {
            scheduleNext(30_000);
          }
        }
      }, delayMs);
    };

    scheduleNext(30_000);
    return () => {
      cancelled = true;
      if (timerId !== null) window.clearTimeout(timerId);
    };
  }, [binding, report?.editable]);

  // Live pending AI proposal poller (§6.1): pulls structured proposals submitted by Agent tools
  const pollPendingProposals = useCallback(async () => {
    if (!binding || !aiEditEnabled || windingDown || leaseLost) return;
    const curStudio = studioRef.current;
    if (!curStudio) return;
    try {
      const page = await listOfficeProposals(binding.editSessionId, { status: 'pending', limit: 5 });
      const candidate = page.items.find(
        (item) =>
          item.status === 'pending' &&
          !dismissedProposalIdsRef.current.has(item.proposalId) &&
          curStudio.pendingProposal?.proposalId !== item.proposalId,
      );
      if (!candidate) return;
      const detailRes = await getOfficeProposal(candidate.proposalId);
      const prop = detailRes.proposal;
      const latestStudio = studioRef.current;
      if (
        !latestStudio ||
        prop.status !== 'pending' ||
        prop.expectedRevision !== latestStudio.revision ||
        dismissedProposalIdsRef.current.has(prop.proposalId)
      ) {
        return;
      }
      const overlay = buildPendingProposalOverlay(latestStudio, {
        proposalId: prop.proposalId,
        proposalDigest: prop.proposalDigest,
        expectedRevision: prop.expectedRevision,
        expiresAt: prop.expiresAt,
        summary: prop.summary || candidate.summary || '',
        changes: prop.changes,
      });
      const firstChange = prop.changes[0];
      const firstRange = firstChange && 'range' in firstChange ? firstChange.range : null;
      setStudio((prev) => {
        if (!prev || prev.revision !== prop.expectedRevision) return prev;
        const targetSheetId =
          firstRange && prev.sheets.some((s) => s.sheetId === firstRange.sheetId)
            ? firstRange.sheetId
            : prev.activeSheetId;
        return { ...prev, activeSheetId: targetSheetId, pendingProposal: overlay };
      });
      if (firstRange && gridWrapRef.current) {
        const targetTop = Math.max(0, (firstRange.rowStart - 2) * VIRTUAL_ROW_HEIGHT);
        gridWrapRef.current.scrollTop = targetTop;
        setGridViewport((cur) => ({ ...cur, scrollTop: targetTop }));
      }
    } catch {
      // Transient polling errors are non-fatal; next tick will retry.
    }
  }, [binding, aiEditEnabled, windingDown, leaseLost]);

  useEffect(() => {
    if (!binding || !aiEditEnabled || windingDown || leaseLost) return;
    const tick = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      void pollPendingProposals();
    };
    const intervalId = window.setInterval(tick, 2500);
    const onFocus = () => tick();
    window.addEventListener('focus', onFocus);
    return () => {
      window.clearInterval(intervalId);
      window.removeEventListener('focus', onFocus);
    };
  }, [binding, aiEditEnabled, windingDown, leaseLost, pollPendingProposals]);

  const lastHandledReloadRef = useRef<number>(reloadSignal);

  useEffect(() => {
    void hydrateFromServer(false);
  }, [hydrateFromServer]);

  useEffect(() => {
    if (reloadSignal <= 0 || reloadSignal === lastHandledReloadRef.current) return;
    lastHandledReloadRef.current = reloadSignal;
    void hydrateFromServer(true);
  }, [reloadSignal, hydrateFromServer]);

  const anchorPillToTopOfRange = useCallback((ranges: CellRangeRect[]) => {
    const last = ranges[ranges.length - 1];
    if (!last || !gridTableRef.current) return;
    const topLeftRef = toA1Ref(last.rowStart, last.colStart);
    const td = gridTableRef.current.querySelector<HTMLTableCellElement>(`td[data-cell-ref="${topLeftRef}"]`);
    if (!td) return;
    const rect = td.getBoundingClientRect();
    setFloatPill({
      x: rect.left,
      y: Math.max(12, rect.top - 44),
    });
  }, []);

  // Global mouseup ends click or drag selection and immediately floats the revision trigger capsule above the selection.
  useEffect(() => {
    const handleMouseUp = () => {
      if (!dragStateRef.current?.active) return;
      dragStateRef.current = null;
      setSelectedRanges((cur) => {
        if (cur.length > 0) {
          anchorPillToTopOfRange(cur);
        }
        return cur;
      });
    };
    window.addEventListener('mouseup', handleMouseUp);
    return () => window.removeEventListener('mouseup', handleMouseUp);
  }, [anchorPillToTopOfRange]);

  const activeSheet = useMemo(() => {
    if (!studio) return null;
    return studio.sheets.find((s) => s.sheetId === studio.activeSheetId) ?? studio.sheets[0] ?? null;
  }, [studio]);

  const baselineMap = useMemo(() => {
    if (!studio || !activeSheet) return {};
    return studio.baselineBySheet[activeSheet.sheetId] ?? {};
  }, [studio, activeSheet]);

  const selectedRef = toA1Ref(selectedCell.row, selectedCell.col);
  const selectedSummaryLabel = useMemo(
    () => selectedRanges.map((r) => formatRangeLabel(r)).join(', ') || selectedRef,
    [selectedRanges, selectedRef],
  );
  const activeSelectedCellData = activeSheet?.cells[selectedRef];

  useEffect(() => {
    if (!activeSheet) return;
    setFormulaDraft(cellInputString(activeSheet.cells[selectedRef]));
  }, [activeSheet, selectedRef]);

  useEffect(() => {
    if (editingCell) {
      inlineInputRef.current?.focus();
      inlineInputRef.current?.select();
    }
  }, [editingCell]);

  const pendingValueChanges = useMemo(
    () => (studio ? buildDifferentialSaveChanges(studio) : []),
    [studio],
  );
  const pendingStyleUpdates = useMemo(
    () => (studio ? buildDifferentialStyleUpdates(studio) : []),
    [studio],
  );
  const totalDirtyCount = studio?.changeLog.length ?? 0;
  const isDirty = pendingValueChanges.length > 0 || pendingStyleUpdates.length > 0;
  const isEditable = Boolean(report?.editable) && !viewOriginal;

  const syncRevisionAndDraft = useCallback(
    (next: StudioWorkbookState) => {
      if (!binding) return;
      void advanceOfficeRevision(binding.documentId, binding, next.revision).catch(() => {});
      const diffChanges = buildDifferentialSaveChanges(next);
      if (diffChanges.length > 0) {
        void saveOfficeDraft(binding.documentId, {
          binding,
          revision: next.revision,
          baseFileVersion: fileVersion,
          draftState: { changes: diffChanges },
        }).catch(() => {});
      }
    },
    [binding, fileVersion],
  );

  const commitCellValue = useCallback(
    (row: number, col: number, rawInput: string) => {
      if (!studio || !activeSheet || !binding || !report?.editable) return;
      const next = applyManualCellEdit(studio, activeSheet.sheetId, row, col, rawInput);
      if (next.revision === studio.revision) return;
      setStudio(next);
      setConflictActive(false);
      syncRevisionAndDraft(next);
    },
    [studio, activeSheet, binding, report?.editable, syncRevisionAndDraft],
  );

  const handleApplyStyle = useCallback(
    (patch: CellStylePatch) => {
      if (!studio || !activeSheet || !isEditable) return;
      const next = applyCellStylePatch(studio, activeSheet.sheetId, selectedRanges, patch);
      if (next.revision === studio.revision) return;
      setStudio(next);
      setOpenPalette(null);
      setConflictActive(false);
      if (binding) {
        void advanceOfficeRevision(binding.documentId, binding, next.revision).catch(() => {});
      }
    },
    [studio, activeSheet, isEditable, selectedRanges, binding],
  );

  const handleStartEdit = useCallback(
    (row: number, col: number) => {
      if (!isEditable || !activeSheet) return;
      if (isCellProtected(activeSheet, row, col)) {
        toast.open({ content: t('office.studio.protectedCellNotice'), variant: 'warning' });
        return;
      }
      const ref = toA1Ref(row, col);
      setSelectedCell({ row, col });
      setSelectedRanges([makeRect({ row, col }, { row, col })]);
      setEditingCell({ row, col });
      setEditorDraft(cellInputString(activeSheet.cells[ref]));
      setFloatPill(null);
      setAiPopover(null);
    },
    [isEditable, activeSheet, t],
  );

  const handleCommitInline = useCallback(() => {
    if (!editingCell) return;
    commitCellValue(editingCell.row, editingCell.col, editorDraft);
    setEditingCell(null);
  }, [editingCell, editorDraft, commitCellValue]);

  const handleUndo = useCallback(() => {
    if (!studio || studio.undoStack.length === 0) return;
    const next = undoStudioEdit(studio);
    setStudio(next);
    if (binding) {
      void advanceOfficeRevision(binding.documentId, binding, next.revision).catch(() => {});
    }
  }, [studio, binding]);

  const handleRedo = useCallback(() => {
    if (!studio || studio.redoStack.length === 0) return;
    const next = redoStudioEdit(studio);
    setStudio(next);
    if (binding) {
      void advanceOfficeRevision(binding.documentId, binding, next.revision).catch(() => {});
    }
  }, [studio, binding]);

  const handleRevertCell = useCallback(
    (sheetId: string, ref: string) => {
      if (!studio) return;
      const next = revertSingleCellChange(studio, sheetId, ref);
      if (next.revision === studio.revision) return;
      setStudio(next);
      setFloatPill(null);
      syncRevisionAndDraft(next);
      toast.open({ content: t('office.studio.revertedSingleCell', { ref }), variant: 'info' });
    },
    [studio, syncRevisionAndDraft, t],
  );

  const handleRevertAll = useCallback(() => {
    if (!studio || studio.changeLog.length === 0) return;
    const next = revertAllStudioChanges(studio);
    setStudio(next);
    setFloatPill(null);
    setHighlightedDeps([]);
    if (binding) {
      void advanceOfficeRevision(binding.documentId, binding, next.revision).catch(() => {});
      void clearOfficeDraft(binding.documentId).catch(() => {});
    }
    toast.open({ content: t('office.studio.revertedAllChanges'), variant: 'info' });
  }, [studio, binding, t]);

  const handleSave = useCallback(async () => {
    if (!studio || !binding || !report?.editable || saving) return;
    const changes = buildDifferentialSaveChanges(studio);
    const styleUpdates = buildDifferentialStyleUpdates(studio);
    if (changes.length === 0 && styleUpdates.length === 0) {
      toast.open({ content: t('office.studio.noChangesToSave'), variant: 'info' });
      return;
    }
    setSaving(true);
    try {
      const res = await saveOfficeDocument(
        binding.documentId,
        {
          binding,
          operationId: makeOpId('op_save'),
          snapshotRevision: studio.revision,
          baseFileVersion: fileVersion,
          changes,
          styleUpdates: styleUpdates.length > 0 ? styleUpdates : undefined,
        },
        etag,
      );
      setEtag(res.etag);
      setFileVersion(res.saved.fileVersion);
      setVersions(res.versions);
      setStudio(createInitialStudioState(res.workbook, res.saved.savedRevision));
      setConflictActive(false);
      setDraftNotice(null);
      toast.open({
        content: t('office.studio.savedSuccess', { version: res.saved.fileVersion }),
        variant: 'success',
      });
      onSaved?.();
    } catch (err) {
      if (err instanceof OfficeApiError && err.problem.code === 'SOURCE_CHANGED') {
        setConflictActive(true);
        toast.open({ content: t('office.error.sourceChanged'), variant: 'warning' });
      } else {
        const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.saveFailed';
        toast.open({ content: t(key, { defaultValue: t('office.error.saveFailed') }), variant: 'error' });
      }
    } finally {
      setSaving(false);
    }
  }, [studio, binding, report?.editable, saving, fileVersion, etag, t, onSaved]);

  const handleSaveAs = useCallback(async () => {
    if (!studio || !binding) return;
    const stem = artifactName.replace(/\.xlsx$/i, '');
    const suggestedName = `${stem}.xlsx`;
    try {
      const changes = buildDifferentialSaveChanges(studio);
      const styleUpdates = buildDifferentialStyleUpdates(studio);
      const bytes = await exportOfficeWorkbookBytes(binding.documentId, {
        changes: changes.length > 0 ? changes : undefined,
        styleUpdates: styleUpdates.length > 0 ? styleUpdates : undefined,
      });
      const outcome = await saveBinaryFileWithDialog(bytes, suggestedName);
      if (outcome === 'saved') {
        toast.open({ content: t('office.studio.saveAsSuccess', { name: suggestedName }), variant: 'success' });
      } else if (outcome === 'failed') {
        toast.open({ content: t('office.error.saveFailed'), variant: 'error' });
      }
    } catch (err) {
      const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.saveFailed';
      toast.open({ content: t(key, { defaultValue: t('office.error.saveFailed') }), variant: 'error' });
    }
  }, [studio, binding, artifactName, t]);

  const handleRestoreVersion = useCallback(
    async (targetVersion: string) => {
      if (!studio || !binding || saving) return;
      setSaving(true);
      try {
        const res = await restoreOfficeVersion(
          binding.documentId,
          targetVersion,
          {
            binding,
            operationId: makeOpId('op_restore'),
            snapshotRevision: studio.revision + 1,
            baseFileVersion: fileVersion,
          },
          etag,
        );
        setEtag(res.etag);
        setFileVersion(res.saved.fileVersion);
        setVersions(res.versions);
        setStudio(createInitialStudioState(res.workbook, res.saved.savedRevision));
        setViewOriginal(false);
        toast.open({
          content: t('office.studio.versionRestored', {
            from: targetVersion,
            to: res.saved.fileVersion,
          }),
          variant: 'success',
        });
        onSaved?.();
      } catch (err) {
        const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.restoreFailed';
        toast.open({ content: t(key, { defaultValue: t('office.error.restoreFailed') }), variant: 'error' });
      } finally {
        setSaving(false);
      }
    },
    [studio, binding, saving, fileVersion, etag, t, onSaved],
  );

  const handleSubmitSelectionAiComment = useCallback(
    async (comment: string) => {
      if (!binding || !activeSheet || selectedRanges.length === 0) return;
      setAiSubmitting(true);
      try {
        const fullSheetRect: OfficeRect = {
          sheetId: activeSheet.sheetId,
          rowStart: 0,
          rowEnd: Math.max(1, activeSheet.rowCount),
          colStart: 0,
          colEnd: Math.max(1, activeSheet.colCount),
        };
        await updateOfficeScopes(binding.documentId, binding, [fullSheetRect], [fullSheetRect]);

        const rangeLabels = selectedRanges.map((rng) => `${activeSheet.name}!${formatRangeLabel(rng)}`);
        const scopeLabel = rangeLabels.join(', ');
        setAuthorizedScopeLabel(scopeLabel);

        // Build compact sample of selected cells (up to 24 cells) so AI immediately sees context.
        const snippets: string[] = [];
        for (const rng of selectedRanges) {
          for (let r = rng.rowStart; r < rng.rowEnd && snippets.length < 24; r += 1) {
            for (let c = rng.colStart; c < rng.colEnd && snippets.length < 24; c += 1) {
              const ref = toA1Ref(r, c);
              const cell = activeSheet.cells[ref];
              if (cell?.display || cell?.formula) {
                snippets.push(`${ref}=${cell.formula ?? cell.display}`);
              }
            }
          }
        }
        const prompt = t('office.studio.aiSelectionCommentPrompt', {
          file: artifactName,
          ranges: scopeLabel,
          comment,
          preview: snippets.length > 0 ? snippets.join('；') : t('office.studio.emptySelectionCells'),
        });
        sendOfficePrompt({ text: prompt });
        setAiPopover(null);
        setFloatPill(null);
        toast.open({ content: t('office.studio.aiCommentSent', { ranges: scopeLabel }), variant: 'success' });
      } catch (err) {
        const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.scopeFailed';
        toast.open({ content: t(key, { defaultValue: t('office.error.scopeFailed') }), variant: 'error' });
      } finally {
        setAiSubmitting(false);
      }
    },
    [binding, activeSheet, selectedRanges, artifactName, t],
  );

  const handleRestoreDraft = useCallback(() => {
    if (!studio || !draftNotice || !binding) return;
    const restored = applyGrantedAiChanges(studio, draftNotice.changes);
    const nextStudio: StudioWorkbookState = {
      ...restored,
      changeLog: restored.changeLog.map((item) => ({ ...item, source: 'manual' })),
    };
    setStudio(nextStudio);
    setDraftNotice(null);
    void advanceOfficeRevision(binding.documentId, binding, nextStudio.revision).catch(() => {});
    toast.open({ content: t('office.studio.draftRestored'), variant: 'success' });
  }, [studio, draftNotice, binding, t]);

  const handleDiscardDraft = useCallback(async () => {
    if (!binding) {
      setDraftNotice(null);
      return;
    }
    setDraftNotice(null);
    try {
      await clearOfficeDraft(binding.documentId);
    } catch {
      // Ignore cleanup failures.
    }
  }, [binding]);

  const handleConfirmPendingProposal = useCallback(
    async (alsoSave = false) => {
      if (!studio?.pendingProposal || !binding || applyingProposal || saving) return;
      const prop = studio.pendingProposal;
      const applyOpId = makeOpId('op_apply');
      setApplyingProposal(true);
      try {
        const grantRes = await grantOfficeApply(binding.documentId, {
          schemaVersion: 1,
          type: 'office.apply',
          binding,
          operationId: applyOpId,
          expectedRevision: studio.revision,
          proposalId: prop.proposalId,
          proposalDigest: prop.proposalDigest,
        });
        const granted = grantRes.granted;
        const nextStudio = applyGrantedAiChanges(studio, granted.changes);
        dismissedProposalIdsRef.current.add(prop.proposalId);

        // Report office.failed if every target cell was protected/no-op so revision invariants stay intact.
        if (nextStudio.revision !== studio.revision + 1) {
          setStudio((prev) => (prev ? { ...prev, pendingProposal: null } : prev));
          await ackOfficeApply(granted.proposalId, granted.ticket, {
            schemaVersion: 1,
            type: 'office.failed',
            binding,
            operationId: applyOpId,
            error: {
              code: 'NOT_ALLOWED',
              detail_key: 'office.error.protectedCell',
              retryable: false,
            },
          });
          toast.open({ content: t('office.studio.protectedCellNotice'), variant: 'warning' });
          return;
        }

        setStudio(nextStudio);
        const updatedSheet = nextStudio.sheets.find((s) => s.sheetId === nextStudio.activeSheetId);
        setFormulaDraft(cellInputString(updatedSheet?.cells[toA1Ref(selectedCell.row, selectedCell.col)]));

        // Acknowledge FIRST so server ack_apply atomically advances session.revision (no race with advanceOfficeRevision).
        await ackOfficeApply(granted.proposalId, granted.ticket, {
          schemaVersion: 1,
          type: 'office.applied',
          binding,
          operationId: applyOpId,
          revision: nextStudio.revision,
          undoable: true,
        });

        const diffChanges = buildDifferentialSaveChanges(nextStudio);
        const diffStyles = buildDifferentialStyleUpdates(nextStudio);

        if (alsoSave && report?.editable && (diffChanges.length > 0 || diffStyles.length > 0)) {
          const saveRes = await saveOfficeDocument(
            binding.documentId,
            {
              binding,
              operationId: makeOpId('op_save'),
              snapshotRevision: nextStudio.revision,
              baseFileVersion: fileVersion,
              changes: diffChanges,
              styleUpdates: diffStyles.length > 0 ? diffStyles : undefined,
            },
            etag,
          );
          setEtag(saveRes.etag);
          setFileVersion(saveRes.saved.fileVersion);
          setVersions(saveRes.versions);
          setStudio(createInitialStudioState(saveRes.workbook, saveRes.saved.savedRevision));
          setConflictActive(false);
          setDraftNotice(null);
          toast.open({
            content: t('office.studio.proposalAppliedAndSaved', { version: saveRes.saved.fileVersion }),
            variant: 'success',
          });
          onSaved?.();
          return;
        }

        if (diffChanges.length > 0) {
          void saveOfficeDraft(binding.documentId, {
            binding,
            revision: nextStudio.revision,
            baseFileVersion: fileVersion,
            draftState: { changes: diffChanges },
          }).catch(() => {});
        }
        toast.open({ content: t('office.studio.proposalApplied'), variant: 'success' });
      } catch (err) {
        if (err instanceof OfficeApiError && err.problem.code === 'SOURCE_CHANGED') {
          setConflictActive(true);
          toast.open({ content: t('office.error.sourceChanged'), variant: 'warning' });
        } else {
          const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.applyFailed';
          toast.open({ content: t(key, { defaultValue: t('office.error.applyFailed') }), variant: 'error' });
        }
      } finally {
        setApplyingProposal(false);
      }
    },
    [studio, binding, applyingProposal, saving, selectedCell, report?.editable, fileVersion, etag, onSaved, t],
  );

  const handleRejectPendingProposal = useCallback(async () => {
    const prop = studio?.pendingProposal;
    if (!prop || applyingProposal) return;
    dismissedProposalIdsRef.current.add(prop.proposalId);
    setStudio((s) => (s ? { ...s, pendingProposal: null } : s));
    try {
      await rejectOfficeProposal(prop.proposalId);
      toast.open({ content: t('office.studio.proposalRejected'), variant: 'info' });
    } catch {
      // Already expired or rejected on server.
    }
  }, [studio?.pendingProposal, applyingProposal, t]);

  const handleClearSelectedCells = useCallback(() => {
    if (!studio || !activeSheet || !isEditable) return;
    const edits: Array<{ row: number; col: number; rawInput: string }> = [];
    const seen = new Set<string>();
    const ranges =
      selectedRanges.length > 0
        ? selectedRanges
        : [makeRect(selectedCell, selectedCell)];
    for (const rng of ranges) {
      for (let r = rng.rowStart; r < rng.rowEnd; r += 1) {
        for (let c = rng.colStart; c < rng.colEnd; c += 1) {
          const key = `${r}:${c}`;
          if (seen.has(key)) continue;
          seen.add(key);
          edits.push({ row: r, col: c, rawInput: '' });
        }
      }
    }
    const next = applyBatchCellInputs(studio, activeSheet.sheetId, edits);
    if (next.revision === studio.revision) return;
    setStudio(next);
    setFormulaDraft('');
    setFloatPill(null);
    syncRevisionAndDraft(next);
  }, [studio, activeSheet, isEditable, selectedRanges, selectedCell, syncRevisionAndDraft]);

  const handleGridCopy = useCallback(
    (event: ClipboardEvent<HTMLDivElement>) => {
      if (!activeSheet || editingCell || isTextInputTarget(event.target)) return;
      const primaryRange =
        selectedRanges[selectedRanges.length - 1] ?? makeRect(selectedCell, selectedCell);
      const extracted = extractRangeClipboardData(activeSheet, primaryRange);
      event.preventDefault();
      event.clipboardData?.setData('text/plain', extracted.tsv);
      void writeClipboard(extracted.tsv);
      clipboardRef.current = {
        sheetId: activeSheet.sheetId,
        range: primaryRange,
        matrix: extracted.matrix,
        tsv: extracted.tsv,
      };
      setCopiedOverlay({ sheetId: activeSheet.sheetId, range: primaryRange });
    },
    [activeSheet, editingCell, selectedRanges, selectedCell],
  );

  const handleGridCut = useCallback(
    (event: ClipboardEvent<HTMLDivElement>) => {
      if (!activeSheet || editingCell || isTextInputTarget(event.target)) return;
      handleGridCopy(event);
      if (isEditable) {
        handleClearSelectedCells();
      }
    },
    [activeSheet, editingCell, handleGridCopy, isEditable, handleClearSelectedCells],
  );

  const handleGridPaste = useCallback(
    (event: ClipboardEvent<HTMLDivElement>) => {
      if (!studio || !activeSheet || !isEditable || editingCell || isTextInputTarget(event.target)) return;
      const clipText = event.clipboardData?.getData('text/plain') ?? '';
      const internal = clipboardRef.current;
      const useInternalRich = Boolean(internal && (!clipText || clipText === internal.tsv));

      if (!useInternalRich && !clipText) return;
      event.preventDefault();

      const targetRanges =
        selectedRanges.length > 0
          ? selectedRanges
          : [makeRect(selectedCell, selectedCell)];
      const anchorRange = targetRanges[targetRanges.length - 1];
      const edits: Array<{ row: number; col: number; rawInput: string; style?: CellStylePatch }> = [];

      if (useInternalRich && internal) {
        const rows = internal.matrix;
        const isSingleCell = rows.length === 1 && rows[0].length === 1;
        if (isSingleCell) {
          const payload = rows[0][0];
          for (const rng of targetRanges) {
            for (let r = rng.rowStart; r < rng.rowEnd; r += 1) {
              for (let c = rng.colStart; c < rng.colEnd; c += 1) {
                edits.push({ row: r, col: c, rawInput: payload.input, style: payload.style });
              }
            }
          }
        } else {
          for (let dr = 0; dr < rows.length; dr += 1) {
            for (let dc = 0; dc < rows[dr].length; dc += 1) {
              const payload = rows[dr][dc];
              edits.push({
                row: anchorRange.rowStart + dr,
                col: anchorRange.colStart + dc,
                rawInput: payload.input,
                style: payload.style,
              });
            }
          }
        }
      } else {
        const parsedRows = parseClipboardTsv(clipText);
        if (parsedRows.length === 0) return;
        const isSingleCell = parsedRows.length === 1 && parsedRows[0].length === 1;
        if (isSingleCell) {
          const rawVal = parsedRows[0][0];
          for (const rng of targetRanges) {
            for (let r = rng.rowStart; r < rng.rowEnd; r += 1) {
              for (let c = rng.colStart; c < rng.colEnd; c += 1) {
                edits.push({ row: r, col: c, rawInput: rawVal });
              }
            }
          }
        } else {
          for (let dr = 0; dr < parsedRows.length; dr += 1) {
            for (let dc = 0; dc < parsedRows[dr].length; dc += 1) {
              edits.push({
                row: anchorRange.rowStart + dr,
                col: anchorRange.colStart + dc,
                rawInput: parsedRows[dr][dc],
              });
            }
          }
        }
      }

      const next = applyBatchCellInputs(studio, activeSheet.sheetId, edits);
      if (next.revision === studio.revision) return;
      setStudio(next);
      const updatedSheet = next.sheets.find((s) => s.sheetId === activeSheet.sheetId);
      const activeCellAfter = updatedSheet?.cells[toA1Ref(selectedCell.row, selectedCell.col)];
      setFormulaDraft(cellInputString(activeCellAfter));
      setFloatPill(null);
      syncRevisionAndDraft(next);
    },
    [studio, activeSheet, isEditable, editingCell, selectedRanges, selectedCell, syncRevisionAndDraft],
  );

  const visibleRowIndices = useMemo(() => {
    if (!activeSheet) return [];
    const hidden = new Set(activeSheet.hiddenRows);
    const out: number[] = [];
    for (let i = 0; i < activeSheet.rowCount; i += 1) {
      if (!hidden.has(i)) out.push(i);
    }
    return out;
  }, [activeSheet]);

  const visibleColIndices = useMemo(() => {
    if (!activeSheet) return [];
    const hidden = new Set(activeSheet.hiddenCols);
    const out: number[] = [];
    for (let i = 0; i < activeSheet.colCount; i += 1) {
      if (!hidden.has(i)) out.push(i);
    }
    return out;
  }, [activeSheet]);

  const pendingProposalItems = useMemo(() => {
    if (!studio?.pendingProposal) return [];
    const sheetsById = new Map(studio.sheets.map((s) => [s.sheetId, s]));
    return Object.entries(studio.pendingProposal.cellPreviews).map(([key, preview]) => {
      const sheet = sheetsById.get(preview.sheetId);
      const currentCell = sheet?.cells[preview.ref];
      const coords = parseA1Cell(preview.ref);
      return {
        key,
        sheetId: preview.sheetId,
        sheetName: sheet?.name ?? `Sheet ${preview.sheetId}`,
        ref: preview.ref,
        row: coords?.row ?? 0,
        col: coords?.col ?? 0,
        beforeDisplay: currentCell?.display ?? '',
        afterDisplay: preview.afterDisplay,
        formula: preview.formula,
        dependencies: preview.dependencies,
      };
    });
  }, [studio]);

  const scrollRowIntoView = useCallback(
    (targetRow: number) => {
      const wrap = gridWrapRef.current;
      if (!wrap) return;
      const visIdx = visibleRowIndices.indexOf(targetRow);
      if (visIdx < 0) return;
      const rowTop = visIdx * VIRTUAL_ROW_HEIGHT;
      const rowBottom = rowTop + VIRTUAL_ROW_HEIGHT;
      const headerOffset = VIRTUAL_ROW_HEIGHT;
      if (rowTop < wrap.scrollTop) {
        wrap.scrollTop = Math.max(0, rowTop - VIRTUAL_ROW_HEIGHT);
      } else if (rowBottom + headerOffset > wrap.scrollTop + wrap.clientHeight) {
        wrap.scrollTop = Math.max(0, rowBottom + headerOffset - wrap.clientHeight + VIRTUAL_ROW_HEIGHT);
      }
    },
    [visibleRowIndices],
  );

  const moveTo = useCallback(
    (nextRow: number, nextCol: number) => {
      setSelectedCell({ row: nextRow, col: nextCol });
      setSelectedRanges([makeRect({ row: nextRow, col: nextCol }, { row: nextRow, col: nextCol })]);
      setFloatPill(null);
      scrollRowIntoView(nextRow);
    },
    [scrollRowIntoView],
  );

  const handleGridKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if (!activeSheet) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        void handleSave();
        return;
      }
      if (isTextInputTarget(event.target)) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        if (event.shiftKey) handleRedo();
        else handleUndo();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'b' && !editingCell && isEditable) {
        event.preventDefault();
        handleApplyStyle({ bold: !activeSelectedCellData?.bold });
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'i' && !editingCell && isEditable) {
        event.preventDefault();
        handleApplyStyle({ italic: !activeSelectedCellData?.italic });
        return;
      }
      if (editingCell) return;

      if (event.key === 'Escape') {
        if (viewOriginal) {
          setViewOriginal(false);
        }
        setCopiedOverlay(null);
        setFloatPill(null);
        setAiPopover(null);
        return;
      }

      if ((event.key === 'Delete' || event.key === 'Backspace') && isEditable) {
        event.preventDefault();
        handleClearSelectedCells();
        return;
      }

      if (event.key === 'ArrowUp') {
        event.preventDefault();
        moveTo(Math.max(0, selectedCell.row - 1), selectedCell.col);
      } else if (event.key === 'ArrowDown') {
        event.preventDefault();
        moveTo(Math.min(activeSheet.rowCount - 1, selectedCell.row + 1), selectedCell.col);
      } else if (event.key === 'ArrowLeft') {
        event.preventDefault();
        moveTo(selectedCell.row, Math.max(0, selectedCell.col - 1));
      } else if (event.key === 'ArrowRight' || event.key === 'Tab') {
        event.preventDefault();
        moveTo(selectedCell.row, Math.min(activeSheet.colCount - 1, selectedCell.col + 1));
      } else if (event.key === 'Enter' || event.key === 'F2') {
        event.preventDefault();
        handleStartEdit(selectedCell.row, selectedCell.col);
      }
    },
    [
      activeSheet,
      editingCell,
      isEditable,
      activeSelectedCellData,
      handleSave,
      handleUndo,
      handleRedo,
      handleApplyStyle,
      handleStartEdit,
      handleClearSelectedCells,
      moveTo,
      viewOriginal,
      selectedCell,
    ],
  );

  if (loading) {
    return (
      <div className="flex h-full min-h-[240px] items-center justify-center gap-2 text-sm text-text-muted" data-testid="xlsx-studio-loading">
        <LoaderCircle className="animate-spin" size={16} />
        <span>{t('office.studio.loadingEditor')}</span>
      </div>
    );
  }

  if (loadError || !studio || !activeSheet) {
    return (
      <div className="flex h-full min-h-[240px] flex-col items-center justify-center gap-3 p-6 text-center text-sm text-text-muted" data-testid="xlsx-studio-error">
        <div className="flex items-center gap-2 text-danger">
          <AlertTriangle size={16} />
          <span>{loadError || t('office.error.openFailed')}</span>
        </div>
        {onFallbackToPreview && (
          <button type="button" className="office-studio__btn" onClick={onFallbackToPreview}>
            {t('office.studio.backToPreview')}
          </button>
        )}
      </div>
    );
  }

  const isVirtualized = visibleRowIndices.length > VIRTUAL_ROW_THRESHOLD;
  const maxVirtualStart = Math.max(0, visibleRowIndices.length - 1);
  const virtualStartIdx = isVirtualized
    ? Math.min(maxVirtualStart, Math.max(0, Math.floor(gridViewport.scrollTop / VIRTUAL_ROW_HEIGHT) - VIRTUAL_OVERSCAN))
    : 0;
  const virtualEndIdx = isVirtualized
    ? Math.min(
        visibleRowIndices.length,
        Math.max(
          virtualStartIdx + 1,
          Math.ceil((gridViewport.scrollTop + Math.max(gridViewport.clientHeight, 480)) / VIRTUAL_ROW_HEIGHT) +
            VIRTUAL_OVERSCAN,
        ),
      )
    : visibleRowIndices.length;
  const renderedRowIndices = isVirtualized
    ? visibleRowIndices.slice(virtualStartIdx, virtualEndIdx)
    : visibleRowIndices;
  const topSpacerHeight = isVirtualized ? virtualStartIdx * VIRTUAL_ROW_HEIGHT : 0;
  const bottomSpacerHeight = isVirtualized
    ? Math.max(0, (visibleRowIndices.length - virtualEndIdx) * VIRTUAL_ROW_HEIGHT)
    : 0;

  const modifiedRefSet = new Set(
    studio.changeLog.filter((item) => item.sheetId === activeSheet.sheetId).map((item) => item.ref),
  );
  const highlightedDepSet = new Set(highlightedDeps);

  return (
    <div
      ref={studioRootRef}
      className={`office-studio${isFullscreen ? ' office-studio--fullscreen' : ''}`}
      data-testid="xlsx-studio-workspace"
      tabIndex={0}
      onKeyDown={handleGridKeyDown}
      onCopy={handleGridCopy}
      onCut={handleGridCut}
      onPaste={handleGridPaste}
      onClick={() => {
        if (openPalette) setOpenPalette(null);
      }}
    >
      {/* Top command bar */}
      <div className="office-studio__topbar">
        <div className="office-studio__group">
          {report?.editable ? (
            <span
              className={`office-studio__badge ${isDirty ? 'office-studio__badge--dirty' : 'office-studio__badge--saved'}`}
              data-testid="xlsx-studio-status-badge"
            >
              {isDirty
                ? t('office.studio.unsavedCount', { count: totalDirtyCount })
                : t('office.studio.savedVersion', { version: fileVersion })}
            </span>
          ) : (
            <span className="office-studio__badge office-studio__badge--readonly" data-testid="xlsx-studio-readonly-badge">
              <Lock size={11} />
              <span>{t('office.studio.readOnlyMode')}</span>
            </span>
          )}

          <div className="office-studio__sep" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--ghost office-studio__btn--icon"
            title={t('office.studio.undo')}
            aria-label={t('office.studio.undo')}
            disabled={studio.undoStack.length === 0 || !isEditable}
            onClick={handleUndo}
          >
            <Undo2 size={14} />
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--ghost office-studio__btn--icon"
            title={t('office.studio.redo')}
            aria-label={t('office.studio.redo')}
            disabled={studio.redoStack.length === 0 || !isEditable}
            onClick={handleRedo}
          >
            <Redo2 size={14} />
          </button>
        </div>

        <div className="office-studio__group">
          {report?.editable && (
            <button
              type="button"
              className={`office-studio__btn office-studio__btn--ghost office-studio__btn--icon${formatBarOpen ? ' office-studio__btn--active' : ''}`}
              data-testid="xlsx-studio-toggle-format"
              title={t('office.studio.formatTooltip')}
              aria-label={t('office.studio.formatTooltip')}
              onClick={() => setFormatBarOpen((v) => !v)}
            >
              <Type size={14} />
            </button>
          )}

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${viewOriginal ? ' office-studio__btn--active' : ''}`}
            data-testid="xlsx-studio-view-original"
            title={t('office.studio.viewOriginalTooltip')}
            aria-label={t('office.studio.viewOriginal')}
            onClick={() => {
              setEditingCell(null);
              setViewOriginal((v) => !v);
            }}
          >
            <Eye size={14} />
            <span className="office-studio__btn-label">{t('office.studio.viewOriginalShort')}</span>
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${inspectorTab === 'changes' ? ' office-studio__btn--active' : ''}`}
            data-testid="xlsx-studio-all-changes"
            title={t('office.studio.allChangesTooltip')}
            aria-label={t('office.studio.allChanges')}
            onClick={() => setInspectorTab((tab) => (tab === 'changes' ? null : 'changes'))}
          >
            <GitCompare size={14} />
            <span className="office-studio__btn-label">{t('office.studio.allChangesShort')}</span>
            {studio.changeLog.length > 0 && (
              <span className="office-studio__btn-count">{studio.changeLog.length}</span>
            )}
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${inspectorTab === 'versions' ? ' office-studio__btn--active' : ''}`}
            data-testid="xlsx-studio-versions"
            title={t('office.studio.versionsTooltip')}
            aria-label={t('office.studio.versionsAndRecovery')}
            onClick={() => setInspectorTab((tab) => (tab === 'versions' ? null : 'versions'))}
          >
            <History size={14} />
            <span className="office-studio__btn-label">{t('office.studio.versionsShort')}</span>
          </button>

          <div className="office-studio__sep" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--primary"
            data-testid="xlsx-studio-save"
            disabled={!report?.editable || !isDirty || saving}
            onClick={() => void handleSave()}
          >
            {saving ? <LoaderCircle className="animate-spin" size={13} /> : <Save size={13} />}
            <span>{t('office.studio.save')}</span>
          </button>
        </div>
      </div>

      {/* Collapsible Formatting Ribbon (Font Family, Size, B/I, Text/Fill Color, Align, Wrap, Number Format) */}
      {report?.editable && formatBarOpen && (
        <div
          className="office-studio__format-bar"
          data-testid="xlsx-studio-format-bar"
          onClick={(e) => e.stopPropagation()}
        >
          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontFamily')}
            disabled={!isEditable}
            value={activeSelectedCellData?.fontFamily ?? 'Microsoft YaHei'}
            onChange={(e) => handleApplyStyle({ fontFamily: e.target.value })}
          >
            {FONT_FAMILY_OPTIONS.map((fam) => (
              <option key={fam} value={fam}>
                {t(`office.studio.fonts.${fam}`, { defaultValue: fam })}
              </option>
            ))}
          </select>

          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontSize')}
            disabled={!isEditable}
            value={String(activeSelectedCellData?.fontSize ?? 11)}
            onChange={(e) => handleApplyStyle({ fontSize: Number(e.target.value) })}
          >
            {FONT_SIZE_OPTIONS.map((sz) => (
              <option key={sz} value={sz}>
                {sz}px
              </option>
            ))}
          </select>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.bold ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.bold')}
            aria-label={t('office.studio.bold')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ bold: !activeSelectedCellData?.bold })}
          >
            <Bold size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.italic ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.italic')}
            aria-label={t('office.studio.italic')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ italic: !activeSelectedCellData?.italic })}
          >
            <Italic size={13} />
          </button>

          <div className="office-studio__sep" />

          {/* Text Color Picker */}
          <div className="office-studio__palette-wrap">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              title={t('office.studio.textColor')}
              aria-label={t('office.studio.textColor')}
              disabled={!isEditable}
              onClick={() => setOpenPalette((p) => (p === 'text' ? null : 'text'))}
            >
              <Type size={12} />
              <span
                className="office-studio__swatch-bar"
                style={{ backgroundColor: activeSelectedCellData?.textColor ?? undefined }}
              />
            </button>
            {openPalette === 'text' && (
              <div className="office-studio__palette-pop" role="menu">
                <div className="office-studio__palette-grid">
                  {DOC_TEXT_COLORS.map((hex) => (
                    <button
                      key={hex}
                      type="button"
                      className="office-studio__swatch"
                      style={{ backgroundColor: hex }}
                      aria-label={hex}
                      onClick={() => handleApplyStyle({ textColor: hex })}
                    />
                  ))}
                </div>
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm"
                  onClick={() => handleApplyStyle({ textColor: null })}
                >
                  {t('office.studio.resetColor')}
                </button>
              </div>
            )}
          </div>

          {/* Fill Color Picker */}
          <div className="office-studio__palette-wrap">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              title={t('office.studio.fillColor')}
              aria-label={t('office.studio.fillColor')}
              disabled={!isEditable}
              onClick={() => setOpenPalette((p) => (p === 'fill' ? null : 'fill'))}
            >
              <PaintBucket size={12} />
              <span
                className="office-studio__swatch-bar"
                style={{ backgroundColor: activeSelectedCellData?.bgColor ?? undefined }}
              />
            </button>
            {openPalette === 'fill' && (
              <div className="office-studio__palette-pop" role="menu">
                <div className="office-studio__palette-grid">
                  {DOC_FILL_COLORS.map((hex) => (
                    <button
                      key={hex}
                      type="button"
                      className="office-studio__swatch"
                      style={{ backgroundColor: hex }}
                      aria-label={hex}
                      onClick={() => handleApplyStyle({ bgColor: hex })}
                    />
                  ))}
                </div>
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm"
                  onClick={() => handleApplyStyle({ bgColor: null })}
                >
                  {t('office.studio.noFill')}
                </button>
              </div>
            )}
          </div>

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.align === 'left' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignLeft')}
            aria-label={t('office.studio.alignLeft')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ align: 'left' })}
          >
            <AlignLeft size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.align === 'center' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignCenter')}
            aria-label={t('office.studio.alignCenter')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ align: 'center' })}
          >
            <AlignCenter size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.align === 'right' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignRight')}
            aria-label={t('office.studio.alignRight')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ align: 'right' })}
          >
            <AlignRight size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeSelectedCellData?.wrapText ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.wrapText')}
            aria-label={t('office.studio.wrapText')}
            disabled={!isEditable}
            onClick={() => handleApplyStyle({ wrapText: !activeSelectedCellData?.wrapText })}
          >
            <WrapText size={13} />
          </button>

          <div className="office-studio__sep" />

          <select
            className="office-studio__select"
            aria-label={t('office.studio.numberFormat')}
            disabled={!isEditable}
            value={activeSelectedCellData?.numberFormat ?? 'General'}
            onChange={(e) => handleApplyStyle({ numberFormat: e.target.value })}
          >
            <option value="General">{t('office.studio.fmtGeneral')}</option>
            <option value="#,##0">{t('office.studio.fmtNumber')}</option>
            <option value="¥#,##0.00">{t('office.studio.fmtCurrency')}</option>
            <option value="0.0%">{t('office.studio.fmtPercent')}</option>
          </select>

          <span className="ml-auto text-xs text-text-muted hidden sm:inline">
            {t('office.studio.selectionTip')}
          </span>
        </div>
      )}

      {/* Contextual banners */}
      {viewOriginal && (
        <div
          className="office-studio__banner office-studio__banner--info"
          role="status"
          data-testid="xlsx-studio-original-banner"
        >
          <div className="office-studio__banner-main">
            <Eye size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">{t('office.studio.viewingOriginalBanner')}</span>
          </div>
          <div className="office-studio__banner-actions">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              onClick={() => setViewOriginal(false)}
            >
              {t('office.studio.exitViewOriginal')}
            </button>
          </div>
        </div>
      )}

      {report && !report.editable && (
        <div className="office-studio__banner office-studio__banner--warning" role="status">
          <span className="office-studio__banner-text">
            {t('office.studio.readOnlyReasonBanner', {
              reasons: report.readOnlyReasons.join(', '),
            })}
          </span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
          </div>
        </div>
      )}

      {conflictActive && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert">
          <span className="office-studio__banner-text">{t('office.studio.sourceConflictBanner')}</span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
            <button type="button" className="office-studio__btn" onClick={() => void hydrateFromServer(true)}>
              {t('office.studio.reloadLatest')}
            </button>
          </div>
        </div>
      )}

      {draftNotice && (
        <div className="office-studio__banner office-studio__banner--info" role="status" data-testid="xlsx-studio-draft-banner">
          <span className="office-studio__banner-text">
            {draftNotice.drifted
              ? t('office.studio.draftDriftedNotice', { revision: draftNotice.revision })
              : t('office.studio.draftAvailableNotice', { revision: draftNotice.revision })}
          </span>
          <div className="office-studio__banner-actions">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--primary"
              data-testid="xlsx-studio-restore-draft"
              onClick={handleRestoreDraft}
            >
              <RotateCcw size={12} />
              <span>{t('office.studio.restoreDraft')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn"
              data-testid="xlsx-studio-discard-draft"
              onClick={() => void handleDiscardDraft()}
            >
              <X size={12} />
              <span>{t('office.studio.discardDraft')}</span>
            </button>
          </div>
        </div>
      )}

      {windingDown && (
        <div className="office-studio__banner office-studio__banner--warning" role="status" data-testid="xlsx-studio-winding-down">
          <span className="office-studio__banner-text">{t('office.studio.windingDownBanner')}</span>
        </div>
      )}

      {leaseLost && !conflictActive && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert" data-testid="xlsx-studio-lease-lost">
          <span className="office-studio__banner-text">{t('office.studio.leaseLostBanner')}</span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
            <button type="button" className="office-studio__btn" onClick={() => void hydrateFromServer(true)}>
              {t('office.studio.reloadLatest')}
            </button>
          </div>
        </div>
      )}

      {studio.pendingProposal && (
        <div className="office-studio__banner office-studio__banner--info" data-testid="xlsx-studio-proposal-banner">
          <div className="office-studio__banner-main">
            <ShieldCheck size={15} className="office-studio__banner-icon" />
            <div className="office-studio__banner-proposal-body">
              <span className="office-studio__banner-pill">
                {t('office.studio.proposalBadgeCount', {
                  count: pendingProposalItems.length,
                })}
              </span>
              <span
                className="office-studio__banner-summary"
                title={studio.pendingProposal.summary || t('office.studio.aiProposedEdits')}
                onClick={() => setInspectorTab('changes')}
              >
                {studio.pendingProposal.summary || t('office.studio.aiProposedEdits')}
              </span>
            </div>
          </div>
          <div className="office-studio__banner-actions">
            <button
              type="button"
              className={`office-studio__btn office-studio__btn--sm${inspectorTab === 'changes' ? ' office-studio__btn--active' : ''}`}
              data-testid="xlsx-studio-proposal-details"
              onClick={() => setInspectorTab((cur) => (cur === 'changes' ? null : 'changes'))}
            >
              <GitCompare size={12} />
              <span>{t('office.studio.proposalViewDetails')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              data-testid="xlsx-studio-reject-proposal"
              disabled={applyingProposal || saving}
              onClick={() => void handleRejectPendingProposal()}
            >
              {t('office.studio.rejectProposal')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              data-testid="xlsx-studio-confirm-proposal"
              disabled={applyingProposal || saving}
              onClick={() => void handleConfirmPendingProposal(false)}
            >
              <span>{t('office.studio.applyOnlyProposal')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              data-testid="xlsx-studio-confirm-save-proposal"
              disabled={applyingProposal || saving || !report?.editable}
              onClick={() => void handleConfirmPendingProposal(true)}
            >
              {applyingProposal ? <LoaderCircle className="animate-spin" size={12} /> : <Check size={12} />}
              <span>{t('office.studio.applyAndSaveProposal')}</span>
            </button>
          </div>
        </div>
      )}

      {/* Formula bar */}
      <div className="office-studio__formula-bar">
        <span className="office-studio__cell-ref" data-testid="xlsx-studio-selected-ref" title={selectedSummaryLabel}>
          {selectedSummaryLabel}
        </span>
        <span className="office-studio__fx-label" aria-hidden="true">
          fx
        </span>
        <input
          type="text"
          className="office-studio__formula-input"
          data-testid="xlsx-studio-formula-input"
          aria-label={t('office.studio.formulaBarLabel')}
          value={formulaDraft}
          disabled={!isEditable || isCellProtected(activeSheet, selectedCell.row, selectedCell.col)}
          onChange={(e) => setFormulaDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              commitCellValue(selectedCell.row, selectedCell.col, formulaDraft);
            } else if (e.key === 'Escape') {
              e.preventDefault();
              setFormulaDraft(cellInputString(activeSheet.cells[selectedRef]));
            }
          }}
        />
        {authorizedScopeLabel && (
          <span className="office-studio__badge office-studio__badge--original" title={authorizedScopeLabel}>
            <ShieldCheck size={11} />
            <span>{authorizedScopeLabel}</span>
          </span>
        )}
      </div>

      {/* Main workspace: Spreadsheet grid + Optional Inspector drawer */}
      <div className="office-studio__workspace">
        <div
          ref={gridWrapRef}
          className="office-studio__grid-wrap"
          onScroll={(e) => {
            if (floatPill) setFloatPill(null);
            if (!isVirtualized) return;
            const el = e.currentTarget;
            if (scrollRafRef.current !== null) return;
            scrollRafRef.current = requestAnimationFrame(() => {
              scrollRafRef.current = null;
              setGridViewport({ scrollTop: el.scrollTop, clientHeight: el.clientHeight });
            });
          }}
        >
          <table ref={gridTableRef} className="office-studio__table" role="grid" aria-label={artifactName}>
            <thead>
              <tr>
                <th className="office-studio__th-corner" scope="col" />
                {visibleColIndices.map((c) => (
                  <th
                    key={c}
                    scope="col"
                    className={`office-studio__th-col${selectedCell.col === c ? ' office-studio__th--active' : ''}`}
                  >
                    {indexToColLetters(c)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {topSpacerHeight > 0 && (
                <tr aria-hidden="true">
                  <td
                    colSpan={visibleColIndices.length + 1}
                    style={{ height: topSpacerHeight, padding: 0, border: 'none' }}
                  />
                </tr>
              )}
              {renderedRowIndices.map((r) => {
                return (
                  <tr key={r}>
                    <th
                      scope="row"
                      className={`office-studio__th-row${selectedCell.row === r ? ' office-studio__th--active' : ''}`}
                    >
                      {r + 1}
                    </th>
                    {visibleColIndices.map((c) => {
                      const ref = toA1Ref(r, c);
                      const cell = viewOriginal ? baselineMap[ref] : activeSheet.cells[ref];
                      const preview = studio.pendingProposal?.cellPreviews[`${activeSheet.sheetId}:${ref}`];
                      const isSelected = selectedCell.row === r && selectedCell.col === c;
                      const inRange = isCellInRanges(r, c, selectedRanges);
                      const isEditing = editingCell?.row === r && editingCell?.col === c;
                      const isProtected = isCellProtected(activeSheet, r, c);
                      const isModified = modifiedRefSet.has(ref);
                      const isDep = highlightedDepSet.has(ref);

                      const hasCustomFill = Boolean(cell?.bgColor);
                      const classes = ['office-studio__cell'];
                      if (cell?.bold) classes.push('office-studio__cell--bold');
                      if (cell?.italic) classes.push('office-studio__cell--italic');
                      if (cell?.wrapText) classes.push('office-studio__cell--wrap');
                      if (cell?.align === 'right') classes.push('office-studio__cell--right');
                      if (cell?.align === 'center') classes.push('office-studio__cell--center');
                      if (isProtected) classes.push('office-studio__cell--protected');
                      if (preview) classes.push('office-studio__cell--proposal');
                      else if (isDep) classes.push('office-studio__cell--dependency');
                      else if (viewOriginal && isModified) classes.push('office-studio__cell--original-view');
                      else if (isModified) {
                        classes.push('office-studio__cell--modified');
                        if (!hasCustomFill) classes.push('office-studio__cell--modified-tint');
                      }
                      if (inRange && !isSelected) classes.push('office-studio__cell--in-range');
                      if (
                        copiedOverlay &&
                        copiedOverlay.sheetId === activeSheet.sheetId &&
                        isCellInRanges(r, c, [copiedOverlay.range])
                      ) {
                        classes.push('office-studio__cell--copied');
                      }
                      if (isSelected) classes.push('office-studio__cell--selected');

                      const displayText = preview ? preview.afterDisplay : (cell?.display ?? '');

                      const handleCellMouseDown = (e: ReactMouseEvent<HTMLTableCellElement>) => {
                        if (e.button !== 0) return;
                        if (editingCell && (editingCell.row !== r || editingCell.col !== c)) {
                          handleCommitInline();
                        }
                        if (!editingCell || editingCell.row !== r || editingCell.col !== c) {
                          studioRootRef.current?.focus({ preventScroll: true });
                        }
                        setFloatPill(null);
                        setAiPopover(null);
                        const baseRanges = e.ctrlKey || e.metaKey ? [...selectedRanges] : [];
                        const single = makeRect({ row: r, col: c }, { row: r, col: c });
                        setSelectedCell({ row: r, col: c });
                        setSelectedRanges([...baseRanges, single]);
                        dragStateRef.current = {
                          active: true,
                          anchor: { row: r, col: c },
                          baseRanges,
                        };
                      };

                      const handleCellMouseEnter = () => {
                        if (!dragStateRef.current?.active) return;
                        const rect = makeRect(dragStateRef.current.anchor, { row: r, col: c });
                        setSelectedRanges([...dragStateRef.current.baseRanges, rect]);
                      };

                      const handleCellContextMenu = (e: ReactMouseEvent<HTMLTableCellElement>) => {
                        e.preventDefault();
                        if (editingCell) handleCommitInline();
                        if (!isCellInRanges(r, c, selectedRanges)) {
                          setSelectedCell({ row: r, col: c });
                          setSelectedRanges([makeRect({ row: r, col: c }, { row: r, col: c })]);
                        }
                        setFloatPill(null);
                        setAiPopover({ x: e.clientX + 6, y: e.clientY + 6 });
                      };

                      return (
                        <td
                          key={c}
                          className={classes.join(' ')}
                          data-cell-ref={ref}
                          style={{
                            fontFamily: cell?.fontFamily ?? undefined,
                            fontSize: cell?.fontSize ? `${cell.fontSize}px` : undefined,
                            color: cell?.textColor ?? undefined,
                            backgroundColor:
                              !preview && !isDep && !(viewOriginal && isModified) && cell?.bgColor
                                ? cell.bgColor
                                : undefined,
                          }}
                          title={
                            isModified && baselineMap[ref]
                              ? `${baselineMap[ref].display || '∅'} → ${activeSheet.cells[ref]?.display || '∅'}`
                              : cell?.formula ?? displayText
                          }
                          onMouseDown={handleCellMouseDown}
                          onMouseEnter={handleCellMouseEnter}
                          onContextMenu={handleCellContextMenu}
                          onDoubleClick={() => handleStartEdit(r, c)}
                        >
                          {isEditing ? (
                            <input
                              ref={inlineInputRef}
                              type="text"
                              className="office-studio__cell-editor"
                              value={editorDraft}
                              onChange={(e) => setEditorDraft(e.target.value)}
                              onBlur={handleCommitInline}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') {
                                  e.preventDefault();
                                  handleCommitInline();
                                } else if (e.key === 'Escape') {
                                  e.preventDefault();
                                  setEditingCell(null);
                                }
                              }}
                            />
                          ) : (
                            displayText
                          )}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
              {bottomSpacerHeight > 0 && (
                <tr aria-hidden="true">
                  <td
                    colSpan={visibleColIndices.length + 1}
                    style={{ height: bottomSpacerHeight, padding: 0, border: 'none' }}
                  />
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {/* Dockable / Slide-over Inspector Drawer: All Changes + Versions & Recovery */}
        {inspectorTab && (
          <aside
            className={`office-studio__drawer${isFullscreen ? '' : ' office-studio__drawer--overlay'}`}
            data-testid="xlsx-studio-inspector"
          >
            <div className="office-studio__drawer-tabs">
              <div className="office-studio__group">
                <button
                  type="button"
                  className={`office-studio__btn office-studio__btn--sm${inspectorTab === 'changes' ? ' office-studio__btn--active' : ''}`}
                  onClick={() => setInspectorTab('changes')}
                >
                  <GitCompare size={12} />
                  <span>{t('office.studio.allChanges')}</span>
                </button>
                <button
                  type="button"
                  className={`office-studio__btn office-studio__btn--sm${inspectorTab === 'versions' ? ' office-studio__btn--active' : ''}`}
                  onClick={() => setInspectorTab('versions')}
                >
                  <History size={12} />
                  <span>{t('office.studio.versionsAndRecovery')}</span>
                </button>
              </div>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
                aria-label={t('office.studio.closeInspector')}
                onClick={() => {
                  setInspectorTab(null);
                  setHighlightedDeps([]);
                }}
              >
                <X size={13} />
              </button>
            </div>

            {inspectorTab === 'changes' && studio.changeLog.length > 0 && (
              <div className="office-studio__drawer-subbar">
                <span>{t('office.studio.totalChangesCount', { count: studio.changeLog.length })}</span>
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm office-studio__btn--danger-ghost"
                  data-testid="xlsx-studio-revert-all"
                  onClick={handleRevertAll}
                >
                  <RotateCcw size={11} />
                  <span>{t('office.studio.revertAllChanges')}</span>
                </button>
              </div>
            )}

            <div className="office-studio__drawer-body">
              {inspectorTab === 'changes' ? (
                studio.changeLog.length === 0 && pendingProposalItems.length === 0 ? (
                  <div className="office-studio__empty">{t('office.studio.noChangesYet')}</div>
                ) : (
                  <>
                    {studio.pendingProposal && pendingProposalItems.length > 0 && (
                      <div className="office-studio__proposal-section" data-testid="xlsx-studio-proposal-drawer">
                        <div className="office-studio__proposal-section-head">
                          <div className="office-studio__group">
                            <ShieldCheck size={14} />
                            <span>
                              {t('office.studio.pendingProposalDrawerTitle', {
                                count: pendingProposalItems.length,
                              })}
                            </span>
                          </div>
                        </div>
                        {studio.pendingProposal.summary && (
                          <div className="office-studio__proposal-summary-full">
                            {studio.pendingProposal.summary}
                          </div>
                        )}
                        <div className="office-studio__banner-actions">
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm"
                            disabled={applyingProposal || saving}
                            onClick={() => void handleRejectPendingProposal()}
                          >
                            {t('office.studio.rejectProposal')}
                          </button>
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm"
                            disabled={applyingProposal || saving}
                            onClick={() => void handleConfirmPendingProposal(false)}
                          >
                            {t('office.studio.applyOnlyProposal')}
                          </button>
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
                            disabled={applyingProposal || saving || !report?.editable}
                            onClick={() => void handleConfirmPendingProposal(true)}
                          >
                            {applyingProposal ? (
                              <LoaderCircle className="animate-spin" size={11} />
                            ) : (
                              <Check size={11} />
                            )}
                            <span>{t('office.studio.applyAndSaveProposal')}</span>
                          </button>
                        </div>

                        {pendingProposalItems.map((item) => (
                          <div
                            key={item.key}
                            className="office-studio__card office-studio__card--clickable"
                            onMouseEnter={() => setHighlightedDeps(item.dependencies)}
                            onMouseLeave={() => setHighlightedDeps([])}
                            onClick={() => {
                              setStudio((s) => (s ? { ...s, activeSheetId: item.sheetId } : s));
                              setSelectedCell({ row: item.row, col: item.col });
                              setSelectedRanges([
                                makeRect({ row: item.row, col: item.col }, { row: item.row, col: item.col }),
                              ]);
                              setHighlightedDeps(item.dependencies);
                              scrollRowIntoView(item.row);
                            }}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter' || e.key === ' ') {
                                e.preventDefault();
                                setStudio((s) => (s ? { ...s, activeSheetId: item.sheetId } : s));
                                setSelectedCell({ row: item.row, col: item.col });
                                setSelectedRanges([
                                  makeRect({ row: item.row, col: item.col }, { row: item.row, col: item.col }),
                                ]);
                                setHighlightedDeps(item.dependencies);
                                scrollRowIntoView(item.row);
                              }
                            }}
                            role="button"
                            tabIndex={0}
                          >
                            <div className="office-studio__card-head">
                              <span>
                                {item.sheetName}!{item.ref}
                              </span>
                              <span className="office-studio__badge">{t('office.studio.sourceAi')}</span>
                            </div>
                            <div className="office-studio__diff-stack">
                              <div className="office-studio__diff-line">
                                <span className="office-studio__diff-tag">{t('office.studio.diffBeforeLabel')}</span>
                                <span className="office-studio__diff-before">{item.beforeDisplay || '∅'}</span>
                              </div>
                              <div className="office-studio__diff-line">
                                <span className="office-studio__diff-tag">{t('office.studio.diffProposedLabel')}</span>
                                <span className="office-studio__diff-after">{item.afterDisplay || '∅'}</span>
                              </div>
                            </div>
                            {item.formula && (
                              <div className="office-studio__diff-line">
                                <span className="office-studio__diff-tag">fx</span>
                                <code className="office-studio__diff-after">{item.formula}</code>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {studio.pendingProposal && studio.changeLog.length > 0 && (
                      <div className="office-studio__drawer-section-label">
                        {t('office.studio.appliedChangesSection', { count: studio.changeLog.length })}
                      </div>
                    )}

                    {studio.changeLog.map((item) => (
                    <div
                      key={item.id}
                      className="office-studio__card office-studio__card--clickable"
                      onMouseEnter={() => setHighlightedDeps(item.dependencies)}
                      onMouseLeave={() => setHighlightedDeps([])}
                      onClick={() => {
                        setStudio((s) => (s ? { ...s, activeSheetId: item.sheetId } : s));
                        setSelectedCell({ row: item.row, col: item.col });
                        setSelectedRanges([makeRect({ row: item.row, col: item.col }, { row: item.row, col: item.col })]);
                        setHighlightedDeps(item.dependencies);
                        scrollRowIntoView(item.row);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setStudio((s) => (s ? { ...s, activeSheetId: item.sheetId } : s));
                          setSelectedCell({ row: item.row, col: item.col });
                          setSelectedRanges([makeRect({ row: item.row, col: item.col }, { row: item.row, col: item.col })]);
                          setHighlightedDeps(item.dependencies);
                          scrollRowIntoView(item.row);
                        }
                      }}
                      role="button"
                      tabIndex={0}
                    >
                      <div className="office-studio__card-head">
                        <span>
                          {item.sheetName}!{item.ref}
                        </span>
                        <div className="office-studio__group">
                          <span className="office-studio__badge">
                            {item.styleOnly
                              ? t('office.studio.sourceStyle')
                              : item.source === 'ai'
                                ? t('office.studio.sourceAi')
                                : t('office.studio.sourceManual')}
                          </span>
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm"
                            title={t('office.studio.revertSingle')}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleRevertCell(item.sheetId, item.ref);
                            }}
                          >
                            <RotateCcw size={11} />
                            <span>{t('office.studio.revertSingle')}</span>
                          </button>
                        </div>
                      </div>

                      {item.styleOnly ? (
                        <div className="text-xs text-text-muted">{t('office.studio.styleUpdatedNote')}</div>
                      ) : (
                        <div className="office-studio__diff-stack">
                          <div className="office-studio__diff-line">
                            <span className="office-studio__diff-tag">{t('office.studio.diffBeforeLabel')}</span>
                            <span className="office-studio__diff-before">{item.beforeDisplay || '∅'}</span>
                          </div>
                          <div className="office-studio__diff-line">
                            <span className="office-studio__diff-tag">{t('office.studio.diffAfterLabel')}</span>
                            <span className="office-studio__diff-after">{item.afterDisplay || '∅'}</span>
                          </div>
                        </div>
                      )}

                      {item.formula && (
                        <div className="office-studio__diff-line">
                          <span className="office-studio__diff-tag">fx</span>
                          <code className="office-studio__diff-after">{item.formula}</code>
                        </div>
                      )}
                      {item.dependencies.length > 0 && (
                        <div className="office-studio__group">
                          <span className="text-xs text-text-muted">{t('office.studio.dependsOn')}:</span>
                          {item.dependencies.map((dep) => (
                            <span key={dep} className="office-studio__dep-chip">
                              {dep}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                  </>
                )
              ) : (
                versions
                  .slice()
                  .reverse()
                  .map((ver) => {
                    const isCurrent = ver.fileVersion === fileVersion;
                    return (
                      <div
                        key={ver.fileVersion}
                        className="office-studio__card office-studio__card--clickable"
                        role="button"
                        tabIndex={0}
                        title={t('office.studio.clickToViewVersion')}
                        onClick={() => setVersionModal({ leftVersion: ver.fileVersion, mode: 'single' })}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            setVersionModal({ leftVersion: ver.fileVersion, mode: 'single' });
                          }
                        }}
                      >
                        <div className="office-studio__card-head">
                          <div className="office-studio__group">
                            <span>{ver.fileVersion}</span>
                            {ver.restoredFrom && (
                              <span className="office-studio__badge office-studio__badge--original">
                                {t('office.studio.restoredFromBadge', { version: ver.restoredFrom })}
                              </span>
                            )}
                            {isCurrent && (
                              <span className="office-studio__badge office-studio__badge--saved">
                                {t('office.studio.currentVersion')}
                              </span>
                            )}
                          </div>
                          <div className="office-studio__group">
                            <button
                              type="button"
                              className="office-studio__btn office-studio__btn--sm"
                              title={t('office.studio.compareVersion')}
                              onClick={(e) => {
                                e.stopPropagation();
                                setVersionModal({ leftVersion: ver.fileVersion, mode: 'compare' });
                              }}
                            >
                              <Columns2 size={11} />
                              <span>{t('office.studio.compareVersion')}</span>
                            </button>
                            {!isCurrent && (
                              <button
                                type="button"
                                className="office-studio__btn office-studio__btn--sm"
                                disabled={saving}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleRestoreVersion(ver.fileVersion);
                                }}
                              >
                                <RotateCcw size={11} />
                                <span>{t('office.studio.restoreVersion')}</span>
                              </button>
                            )}
                          </div>
                        </div>
                        <div className="office-studio__group text-xs text-text-muted">
                          <Clock size={12} />
                          <span>{ver.savedAt}</span>
                        </div>
                      </div>
                    );
                  })
              )}
            </div>
          </aside>
        )}
      </div>

      {/* Floating pill shown immediately above ANY clicked cell or dragged/multi-selected range */}
      {floatPill &&
        !aiPopover &&
        !editingCell &&
        aiEditEnabled &&
        !windingDown &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="office-float-pill"
            style={{
              left: `${Math.max(16, Math.min(floatPill.x, window.innerWidth - 220))}px`,
              top: `${Math.max(12, Math.min(floatPill.y, window.innerHeight - 60))}px`,
            }}
            data-testid="xlsx-float-comment-pill"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              className="office-float-pill__trigger"
              onClick={() => {
                setAiPopover(floatPill);
                setFloatPill(null);
              }}
            >
              <MessageSquarePlus size={14} />
              <span>{t('office.studio.markRevisionComment')}</span>
            </button>
            {modifiedRefSet.has(selectedRef) && (
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
                title={t('office.studio.revertSingle')}
                aria-label={t('office.studio.revertSingle')}
                onClick={() => handleRevertCell(activeSheet.sheetId, selectedRef)}
              >
                <RotateCcw size={12} />
              </button>
            )}
          </div>,
          document.body,
        )}

      {/* Selection AI Comment Popover (drag-select pill or right-click) */}
      {aiPopover && (
        <SelectionCommentPopover
          sheetName={activeSheet.name}
          ranges={selectedRanges}
          anchor={aiPopover}
          submitting={aiSubmitting}
          onRemoveRange={(idx) =>
            setSelectedRanges((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== idx) : prev))
          }
          onSubmit={(comment) => void handleSubmitSelectionAiComment(comment)}
          onClose={() => setAiPopover(null)}
        />
      )}

      {/* Unified Version Viewer & Side-by-Side Compare Modal */}
      {versionModal && binding && (
        <VersionCompareModal
          documentId={binding.documentId}
          currentVersion={fileVersion}
          versions={versions}
          initialLeftVersion={versionModal.leftVersion}
          initialMode={versionModal.mode}
          restoring={saving}
          onRestoreVersion={(ver) => void handleRestoreVersion(ver)}
          onClose={() => setVersionModal(null)}
        />
      )}

      {/* Footer: Sheet tabs & structural fidelity indicator */}
      <div className="office-studio__footer">
        <div className="office-studio__sheet-tabs" role="tablist">
          {studio.sheets.map((sheet) => (
            <button
              key={sheet.sheetId}
              type="button"
              role="tab"
              aria-selected={sheet.sheetId === activeSheet.sheetId}
              className={`office-studio__sheet-tab${sheet.sheetId === activeSheet.sheetId ? ' office-studio__sheet-tab--active' : ''}`}
              onClick={() => {
                setEditingCell(null);
                setHighlightedDeps([]);
                setFloatPill(null);
                setAiPopover(null);
                if (gridWrapRef.current) {
                  gridWrapRef.current.scrollTop = 0;
                }
                setGridViewport((cur) => ({ ...cur, scrollTop: 0 }));
                setStudio((s) => (s ? { ...s, activeSheetId: sheet.sheetId } : s));
                setSelectedCell({ row: 0, col: 0 });
                setSelectedRanges([{ rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 1 }]);
              }}
            >
              {sheet.name}
            </button>
          ))}
        </div>

        <div className="office-studio__group text-xs text-text-muted">
          {isVirtualized && (
            <span data-testid="xlsx-studio-virtualized-badge">
              {t('office.studio.virtualizedRowsBadge', { count: visibleRowIndices.length })}
            </span>
          )}
          {report && report.chartCount > 0 && (
            <span>{t('office.studio.chartsPreserved', { count: report.chartCount })}</span>
          )}
          <span>{t('office.studio.revisionLabel', { rev: studio.revision })}</span>
        </div>
      </div>
    </div>
  );
}
