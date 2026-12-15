/**
 * WorkPal Online PowerPoint (.pptx) Studio — Unified Visual Canvas & Object-Level AI Collaboration (§8.3).
 *
 * Visually & structurally aligned 100% with XlsxStudioWorkspace & DocxStudioWorkspace:
 * - Same .office-studio root shell, single-row .office-studio__topbar, collapsible .office-studio__format-bar,
 *   .office-studio__drawer (Changes & Versions), .office-studio__footer, and OfficeVersionModalShell compare modal
 * - Left collapsible live-scaled Slide Thumbnail Rail with modified/proposal status dots
 * - Center high-fidelity 16:9 / 4:3 scaled slide stage with direct click-to-edit text boxes,
 *   embedded images, styled tables, and protected chart/group cards
 * - Direct-manipulation Portal .office-float-pill & SelectionCommentPopover for object-anchored AI edits
 * - Real-time AI proposal preview right on the slide (Git inline diff + per-shape Accept/Reject + single-step Ctrl+Z)
 * - Lossless differential OOXML save (only touched slide XMLs change; masters/themes/media/charts byte-identical)
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  AlignCenter,
  AlignLeft,
  AlignRight,
  BarChart3,
  Bold,
  Briefcase,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  Columns2,
  CopyPlus,
  Eye,
  GitCompare,
  History,
  Italic,
  Layers,
  LayoutGrid,
  LayoutTemplate,
  LoaderCircle,
  Lock,
  MessageSquarePlus,
  Minimize2,
  Move,
  PanelLeft,
  PenLine,
  PlusSquare,
  Redo2,
  RotateCcw,
  Save,
  ShieldCheck,
  Sparkles,
  Trash2,
  Type,
  Underline,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../../components/ui/Toast/toastStore';
import { useChatStore } from '../../../stores';
import type { OfficeBinding } from '../core/contract';
import { computeInlineGitDiff } from '../core/docxEditorModel';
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
  reportOfficeTelemetry,
  restoreOfficeVersion,
  saveOfficeDocument,
  saveOfficeDraft,
  type HydratedPptxShape,
  type HydratedPptxSlide,
  type OfficeDocumentSource,
  type OfficeVersionItem,
  type PptxPackageReport,
  type PptxSlideOp,
  type PptxStylePatch,
} from '../core/officeApi';
import {
  addPptxTextBox,
  applyGrantedPptxProposal,
  applyManualShapeEdit,
  applyPptxStylePatch,
  buildDifferentialPptxSavePayload,
  buildPendingPptxProposalOverlay,
  clonePptxSlides,
  computePptxDeckStats,
  createInitialPptxStudioState,
  deletePptxShape,
  deletePptxSlide,
  duplicatePptxSlide,
  findPptxShape,
  hasPendingPptxDiff,
  makeShapeKey,
  moveResizePptxShape,
  redoPptxEdit,
  restorePptxDraftSlides,
  revertAllPptxChanges,
  revertSinglePptxShape,
  setPptxProposalShapeDecision,
  undoPptxEdit,
  type StudioPptxState,
} from '../core/pptxEditorModel';
import { saveBinaryFileWithDialog } from '../localFileActions';
import { sendOfficePrompt } from '../officeChatBridge';
import { PptxVersionCompareModal, type PptxVersionModalMode } from './PptxVersionCompareModal';
import { SelectionCommentPopover } from './SelectionCommentPopover';
import './XlsxStudioWorkspace.css';
import './DocxStudioWorkspace.css';
import './PptxStudioWorkspace.css';

type InspectorTab = 'changes' | 'versions' | null;

const PPTX_TEXT_COLORS = [
  '#0F172A',
  '#FFFFFF',
  '#DC2626',
  '#2563EB',
  '#15803D',
  '#D97706',
  '#7C3AED',
  '#64748B',
] as const;

const PPTX_FONT_SIZES = [12, 14, 16, 18, 20, 24, 28, 36, 44] as const;

const PPTX_FONT_FAMILIES = [
  'Microsoft YaHei',
  'PingFang SC',
  'SimSun',
  'Inter',
  'Arial',
] as const;

interface LivePptxStudioCacheEntry {
  binding: OfficeBinding;
  etag: string;
  fileVersion: string;
  report: PptxPackageReport | null;
  versions: OfficeVersionItem[];
  studio: StudioPptxState;
  activeSlideIndex: number;
}

const LIVE_PPTX_STUDIO_CACHE = new Map<string, LivePptxStudioCacheEntry>();

export function clearLivePptxStudioCache(path?: string, source?: OfficeDocumentSource): void {
  if (!path) {
    LIVE_PPTX_STUDIO_CACHE.clear();
    return;
  }
  LIVE_PPTX_STUDIO_CACHE.delete(`${source ?? 'workspace'}:${path}`);
}

export function hasUnsavedLivePptxChanges(path: string, source: OfficeDocumentSource = 'workspace'): boolean {
  const entry = LIVE_PPTX_STUDIO_CACHE.get(`${source}:${path}`);
  if (!entry) return false;
  return hasPendingPptxDiff(entry.studio);
}

export interface PptxStudioWorkspaceProps {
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

function isTextInputTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || target.isContentEditable;
}

function renderGitInlineDiff(before: string, after: string) {
  return computeInlineGitDiff(before, after).map((seg, idx) => {
    if (seg.kind === 'removed') {
      return (
        <del key={idx} className="docx-diff-del">
          {seg.text}
        </del>
      );
    }
    if (seg.kind === 'added') {
      return (
        <ins key={idx} className="docx-diff-ins">
          {seg.text}
        </ins>
      );
    }
    return <span key={idx}>{seg.text}</span>;
  });
}

export function PptxStudioWorkspace({
  artifactName,
  artifactPath,
  source = 'workspace',
  isFullscreen,
  reloadSignal = 0,
  onFallbackToPreview,
  onSaved,
}: PptxStudioWorkspaceProps) {
  const { t } = useTranslation();
  const activeChatSessionId = useChatStore((s) => s.activeSessionId);

  const cacheKey = `${source}:${artifactPath}`;
  const initialCacheRef = useRef<LivePptxStudioCacheEntry | null>(LIVE_PPTX_STUDIO_CACHE.get(cacheKey) ?? null);
  const cachedInitial = initialCacheRef.current;

  const [loading, setLoading] = useState(!cachedInitial);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [binding, setBinding] = useState<OfficeBinding | null>(cachedInitial?.binding ?? null);
  const [etag, setEtag] = useState<string>(cachedInitial?.etag ?? '');
  const [fileVersion, setFileVersion] = useState<string>(cachedInitial?.fileVersion ?? 'v1');
  const [report, setReport] = useState<PptxPackageReport | null>(cachedInitial?.report ?? null);
  const [versions, setVersions] = useState<OfficeVersionItem[]>(cachedInitial?.versions ?? []);
  const [studio, setStudio] = useState<StudioPptxState | null>(cachedInitial?.studio ?? null);

  const [activeSlideIndex, setActiveSlideIndex] = useState<number>(cachedInitial?.activeSlideIndex ?? 0);
  const [selectedShapeId, setSelectedShapeId] = useState<string | null>(null);
  const [editingShapeId, setEditingShapeId] = useState<string | null>(null);
  const [editorDraft, setEditorDraft] = useState('');

  const [viewOriginal, setViewOriginal] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>(null);
  const [showFormatBar, setShowFormatBar] = useState(false);
  const [showThumbRail, setShowThumbRail] = useState(isFullscreen);
  const [openColorPalette, setOpenColorPalette] = useState(false);
  const [zoomMultiplier, setZoomMultiplier] = useState<number>(1.0);

  const [saving, setSaving] = useState(false);
  const [applyingProposal, setApplyingProposal] = useState(false);
  const [conflictActive, setConflictActive] = useState(false);
  const [windingDown, setWindingDown] = useState(false);
  const [leaseLost, setLeaseLost] = useState(false);

  const [draftNotice, setDraftNotice] = useState<{
    revision: number;
    drifted: boolean;
    slides: HydratedPptxSlide[];
    slideOps?: PptxSlideOp[];
    slideOriginMap?: Record<string, string>;
  } | null>(null);

  const [dragPreview, setDragPreview] = useState<{
    slideId: string;
    shapeId: string;
    mode: 'move' | 'resize';
    x: number;
    y: number;
    width: number;
    height: number;
  } | null>(null);

  const [floatPill, setFloatPill] = useState<{
    x: number;
    y: number;
    slideId: string;
    slideIndex: number;
    shapeId: string;
    shapeName: string;
  } | null>(null);
  const [aiPopover, setAiPopover] = useState<{
    x: number;
    y: number;
    slideId: string;
    slideIndex: number;
    shapeId: string;
    shapeName: string;
  } | null>(null);

  const [regenPopover, setRegenPopover] = useState<{
    left: number;
    bottom: number;
    mode: 'copy' | 'redesign';
    presets: string[];
    customNote: string;
  } | null>(null);

  const [versionModal, setVersionModal] = useState<{
    leftVersion: string;
    mode: PptxVersionModalMode;
  } | null>(null);

  const bodyRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLTextAreaElement>(null);
  const [stageSize, setStageSize] = useState<{ width: number; height: number }>({ width: 720, height: 480 });
  const [bodyWidth, setBodyWidth] = useState<number>(isFullscreen ? 1200 : 720);

  const studioRef = useRef<StudioPptxState | null>(studio);
  studioRef.current = studio;
  const bindingRef = useRef<OfficeBinding | null>(binding);
  bindingRef.current = binding;
  const etagRef = useRef<string>(etag);
  etagRef.current = etag;
  const fileVersionRef = useRef<string>(fileVersion);
  fileVersionRef.current = fileVersion;
  const saveTimerRef = useRef<number | null>(null);
  const seenProposalIdRef = useRef<string | null>(null);
  const lastReloadSignalRef = useRef<number>(reloadSignal);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  // Persist live state across right-panel <-> fullscreen handoff
  useEffect(() => {
    if (binding && studio) {
      LIVE_PPTX_STUDIO_CACHE.set(cacheKey, {
        binding,
        etag,
        fileVersion,
        report,
        versions,
        studio,
        activeSlideIndex,
      });
    }
  }, [cacheKey, binding, etag, fileVersion, report, versions, studio, activeSlideIndex]);

  // Measure slide stage & body width smoothly via ResizeObserver
  useEffect(() => {
    const el = stageRef.current;
    const bodyEl = bodyRef.current;
    if (!el && !bodyEl) return;
    const measure = () => {
      if (el) {
        setStageSize({
          width: Math.max(260, el.clientWidth - 40),
          height: Math.max(180, el.clientHeight - 40),
        });
      }
      if (bodyEl) {
        setBodyWidth(bodyEl.clientWidth);
      }
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    if (el) ro.observe(el);
    if (bodyEl) ro.observe(bodyEl);
    return () => ro.disconnect();
  }, [showThumbRail, inspectorTab, isFullscreen]);

  const zoomIn = useCallback(() => {
    setZoomMultiplier((z) => Math.min(2.5, Number((z + 0.15).toFixed(2))));
  }, []);

  const zoomOut = useCallback(() => {
    setZoomMultiplier((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))));
  }, []);

  const resetZoom = useCallback(() => {
    setZoomMultiplier(1.0);
  }, []);

  // Support Ctrl/Cmd + mouse wheel smooth zoom on the slide stage
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const delta = e.deltaY < 0 ? 0.1 : -0.1;
      setZoomMultiplier((z) => Math.min(2.5, Math.max(0.5, Number((z + delta).toFixed(2)))));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [loading, studio !== null]);

  // Dismiss floating pill on outside click
  useEffect(() => {
    if (!floatPill) return;
    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('[data-testid="pptx-float-comment-pill"]')) return;
      if (stageRef.current?.contains(target)) return;
      setFloatPill(null);
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [floatPill]);

  // Dismiss regenerate popover on outside click
  useEffect(() => {
    if (!regenPopover) return;
    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('[data-testid="pptx-regen-popover"]')) return;
      if (target?.closest('[data-testid="pptx-regenerate-slide"]')) return;
      setRegenPopover(null);
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [regenPopover]);

  // Focus inline textarea when editing a shape
  useEffect(() => {
    if (editingShapeId && editorRef.current) {
      editorRef.current.focus();
      const len = editorRef.current.value.length;
      editorRef.current.setSelectionRange(len, len);
    }
  }, [editingShapeId]);

  // Open PPTX editing session
  const loadSession = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    setConflictActive(false);
    setLeaseLost(false);
    try {
      const res = await openOfficeSession({
        path: artifactPath,
        source,
        associationId: activeChatSessionId || 'chat_default',
      });
      if (!res.presentation) {
        throw new Error('Missing hydrated PPTX presentation in session response');
      }
      const nextStudio = createInitialPptxStudioState(
        res.presentation,
        res.session.revision,
        res.session.savedRevision,
      );
      setBinding(res.session.binding);
      setEtag(res.etag);
      setFileVersion(res.session.fileVersion);
      setReport((res.report as PptxPackageReport | undefined) ?? null);
      setVersions(res.versions ?? []);
      setStudio(nextStudio);
      setActiveSlideIndex(0);
      setSelectedShapeId(null);
      setEditingShapeId(null);
      setWindingDown(res.flags?.['office.slides'] === false || res.flags?.['office.editor'] === false);
      window.dispatchEvent(new CustomEvent('workpal:office-session-changed'));

      // Check for recoverable draft (A20)
      try {
        const latest = await loadLatestOfficeDraft(res.session.binding.documentId);
        const draftState = latest.draft?.draftState as
          | {
              slides?: HydratedPptxSlide[];
              slideOps?: PptxSlideOp[];
              slideOriginMap?: Record<string, string>;
            }
          | undefined;
        const draftSlides = draftState?.slides;
        if (latest.draft && Array.isArray(draftSlides) && draftSlides.length > 0) {
          setDraftNotice({
            revision: latest.draft.revision,
            drifted: Boolean(latest.draft.sourceDrifted),
            slides: draftSlides,
            slideOps: Array.isArray(draftState?.slideOps) ? draftState.slideOps : [],
            slideOriginMap:
              draftState?.slideOriginMap && typeof draftState.slideOriginMap === 'object'
                ? draftState.slideOriginMap
                : {},
          });
        } else {
          setDraftNotice(null);
        }
      } catch {
        // Ignore draft probe errors
      }
    } catch (err) {
      const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.openFailed';
      setLoadError(t(key, { defaultValue: t('office.error.openFailed') }));
    } finally {
      setLoading(false);
    }
  }, [artifactPath, source, activeChatSessionId, t]);

  useEffect(() => {
    if (initialCacheRef.current && reloadSignal === lastReloadSignalRef.current) {
      return;
    }
    lastReloadSignalRef.current = reloadSignal;
    initialCacheRef.current = null;
    void loadSession();
  }, [reloadSignal, loadSession]);

  // Periodic lease renewal (§6.2)
  useEffect(() => {
    if (!binding) return;
    const timer = window.setInterval(() => {
      const curBinding = bindingRef.current;
      if (!curBinding) return;
      void renewOfficeLease(curBinding.editSessionId, curBinding)
        .then((res) => {
          setWindingDown(Boolean(res.windingDown));
          setLeaseLost(false);
        })
        .catch((err) => {
          if (err instanceof OfficeApiError && err.problem.code === 'STALE_BINDING') {
            setLeaseLost(true);
          }
        });
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [binding]);

  // Poll for incoming AI proposals targeting this PPTX session
  useEffect(() => {
    if (!binding) return;
    let cancelled = false;
    const poll = async () => {
      const curBinding = bindingRef.current;
      const curStudio = studioRef.current;
      if (cancelled || !curBinding || !curStudio) return;
      try {
        const list = await listOfficeProposals(curBinding.editSessionId, { status: 'pending', limit: 5 });
        if (cancelled) return;
        const latest = list.items[0];
        if (!latest) {
          if (curStudio.pendingProposal) {
            setStudio((s) => (s ? { ...s, pendingProposal: null } : s));
            toast.open({ content: t('office.pptx.proposalExpiredToast'), variant: 'info' });
          }
          return;
        }
        if (curStudio.pendingProposal?.proposalId === latest.proposalId) return;
        const detail = await getOfficeProposal(latest.proposalId);
        if (cancelled || detail.proposal.status !== 'pending') return;
        const overlay = buildPendingPptxProposalOverlay(curStudio, {
          proposalId: detail.proposal.proposalId,
          proposalDigest: detail.proposal.proposalDigest,
          expectedRevision: detail.proposal.expectedRevision,
          summary: detail.proposal.summary ?? '',
          expiresAt: detail.proposal.expiresAt,
          changes: detail.proposal.changes,
        });
        if (!overlay) return;
        setStudio((prev) => (prev ? { ...prev, pendingProposal: overlay } : prev));
        // Auto-navigate to the first slide impacted by the proposal & surface the review drawer
        const firstPreview = Object.values(overlay.shapePreviews)[0];
        if (firstPreview) {
          setActiveSlideIndex(Math.max(0, firstPreview.slideIndex - 1));
          setSelectedShapeId(firstPreview.shapeId);
        }
        setInspectorTab((curTab) => curTab ?? 'changes');
        if (seenProposalIdRef.current !== overlay.proposalId) {
          seenProposalIdRef.current = overlay.proposalId;
          toast.open({ content: t('office.pptx.newProposalToast'), variant: 'info' });
        }
      } catch {
        // Ignore transient poll errors
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2000);
    const onFocus = () => void poll();
    window.addEventListener('focus', onFocus);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener('focus', onFocus);
    };
  }, [binding, t]);

  // Cleanup draft debounce timer & active drag listeners on unmount
  useEffect(() => {
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
      if (dragCleanupRef.current) {
        dragCleanupRef.current();
        dragCleanupRef.current = null;
      }
    };
  }, []);

  const scheduleDraftOnly = useCallback(() => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = window.setTimeout(() => {
      const curBinding = bindingRef.current;
      const curStudio = studioRef.current;
      if (!curBinding || !curStudio || !hasPendingPptxDiff(curStudio)) return;
      void saveOfficeDraft(curBinding.documentId, {
        binding: curBinding,
        revision: curStudio.revision,
        baseFileVersion: fileVersionRef.current,
        draftState: {
          slides: curStudio.slides,
          slideOps: curStudio.slideOps,
          slideOriginMap: curStudio.slideOriginMap,
        },
      }).catch(() => {});
    }, 1500);
  }, []);

  const syncRevisionAndDraft = useCallback(
    (nextStudio: StudioPptxState) => {
      const curBinding = bindingRef.current;
      if (!curBinding) return;
      void advanceOfficeRevision(curBinding.documentId, curBinding, nextStudio.revision).catch(() => {});
      scheduleDraftOnly();
    },
    [scheduleDraftOnly],
  );

  const isEditable = Boolean(report?.editable && !viewOriginal && !leaseLost && !windingDown);
  const currentSlides = viewOriginal ? (studio?.baselineSlides ?? []) : (studio?.slides ?? []);
  const activeSlide = currentSlides[activeSlideIndex] ?? currentSlides[0] ?? null;

  const selectedShape = useMemo<HydratedPptxShape | null>(() => {
    if (!activeSlide || !selectedShapeId) return null;
    return activeSlide.shapes.find((sh) => sh.shapeId === selectedShapeId) ?? null;
  }, [activeSlide, selectedShapeId]);

  const changeByKey = useMemo(() => {
    const map = new Map<string, (typeof studio extends null ? never : StudioPptxState['changeLog'][number])>();
    if (!studio) return map;
    for (const item of studio.changeLog) {
      map.set(makeShapeKey(item.slideId, item.shapeId), item);
    }
    return map;
  }, [studio]);

  const modifiedSlideIds = useMemo(() => {
    const set = new Set<string>();
    studio?.changeLog.forEach((c) => set.add(c.slideId));
    return set;
  }, [studio]);

  const proposalSlideIds = useMemo(() => {
    const set = new Set<string>();
    if (studio?.pendingProposal) {
      Object.values(studio.pendingProposal.shapePreviews).forEach((p) => set.add(p.slideId));
    }
    return set;
  }, [studio]);

  const pendingPreviewList = useMemo(
    () => (studio?.pendingProposal ? Object.values(studio.pendingProposal.shapePreviews) : []),
    [studio],
  );

  const stats = useMemo(
    () => (studio ? computePptxDeckStats(studio.slides) : { slideCount: 0, editableShapeCount: 0 }),
    [studio],
  );

  const hasLiveDraftDelta = useMemo(() => {
    if (!studio || !activeSlide || !editingShapeId) return false;
    const found = findPptxShape(studio.slides, activeSlide.slideId, editingShapeId);
    return Boolean(found && found.shape.text !== editorDraft);
  }, [studio, activeSlide, editingShapeId, editorDraft]);

  const isDirty = Boolean((studio && hasPendingPptxDiff(studio)) || hasLiveDraftDelta);

  const commitActiveEdit = useCallback((): StudioPptxState | null => {
    const cur = studioRef.current;
    if (!cur || !editingShapeId) return cur;
    const slide = cur.slides[activeSlideIndex];
    if (!slide) return cur;
    const next = applyManualShapeEdit(cur, slide.slideId, editingShapeId, editorDraft);
    if (next !== cur) {
      studioRef.current = next;
      setStudio(next);
      syncRevisionAndDraft(next);
    }
    return next;
  }, [editingShapeId, activeSlideIndex, editorDraft, syncRevisionAndDraft]);

  const handleApplyStyle = useCallback(
    (patch: PptxStylePatch) => {
      if (!studio || !activeSlide || !selectedShapeId || !isEditable) return;
      const base = editingShapeId === selectedShapeId ? (commitActiveEdit() ?? studio) : studio;
      const next = applyPptxStylePatch(base, activeSlide.slideId, selectedShapeId, patch);
      if (next === base) return;
      studioRef.current = next;
      setStudio(next);
      setOpenColorPalette(false);
      syncRevisionAndDraft(next);
    },
    [studio, activeSlide, selectedShapeId, isEditable, editingShapeId, commitActiveEdit, syncRevisionAndDraft],
  );

  const handleUndo = useCallback(() => {
    if (!studio || studio.undoStack.length === 0) return;
    setEditingShapeId(null);
    const next = undoPptxEdit(studio);
    studioRef.current = next;
    setStudio(next);
    syncRevisionAndDraft(next);
  }, [studio, syncRevisionAndDraft]);

  const handleRedo = useCallback(() => {
    if (!studio || studio.redoStack.length === 0) return;
    setEditingShapeId(null);
    const next = redoPptxEdit(studio);
    studioRef.current = next;
    setStudio(next);
    syncRevisionAndDraft(next);
  }, [studio, syncRevisionAndDraft]);

  const handleRevertShape = useCallback(
    (slideId: string, shapeId: string) => {
      if (!studio) return;
      setEditingShapeId(null);
      const next = revertSinglePptxShape(studio, slideId, shapeId);
      studioRef.current = next;
      setStudio(next);
      syncRevisionAndDraft(next);
    },
    [studio, syncRevisionAndDraft],
  );

  const handleRevertAll = useCallback(() => {
    if (!studio || !hasPendingPptxDiff(studio)) return;
    setEditingShapeId(null);
    const next = revertAllPptxChanges(studio);
    studioRef.current = next;
    setStudio(next);
    setActiveSlideIndex((idx) => Math.min(idx, Math.max(0, next.slides.length - 1)));
    syncRevisionAndDraft(next);
    toast.open({ content: t('office.studio.revertedAllChanges'), variant: 'info' });
  }, [studio, syncRevisionAndDraft, t]);

  const handleAddTextBox = useCallback(() => {
    if (!studio || !activeSlide || !isEditable) return;
    const base = editingShapeId ? (commitActiveEdit() ?? studio) : studio;
    const { state: next, shapeId } = addPptxTextBox(base, activeSlide.slideId, {
      text: t('office.pptx.defaultNewTextBox'),
    });
    if (!shapeId || next === base) return;
    studioRef.current = next;
    setStudio(next);
    setSelectedShapeId(shapeId);
    setEditingShapeId(shapeId);
    setEditorDraft(t('office.pptx.defaultNewTextBox'));
    setFloatPill(null);
    syncRevisionAndDraft(next);
  }, [studio, activeSlide, isEditable, editingShapeId, commitActiveEdit, syncRevisionAndDraft, t]);

  const handleDeleteSelectedShape = useCallback(() => {
    if (!studio || !activeSlide || !selectedShapeId || !isEditable) return;
    const found = findPptxShape(studio.slides, activeSlide.slideId, selectedShapeId);
    if (!found || !found.shape.editable || found.shape.protected) return;
    setEditingShapeId(null);
    setFloatPill(null);
    const next = deletePptxShape(studio, activeSlide.slideId, selectedShapeId);
    if (next === studio) return;
    studioRef.current = next;
    setStudio(next);
    setSelectedShapeId(null);
    syncRevisionAndDraft(next);
  }, [studio, activeSlide, selectedShapeId, isEditable, syncRevisionAndDraft]);

  const handleDuplicateActiveSlide = useCallback(() => {
    if (!studio || !activeSlide || !isEditable) return;
    const base = editingShapeId ? (commitActiveEdit() ?? studio) : studio;
    setEditingShapeId(null);
    setFloatPill(null);
    const { state: next, newSlideIndex } = duplicatePptxSlide(base, activeSlide.slideId);
    if (next === base) return;
    studioRef.current = next;
    setStudio(next);
    setActiveSlideIndex(newSlideIndex);
    setSelectedShapeId(null);
    syncRevisionAndDraft(next);
    toast.open({ content: t('office.pptx.slideDuplicatedToast'), variant: 'info' });
  }, [studio, activeSlide, isEditable, editingShapeId, commitActiveEdit, syncRevisionAndDraft, t]);

  const handleDeleteActiveSlide = useCallback(() => {
    if (!studio || !activeSlide || !isEditable) return;
    if (studio.slides.length <= 1) {
      toast.open({ content: t('office.pptx.cannotDeleteLastSlide'), variant: 'warning' });
      return;
    }
    const base = editingShapeId ? (commitActiveEdit() ?? studio) : studio;
    setEditingShapeId(null);
    setFloatPill(null);
    const next = deletePptxSlide(base, activeSlide.slideId);
    if (next === base) return;
    studioRef.current = next;
    setStudio(next);
    setActiveSlideIndex((idx) => Math.max(0, Math.min(idx, next.slides.length - 1)));
    setSelectedShapeId(null);
    syncRevisionAndDraft(next);
    toast.open({ content: t('office.pptx.slideDeletedToast'), variant: 'info' });
  }, [studio, activeSlide, isEditable, editingShapeId, commitActiveEdit, syncRevisionAndDraft, t]);

  const startShapeDrag = useCallback(
    (
      e: ReactMouseEvent<HTMLElement>,
      sh: HydratedPptxShape,
      mode: 'move' | 'resize',
      scale: number,
    ) => {
      if (!studio || !activeSlide || !isEditable || !sh.editable || sh.protected) return;
      e.preventDefault();
      e.stopPropagation();
      if (editingShapeId) {
        commitActiveEdit();
        setEditingShapeId(null);
      }
      setSelectedShapeId(sh.shapeId);
      setFloatPill(null);

      const startClientX = e.clientX;
      const startClientY = e.clientY;
      const slideW = Math.max(1, studio.widthPx * scale);
      const slideH = Math.max(1, studio.heightPx * scale);
      const orig = { x: sh.x, y: sh.y, width: sh.width, height: sh.height };
      const targetSlideId = activeSlide.slideId;
      const targetShapeId = sh.shapeId;

      let latestRect = { ...orig };
      setDragPreview({ slideId: targetSlideId, shapeId: targetShapeId, mode, ...orig });

      const onMove = (ev: MouseEvent) => {
        const dx = (ev.clientX - startClientX) / slideW;
        const dy = (ev.clientY - startClientY) / slideH;
        if (mode === 'move') {
          const nx = Math.min(Math.max(0, orig.x + dx), Math.max(0, 1 - orig.width));
          const ny = Math.min(Math.max(0, orig.y + dy), Math.max(0, 1 - orig.height));
          latestRect = { x: nx, y: ny, width: orig.width, height: orig.height };
        } else {
          const nw = Math.min(Math.max(0.06, orig.width + dx), Math.max(0.06, 1 - orig.x));
          const nh = Math.min(Math.max(0.04, orig.height + dy), Math.max(0.04, 1 - orig.y));
          latestRect = { x: orig.x, y: orig.y, width: nw, height: nh };
        }
        setDragPreview({ slideId: targetSlideId, shapeId: targetShapeId, mode, ...latestRect });
      };

      const cleanupListeners = () => {
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
      };

      const onUp = () => {
        cleanupListeners();
        dragCleanupRef.current = null;
        setDragPreview(null);
        const cur = studioRef.current;
        if (!cur) return;
        const next = moveResizePptxShape(cur, targetSlideId, targetShapeId, latestRect);
        if (next !== cur) {
          studioRef.current = next;
          setStudio(next);
          syncRevisionAndDraft(next);
        }
      };

      dragCleanupRef.current?.();
      dragCleanupRef.current = cleanupListeners;
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    },
    [studio, activeSlide, isEditable, editingShapeId, commitActiveEdit, syncRevisionAndDraft],
  );

  const performSaveWithStudio = useCallback(
    async (targetStudio: StudioPptxState): Promise<string | null> => {
      const curBinding = bindingRef.current;
      if (!curBinding || !report?.editable) return null;
      const { changes, styleUpdates, layoutOps, slideOps } = buildDifferentialPptxSavePayload(targetStudio);
      if (changes.length === 0 && styleUpdates.length === 0 && layoutOps.length === 0 && slideOps.length === 0) {
        toast.open({ content: t('office.studio.noChangesToSave'), variant: 'info' });
        return null;
      }

      setSaving(true);
      setConflictActive(false);
      const tSave = performance.now();
      try {
        const res = await saveOfficeDocument(
          curBinding.documentId,
          {
            binding: curBinding,
            operationId: makeOpId('op_save'),
            snapshotRevision: targetStudio.revision,
            baseFileVersion: fileVersionRef.current,
            changes,
            styleUpdates,
            layoutOps,
            slideOps,
          },
          etagRef.current,
        );
        setEtag(res.etag);
        setFileVersion(res.saved.fileVersion);
        setVersions(res.versions);
        if (res.presentation) {
          const fresh = createInitialPptxStudioState(
            res.presentation,
            targetStudio.revision,
            targetStudio.revision,
          );
          studioRef.current = fresh;
          setStudio(fresh);
          setActiveSlideIndex((idx) => Math.max(0, Math.min(idx, Math.max(0, fresh.slides.length - 1))));
        } else {
          const synced: StudioPptxState = {
            ...targetStudio,
            baselineSlides: clonePptxSlides(targetStudio.slides),
            savedRevision: targetStudio.revision,
            changeLog: [],
            slideOps: [],
            slideOriginMap: {},
          };
          studioRef.current = synced;
          setStudio(synced);
        }
        setEditingShapeId(null);
        setDraftNotice(null);
        void clearOfficeDraft(curBinding.documentId).catch(() => {});
        reportOfficeTelemetry({
          event: 'save',
          format: 'pptx',
          durationMs: Math.round(performance.now() - tSave),
          outcome: 'ok',
          sessionId: curBinding.editSessionId,
        });
        onSaved?.();
        return res.saved.fileVersion;
      } catch (err) {
        if (err instanceof OfficeApiError && err.problem.code === 'SOURCE_CHANGED') {
          setConflictActive(true);
          reportOfficeTelemetry({
            event: 'conflict',
            format: 'pptx',
            outcome: 'conflict',
            errorCode: 'SOURCE_CHANGED',
            sessionId: curBinding.editSessionId,
          });
          toast.open({ content: t('office.error.sourceChanged'), variant: 'error' });
        } else {
          const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.saveFailed';
          reportOfficeTelemetry({
            event: 'save',
            format: 'pptx',
            outcome: 'error',
            errorCode: err instanceof OfficeApiError ? err.problem.code : 'SAVE_FAILED',
            sessionId: curBinding.editSessionId,
          });
          toast.open({ content: t(key, { defaultValue: t('office.error.saveFailed') }), variant: 'error' });
        }
        return null;
      } finally {
        setSaving(false);
      }
    },
    [report, onSaved, t],
  );

  const handleSave = useCallback(async () => {
    if (!studioRef.current) return;
    const latest = editingShapeId ? commitActiveEdit() : studioRef.current;
    if (!latest) return;
    const savedVer = await performSaveWithStudio(latest);
    if (savedVer) {
      toast.open({ content: t('office.studio.savedSuccess', { version: savedVer }), variant: 'success' });
    }
  }, [editingShapeId, commitActiveEdit, performSaveWithStudio, t]);

  const handleSaveAs = useCallback(async () => {
    const curBinding = bindingRef.current;
    const curStudio = studioRef.current;
    if (!curBinding || !curStudio) return;
    try {
      const payload = buildDifferentialPptxSavePayload(curStudio);
      const bytes = await exportOfficeWorkbookBytes(curBinding.documentId, payload);
      const baseName = artifactName.replace(/\.pptx$/i, '');
      await saveBinaryFileWithDialog(
        bytes,
        `${baseName}_副本.pptx`,
        'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      );
    } catch {
      toast.open({ content: t('office.error.saveFailed'), variant: 'error' });
    }
  }, [artifactName, t]);

  const handleConfirmPendingProposal = useCallback(
    async (autoSave: boolean) => {
      if (applyingProposal) return;
      const curBinding = bindingRef.current;
      const curStudio = studioRef.current;
      if (!curBinding || !curStudio?.pendingProposal) return;
      const prop = curStudio.pendingProposal;
      const acceptedCount = Object.values(prop.shapePreviews).filter((p) => p.decision !== 'rejected').length;
      if (acceptedCount === 0) {
        await rejectOfficeProposal(prop.proposalId).catch(() => {});
        setStudio((prev) => (prev ? { ...prev, pendingProposal: null } : prev));
        toast.open({ content: t('office.studio.proposalRejected'), variant: 'info' });
        return;
      }

      setApplyingProposal(true);
      const opId = makeOpId('op_apply');
      try {
        const { granted } = await grantOfficeApply(curBinding.documentId, {
          schemaVersion: 1,
          type: 'office.apply',
          binding: curBinding,
          operationId: opId,
          expectedRevision: prop.expectedRevision,
          proposalId: prop.proposalId,
          proposalDigest: prop.proposalDigest,
        });
        const nextStudio = applyGrantedPptxProposal(curStudio, 'respect_decisions');
        await ackOfficeApply(prop.proposalId, granted.ticket, {
          schemaVersion: 1,
          type: 'office.applied',
          binding: curBinding,
          operationId: opId,
          revision: nextStudio.revision,
          undoable: true,
        });
        studioRef.current = nextStudio;
        setStudio(nextStudio);
        setEditingShapeId(null);

        if (autoSave && report?.editable) {
          const savedVer = await performSaveWithStudio(nextStudio);
          if (savedVer) {
            toast.open({
              content: t('office.studio.proposalAppliedAndSaved', { version: savedVer }),
              variant: 'success',
            });
          }
        } else {
          scheduleDraftOnly();
          toast.open({ content: t('office.studio.proposalApplied'), variant: 'success' });
        }
      } catch (err) {
        const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.requestFailed';
        toast.open({ content: t(key, { defaultValue: t('office.error.requestFailed') }), variant: 'error' });
      } finally {
        setApplyingProposal(false);
      }
    },
    [applyingProposal, report, performSaveWithStudio, scheduleDraftOnly, t],
  );

  const handleRejectPendingProposal = useCallback(async () => {
    const curStudio = studioRef.current;
    if (!curStudio?.pendingProposal) return;
    const pid = curStudio.pendingProposal.proposalId;
    try {
      await rejectOfficeProposal(pid);
    } catch {
      // Clear local preview even if expired server-side
    }
    setStudio((prev) => (prev ? { ...prev, pendingProposal: null } : prev));
    toast.open({ content: t('office.studio.proposalRejected'), variant: 'info' });
  }, [t]);

  const handleRestoreVersion = useCallback(
    async (targetVersion: string) => {
      const curBinding = bindingRef.current;
      const curStudio = studioRef.current;
      if (!curBinding || !curStudio) return;
      setSaving(true);
      try {
        const res = await restoreOfficeVersion(
          curBinding.documentId,
          targetVersion,
          {
            binding: curBinding,
            operationId: makeOpId('op_restore'),
            snapshotRevision: curStudio.revision + 1,
            baseFileVersion: fileVersionRef.current,
          },
          etagRef.current,
        );
        setEtag(res.etag);
        setFileVersion(res.saved.fileVersion);
        setVersions(res.versions);
        if (res.presentation) {
          const fresh = createInitialPptxStudioState(
            res.presentation,
            curStudio.revision + 1,
            curStudio.revision + 1,
          );
          studioRef.current = fresh;
          setStudio(fresh);
          setActiveSlideIndex(0);
        }
        setVersionModal(null);
        setEditingShapeId(null);
        onSaved?.();
        toast.open({
          content: t('office.studio.versionRestored', {
            from: targetVersion,
            to: res.saved.fileVersion,
          }),
          variant: 'success',
        });
      } catch {
        toast.open({ content: t('office.error.saveFailed'), variant: 'error' });
      } finally {
        setSaving(false);
      }
    },
    [onSaved, t],
  );

  const handleSubmitAiComment = useCallback(
    (comment: string) => {
      if (!aiPopover) return;
      const found = studio ? findPptxShape(studio.slides, aiPopover.slideId, aiPopover.shapeId) : null;
      const quote = (found?.shape.text ?? '').trim().slice(0, 180);
      const prompt = [
        `请针对当前在线 PPT《${artifactName}》第 ${aiPopover.slideIndex} 页（\`${aiPopover.slideId}\`）的文本框 \`${aiPopover.shapeId}\`（${aiPopover.shapeName}）进行修改，并直接调用 \`pptx_edit\` 提交修改提案：`,
        quote ? `当前文本内容：「${quote}」` : '',
        `修改要求：${comment}`,
      ]
        .filter(Boolean)
        .join('\n');
      sendOfficePrompt({ text: prompt });
      setAiPopover(null);
      setFloatPill(null);
      toast.open({ content: t('office.pptx.sentCommentToast'), variant: 'success' });
    },
    [aiPopover, studio, artifactName, t],
  );

  const handleSubmitRegenerateSlide = useCallback(() => {
    if (!regenPopover || !activeSlide) return;
    const editableShapes = activeSlide.shapes.filter((sh) => sh.editable && !sh.protected);
    const shapeSummary = editableShapes
      .slice(0, 12)
      .map((sh) => `- \`${sh.shapeId}\`（${sh.name}）：${(sh.text || '').replace(/\s+/g, ' ').trim().slice(0, 72)}`)
      .join('\n');
    const styleDirectives = [
      ...regenPopover.presets,
      regenPopover.customNote.trim(),
    ]
      .filter(Boolean)
      .join('；');

    const promptLines =
      regenPopover.mode === 'copy'
        ? [
            `请重新优化并重写当前在线 PPT《${artifactName}》第 ${activeSlide.index} 页（\`${activeSlide.slideId}\`，标题：「${activeSlide.title}」）的全部正文与标题文案，保持当前版式与主题风格不变，并直接通过 \`pptx_edit\` 一次性提交修改提案供我在画布上逐框确认：`,
            styleDirectives ? `重写方向：${styleDirectives}` : '重写方向：信息更精炼、重点更突出、适合正式汇报展示。',
            shapeSummary ? `当前页可编辑文本框：\n${shapeSummary}` : '',
          ]
        : [
            `请对当前在线 PPT《${artifactName}》第 ${activeSlide.index} 页（\`${activeSlide.slideId}\`，标题：「${activeSlide.title}」）进行**整页视觉重绘与版式重构**：`,
            styleDirectives ? `重绘要求：${styleDirectives}` : '重绘要求：重新设计信息层次、卡片与视觉节奏，提升专业展示质感。',
            `严格约束：仅重绘第 ${activeSlide.index} 页，严格沿用整份 PPT 的页面尺寸与主题配色，其余页面内容、动画与图表必须原样保留；完成后说明重绘要点，我会在编辑器中刷新并对比版本。`,
          ];

    sendOfficePrompt({ text: promptLines.filter(Boolean).join('\n') });
    setRegenPopover(null);
    toast.open({
      content: t('office.pptx.regenerateSentToast', { index: activeSlide.index }),
      variant: 'success',
    });
  }, [regenPopover, activeSlide, artifactName, t]);

  const handleRootKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        void handleSave();
        return;
      }
      if (event.key === 'Escape') {
        setFloatPill(null);
        setAiPopover(null);
        setRegenPopover(null);
        setOpenColorPalette(false);
        if (editingShapeId) {
          commitActiveEdit();
          setEditingShapeId(null);
        } else if (viewOriginal) {
          setViewOriginal(false);
        }
        return;
      }
      if (isTextInputTarget(event.target)) return;
      if ((event.ctrlKey || event.metaKey) && (event.key === '=' || event.key === '+')) {
        event.preventDefault();
        zoomIn();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key === '-') {
        event.preventDefault();
        zoomOut();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key === '0') {
        event.preventDefault();
        resetZoom();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        if (event.shiftKey) handleRedo();
        else handleUndo();
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
        event.preventDefault();
        handleRedo();
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'b' && isEditable && selectedShape?.editable) {
        event.preventDefault();
        handleApplyStyle({ bold: !selectedShape.bold });
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'i' && isEditable && selectedShape?.editable) {
        event.preventDefault();
        handleApplyStyle({ italic: !selectedShape.italic });
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'u' && isEditable && selectedShape?.editable) {
        event.preventDefault();
        handleApplyStyle({ underline: !selectedShape.underline });
      } else if (event.key === 'PageDown' && studio && activeSlideIndex < studio.slides.length - 1) {
        event.preventDefault();
        setActiveSlideIndex((i) => i + 1);
        setSelectedShapeId(null);
        setEditingShapeId(null);
        setFloatPill(null);
      } else if (event.key === 'PageUp' && activeSlideIndex > 0) {
        event.preventDefault();
        setActiveSlideIndex((i) => i - 1);
        setSelectedShapeId(null);
        setEditingShapeId(null);
        setFloatPill(null);
      }
    },
    [
      handleSave,
      editingShapeId,
      commitActiveEdit,
      viewOriginal,
      handleUndo,
      handleRedo,
      isEditable,
      selectedShape,
      handleApplyStyle,
      studio,
      activeSlideIndex,
      zoomIn,
      zoomOut,
      resetZoom,
    ],
  );

  if (loading && !studio) {
    return (
      <div className="office-studio items-center justify-center gap-2 text-sm text-text-muted" data-testid="pptx-studio-loading">
        <LoaderCircle className="animate-spin" size={18} />
        <span>{t('office.pptx.loadingDeck')}</span>
      </div>
    );
  }

  if (loadError || !studio || !binding || !activeSlide) {
    return (
      <div className="office-studio items-center justify-center gap-3 p-6 text-center" data-testid="pptx-studio-error">
        <AlertTriangle size={22} className="text-amber-500" />
        <div className="text-sm text-text-primary">{loadError ?? t('office.error.openFailed')}</div>
        <div className="office-studio__group">
          <button type="button" className="office-studio__btn" onClick={() => void loadSession()}>
            {t('office.pdf.retry')}
          </button>
          {onFallbackToPreview && (
            <button type="button" className="office-studio__btn office-studio__btn--primary" onClick={onFallbackToPreview}>
              {t('office.studio.backToPreview')}
            </button>
          )}
        </div>
      </div>
    );
  }

  const fitScale = Math.min(
    Math.max(0.2, stageSize.width / Math.max(1, studio.widthPx)),
    Math.max(0.2, stageSize.height / Math.max(1, studio.heightPx)),
  );
  const effectiveScale = Math.min(2.5, Math.max(0.2, fitScale * zoomMultiplier));
  const scaledW = Math.round(studio.widthPx * effectiveScale);
  const scaledH = Math.round(studio.heightPx * effectiveScale);
  const shouldOverlayRail = !isFullscreen && bodyWidth < 680;

  const handleSelectShape = (sh: HydratedPptxShape, e: ReactMouseEvent<HTMLDivElement>) => {
    e.stopPropagation();
    // Never reset editorDraft or disturb cursor when clicking inside the already-editing textarea
    if (editingShapeId === sh.shapeId) {
      return;
    }
    if (editingShapeId && editingShapeId !== sh.shapeId) {
      commitActiveEdit();
      setEditingShapeId(null);
    }
    setSelectedShapeId(sh.shapeId);
    const shapeKey = makeShapeKey(activeSlide.slideId, sh.shapeId);
    const preview = studio.pendingProposal?.shapePreviews[shapeKey];
    if (sh.editable && !sh.protected && !preview) {
      if (isEditable) {
        setEditingShapeId(sh.shapeId);
        setEditorDraft(sh.text);
      }
      if (!windingDown) {
        const rect = e.currentTarget.getBoundingClientRect();
        setFloatPill({
          x: Math.max(16, Math.min(rect.right - 160, window.innerWidth - 220)),
          y: Math.max(12, Math.min(rect.top >= 68 ? rect.top - 44 : rect.bottom + 8, window.innerHeight - 60)),
          slideId: activeSlide.slideId,
          slideIndex: activeSlide.index,
          shapeId: sh.shapeId,
          shapeName: sh.name,
        });
      }
    } else {
      setFloatPill(null);
    }
  };

  return (
    <div
      className="office-studio"
      tabIndex={-1}
      data-testid="pptx-studio-workspace"
      onKeyDown={handleRootKeyDown}
      onClick={() => {
        setOpenColorPalette(false);
      }}
    >
      {/* Unified Single-Row Topbar matching Excel & Word pixel-for-pixel */}
      <div className="office-studio__topbar">
        <div className="office-studio__group">
          {report && !report.editable ? (
            <span className="office-studio__badge office-studio__badge--readonly">
              <Lock size={11} />
              <span>{t('office.studio.readOnlyBadge')}</span>
            </span>
          ) : isDirty ? (
            <span className="office-studio__badge office-studio__badge--dirty">
              {t('office.studio.unsavedCount', { count: Math.max(1, studio.changeLog.length) })}
            </span>
          ) : (
            <span className="office-studio__badge office-studio__badge--saved">
              {t('office.studio.savedVersion', { version: fileVersion })}
            </span>
          )}

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost${showThumbRail ? ' office-studio__btn--active' : ''}`}
            title={t('office.pptx.slidesRailToggle')}
            aria-label={t('office.pptx.slidesRailToggle')}
            onClick={() => setShowThumbRail((v) => !v)}
          >
            <PanelLeft size={13} />
          </button>

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.studio.undo')}
            aria-label={t('office.studio.undo')}
            disabled={studio.undoStack.length === 0 || !isEditable}
            onClick={handleUndo}
          >
            <Undo2 size={13} />
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.studio.redo')}
            aria-label={t('office.studio.redo')}
            disabled={studio.redoStack.length === 0 || !isEditable}
            onClick={handleRedo}
          >
            <Redo2 size={13} />
          </button>

          <span className="pptx-footer__sep" aria-hidden="true" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomOut')}
            aria-label={t('office.pdf.zoomOut')}
            data-testid="pptx-topbar-zoom-out"
            disabled={zoomMultiplier <= 0.5}
            onClick={zoomOut}
          >
            <ZoomOut size={13} />
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--ghost pptx-zoom-reset-btn"
            title="100%"
            onClick={resetZoom}
          >
            <span className="text-xs tabular-nums">{Math.round(zoomMultiplier * 100)}%</span>
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomIn')}
            aria-label={t('office.pdf.zoomIn')}
            data-testid="pptx-topbar-zoom-in"
            disabled={zoomMultiplier >= 2.5}
            onClick={zoomIn}
          >
            <ZoomIn size={13} />
          </button>
        </div>

        <div className="office-studio__group">
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pptx.addTextBox')}
            aria-label={t('office.pptx.addTextBox')}
            data-testid="pptx-add-textbox"
            disabled={!isEditable}
            onClick={handleAddTextBox}
          >
            <PlusSquare size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost${showFormatBar ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.toggleFormatBar')}
            aria-label={t('office.studio.toggleFormatBar')}
            disabled={!isEditable}
            onClick={() => setShowFormatBar((v) => !v)}
          >
            <Type size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--ghost${viewOriginal ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.viewOriginal')}
            onClick={() => {
              if (!viewOriginal && editingShapeId) {
                commitActiveEdit();
                setEditingShapeId(null);
              }
              setViewOriginal((v) => !v);
            }}
          >
            <Eye size={13} />
            <span className="office-studio__btn-label">{t('office.studio.viewOriginalShort')}</span>
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--ghost${inspectorTab === 'changes' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.allChanges')}
            onClick={() => setInspectorTab((tab) => (tab === 'changes' ? null : 'changes'))}
          >
            <GitCompare size={13} />
            <span className="office-studio__btn-label">{t('office.studio.allChangesShort')}</span>
            {(studio.changeLog.length > 0 || pendingPreviewList.length > 0) && (
              <span className="office-studio__count">{studio.changeLog.length + pendingPreviewList.length}</span>
            )}
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--ghost${inspectorTab === 'versions' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.versionsAndRecovery')}
            onClick={() => setInspectorTab((tab) => (tab === 'versions' ? null : 'versions'))}
          >
            <History size={13} />
            <span className="office-studio__btn-label">{t('office.studio.versionsShort')}</span>
          </button>

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
            data-testid="pptx-studio-save"
            disabled={!isDirty || saving || !report?.editable || leaseLost}
            onClick={() => void handleSave()}
          >
            {saving ? <LoaderCircle className="animate-spin" size={13} /> : <Save size={13} />}
            <span>{t('office.studio.save')}</span>
          </button>
        </div>
      </div>

      {/* Collapsible Formatting Bar (matching Excel & Word .office-studio__format-bar) */}
      {showFormatBar && (
        <div
          className="office-studio__format-bar"
          data-testid="pptx-studio-format-bar"
          onClick={(e) => e.stopPropagation()}
        >
          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontFamily')}
            disabled={!isEditable || !selectedShape?.editable}
            value={selectedShape?.fontFamily ?? 'Microsoft YaHei'}
            onChange={(e) => handleApplyStyle({ fontFamily: e.target.value })}
          >
            {PPTX_FONT_FAMILIES.map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>

          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontSize')}
            disabled={!isEditable || !selectedShape?.editable}
            value={Math.round(selectedShape?.fontSize ?? 16)}
            onChange={(e) => handleApplyStyle({ fontSize: Number(e.target.value) })}
          >
            {PPTX_FONT_SIZES.map((sz) => (
              <option key={sz} value={sz}>
                {sz}pt
              </option>
            ))}
          </select>

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.bold ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.bold')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ bold: !selectedShape?.bold })}
          >
            <Bold size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.italic ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.italic')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ italic: !selectedShape?.italic })}
          >
            <Italic size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.underline ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.underline')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ underline: !selectedShape?.underline })}
          >
            <Underline size={13} />
          </button>

          <div className="relative">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
              title={t('office.studio.textColor')}
              disabled={!isEditable || !selectedShape?.editable}
              onClick={() => setOpenColorPalette((v) => !v)}
            >
              <span
                className="inline-block w-3 h-3 rounded-sm border border-border"
                style={{ backgroundColor: selectedShape?.textColor || '#0F172A' }}
              />
            </button>
            {openColorPalette && (
              <div className="office-studio__palette">
                {PPTX_TEXT_COLORS.map((hex) => (
                  <button
                    key={hex}
                    type="button"
                    className="office-studio__swatch"
                    style={{ backgroundColor: hex }}
                    onClick={() => handleApplyStyle({ textColor: hex })}
                  />
                ))}
              </div>
            )}
          </div>

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.align === 'left' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignLeft')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ align: 'left' })}
          >
            <AlignLeft size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.align === 'center' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignCenter')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ align: 'center' })}
          >
            <AlignCenter size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${selectedShape?.align === 'right' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignRight')}
            disabled={!isEditable || !selectedShape?.editable}
            onClick={() => handleApplyStyle({ align: 'right' })}
          >
            <AlignRight size={13} />
          </button>

          <div className="office-studio__sep" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm"
            title={t('office.pptx.addTextBox')}
            disabled={!isEditable}
            onClick={handleAddTextBox}
          >
            <PlusSquare size={12} />
            <span>{t('office.pptx.addTextBoxShort')}</span>
          </button>

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--danger-ghost"
            title={t('office.pptx.deleteTextBox')}
            data-testid="pptx-delete-textbox"
            disabled={!isEditable || !selectedShape?.editable || selectedShape?.protected}
            onClick={handleDeleteSelectedShape}
          >
            <Trash2 size={12} />
            <span>{t('office.pptx.deleteTextBoxShort')}</span>
          </button>
        </div>
      )}

      {/* Contextual Banners */}
      {viewOriginal && (
        <div className="office-studio__banner office-studio__banner--info" role="status">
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
          <div className="office-studio__banner-main">
            <Lock size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">
              {report.readOnlyReasons.length > 0
                ? t(report.readOnlyReasons[0], { defaultValue: t('office.error.documentReadOnly') })
                : t('office.error.documentReadOnly')}
            </span>
          </div>
        </div>
      )}

      {leaseLost && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert">
          <div className="office-studio__banner-main">
            <AlertTriangle size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">{t('office.error.staleBinding')}</span>
          </div>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDialog')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              onClick={() => void loadSession()}
            >
              {t('office.studio.reloadDiskVersion')}
            </button>
          </div>
        </div>
      )}

      {windingDown && !leaseLost && (
        <div className="office-studio__banner office-studio__banner--warning" role="status">
          <div className="office-studio__banner-main">
            <AlertTriangle size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">{t('office.studio.windingDownBanner')}</span>
          </div>
        </div>
      )}

      {conflictActive && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert">
          <div className="office-studio__banner-main">
            <AlertTriangle size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">{t('office.studio.sourceChangedBanner')}</span>
          </div>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDialog')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              onClick={() => void loadSession()}
            >
              {t('office.studio.reloadDiskVersion')}
            </button>
          </div>
        </div>
      )}

      {draftNotice && (
        <div className="office-studio__banner office-studio__banner--info" role="status">
          <div className="office-studio__banner-main">
            <History size={14} className="office-studio__banner-icon" />
            <span className="office-studio__banner-text">
              {draftNotice.drifted
                ? t('office.studio.draftDriftedNotice', { rev: draftNotice.revision })
                : t('office.studio.draftAvailableNotice', { rev: draftNotice.revision })}
            </span>
          </div>
          <div className="office-studio__banner-actions">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              onClick={() => {
                setDraftNotice(null);
                void clearOfficeDraft(binding.documentId).catch(() => {});
              }}
            >
              {t('office.studio.discardDraft')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              onClick={() => {
                const restored = restorePptxDraftSlides(
                  studio,
                  draftNotice.slides,
                  draftNotice.revision,
                  draftNotice.slideOps ?? [],
                  draftNotice.slideOriginMap ?? {},
                );
                studioRef.current = restored;
                setStudio(restored);
                setDraftNotice(null);
                toast.open({ content: t('office.studio.draftRestored'), variant: 'success' });
              }}
            >
              {t('office.studio.restoreDraft')}
            </button>
          </div>
        </div>
      )}

      {studio.pendingProposal && pendingPreviewList.length > 0 && (
        <div className="office-studio__banner office-studio__banner--info" role="status" data-testid="pptx-proposal-banner">
          <div className="office-studio__banner-main">
            <ShieldCheck size={15} className="office-studio__banner-icon" />
            <div className="office-studio__banner-proposal-body">
              <span className="office-studio__banner-pill">
                {t('office.studio.proposalBadgeCount', { count: pendingPreviewList.length })}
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
              onClick={() => setInspectorTab((cur) => (cur === 'changes' ? null : 'changes'))}
            >
              <GitCompare size={12} />
              <span>{t('office.studio.proposalViewDetails')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              data-testid="pptx-reject-proposal"
              disabled={applyingProposal || saving}
              onClick={() => void handleRejectPendingProposal()}
            >
              {t('office.studio.rejectProposal')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              data-testid="pptx-confirm-apply-only"
              disabled={applyingProposal || saving}
              onClick={() => void handleConfirmPendingProposal(false)}
            >
              {t('office.studio.applyOnlyProposal')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              data-testid="pptx-confirm-apply-save"
              disabled={applyingProposal || saving || !report?.editable}
              onClick={() => void handleConfirmPendingProposal(true)}
            >
              {applyingProposal ? <LoaderCircle className="animate-spin" size={12} /> : <Check size={12} />}
              <span>{t('office.studio.applyAndSaveProposal')}</span>
            </button>
          </div>
        </div>
      )}

      {/* Workspace Body: Left Thumbnail Rail + Center Scaled Slide Stage + Right Inspector Drawer */}
      <div ref={bodyRef} className="pptx-studio__body">
        {showThumbRail && (
          <aside className={`pptx-studio__rail${shouldOverlayRail ? ' pptx-studio__rail--overlay' : ''}`}>
            <div className="pptx-studio__rail-head">
              <span className="pptx-studio__rail-title">
                {t('office.pptx.slidesRailTitle', { count: currentSlides.length })}
              </span>
              <div className="office-studio__group">
                {isEditable && (
                  <>
                    <button
                      type="button"
                      className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                      title={t('office.pptx.duplicateSlide')}
                      aria-label={t('office.pptx.duplicateSlide')}
                      data-testid="pptx-duplicate-slide"
                      onClick={handleDuplicateActiveSlide}
                    >
                      <CopyPlus size={12} />
                    </button>
                    <button
                      type="button"
                      className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                      title={t('office.pptx.deleteSlide')}
                      aria-label={t('office.pptx.deleteSlide')}
                      data-testid="pptx-delete-slide"
                      disabled={currentSlides.length <= 1}
                      onClick={handleDeleteActiveSlide}
                    >
                      <Trash2 size={12} />
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                  onClick={() => setShowThumbRail(false)}
                >
                  <X size={12} />
                </button>
              </div>
            </div>
            <div className="pptx-studio__rail-list">
              {currentSlides.map((sl, idx) => {
                const isActive = idx === activeSlideIndex;
                const hasMod = modifiedSlideIds.has(sl.slideId);
                const hasProp = proposalSlideIds.has(sl.slideId);
                const thumbScale = 166 / Math.max(1, studio.widthPx);
                return (
                  <button
                    key={sl.slideId}
                    type="button"
                    className={`pptx-studio__thumb${isActive ? ' pptx-studio__thumb--active' : ''}`}
                    onClick={() => {
                      if (editingShapeId) {
                        commitActiveEdit();
                        setEditingShapeId(null);
                      }
                      setActiveSlideIndex(idx);
                      setSelectedShapeId(null);
                      setFloatPill(null);
                    }}
                  >
                    <div
                      className="pptx-studio__thumb-preview"
                      style={{
                        aspectRatio: `${studio.widthPx} / ${studio.heightPx}`,
                        backgroundColor: sl.backgroundColor || '#FFFFFF',
                      }}
                    >
                      <div
                        style={{
                          width: `${studio.widthPx}px`,
                          height: `${studio.heightPx}px`,
                          transform: `scale(${thumbScale})`,
                          transformOrigin: 'top left',
                          position: 'relative',
                          pointerEvents: 'none',
                        }}
                      >
                        {sl.shapes.map((sh) => (
                          <div
                            key={sh.shapeId}
                            style={{
                              position: 'absolute',
                              left: `${sh.x * 100}%`,
                              top: `${sh.y * 100}%`,
                              width: `${sh.width * 100}%`,
                              height: `${sh.height * 100}%`,
                              backgroundColor: sh.fillColor || undefined,
                              overflow: 'hidden',
                              fontSize: `${sh.fontSize}px`,
                              fontWeight: sh.bold ? 700 : undefined,
                              color: sh.textColor || '#0F172A',
                              padding: '4px',
                            }}
                          >
                            {sh.kind === 'image' && sh.imageDataUrl ? (
                              <img src={sh.imageDataUrl} alt="" className="pptx-studio__shape-img" />
                            ) : (
                              sh.text
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                    <div className="pptx-studio__thumb-meta">
                      <span className="font-mono text-[10.5px] opacity-70">{sl.index}</span>
                      <span className="pptx-studio__thumb-title" title={sl.title}>
                        {sl.title}
                      </span>
                      <span className="pptx-studio__thumb-dots">
                        {hasProp && <span className="pptx-studio__dot pptx-studio__dot--proposal" />}
                        {hasMod && <span className="pptx-studio__dot pptx-studio__dot--modified" />}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>
        )}

        {/* Center High-Fidelity Slide Stage */}
        <div
          ref={stageRef}
          className="pptx-studio__stage"
          onScroll={() => setFloatPill(null)}
          onClick={() => {
            if (editingShapeId) {
              commitActiveEdit();
              setEditingShapeId(null);
            }
            setSelectedShapeId(null);
            setFloatPill(null);
          }}
        >
          <div
            className="pptx-studio__canvas-wrap"
            style={{ width: `${scaledW}px`, height: `${scaledH}px` }}
          >
            <div
              className="pptx-studio__slide"
              data-testid={`pptx-slide-${activeSlide.slideId}`}
              style={{
                width: `${studio.widthPx}px`,
                height: `${studio.heightPx}px`,
                transform: `scale(${effectiveScale})`,
                backgroundColor: activeSlide.backgroundColor || '#FFFFFF',
              }}
            >
              {activeSlide.shapes.map((sh) => {
                const key = makeShapeKey(activeSlide.slideId, sh.shapeId);
                const preview = studio.pendingProposal?.shapePreviews[key];
                const changeRec = changeByKey.get(key);
                const isSelected = selectedShapeId === sh.shapeId;
                const isEditing = editingShapeId === sh.shapeId && isEditable && sh.editable && !preview;

                const shapeClasses = ['pptx-studio__shape'];
                if (sh.editable && !sh.protected) shapeClasses.push('pptx-studio__shape--editable');
                else shapeClasses.push('pptx-studio__shape--protected');
                if (isSelected) shapeClasses.push('pptx-studio__shape--selected');
                if (preview) {
                  if (preview.decision === 'accepted') shapeClasses.push('pptx-studio__shape--proposal-accepted');
                  else if (preview.decision === 'rejected') shapeClasses.push('pptx-studio__shape--proposal-rejected');
                  else shapeClasses.push('pptx-studio__shape--proposal');
                } else if (!viewOriginal && changeRec) {
                  shapeClasses.push('pptx-studio__shape--modified');
                }

                const textStyle: React.CSSProperties = {
                  textAlign: sh.align,
                  fontWeight: sh.bold ? 700 : undefined,
                  fontStyle: sh.italic ? 'italic' : undefined,
                  textDecoration: sh.underline ? 'underline' : undefined,
                  fontSize: `${sh.fontSize}px`,
                  fontFamily: sh.fontFamily || undefined,
                  color: sh.textColor || '#0F172A',
                };

                const activeDrag =
                  dragPreview && dragPreview.slideId === activeSlide.slideId && dragPreview.shapeId === sh.shapeId
                    ? dragPreview
                    : null;
                const boxX = activeDrag ? activeDrag.x : sh.x;
                const boxY = activeDrag ? activeDrag.y : sh.y;
                const boxW = activeDrag ? activeDrag.width : sh.width;
                const boxH = activeDrag ? activeDrag.height : sh.height;

                return (
                  <div
                    key={sh.shapeId}
                    data-shape-id={sh.shapeId}
                    className={`${shapeClasses.join(' ')}${activeDrag ? ' pptx-studio__shape--dragging' : ''}`}
                    title={sh.protected ? t('office.pptx.protectedShapeTooltip', { name: sh.name }) : sh.name}
                    style={{
                      left: `${boxX * 100}%`,
                      top: `${boxY * 100}%`,
                      width: `${boxW * 100}%`,
                      height: `${boxH * 100}%`,
                      transform: sh.rotation ? `rotate(${sh.rotation}deg)` : undefined,
                      backgroundColor: sh.fillColor || undefined,
                      border: sh.strokeColor ? `1px solid ${sh.strokeColor}` : undefined,
                    }}
                    onClick={(e) => handleSelectShape(sh, e)}
                  >
                    {/* Phase 3B Move & Resize Handles on selected editable shape */}
                    {isSelected && isEditable && sh.editable && !sh.protected && !preview && (
                      <>
                        <div
                          className="pptx-studio__drag-handle"
                          title={t('office.pptx.dragMoveTooltip')}
                          data-testid={`pptx-move-handle-${sh.shapeId}`}
                          onMouseDown={(e) => startShapeDrag(e, sh, 'move', effectiveScale)}
                          onClick={(e) => e.stopPropagation()}
                        >
                          <Move size={11} />
                        </div>
                        <div
                          className="pptx-studio__resize-handle"
                          title={t('office.pptx.dragResizeTooltip')}
                          data-testid={`pptx-resize-handle-${sh.shapeId}`}
                          onMouseDown={(e) => startShapeDrag(e, sh, 'resize', effectiveScale)}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </>
                    )}
                    {preview && (
                      <div
                        className={`pptx-studio__shape-review-bar${boxY < 0.08 ? ' pptx-studio__shape-review-bar--below' : ''}`}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <Sparkles size={11} className="text-blue-600" />
                        <button
                          type="button"
                          className={`docx-studio__mini-btn docx-studio__mini-btn--accept${preview.decision === 'accepted' ? ' docx-studio__mini-btn--accept-active' : ''}`}
                          onClick={() =>
                            setStudio((s) => (s ? setPptxProposalShapeDecision(s, key, 'accepted') : s))
                          }
                        >
                          <Check size={10} />
                          <span>{t('office.word.acceptParagraph')}</span>
                        </button>
                        <button
                          type="button"
                          className={`docx-studio__mini-btn docx-studio__mini-btn--reject${preview.decision === 'rejected' ? ' docx-studio__mini-btn--reject-active' : ''}`}
                          onClick={() =>
                            setStudio((s) => (s ? setPptxProposalShapeDecision(s, key, 'rejected') : s))
                          }
                        >
                          <X size={10} />
                          <span>{t('office.word.rejectParagraph')}</span>
                        </button>
                      </div>
                    )}

                    {sh.kind === 'image' && sh.imageDataUrl ? (
                      <img src={sh.imageDataUrl} alt={sh.name} className="pptx-studio__shape-img" />
                    ) : sh.kind === 'table' && sh.table ? (
                      <table className="pptx-studio__shape-table">
                        <tbody>
                          {sh.table.rows.map((row, ri) => (
                            <tr key={ri}>
                              {row.map((cell, ci) => (
                                <td key={ci} style={{ backgroundColor: cell.bgColor || undefined }}>
                                  {cell.text}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : sh.kind === 'chart' || sh.kind === 'group' ? (
                      <div className="pptx-studio__shape-readonly-card">
                        {sh.kind === 'chart' ? <BarChart3 size={20} /> : <Layers size={20} />}
                        <span className="font-medium">{sh.name}</span>
                        {sh.text && sh.text !== sh.name && <span className="text-xs opacity-80">{sh.text}</span>}
                        {sh.kind === 'chart' && sh.chartMeta && !sh.chartMeta.consistent && (
                          <span className="pptx-studio__chart-warn-badge">
                            <AlertTriangle size={11} />
                            <span>
                              {sh.chartMeta.hasExternalLink
                                ? t('office.pptx.chartExternalLinkBadge')
                                : sh.chartMeta.sharedWorkbook
                                  ? t('office.pptx.chartSharedWorkbookBadge')
                                  : t('office.pptx.chartInconsistentBadge')}
                            </span>
                          </span>
                        )}
                      </div>
                    ) : (
                      <div
                        className={`pptx-studio__shape-inner${sh.verticalAlign === 'middle' ? ' pptx-studio__shape-inner--middle' : sh.verticalAlign === 'bottom' ? ' pptx-studio__shape-inner--bottom' : ''}`}
                      >
                        {preview ? (
                          <div className="pptx-studio__shape-text" style={textStyle}>
                            {renderGitInlineDiff(preview.beforeText, preview.afterText)}
                          </div>
                        ) : isEditing ? (
                          <textarea
                            ref={editorRef}
                            className="pptx-studio__shape-editor"
                            style={textStyle}
                            value={editorDraft}
                            onChange={(e) => {
                              setFloatPill(null);
                              setEditorDraft(e.target.value);
                            }}
                            onBlur={() => {
                              commitActiveEdit();
                              setEditingShapeId(null);
                            }}
                          />
                        ) : (
                          <div className="pptx-studio__shape-text" style={textStyle}>
                            {sh.text}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {activeSlide.notes && (
            <div className="pptx-studio__notes">
              <div className="pptx-studio__notes-label">{t('office.pptx.speakerNotesLabel')}</div>
              <div>{activeSlide.notes}</div>
            </div>
          )}
        </div>

        {/* Unified Right Inspector Drawer (Changes & Versions — pixel-identical to Excel & Word) */}
        {inspectorTab && (
          <aside
            className={`office-studio__drawer${isFullscreen ? '' : ' office-studio__drawer--overlay'}`}
            data-testid="pptx-inspector-drawer"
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
                aria-label={t('common.close')}
                onClick={() => setInspectorTab(null)}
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
                  onClick={handleRevertAll}
                >
                  <RotateCcw size={11} />
                  <span>{t('office.studio.revertAllChanges')}</span>
                </button>
              </div>
            )}

            <div className="office-studio__drawer-body">
              {inspectorTab === 'changes' ? (
                studio.changeLog.length === 0 && pendingPreviewList.length === 0 ? (
                  <div className="office-studio__empty">{t('office.pptx.noChangesYet')}</div>
                ) : (
                  <>
                    {studio.pendingProposal && pendingPreviewList.length > 0 && (
                      <div className="office-studio__proposal-section">
                        <div className="office-studio__proposal-section-head">
                          <div className="office-studio__group">
                            <ShieldCheck size={14} />
                            <span>
                              {t('office.studio.pendingProposalDrawerTitle', { count: pendingPreviewList.length })}
                            </span>
                          </div>
                        </div>
                        {studio.pendingProposal.summary && (
                          <div className="office-studio__proposal-summary-full">{studio.pendingProposal.summary}</div>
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
                            className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
                            disabled={applyingProposal || saving || !report?.editable}
                            onClick={() => void handleConfirmPendingProposal(true)}
                          >
                            <Check size={11} />
                            <span>{t('office.studio.applyAndSaveProposal')}</span>
                          </button>
                        </div>

                        {pendingPreviewList.map((item) => (
                          <div
                            key={item.key}
                            className="office-studio__card office-studio__card--clickable"
                            onClick={() => {
                              setActiveSlideIndex(Math.max(0, item.slideIndex - 1));
                              setSelectedShapeId(item.shapeId);
                            }}
                          >
                            <div className="office-studio__card-head">
                              <span>
                                P{item.slideIndex} · {item.shapeName}
                              </span>
                              <div className="docx-studio__para-review-actions">
                                <button
                                  type="button"
                                  className={`docx-studio__mini-btn docx-studio__mini-btn--accept${item.decision === 'accepted' ? ' docx-studio__mini-btn--accept-active' : ''}`}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setStudio((s) =>
                                      s ? setPptxProposalShapeDecision(s, item.key, 'accepted') : s,
                                    );
                                  }}
                                >
                                  <Check size={11} />
                                </button>
                                <button
                                  type="button"
                                  className={`docx-studio__mini-btn docx-studio__mini-btn--reject${item.decision === 'rejected' ? ' docx-studio__mini-btn--reject-active' : ''}`}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setStudio((s) =>
                                      s ? setPptxProposalShapeDecision(s, item.key, 'rejected') : s,
                                    );
                                  }}
                                >
                                  <X size={11} />
                                </button>
                              </div>
                            </div>
                            <div className="docx-compare__inline">
                              {renderGitInlineDiff(item.beforeText, item.afterText)}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {studio.changeLog.map((item) => {
                      const isSlideOp = item.changeKind === 'duplicate_slide' || item.changeKind === 'delete_slide';
                      const badgeText =
                        item.changeKind === 'duplicate_slide'
                          ? t('office.pptx.changeKindDuplicateSlide')
                          : item.changeKind === 'delete_slide'
                            ? t('office.pptx.changeKindDeleteSlide')
                            : item.changeKind === 'added_shape'
                              ? t('office.pptx.changeKindAddedShape')
                              : item.changeKind === 'deleted_shape'
                                ? t('office.pptx.changeKindDeletedShape')
                                : item.changeKind === 'layout'
                                  ? t('office.pptx.changeKindLayout')
                                  : item.styleOnly
                                    ? t('office.studio.sourceStyle')
                                    : item.source === 'ai'
                                      ? t('office.studio.sourceAi')
                                      : t('office.studio.sourceManual');
                      return (
                        <div
                          key={item.id}
                          className="office-studio__card office-studio__card--clickable"
                          onClick={() => {
                            if (item.changeKind !== 'delete_slide') {
                              setActiveSlideIndex(Math.max(0, Math.min(item.slideIndex - 1, currentSlides.length - 1)));
                              if (!isSlideOp && item.changeKind !== 'deleted_shape') {
                                setSelectedShapeId(item.shapeId);
                              }
                            }
                          }}
                        >
                          <div className="office-studio__card-head">
                            <span>
                              P{item.slideIndex} · {item.shapeName}
                            </span>
                            <div className="office-studio__group">
                              <span className="office-studio__badge">{badgeText}</span>
                              {!isSlideOp && (
                                <button
                                  type="button"
                                  className="office-studio__btn office-studio__btn--sm"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleRevertShape(item.slideId, item.shapeId);
                                  }}
                                >
                                  <RotateCcw size={11} />
                                  <span>{t('office.studio.revertSingle')}</span>
                                </button>
                              )}
                            </div>
                          </div>
                          {item.changeKind === 'layout' ? (
                            <div className="text-xs text-text-muted">{t('office.pptx.layoutUpdatedNote')}</div>
                          ) : item.changeKind === 'duplicate_slide' ? (
                            <div className="text-xs text-text-muted">{t('office.pptx.slideDuplicatedToast')}</div>
                          ) : item.changeKind === 'delete_slide' ? (
                            <div className="text-xs text-text-muted">{t('office.pptx.slideDeletedToast')}</div>
                          ) : item.styleOnly ? (
                            <div className="text-xs text-text-muted">{t('office.studio.styleUpdatedNote')}</div>
                          ) : (
                            <div className="docx-compare__inline">
                              {renderGitInlineDiff(item.beforeText, item.afterText)}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </>
                )
              ) : versions.length === 0 ? (
                <div className="office-studio__empty">{t('office.word.noVersionsYet')}</div>
              ) : (
                [...versions].reverse().map((ver) => {
                  const isCurrent = ver.fileVersion === fileVersion;
                  return (
                    <div
                      key={ver.fileVersion}
                      className="office-studio__card office-studio__card--clickable"
                      title={t('office.studio.clickToViewVersion')}
                      onClick={() => setVersionModal({ leftVersion: ver.fileVersion, mode: 'single' })}
                    >
                      <div className="office-studio__card-head">
                        <div className="office-studio__group">
                          <span>{ver.fileVersion}</span>
                          {isCurrent && (
                            <span className="office-studio__badge office-studio__badge--saved">
                              {t('office.studio.currentVersion')}
                            </span>
                          )}
                          {ver.restoredFrom && (
                            <span className="office-studio__badge">
                              {t('office.studio.restoredFromBadge', { version: ver.restoredFrom })}
                            </span>
                          )}
                        </div>
                        <div className="office-studio__group">
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm"
                            onClick={(e) => {
                              e.stopPropagation();
                              setVersionModal({ leftVersion: ver.fileVersion, mode: 'compare' });
                            }}
                          >
                            <Columns2 size={11} />
                            <span>{t('office.studio.compareVersion')}</span>
                          </button>
                          {!isCurrent && report?.editable && (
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
                      <div className="text-xs text-text-muted flex items-center gap-1">
                        <Clock size={11} />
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

      {/* Unified Bottom Status Bar */}
      <div className="office-studio__footer">
        <div className="office-studio__group">
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            disabled={activeSlideIndex <= 0}
            aria-label={t('office.pdf.prevPage')}
            onClick={() => {
              if (editingShapeId) {
                commitActiveEdit();
                setEditingShapeId(null);
              }
              setActiveSlideIndex((i) => Math.max(0, i - 1));
              setSelectedShapeId(null);
              setFloatPill(null);
            }}
          >
            <ChevronLeft size={12} />
          </button>
          <span>
            {t('office.pptx.footerSlideStats', {
              current: Math.min(activeSlideIndex + 1, Math.max(1, currentSlides.length)),
              total: currentSlides.length,
              shapes: stats.editableShapeCount,
            })}
          </span>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            disabled={activeSlideIndex >= currentSlides.length - 1}
            aria-label={t('office.pdf.nextPage')}
            onClick={() => {
              if (editingShapeId) {
                commitActiveEdit();
                setEditingShapeId(null);
              }
              setActiveSlideIndex((i) => Math.min(currentSlides.length - 1, i + 1));
              setSelectedShapeId(null);
              setFloatPill(null);
            }}
          >
            <ChevronRight size={12} />
          </button>
          {isEditable && (
            <>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                title={t('office.pptx.duplicateSlide')}
                aria-label={t('office.pptx.duplicateSlide')}
                onClick={handleDuplicateActiveSlide}
              >
                <CopyPlus size={12} />
              </button>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                title={t('office.pptx.deleteSlide')}
                aria-label={t('office.pptx.deleteSlide')}
                disabled={stats.slideCount <= 1}
                onClick={handleDeleteActiveSlide}
              >
                <Trash2 size={12} />
              </button>
              {!windingDown && (
                <>
                  <span className="pptx-footer__sep" aria-hidden="true" />
                  <button
                    type="button"
                    className={`office-studio__btn office-studio__btn--sm pptx-regen-trigger${regenPopover ? ' pptx-regen-trigger--open' : ''}`}
                    title={t('office.pptx.regenerateSlide')}
                    data-testid="pptx-regenerate-slide"
                    onClick={(e) => {
                      e.stopPropagation();
                      const rect = e.currentTarget.getBoundingClientRect();
                      setFloatPill(null);
                      setAiPopover(null);
                      setRegenPopover((cur) =>
                        cur
                          ? null
                          : {
                              left: Math.max(12, Math.min(rect.left, window.innerWidth - 416)),
                              bottom: Math.max(16, window.innerHeight - rect.top + 10),
                              mode: 'copy',
                              presets: [],
                              customNote: '',
                            },
                      );
                    }}
                  >
                    <Sparkles size={12} className="pptx-regen-trigger__icon" />
                    <span>{t('office.pptx.regenerateSlideShort')}</span>
                  </button>
                </>
              )}
            </>
          )}
        </div>

        <div className="office-studio__group">
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomOut')}
            disabled={zoomMultiplier <= 0.5}
            onClick={zoomOut}
          >
            <ZoomOut size={12} />
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--ghost pptx-zoom-reset-btn"
            title="100%"
            onClick={resetZoom}
          >
            <span className="text-xs tabular-nums">{Math.round(zoomMultiplier * 100)}%</span>
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomIn')}
            disabled={zoomMultiplier >= 2.5}
            onClick={zoomIn}
          >
            <ZoomIn size={12} />
          </button>
          <span className="ml-2">{t('office.studio.revisionLabel', { rev: studio.revision })}</span>
        </div>
      </div>

      {/* Unified Floating "标记修改意见" Pill via Portal */}
      {floatPill &&
        !aiPopover &&
        !windingDown &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="office-float-pill"
            style={{
              left: `${Math.max(16, Math.min(floatPill.x, window.innerWidth - 220))}px`,
              top: `${Math.max(12, Math.min(floatPill.y, window.innerHeight - 60))}px`,
            }}
            data-testid="pptx-float-comment-pill"
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
            }}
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
            {changeByKey.has(makeShapeKey(floatPill.slideId, floatPill.shapeId)) && (
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
                title={t('office.studio.revertSingle')}
                aria-label={t('office.studio.revertSingle')}
                onClick={() => {
                  handleRevertShape(floatPill.slideId, floatPill.shapeId);
                  setFloatPill(null);
                }}
              >
                <RotateCcw size={12} />
              </button>
            )}
          </div>,
          document.body,
        )}

      {/* Unified AI Revision Comment Capsule via Portal */}
      {aiPopover && (
        <SelectionCommentPopover
          anchor={{ x: aiPopover.x, y: aiPopover.y }}
          placeholderRange={`P${aiPopover.slideIndex} · ${aiPopover.shapeName}`}
          targetLabels={[`P${aiPopover.slideIndex} · ${aiPopover.shapeName} (${aiPopover.shapeId})`]}
          submitting={false}
          testId="pptx-ai-comment-popover"
          onSubmit={(comment) => handleSubmitAiComment(comment)}
          onClose={() => setAiPopover(null)}
        />
      )}

      {/* Flagship AI Regenerate Current Slide Popover via Portal */}
      {regenPopover &&
        activeSlide &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="pptx-regen-popover"
            data-testid="pptx-regen-popover"
            role="dialog"
            aria-label={t('office.pptx.regenerateSlideTitle', { index: activeSlide.index })}
            style={{
              left: `${Math.max(12, Math.min(regenPopover.left, window.innerWidth - 412))}px`,
              bottom: `${Math.max(16, Math.min(regenPopover.bottom, window.innerHeight - 240))}px`,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="pptx-regen-popover__glow" aria-hidden="true" />
            <div className="pptx-regen-popover__head">
              <div className="pptx-regen-popover__head-left">
                <span className="pptx-regen-popover__page-badge">P{activeSlide.index}</span>
                <div className="pptx-regen-popover__title-wrap">
                  <div className="pptx-regen-popover__title">
                    <span>{t('office.pptx.regenerateSlideTitle', { index: activeSlide.index })}</span>
                  </div>
                  <div className="pptx-regen-popover__subtitle" title={activeSlide.title}>
                    {activeSlide.title ? `${activeSlide.title} · ` : ''}
                    {t('office.pptx.regenerateShapeCount', {
                      count: activeSlide.shapes.filter((sh) => sh.editable && !sh.protected).length,
                    })}
                  </div>
                </div>
              </div>
              <button
                type="button"
                className="pptx-regen-popover__close"
                aria-label={t('common.close')}
                onClick={() => setRegenPopover(null)}
              >
                <X size={14} />
              </button>
            </div>

            <div className="pptx-regen-popover__modes">
              <button
                type="button"
                className={`pptx-regen-popover__mode-card${regenPopover.mode === 'copy' ? ' pptx-regen-popover__mode-card--active' : ''}`}
                onClick={() => setRegenPopover((cur) => (cur ? { ...cur, mode: 'copy' } : cur))}
              >
                <div className="pptx-regen-popover__mode-top">
                  <span className="pptx-regen-popover__mode-icon">
                    <PenLine size={13} />
                  </span>
                  <span className="pptx-regen-popover__mode-tag">{t('office.pptx.regenerateModeRecommended')}</span>
                  {regenPopover.mode === 'copy' && (
                    <span className="pptx-regen-popover__mode-check" aria-hidden="true">
                      <Check size={10} strokeWidth={3} />
                    </span>
                  )}
                </div>
                <span className="pptx-regen-popover__mode-title">{t('office.pptx.regenerateModeCopyTitle')}</span>
                <span className="pptx-regen-popover__mode-desc">{t('office.pptx.regenerateModeCopyDesc')}</span>
              </button>

              <button
                type="button"
                className={`pptx-regen-popover__mode-card${regenPopover.mode === 'redesign' ? ' pptx-regen-popover__mode-card--active' : ''}`}
                onClick={() => setRegenPopover((cur) => (cur ? { ...cur, mode: 'redesign' } : cur))}
              >
                <div className="pptx-regen-popover__mode-top">
                  <span className="pptx-regen-popover__mode-icon pptx-regen-popover__mode-icon--alt">
                    <LayoutTemplate size={13} />
                  </span>
                  {regenPopover.mode === 'redesign' && (
                    <span className="pptx-regen-popover__mode-check" aria-hidden="true">
                      <Check size={10} strokeWidth={3} />
                    </span>
                  )}
                </div>
                <span className="pptx-regen-popover__mode-title">{t('office.pptx.regenerateModeRedesignTitle')}</span>
                <span className="pptx-regen-popover__mode-desc">{t('office.pptx.regenerateModeRedesignDesc')}</span>
              </button>
            </div>

            <div className="pptx-regen-popover__section">
              <div className="pptx-regen-popover__section-label">{t('office.pptx.regeneratePresetLabel')}</div>
              <div className="pptx-regen-popover__presets">
                {(
                  [
                    { label: t('office.pptx.regeneratePresetConcise'), icon: Minimize2 },
                    { label: t('office.pptx.regeneratePresetData'), icon: BarChart3 },
                    { label: t('office.pptx.regeneratePresetLayout'), icon: LayoutGrid },
                    { label: t('office.pptx.regeneratePresetExecutive'), icon: Briefcase },
                  ] as const
                ).map(({ label, icon: ChipIcon }) => {
                  const active = regenPopover.presets.includes(label);
                  return (
                    <button
                      key={label}
                      type="button"
                      className={`pptx-regen-popover__chip${active ? ' pptx-regen-popover__chip--active' : ''}`}
                      onClick={() =>
                        setRegenPopover((cur) => {
                          if (!cur) return cur;
                          const next = cur.presets.includes(label)
                            ? cur.presets.filter((p) => p !== label)
                            : [...cur.presets, label];
                          return { ...cur, presets: next };
                        })
                      }
                    >
                      {active ? <Check size={11} strokeWidth={2.5} /> : <ChipIcon size={11} />}
                      <span>{label}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="pptx-regen-popover__composer">
              <textarea
                autoFocus
                rows={2}
                className="pptx-regen-popover__input"
                placeholder={t('office.pptx.regenerateInputPlaceholder')}
                value={regenPopover.customNote}
                onChange={(e) =>
                  setRegenPopover((cur) => (cur ? { ...cur, customNote: e.target.value } : cur))
                }
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    handleSubmitRegenerateSlide();
                  } else if (e.key === 'Escape') {
                    setRegenPopover(null);
                  }
                }}
              />
              <span className="pptx-regen-popover__kbd-hint">{t('office.pptx.regenerateEnterHint')}</span>
            </div>

            <div className="pptx-regen-popover__foot">
              <span className="pptx-regen-popover__hint">
                <ShieldCheck size={12} className="shrink-0" />
                <span>{t('office.pptx.regenerateSafetyHint')}</span>
              </span>
              <button
                type="button"
                className="pptx-regen-popover__cta"
                data-testid="pptx-regen-submit"
                onClick={handleSubmitRegenerateSlide}
              >
                <Sparkles size={13} />
                <span>{t('office.pptx.regenerateSubmit')}</span>
              </button>
            </div>
          </div>,
          document.body,
        )}

      {/* Unified Single-Version Preview & Dual-Pane Compare Modal */}
      {versionModal && binding && (
        <PptxVersionCompareModal
          documentId={binding.documentId}
          artifactName={artifactName}
          currentVersion={fileVersion}
          versions={versions}
          initialLeftVersion={versionModal.leftVersion}
          initialMode={versionModal.mode}
          restoring={saving}
          onRestoreVersion={(targetVer) => void handleRestoreVersion(targetVer)}
          onClose={() => setVersionModal(null)}
        />
      )}
    </div>
  );
}
