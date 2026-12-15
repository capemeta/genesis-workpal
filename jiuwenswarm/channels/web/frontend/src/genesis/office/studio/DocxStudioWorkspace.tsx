/**
 * WorkPal Online Word (.docx) Studio — Flagship A4 Paper + Git-Style Diff Review Edition.
 *
 * Features:
 * - Seamless right-panel & maximized fullscreen single-instance handoff
 * - Authentic A4 paper surface + collapsible Heading Outline navigation rail
 * - Word-habit editing: direct paragraph & table-cell typing, IME-safe Enter split & Backspace merge,
 *   formatting bar (Heading 1-3, Font, Size, B/I/U, Text & Highlight Color, Align)
 * - Git-style inline diff review (deleted red strikethrough / added green / modified amber gutter)
 * - Per-paragraph Accept/Reject AND batch Apply & Save with single-step Ctrl+Z undo
 * - Strong ETag / If-Match atomic differential save + Version History & Git-Diff Compare Modal + A20 Draft Recovery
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
  AlignJustify,
  AlignLeft,
  AlignRight,
  Bold,
  Check,
  Clock,
  Columns2,
  Eye,
  GitCompare,
  Highlighter,
  History,
  Italic,
  ListTree,
  LoaderCircle,
  Lock,
  MessageSquarePlus,
  Redo2,
  RotateCcw,
  Save,
  ShieldCheck,
  Sparkles,
  Type,
  Underline,
  Undo2,
  X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../../components/ui/Toast/toastStore';
import { useChatStore } from '../../../stores';
import type { OfficeBinding } from '../core/contract';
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
  type DocxPackageReport,
  type DocxParagraphStyle,
  type DocxStylePatch,
  type HydratedDocxBlock,
  type HydratedDocxParagraph,
  type OfficeDocumentSource,
  type OfficeVersionItem,
} from '../core/officeApi';
import {
  applyDocxStylePatch,
  applyGrantedDocxProposal,
  applyManualParagraphEdit,
  buildDifferentialDocxSavePayload,
  buildPendingDocxProposalOverlay,
  cloneDocxBlocks,
  computeDocxWordStats,
  computeInlineGitDiff,
  createInitialDocxStudioState,
  deleteAndMergeDocxParagraph,
  extractDocxOutline,
  findDocxParagraph,
  insertDocxParagraphAfter,
  redoDocxEdit,
  restoreDocxDraftBlocks,
  revertAllDocxChanges,
  revertSingleDocxParagraph,
  setDocxProposalParagraphDecision,
  undoDocxEdit,
  type StudioDocxState,
} from '../core/docxEditorModel';
import { sendOfficePrompt } from '../officeChatBridge';
import { saveBinaryFileWithDialog } from '../localFileActions';
import { DocxVersionCompareModal, type DocxVersionModalMode } from './DocxVersionCompareModal';
import { SelectionCommentPopover } from './SelectionCommentPopover';
import './XlsxStudioWorkspace.css';
import './DocxStudioWorkspace.css';

type InspectorTab = 'changes' | 'versions' | null;

const WORD_TEXT_COLORS = [
  '#0F172A',
  '#DC2626',
  '#2563EB',
  '#15803D',
  '#D97706',
  '#7C3AED',
  '#0E7490',
  '#64748B',
] as const;

const WORD_HIGHLIGHT_COLORS = [
  '#FEF08A',
  '#DCFCE7',
  '#DBEAFE',
  '#FCE7F3',
  '#FFEDD5',
  '#F3E8FF',
  '#E2E8F0',
  '#FEE2E2',
] as const;

const WORD_FONT_SIZES = [10, 11, 12, 14, 16, 18, 22] as const;

const WORD_FONT_FAMILIES = [
  'Microsoft YaHei',
  'SimSun',
  'SimHei',
  'KaiTi',
  'FangSong',
  'Calibri',
  'Arial',
] as const;

interface LiveDocxStudioCacheEntry {
  binding: OfficeBinding;
  etag: string;
  fileVersion: string;
  report: DocxPackageReport | null;
  versions: OfficeVersionItem[];
  studio: StudioDocxState;
}

const LIVE_DOCX_STUDIO_CACHE = new Map<string, LiveDocxStudioCacheEntry>();

export function hasUnsavedLiveDocxChanges(
  artifactPath: string,
  source: OfficeDocumentSource = 'workspace',
): boolean {
  const cached = LIVE_DOCX_STUDIO_CACHE.get(`${source}:${artifactPath}`);
  if (!cached) return false;
  return cached.studio.changeLog.length > 0;
}

export function clearLiveDocxStudioCache(
  artifactPath: string,
  source: OfficeDocumentSource = 'workspace',
): void {
  LIVE_DOCX_STUDIO_CACHE.delete(`${source}:${artifactPath}`);
}

export interface DocxStudioWorkspaceProps {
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

function autoResizeTextarea(el: HTMLTextAreaElement | null): void {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = `${Math.max(24, el.scrollHeight)}px`;
}

function isTextInputTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || target.isContentEditable;
}

function renderGitInlineDiff(before: string, after: string) {
  const segments = computeInlineGitDiff(before, after);
  return segments.map((seg, idx) => {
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

export function DocxStudioWorkspace({
  artifactName,
  artifactPath,
  source = 'workspace',
  isFullscreen,
  reloadSignal = 0,
  onFallbackToPreview,
  onSaved,
}: DocxStudioWorkspaceProps) {
  const { t } = useTranslation();
  const activeChatSessionId = useChatStore((s) => s.activeSessionId);

  const cacheKey = `${source}:${artifactPath}`;
  const cachedInitial = LIVE_DOCX_STUDIO_CACHE.get(cacheKey) ?? null;

  const [loading, setLoading] = useState(!cachedInitial);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [binding, setBinding] = useState<OfficeBinding | null>(cachedInitial?.binding ?? null);
  const [etag, setEtag] = useState<string>(cachedInitial?.etag ?? '');
  const [fileVersion, setFileVersion] = useState<string>(cachedInitial?.fileVersion ?? 'v1');
  const [report, setReport] = useState<DocxPackageReport | null>(cachedInitial?.report ?? null);
  const [versions, setVersions] = useState<OfficeVersionItem[]>(cachedInitial?.versions ?? []);
  const [studio, setStudio] = useState<StudioDocxState | null>(cachedInitial?.studio ?? null);

  const [activeParagraphId, setActiveParagraphId] = useState<string | null>(null);
  const [editingParagraphId, setEditingParagraphId] = useState<string | null>(null);
  const [editorDraft, setEditorDraft] = useState('');
  const [selectedSnippet, setSelectedSnippet] = useState<string>('');
  const [selectedParagraphIds, setSelectedParagraphIds] = useState<string[]>([]);

  const [viewOriginal, setViewOriginal] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>(null);
  const [showFormatBar, setShowFormatBar] = useState(false);
  const [showOutline, setShowOutline] = useState(isFullscreen);
  const [openPalette, setOpenPalette] = useState<'text' | 'highlight' | null>(null);

  const [saving, setSaving] = useState(false);
  const [applyingProposal, setApplyingProposal] = useState(false);
  const [conflictActive, setConflictActive] = useState(false);
  const [windingDown, setWindingDown] = useState(false);
  const [leaseLost, setLeaseLost] = useState(false);

  const [draftNotice, setDraftNotice] = useState<{
    revision: number;
    drifted: boolean;
    blocks: HydratedDocxBlock[];
  } | null>(null);

  const [floatPill, setFloatPill] = useState<{
    x: number;
    y: number;
    paragraphIds: string[];
    snippet: string;
  } | null>(null);
  const [aiPopover, setAiPopover] = useState<{
    x: number;
    y: number;
    paragraphIds: string[];
    snippet: string;
  } | null>(null);

  // Unified Single-Version Preview & Dual-Pane Side-by-Side Compare modal state
  const [versionModal, setVersionModal] = useState<{
    leftVersion: string;
    mode: DocxVersionModalMode;
  } | null>(null);

  const rootRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const paraDomRefs = useRef<Map<string, HTMLElement>>(new Map());
  const isComposingRef = useRef(false);
  const saveTimerRef = useRef<number | null>(null);
  const pendingFocusRef = useRef<{ paragraphId: string; offset: number } | null>(null);
  const studioRef = useRef<StudioDocxState | null>(studio);
  studioRef.current = studio;
  const bindingRef = useRef<OfficeBinding | null>(binding);
  bindingRef.current = binding;
  const etagRef = useRef<string>(etag);
  etagRef.current = etag;
  const fileVersionRef = useRef<string>(fileVersion);
  fileVersionRef.current = fileVersion;
  const seenProposalIdRef = useRef<string | null>(null);
  const lastReloadSignalRef = useRef<number>(reloadSignal);
  const justOpenedPillRef = useRef(false);
  const dragStartedInCanvasRef = useRef(false);

  // Dismiss floating pill when clicking outside the A4 canvas and the pill itself
  useEffect(() => {
    if (!floatPill) return;
    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('[data-testid="docx-float-comment-pill"]')) return;
      if (canvasRef.current?.contains(target)) return;
      setFloatPill(null);
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [floatPill]);

  // Persist live state in module cache for lossless right-panel <-> fullscreen handoff
  useEffect(() => {
    if (binding && studio) {
      LIVE_DOCX_STUDIO_CACHE.set(cacheKey, {
        binding,
        etag,
        fileVersion,
        report,
        versions,
        studio,
      });
    }
  }, [cacheKey, binding, etag, fileVersion, report, versions, studio]);

  const hydrateFromServer = useCallback(
    async (forceReload = false) => {
      if (!forceReload) {
        const cached = LIVE_DOCX_STUDIO_CACHE.get(cacheKey);
        if (cached) {
          setBinding(cached.binding);
          setEtag(cached.etag);
          setFileVersion(cached.fileVersion);
          setReport(cached.report);
          setVersions(cached.versions);
          setStudio(cached.studio);
          setLoading(false);
          return;
        }
      }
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
        if (!res.document) {
          throw new Error('Missing hydrated DOCX payload');
        }
        const initialStudio = createInitialDocxStudioState(
          res.document,
          res.session.revision,
          res.session.savedRevision,
        );
        const docReport = (res.report as DocxPackageReport | undefined) ?? {
          editable: res.session.scopes.includes('save'),
          readOnlyReasons: [],
          paragraphCount: res.document.paragraphCount,
          tableCount: res.document.tableCount,
          hasImages: false,
          hasHeadersFooters: false,
          byteSize: 0,
        };
        setBinding(res.session.binding);
        setEtag(res.etag);
        setFileVersion(res.session.fileVersion);
        setReport(docReport);
        setVersions(res.versions);
        setStudio(initialStudio);
        setEditingParagraphId(null);
        setFloatPill(null);
        setAiPopover(null);
        seenProposalIdRef.current = null;
        window.dispatchEvent(new CustomEvent('workpal:office-session-changed'));
        if (res.flags) {
          setWindingDown(!(res.flags['office.editor'] && res.flags['office.word']));
        }
        if (res.document.outline.length > 0 && isFullscreen) {
          setShowOutline(true);
        }

        // Check for recoverable draft
        try {
          const draftRes = await loadLatestOfficeDraft(res.session.binding.documentId);
          const draft = draftRes.draft;
          if (draft && draft.draftState && Array.isArray(draft.draftState.blocks)) {
            setDraftNotice({
              revision: draft.revision,
              drifted: Boolean(draft.sourceDrifted),
              blocks: draft.draftState.blocks as HydratedDocxBlock[],
            });
          } else {
            setDraftNotice(null);
          }
        } catch {
          setDraftNotice(null);
        }
      } catch (err) {
        const msg =
          err instanceof OfficeApiError
            ? t(err.problem.detail_key, { defaultValue: t('office.error.requestFailed') })
            : t('office.error.requestFailed');
        setLoadError(msg);
      } finally {
        setLoading(false);
      }
    },
    [artifactPath, source, activeChatSessionId, cacheKey, isFullscreen, t],
  );

  useEffect(() => {
    void hydrateFromServer(false);
  }, [hydrateFromServer]);

  useEffect(() => {
    if (reloadSignal !== lastReloadSignalRef.current) {
      lastReloadSignalRef.current = reloadSignal;
      void hydrateFromServer(true);
    }
  }, [reloadSignal, hydrateFromServer]);

  // Focus & auto-resize textarea when entering edit mode on a paragraph
  useEffect(() => {
    if (!editingParagraphId) return;
    const ta = textareaRef.current;
    if (!ta) return;
    ta.focus();
    autoResizeTextarea(ta);
    const pending = pendingFocusRef.current;
    if (pending && pending.paragraphId === editingParagraphId) {
      const pos = Math.min(pending.offset, ta.value.length);
      ta.setSelectionRange(pos, pos);
      pendingFocusRef.current = null;
    }
  }, [editingParagraphId]);

  // Lease heartbeat renewal (§6.2)
  useEffect(() => {
    if (!binding) return;
    let cancelled = false;
    let timer: number | null = null;
    const schedule = (delayMs: number) => {
      if (cancelled) return;
      timer = window.setTimeout(async () => {
        const curBinding = bindingRef.current;
        if (cancelled || !curBinding) return;
        try {
          const res = await renewOfficeLease(curBinding.editSessionId, curBinding);
          if (cancelled) return;
          setWindingDown(Boolean(res.windingDown));
          setLeaseLost(false);
          schedule(Math.max(15, res.lease.renewIntervalSeconds) * 1000);
        } catch (err) {
          if (cancelled) return;
          if (err instanceof OfficeApiError && err.problem.code === 'STALE_BINDING') {
            setLeaseLost(true);
            return;
          }
          schedule(30_000);
        }
      }, delayMs);
    };
    schedule(60_000);
    return () => {
      cancelled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [binding?.editSessionId, binding?.bindingEpoch]);

  const scrollToParagraph = useCallback((paragraphId: string) => {
    const el = paraDomRefs.current.get(paragraphId);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, []);

  // Poll pending AI proposals submitted by left-hand Agent tools (`word_edit`)
  useEffect(() => {
    if (!binding) return;
    let cancelled = false;
    const pollOnce = async () => {
      const curBinding = bindingRef.current;
      const curStudio = studioRef.current;
      if (cancelled || !curBinding || !curStudio) return;
      try {
        const list = await listOfficeProposals(curBinding.editSessionId, { status: 'pending', limit: 5 });
        if (cancelled) return;
        const latest = list.items[0];
        if (!latest) return;
        if (
          curStudio.pendingProposal?.proposalId === latest.proposalId ||
          seenProposalIdRef.current === latest.proposalId
        ) {
          return;
        }
        const detail = await getOfficeProposal(latest.proposalId);
        if (cancelled) return;
        seenProposalIdRef.current = latest.proposalId;
        const prop = detail.proposal;
        setStudio((prev) => {
          if (!prev) return prev;
          return buildPendingDocxProposalOverlay(prev, {
            proposalId: prop.proposalId,
            proposalDigest: prop.proposalDigest,
            expectedRevision: prop.expectedRevision,
            expiresAt: prop.expiresAt,
            summary: prop.summary || '',
            changes: prop.changes,
          });
        });
        // Smoothly scroll to first proposed paragraph for "live AI writing" feel
        const firstChange = prop.changes.find((c) => c.action === 'docx.replace_text');
        if (firstChange && firstChange.action === 'docx.replace_text') {
          const targetPid = firstChange.span.paragraphId;
          setActiveParagraphId(targetPid);
          window.requestAnimationFrame(() => scrollToParagraph(targetPid));
        }
      } catch {
        // Transient network hiccup; retry on next poll tick
      }
    };
    const timer = window.setInterval(() => {
      void pollOnce();
    }, 1800);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [binding?.editSessionId, scrollToParagraph]);

  const scheduleDraftOnly = useCallback(() => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = window.setTimeout(() => {
      const b = bindingRef.current;
      const s = studioRef.current;
      if (!b || !s || s.changeLog.length === 0) return;
      void saveOfficeDraft(b.documentId, {
        binding: b,
        revision: s.revision,
        baseFileVersion: fileVersionRef.current,
        draftState: { blocks: s.blocks },
      }).catch(() => {});
    }, 2000);
  }, []);

  const syncRevisionAndDraft = useCallback(
    (nextStudio: StudioDocxState) => {
      const curBinding = bindingRef.current;
      if (!curBinding) return;
      void advanceOfficeRevision(curBinding.documentId, curBinding, nextStudio.revision).catch(() => {});
      scheduleDraftOnly();
    },
    [scheduleDraftOnly],
  );

  useEffect(
    () => () => {
      if (saveTimerRef.current !== null) window.clearTimeout(saveTimerRef.current);
    },
    [],
  );

  const isEditable = Boolean(report?.editable && !viewOriginal && !leaseLost);
  const dirtyCount = studio?.changeLog.length ?? 0;

  const outline = useMemo(() => (studio ? extractDocxOutline(studio.blocks) : []), [studio]);
  const stats = useMemo(() => (studio ? computeDocxWordStats(studio.blocks) : { paragraphCount: 0, wordCount: 0, charCount: 0 }), [studio]);

  const changeByParagraphId = useMemo(() => {
    const map = new Map<string, (typeof studio extends null ? never : StudioDocxState['changeLog'][number])>();
    for (const ch of studio?.changeLog ?? []) {
      map.set(ch.paragraphId, ch);
    }
    return map;
  }, [studio]);

  const baselineByParagraphId = useMemo(() => {
    const map = new Map<string, HydratedDocxParagraph>();
    if (!studio) return map;
    for (const blk of studio.baselineBlocks) {
      if (blk.kind === 'paragraph') {
        map.set(blk.id, blk);
      } else {
        for (const row of blk.rows) {
          for (const cell of row) {
            for (const cp of cell.paragraphs) map.set(cp.id, cp);
          }
        }
      }
    }
    return map;
  }, [studio]);

  const activeParagraph = useMemo(() => {
    if (!studio || !activeParagraphId) return null;
    return findDocxParagraph(studio.blocks, activeParagraphId);
  }, [studio, activeParagraphId]);

  const hasLiveDraftDelta = Boolean(
    editingParagraphId && activeParagraph && activeParagraph.id === editingParagraphId && editorDraft !== activeParagraph.text,
  );
  const effectiveDirtyCount =
    dirtyCount + (hasLiveDraftDelta && editingParagraphId && !changeByParagraphId.has(editingParagraphId) ? 1 : 0);

  const pendingPreviewList = useMemo(() => {
    if (!studio?.pendingProposal) return [];
    return Object.values(studio.pendingProposal.paragraphPreviews);
  }, [studio]);

  const commitActiveEdit = useCallback(
    (overrideText?: string): StudioDocxState | null => {
      if (!editingParagraphId || !studioRef.current) return studioRef.current;
      const textToCommit = overrideText ?? editorDraft;
      const next = applyManualParagraphEdit(studioRef.current, editingParagraphId, textToCommit);
      if (next !== studioRef.current) {
        studioRef.current = next;
        setStudio(next);
        syncRevisionAndDraft(next);
      }
      return next;
    },
    [editingParagraphId, editorDraft, syncRevisionAndDraft],
  );

  const startEditingParagraph = useCallback(
    (para: HydratedDocxParagraph) => {
      if (!isEditable || para.protected) return;
      if (editingParagraphId && editingParagraphId !== para.id) {
        commitActiveEdit();
      }
      setActiveParagraphId(para.id);
      setEditingParagraphId(para.id);
      setEditorDraft(para.text);
      setOpenPalette(null);
    },
    [isEditable, editingParagraphId, commitActiveEdit],
  );

  const handleApplyStyle = useCallback(
    (patch: DocxStylePatch) => {
      if (!studio || !activeParagraphId || !isEditable) return;
      const committed = editingParagraphId === activeParagraphId ? commitActiveEdit() : studioRef.current;
      const baseState = committed ?? studio;
      const next = applyDocxStylePatch(baseState, activeParagraphId, patch);
      if (next === baseState) return;
      studioRef.current = next;
      setStudio(next);
      setOpenPalette(null);
      syncRevisionAndDraft(next);
    },
    [studio, activeParagraphId, isEditable, editingParagraphId, commitActiveEdit, syncRevisionAndDraft],
  );

  const handleUndo = useCallback(() => {
    if (!studio || studio.undoStack.length === 0) return;
    setEditingParagraphId(null);
    const next = undoDocxEdit(studio);
    setStudio(next);
    syncRevisionAndDraft(next);
  }, [studio, syncRevisionAndDraft]);

  const handleRedo = useCallback(() => {
    if (!studio || studio.redoStack.length === 0) return;
    setEditingParagraphId(null);
    const next = redoDocxEdit(studio);
    setStudio(next);
    syncRevisionAndDraft(next);
  }, [studio, syncRevisionAndDraft]);

  const handleRevertParagraph = useCallback(
    (paragraphId: string) => {
      if (!studio) return;
      setEditingParagraphId(null);
      const next = revertSingleDocxParagraph(studio, paragraphId);
      setStudio(next);
      syncRevisionAndDraft(next);
    },
    [studio, syncRevisionAndDraft],
  );

  const handleRevertAll = useCallback(() => {
    if (!studio || studio.changeLog.length === 0) return;
    setEditingParagraphId(null);
    const next = revertAllDocxChanges(studio);
    setStudio(next);
    syncRevisionAndDraft(next);
    toast.open({ content: t('office.studio.revertedAllChanges'), variant: 'info' });
  }, [studio, syncRevisionAndDraft, t]);

  const performSaveWithStudio = useCallback(
    async (targetStudio: StudioDocxState): Promise<string | null> => {
      const curBinding = bindingRef.current;
      if (!curBinding || !report?.editable) return null;
      const { changes, styleUpdates, blockOps } = buildDifferentialDocxSavePayload(targetStudio);
      if (changes.length === 0 && styleUpdates.length === 0 && blockOps.length === 0) {
        toast.open({ content: t('office.studio.noChangesToSave'), variant: 'info' });
        return null;
      }

      setSaving(true);
      setConflictActive(false);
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
            blockOps,
          },
          etagRef.current,
        );
        setEtag(res.etag);
        setFileVersion(res.saved.fileVersion);
        setVersions(res.versions);
        if (res.document) {
          const fresh = createInitialDocxStudioState(
            res.document,
            targetStudio.revision,
            targetStudio.revision,
          );
          setStudio(fresh);
        } else {
          setStudio({
            ...targetStudio,
            baselineBlocks: cloneDocxBlocks(targetStudio.blocks),
            savedRevision: targetStudio.revision,
            changeLog: [],
          });
        }
        setEditingParagraphId(null);
        setDraftNotice(null);
        void clearOfficeDraft(curBinding.documentId).catch(() => {});
        onSaved?.();
        return res.saved.fileVersion;
      } catch (err) {
        if (err instanceof OfficeApiError && err.problem.code === 'SOURCE_CHANGED') {
          setConflictActive(true);
          toast.open({ content: t('office.error.sourceChanged'), variant: 'error' });
        } else {
          const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.saveFailed';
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
    const latest = editingParagraphId ? commitActiveEdit() : studioRef.current;
    if (!latest) return;
    const savedVersion = await performSaveWithStudio(latest);
    if (savedVersion) {
      toast.open({ content: t('office.studio.savedSuccess', { version: savedVersion }), variant: 'success' });
    }
  }, [editingParagraphId, commitActiveEdit, performSaveWithStudio, t]);

  const handleSaveAs = useCallback(async () => {
    const curBinding = bindingRef.current;
    const curStudio = studioRef.current;
    if (!curBinding || !curStudio) return;
    try {
      const payload = buildDifferentialDocxSavePayload(curStudio);
      const bytes = await exportOfficeWorkbookBytes(curBinding.documentId, payload);
      const baseName = artifactName.replace(/\.docx$/i, '');
      const suggested = `${baseName}_副本.docx`;
      await saveBinaryFileWithDialog(
        bytes,
        suggested,
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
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
      const acceptedCount = Object.values(prop.paragraphPreviews).filter((p) => p.decision !== 'rejected').length;
      if (acceptedCount === 0) {
        // All individual paragraphs were rejected -> reject the proposal cleanly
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
        const nextStudio = applyGrantedDocxProposal(curStudio, 'respect_decisions');
        await ackOfficeApply(prop.proposalId, granted.ticket, {
          schemaVersion: 1,
          type: 'office.applied',
          binding: curBinding,
          operationId: opId,
          revision: nextStudio.revision,
          undoable: true,
        });
        setStudio(nextStudio);
        setEditingParagraphId(null);

        if (autoSave && report?.editable) {
          const savedVer = await performSaveWithStudio(nextStudio);
          if (savedVer) {
            toast.open({
              content: t('office.studio.proposalAppliedAndSaved', { version: savedVer }),
              variant: 'success',
            });
          }
        } else {
          // Revision already advanced via ackOfficeApply — only persist local draft snapshot
          studioRef.current = nextStudio;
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
      // Clear local preview even if proposal already expired server-side
    }
    setStudio((prev) => (prev ? { ...prev, pendingProposal: null } : prev));
    toast.open({ content: t('office.studio.proposalRejected'), variant: 'info' });
  }, [t]);

  const handleOpenVersionModal = useCallback(
    (leftVersion: string, mode: DocxVersionModalMode) => {
      setVersionModal({ leftVersion, mode });
    },
    [],
  );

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
        if (res.document) {
          setStudio(
            createInitialDocxStudioState(res.document, curStudio.revision + 1, curStudio.revision + 1),
          );
        }
        setVersionModal(null);
        setEditingParagraphId(null);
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

  const formatParagraphTargetLabel = useCallback((paragraphIds: string[]): string => {
    if (paragraphIds.length === 0) return '';
    if (paragraphIds.length === 1) return paragraphIds[0];
    return `${paragraphIds[0]}~${paragraphIds[paragraphIds.length - 1]} (${paragraphIds.length}段)`;
  }, []);

  const handleSubmitAiComment = useCallback(
    (comment: string) => {
      if (!aiPopover || aiPopover.paragraphIds.length === 0) return;
      const pids = aiPopover.paragraphIds;
      const snippet = aiPopover.snippet.trim();
      const firstPara = studio ? findDocxParagraph(studio.blocks, pids[0]) : null;
      const quote = snippet || (firstPara?.text ?? '').slice(0, 140);
      const targetDesc =
        pids.length === 1
          ? `段落 \`${pids[0]}\``
          : `多个段落（${pids.map((id) => `\`${id}\``).join('、')}）`;
      const prompt = [
        `请针对当前在线 Word 文档《${artifactName}》的${targetDesc}进行修改，并直接调用 \`word_edit\` 提交修改提案：`,
        quote ? `目标原文片段：「${quote}」` : '',
        `修改要求：${comment}`,
      ]
        .filter(Boolean)
        .join('\n');
      sendOfficePrompt({ text: prompt });
      setAiPopover(null);
      setFloatPill(null);
      toast.open({ content: t('office.word.sentCommentToast'), variant: 'success' });
    },
    [aiPopover, studio, artifactName, t],
  );

  const markJustOpenedPill = useCallback(() => {
    justOpenedPillRef.current = true;
    window.setTimeout(() => {
      justOpenedPillRef.current = false;
    }, 0);
  }, []);

  const resolveSelectionAndShowPill = useCallback(
    (target: EventTarget | null, clientX: number, clientY: number) => {
      // Case 1: Drag-selecting text inside an active paragraph <textarea>
      if (target instanceof HTMLTextAreaElement) {
        const ta = target;
        const selected = ta.value.slice(ta.selectionStart ?? 0, ta.selectionEnd ?? 0).trim();
        const pid =
          ta.closest<HTMLElement>('[data-paragraph-id]')?.dataset.paragraphId ?? activeParagraphId;
        if (selected.length > 0 && pid) {
          const canvasRect = canvasRef.current?.getBoundingClientRect();
          const minTop = canvasRect ? Math.max(12, canvasRect.top + 8) : 12;
          markJustOpenedPill();
          setSelectedSnippet(selected.slice(0, 220));
          setSelectedParagraphIds([pid]);
          setFloatPill({
            x: Math.max(16, Math.min(clientX - 50, window.innerWidth - 220)),
            y: Math.max(minTop, Math.min(clientY >= minTop + 48 ? clientY - 46 : clientY + 14, window.innerHeight - 60)),
            paragraphIds: [pid],
            snippet: selected.slice(0, 220),
          });
        }
        return true;
      }

      // Case 2: Drag-selecting text across one or multiple paragraphs on the A4 paper
      const sel = window.getSelection();
      const text = sel?.toString().trim() ?? '';
      if (text.length > 0 && sel && sel.rangeCount > 0 && canvasRef.current) {
        const range = sel.getRangeAt(0);
        const nodes = canvasRef.current.querySelectorAll<HTMLElement>('[data-paragraph-id]');
        const coveredIds: string[] = [];
        nodes.forEach((node) => {
          const pid = node.dataset.paragraphId;
          if (!pid) return;
          try {
            if (range.intersectsNode(node)) {
              coveredIds.push(pid);
            }
          } catch {
            // Ignore detached nodes
          }
        });
        if (coveredIds.length === 0) {
          const startEl =
            range.startContainer instanceof HTMLElement
              ? range.startContainer
              : range.startContainer.parentElement;
          const fallbackPid = startEl?.closest<HTMLElement>('[data-paragraph-id]')?.dataset.paragraphId;
          if (fallbackPid) coveredIds.push(fallbackPid);
        }
        if (coveredIds.length > 0) {
          const rect = range.getBoundingClientRect();
          const canvasRect = canvasRef.current.getBoundingClientRect();
          const minTop = Math.max(12, canvasRect.top + 8);
          const minLeft = Math.max(16, canvasRect.left + 12);
          const maxLeft = Math.min(window.innerWidth - 220, canvasRect.right - 180);
          let anchorX = clientX - 60;
          let anchorY = clientY >= minTop + 48 ? clientY - 46 : clientY + 12;
          if (rect.width > 0 || rect.height > 0) {
            anchorX = rect.left + Math.min(Math.max(0, rect.width / 2 - 70), 220);
            anchorY = rect.top >= minTop + 46 ? rect.top - 44 : Math.min(rect.bottom + 8, window.innerHeight - 60);
          }
          markJustOpenedPill();
          setActiveParagraphId(coveredIds[0]);
          setSelectedSnippet(text.slice(0, 220));
          setSelectedParagraphIds(coveredIds);
          setFloatPill({
            x: Math.max(minLeft, Math.min(anchorX, Math.max(minLeft, maxLeft))),
            y: Math.max(minTop, Math.min(anchorY, window.innerHeight - 60)),
            paragraphIds: coveredIds,
            snippet: text.slice(0, 220),
          });
          return true;
        }
      }
      return false;
    },
    [activeParagraphId, markJustOpenedPill],
  );

  // Also catch drag-selects that start inside the A4 paper but release the mouse outside the canvas
  useEffect(() => {
    const handleWindowMouseUp = (e: MouseEvent) => {
      if (!dragStartedInCanvasRef.current) return;
      dragStartedInCanvasRef.current = false;
      if (canvasRef.current?.contains(e.target as Node)) return;
      resolveSelectionAndShowPill(e.target, e.clientX, e.clientY);
    };
    window.addEventListener('mouseup', handleWindowMouseUp);
    return () => window.removeEventListener('mouseup', handleWindowMouseUp);
  }, [resolveSelectionAndShowPill]);

  const handleCanvasMouseUp = useCallback(
    (e: ReactMouseEvent<HTMLDivElement>) => {
      dragStartedInCanvasRef.current = false;
      if (resolveSelectionAndShowPill(e.target, e.clientX, e.clientY)) {
        return;
      }
      // Case 3: Clicked empty margin outside any paragraph
      const clickedPara = (e.target as HTMLElement | null)?.closest?.('[data-paragraph-id]');
      if (!clickedPara) {
        setSelectedSnippet('');
        setSelectedParagraphIds([]);
        setFloatPill(null);
      }
    },
    [resolveSelectionAndShowPill],
  );

  // Global keyboard shortcuts (Ctrl+S, Ctrl+Z, Ctrl+Shift+Z, Ctrl+B/I/U, Escape)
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
        setOpenPalette(null);
        if (viewOriginal) setViewOriginal(false);
        return;
      }
      if (isTextInputTarget(event.target)) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        if (event.shiftKey) handleRedo();
        else handleUndo();
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'y') {
        event.preventDefault();
        handleRedo();
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'b' && isEditable) {
        event.preventDefault();
        handleApplyStyle({ bold: !activeParagraph?.bold });
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'i' && isEditable) {
        event.preventDefault();
        handleApplyStyle({ italic: !activeParagraph?.italic });
      } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'u' && isEditable) {
        event.preventDefault();
        handleApplyStyle({ underline: !activeParagraph?.underline });
      }
    },
    [handleSave, handleUndo, handleRedo, viewOriginal, isEditable, activeParagraph, handleApplyStyle],
  );

  // Render a single paragraph block (reused for body paragraphs & table cells)
  const renderParagraph = (para: HydratedDocxParagraph, inTable = false) => {
    const baseline = baselineByParagraphId.get(para.id);
    const changeRec = changeByParagraphId.get(para.id);
    const preview = studio?.pendingProposal?.paragraphPreviews[para.id];
    const isActive = activeParagraphId === para.id;
    const isEditing = editingParagraphId === para.id && isEditable && !preview;

    const displayedText = viewOriginal ? (baseline?.text ?? '') : para.text;
    const wrapClasses = ['docx-studio__para-wrap'];
    if (isActive) wrapClasses.push('docx-studio__para-wrap--active');
    if (para.protected) wrapClasses.push('docx-studio__para-wrap--protected');
    if (preview) {
      if (preview.decision === 'accepted') wrapClasses.push('docx-studio__para-wrap--proposal-accepted');
      else if (preview.decision === 'rejected') wrapClasses.push('docx-studio__para-wrap--proposal-rejected');
      else wrapClasses.push('docx-studio__para-wrap--proposal');
    } else if (!viewOriginal && changeRec) {
      if (changeRec.kind === 'added') wrapClasses.push('docx-studio__para-wrap--added');
      else wrapClasses.push('docx-studio__para-wrap--modified');
    }

    const contentClasses = ['docx-studio__para-content'];
    if (para.style === 'heading1') contentClasses.push('docx-studio__para-content--heading1');
    else if (para.style === 'heading2') contentClasses.push('docx-studio__para-content--heading2');
    else if (para.style === 'heading3') contentClasses.push('docx-studio__para-content--heading3');

    const inlineStyle: React.CSSProperties = {
      textAlign: para.align,
      fontWeight: para.bold ? 700 : undefined,
      fontStyle: para.italic ? 'italic' : undefined,
      textDecoration: para.underline ? 'underline' : undefined,
      fontFamily: para.fontFamily || undefined,
      fontSize: para.fontSize ? `${para.fontSize}px` : undefined,
      color: para.textColor || undefined,
      backgroundColor: para.highlightColor || undefined,
      paddingLeft: para.listType ? `${para.listLevel * 18}px` : undefined,
    };

    const handleContextMenu = (e: ReactMouseEvent<HTMLElement>) => {
      if (para.protected || preview) return;
      e.preventDefault();
      let sel = window.getSelection()?.toString().trim() ?? '';
      if (!sel && e.target instanceof HTMLTextAreaElement) {
        sel = e.target.value.slice(e.target.selectionStart ?? 0, e.target.selectionEnd ?? 0).trim();
      }
      setActiveParagraphId(para.id);
      setFloatPill(null);
      setAiPopover({
        x: Math.min(window.innerWidth - 360, Math.max(16, e.clientX + 6)),
        y: Math.min(window.innerHeight - 130, Math.max(16, e.clientY + 6)),
        paragraphIds: [para.id],
        snippet: sel.slice(0, 220),
      });
    };

    const listMarker =
      para.listType === 'bullet' ? '•' : para.listType === 'ordered' ? '▸' : null;

    return (
      <div
        key={para.id}
        ref={(el) => {
          if (el) paraDomRefs.current.set(para.id, el);
          else paraDomRefs.current.delete(para.id);
        }}
        data-paragraph-id={para.id}
        className={wrapClasses.join(' ')}
        onContextMenu={handleContextMenu}
        onClick={(e) => {
          e.stopPropagation();
          setActiveParagraphId(para.id);
          if (e.target instanceof HTMLTextAreaElement) {
            const taSel = e.target.value
              .slice(e.target.selectionStart ?? 0, e.target.selectionEnd ?? 0)
              .trim();
            if (taSel) return;
          }
          const selText = window.getSelection()?.toString().trim() ?? '';
          if (selText) return;
          if (!preview && isEditable && !para.protected && editingParagraphId !== para.id) {
            startEditingParagraph(para);
          }
          // Mirror Excel's direct-click UX: float "标记修改意见" right beside the clicked paragraph
          if (!preview && !para.protected && !windingDown) {
            const rect = e.currentTarget.getBoundingClientRect();
            setFloatPill({
              x: Math.max(16, Math.min(rect.right - 156, window.innerWidth - 220)),
              y: Math.max(12, Math.min(rect.top >= 68 ? rect.top - 42 : rect.bottom + 8, window.innerHeight - 60)),
              paragraphIds: [para.id],
              snippet: '',
            });
          }
        }}
      >
        {preview && (
          <div className="docx-studio__para-review-bar" data-testid={`docx-proposal-para-${para.id}`}>
            <span className="docx-studio__para-review-label">
              <Sparkles size={12} />
              <span>{t('office.word.aiProposedRevision')}</span>
              {preview.decision === 'accepted' && (
                <span className="office-studio__badge office-studio__badge--saved">
                  {t('office.word.markedAccept')}
                </span>
              )}
              {preview.decision === 'rejected' && (
                <span className="office-studio__badge">{t('office.word.markedReject')}</span>
              )}
            </span>
            <div className="docx-studio__para-review-actions">
              <button
                type="button"
                className={`docx-studio__mini-btn docx-studio__mini-btn--accept${preview.decision === 'accepted' ? ' docx-studio__mini-btn--accept-active' : ''}`}
                onClick={(e) => {
                  e.stopPropagation();
                  setStudio((s) => (s ? setDocxProposalParagraphDecision(s, para.id, 'accepted') : s));
                }}
              >
                <Check size={11} />
                <span>{t('office.word.acceptParagraph')}</span>
              </button>
              <button
                type="button"
                className={`docx-studio__mini-btn docx-studio__mini-btn--reject${preview.decision === 'rejected' ? ' docx-studio__mini-btn--reject-active' : ''}`}
                onClick={(e) => {
                  e.stopPropagation();
                  setStudio((s) => (s ? setDocxProposalParagraphDecision(s, para.id, 'rejected') : s));
                }}
              >
                <X size={11} />
                <span>{t('office.word.rejectParagraph')}</span>
              </button>
            </div>
          </div>
        )}

        {para.images && para.images.length > 0 && (
          <div className="docx-studio__image-wrap" style={{ textAlign: para.align }}>
            {para.images.map((img, imgIdx) => (
              <img
                key={img.rId ?? imgIdx}
                src={img.dataUrl}
                alt={img.alt || ''}
                className="docx-studio__inline-img"
                style={{ width: img.widthPx ? `${img.widthPx}px` : undefined }}
                draggable={false}
              />
            ))}
          </div>
        )}

        <div className={listMarker ? 'docx-studio__list-row' : undefined}>
          {listMarker && <span className="docx-studio__list-marker">{listMarker}</span>}
          {preview ? (
            <div className={contentClasses.join(' ')} style={inlineStyle}>
              {renderGitInlineDiff(preview.beforeText, preview.afterText)}
            </div>
          ) : isEditing ? (
            <textarea
              ref={textareaRef}
              rows={1}
              className={contentClasses.join(' ')}
              style={inlineStyle}
              value={editorDraft}
              onCompositionStart={() => {
                isComposingRef.current = true;
              }}
              onCompositionEnd={() => {
                isComposingRef.current = false;
              }}
              onChange={(e) => {
                setFloatPill(null);
                setEditorDraft(e.target.value);
                autoResizeTextarea(e.currentTarget);
              }}
              onBlur={() => {
                commitActiveEdit();
                setEditingParagraphId(null);
              }}
              onSelect={(e) => {
                const ta = e.currentTarget;
                const selected = ta.value.slice(ta.selectionStart, ta.selectionEnd).trim();
                setSelectedSnippet(selected);
              }}
              onKeyUp={(e) => {
                if (!e.shiftKey) return;
                const ta = e.currentTarget;
                const selected = ta.value.slice(ta.selectionStart ?? 0, ta.selectionEnd ?? 0).trim();
                if (selected.length > 0) {
                  const rect = ta.getBoundingClientRect();
                  setFloatPill({
                    x: Math.max(16, Math.min(rect.left + 20, window.innerWidth - 220)),
                    y: Math.max(12, Math.min(rect.top >= 68 ? rect.top - 44 : rect.bottom + 8, window.innerHeight - 60)),
                    paragraphIds: [para.id],
                    snippet: selected.slice(0, 220),
                  });
                }
              }}
              onKeyDown={(e) => {
                if (isComposingRef.current) return;
                if (e.key === 'Enter' && !e.shiftKey && !inTable && studioRef.current) {
                  e.preventDefault();
                  const ta = e.currentTarget;
                  const pos = ta.selectionStart ?? editorDraft.length;
                  const head = editorDraft.slice(0, pos);
                  const tail = editorDraft.slice(ta.selectionEnd ?? pos);
                  const { state: next, newParagraphId } = insertDocxParagraphAfter(
                    studioRef.current,
                    para.id,
                    head,
                    tail,
                  );
                  if (newParagraphId) {
                    pendingFocusRef.current = { paragraphId: newParagraphId, offset: 0 };
                    setStudio(next);
                    setActiveParagraphId(newParagraphId);
                    setEditingParagraphId(newParagraphId);
                    setEditorDraft(tail);
                    syncRevisionAndDraft(next);
                  }
                } else if (
                  e.key === 'Backspace' &&
                  !inTable &&
                  e.currentTarget.selectionStart === 0 &&
                  e.currentTarget.selectionEnd === 0 &&
                  studioRef.current
                ) {
                  const committed = applyManualParagraphEdit(studioRef.current, para.id, editorDraft);
                  const { state: next, focusParagraphId, cursorOffset } = deleteAndMergeDocxParagraph(
                    committed,
                    para.id,
                  );
                  if (focusParagraphId) {
                    e.preventDefault();
                    const prevPara = findDocxParagraph(next.blocks, focusParagraphId);
                    pendingFocusRef.current = { paragraphId: focusParagraphId, offset: cursorOffset };
                    setStudio(next);
                    setActiveParagraphId(focusParagraphId);
                    setEditingParagraphId(focusParagraphId);
                    setEditorDraft(prevPara?.text ?? '');
                    syncRevisionAndDraft(next);
                  }
                } else if (e.key === 'Escape') {
                  e.preventDefault();
                  setEditingParagraphId(null);
                }
              }}
            />
          ) : (
            <div
              className={`${contentClasses.join(' ')}${!displayedText ? ' docx-studio__para-content--placeholder' : ''}`}
              style={inlineStyle}
            >
              {para.protected && <Lock size={11} className="inline mr-1.5 opacity-60" />}
              {!viewOriginal && changeRec && changeRec.kind === 'modified' && !changeRec.styleOnly
                ? displayedText || '\u00A0'
                : displayedText || (isEditable ? '\u00A0' : '')}
            </div>
          )}
        </div>
      </div>
    );
  };

  if (loading) {
    return (
      <div className="office-studio__state" data-testid="docx-studio-loading">
        <LoaderCircle className="animate-spin" size={20} />
        <span>{t('office.word.loadingDocument')}</span>
      </div>
    );
  }

  if (loadError || !studio) {
    return (
      <div className="office-studio__state office-studio__state--error" data-testid="docx-studio-error">
        <AlertTriangle size={20} />
        <span>{loadError || t('office.error.requestFailed')}</span>
        <div className="office-studio__group">
          <button type="button" className="office-studio__btn" onClick={() => void hydrateFromServer(true)}>
            {t('common.retry')}
          </button>
          {onFallbackToPreview && (
            <button type="button" className="office-studio__btn" onClick={onFallbackToPreview}>
              {t('office.studio.backToPreview')}
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      ref={rootRef}
      className={`office-studio docx-studio${isFullscreen ? ' office-studio--fullscreen' : ''}`}
      tabIndex={-1}
      data-testid="docx-studio-root"
      onKeyDown={handleRootKeyDown}
      onClick={() => {
        setOpenPalette(null);
        // Multi-paragraph drag selection dispatches a synthetic click on the common ancestor
        // right after mouseup — preserve the newly opened floating pill & active text selection.
        if (justOpenedPillRef.current) {
          justOpenedPillRef.current = false;
          return;
        }
        if (window.getSelection()?.toString().trim()) {
          return;
        }
        setFloatPill(null);
      }}
    >
      {/* Unified Single-Row Primary Command Bar (matches Excel Studio pixel-for-pixel) */}
      <div className="office-studio__topbar">
        <div className="office-studio__group">
          {report?.editable ? (
            <span
              className={`office-studio__badge${effectiveDirtyCount > 0 ? ' office-studio__badge--dirty' : ' office-studio__badge--saved'}`}
              data-testid="docx-studio-save-status"
            >
              {effectiveDirtyCount > 0
                ? t('office.studio.unsavedCount', { count: effectiveDirtyCount })
                : t('office.studio.savedVersion', { version: fileVersion })}
            </span>
          ) : (
            <span className="office-studio__badge office-studio__badge--readonly" data-testid="docx-studio-readonly-badge">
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
            disabled={!isEditable || studio.undoStack.length === 0}
            onClick={handleUndo}
          >
            <Undo2 size={14} />
          </button>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--ghost office-studio__btn--icon"
            title={t('office.studio.redo')}
            aria-label={t('office.studio.redo')}
            disabled={!isEditable || studio.redoStack.length === 0}
            onClick={handleRedo}
          >
            <Redo2 size={14} />
          </button>
        </div>

        <div className="office-studio__group">
          {outline.length > 0 && (
            <button
              type="button"
              className={`office-studio__btn office-studio__btn--ghost office-studio__btn--icon${showOutline ? ' office-studio__btn--active' : ''}`}
              title={t('office.word.outlineTitle')}
              aria-label={t('office.word.outlineTitle')}
              aria-pressed={showOutline}
              onClick={() => setShowOutline((v) => !v)}
            >
              <ListTree size={14} />
            </button>
          )}

          {report?.editable && (
            <button
              type="button"
              className={`office-studio__btn office-studio__btn--ghost office-studio__btn--icon${showFormatBar ? ' office-studio__btn--active' : ''}`}
              data-testid="docx-studio-toggle-format"
              title={t('office.studio.formatTooltip')}
              aria-label={t('office.studio.formatToggle')}
              aria-pressed={showFormatBar}
              disabled={!isEditable}
              onClick={() => setShowFormatBar((v) => !v)}
            >
              <Type size={14} />
            </button>
          )}

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${viewOriginal ? ' office-studio__btn--active' : ''}`}
            data-testid="docx-studio-view-original"
            title={t('office.studio.viewOriginalTooltip')}
            aria-label={t('office.studio.viewOriginal')}
            aria-pressed={viewOriginal}
            onClick={() => {
              setEditingParagraphId(null);
              setViewOriginal((v) => !v);
            }}
          >
            <Eye size={14} />
            <span className="office-studio__btn-label">{t('office.studio.viewOriginalShort')}</span>
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${inspectorTab === 'changes' ? ' office-studio__btn--active' : ''}`}
            data-testid="docx-studio-all-changes"
            title={t('office.studio.allChangesTooltip')}
            aria-label={t('office.studio.allChanges')}
            onClick={() => setInspectorTab((cur) => (cur === 'changes' ? null : 'changes'))}
          >
            <GitCompare size={14} />
            <span className="office-studio__btn-label">{t('office.studio.allChangesShort')}</span>
            {dirtyCount > 0 && <span className="office-studio__btn-count">{dirtyCount}</span>}
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--ghost${inspectorTab === 'versions' ? ' office-studio__btn--active' : ''}`}
            data-testid="docx-studio-versions"
            title={t('office.studio.versionsTooltip')}
            aria-label={t('office.studio.versionsAndRecovery')}
            onClick={() => setInspectorTab((cur) => (cur === 'versions' ? null : 'versions'))}
          >
            <History size={14} />
            <span className="office-studio__btn-label">{t('office.studio.versionsShort')}</span>
          </button>

          <div className="office-studio__sep" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--primary"
            data-testid="docx-studio-save"
            title={t('office.studio.save')}
            disabled={saving || !report?.editable || effectiveDirtyCount === 0}
            onClick={() => void handleSave()}
          >
            {saving ? <LoaderCircle className="animate-spin" size={13} /> : <Save size={13} />}
            <span>{t('office.studio.save')}</span>
          </button>
        </div>
      </div>

      {/* Collapsible Word Formatting Bar */}
      {showFormatBar && (
        <div
          className="office-studio__format-bar"
          data-testid="docx-studio-format-bar"
          onClick={(e) => e.stopPropagation()}
        >
          <select
            className="office-studio__select"
            aria-label={t('office.word.paragraphStyle')}
            disabled={!isEditable || !activeParagraph}
            value={activeParagraph?.style ?? 'normal'}
            onChange={(e) => handleApplyStyle({ style: e.target.value as DocxParagraphStyle })}
          >
            <option value="normal">{t('office.word.styleNormal')}</option>
            <option value="heading1">{t('office.word.styleHeading1')}</option>
            <option value="heading2">{t('office.word.styleHeading2')}</option>
            <option value="heading3">{t('office.word.styleHeading3')}</option>
          </select>

          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontFamily')}
            disabled={!isEditable || !activeParagraph}
            value={activeParagraph?.fontFamily ?? 'Microsoft YaHei'}
            onChange={(e) => handleApplyStyle({ fontFamily: e.target.value })}
          >
            {WORD_FONT_FAMILIES.map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>

          <select
            className="office-studio__select"
            aria-label={t('office.studio.fontSize')}
            disabled={!isEditable || !activeParagraph}
            value={activeParagraph?.fontSize ?? 14}
            onChange={(e) => handleApplyStyle({ fontSize: Number(e.target.value) })}
          >
            {WORD_FONT_SIZES.map((sz) => (
              <option key={sz} value={sz}>
                {sz}pt
              </option>
            ))}
          </select>

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.bold ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.bold')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ bold: !activeParagraph?.bold })}
          >
            <Bold size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.italic ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.italic')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ italic: !activeParagraph?.italic })}
          >
            <Italic size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.underline ? ' office-studio__btn--active' : ''}`}
            title={t('office.word.underline')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ underline: !activeParagraph?.underline })}
          >
            <Underline size={13} />
          </button>

          <div className="office-studio__sep" />

          <div className="office-studio__palette-wrap">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              title={t('office.studio.textColor')}
              disabled={!isEditable || !activeParagraph}
              onClick={() => setOpenPalette((cur) => (cur === 'text' ? null : 'text'))}
            >
              <Type size={13} />
              <span
                className="office-studio__color-dot"
                style={{ backgroundColor: activeParagraph?.textColor ?? '#0F172A' }}
              />
            </button>
            {openPalette === 'text' && (
              <div className="office-studio__palette-pop" role="menu">
                <div className="office-studio__palette-grid">
                  {WORD_TEXT_COLORS.map((hex) => (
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

          <div className="office-studio__palette-wrap">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              title={t('office.word.highlightColor')}
              disabled={!isEditable || !activeParagraph}
              onClick={() => setOpenPalette((cur) => (cur === 'highlight' ? null : 'highlight'))}
            >
              <Highlighter size={13} />
              <span
                className="office-studio__color-dot"
                style={{ backgroundColor: activeParagraph?.highlightColor ?? 'transparent' }}
              />
            </button>
            {openPalette === 'highlight' && (
              <div className="office-studio__palette-pop" role="menu">
                <div className="office-studio__palette-grid">
                  {WORD_HIGHLIGHT_COLORS.map((hex) => (
                    <button
                      key={hex}
                      type="button"
                      className="office-studio__swatch"
                      style={{ backgroundColor: hex }}
                      aria-label={hex}
                      onClick={() => handleApplyStyle({ highlightColor: hex })}
                    />
                  ))}
                </div>
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm"
                  onClick={() => handleApplyStyle({ highlightColor: null })}
                >
                  {t('office.studio.noFill')}
                </button>
              </div>
            )}
          </div>

          <div className="office-studio__sep" />

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.align === 'left' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignLeft')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ align: 'left' })}
          >
            <AlignLeft size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.align === 'center' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignCenter')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ align: 'center' })}
          >
            <AlignCenter size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.align === 'right' ? ' office-studio__btn--active' : ''}`}
            title={t('office.studio.alignRight')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ align: 'right' })}
          >
            <AlignRight size={13} />
          </button>
          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon${activeParagraph?.align === 'justify' ? ' office-studio__btn--active' : ''}`}
            title={t('office.word.alignJustify')}
            disabled={!isEditable || !activeParagraph}
            onClick={() => handleApplyStyle({ align: 'justify' })}
          >
            <AlignJustify size={13} />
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
          <span className="office-studio__banner-text">
            {t('office.studio.readOnlyReasonBanner', {
              reasons: report.readOnlyReasons.join(', '),
            })}
          </span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
          </div>
        </div>
      )}

      {conflictActive && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert">
          <span className="office-studio__banner-text">{t('office.studio.sourceConflictBanner')}</span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void hydrateFromServer(true)}>
              {t('office.studio.reloadLatest')}
            </button>
          </div>
        </div>
      )}

      {draftNotice && (
        <div className="office-studio__banner office-studio__banner--info" role="status">
          <span className="office-studio__banner-text">
            {draftNotice.drifted
              ? t('office.studio.draftDriftedNotice', { revision: draftNotice.revision })
              : t('office.studio.draftAvailableNotice', { revision: draftNotice.revision })}
          </span>
          <div className="office-studio__banner-actions">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              onClick={() => {
                setStudio((s) => {
                  if (!s) return s;
                  const restored = restoreDocxDraftBlocks(s, draftNotice.blocks, draftNotice.revision);
                  studioRef.current = restored;
                  syncRevisionAndDraft(restored);
                  return restored;
                });
                setDraftNotice(null);
                toast.open({ content: t('office.studio.draftRestored'), variant: 'info' });
              }}
            >
              <RotateCcw size={12} />
              <span>{t('office.studio.restoreDraft')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              onClick={() => {
                setDraftNotice(null);
                if (binding) void clearOfficeDraft(binding.documentId).catch(() => {});
              }}
            >
              <X size={12} />
              <span>{t('office.studio.discardDraft')}</span>
            </button>
          </div>
        </div>
      )}

      {windingDown && (
        <div className="office-studio__banner office-studio__banner--warning" role="status">
          <span className="office-studio__banner-text">{t('office.studio.windingDownBanner')}</span>
        </div>
      )}

      {leaseLost && !conflictActive && (
        <div className="office-studio__banner office-studio__banner--danger" role="alert">
          <span className="office-studio__banner-text">{t('office.studio.leaseLostBanner')}</span>
          <div className="office-studio__banner-actions">
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void handleSaveAs()}>
              {t('office.studio.saveAsDownload')}
            </button>
            <button type="button" className="office-studio__btn office-studio__btn--sm" onClick={() => void hydrateFromServer(true)}>
              {t('office.studio.reloadLatest')}
            </button>
          </div>
        </div>
      )}

      {studio.pendingProposal && (
        <div className="office-studio__banner office-studio__banner--info" data-testid="docx-studio-proposal-banner">
          <div className="office-studio__banner-main">
            <ShieldCheck size={15} className="office-studio__banner-icon" />
            <div className="office-studio__banner-proposal-body">
              <span className="office-studio__banner-pill">
                {t('office.studio.proposalBadgeCount', { count: pendingPreviewList.length })}
              </span>
              <span
                className="office-studio__banner-summary"
                title={studio.pendingProposal.summary || t('office.word.aiProposedRevision')}
                onClick={() => setInspectorTab('changes')}
              >
                {studio.pendingProposal.summary || t('office.word.aiProposedRevision')}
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
              data-testid="docx-studio-reject-proposal"
              disabled={applyingProposal || saving}
              onClick={() => void handleRejectPendingProposal()}
            >
              {t('office.studio.rejectProposal')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm"
              data-testid="docx-studio-confirm-proposal"
              disabled={applyingProposal || saving}
              onClick={() => void handleConfirmPendingProposal(false)}
            >
              {t('office.studio.applyOnlyProposal')}
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
              data-testid="docx-studio-confirm-save-proposal"
              disabled={applyingProposal || saving || !report?.editable}
              onClick={() => void handleConfirmPendingProposal(true)}
            >
              {applyingProposal ? <LoaderCircle className="animate-spin" size={12} /> : <Check size={12} />}
              <span>{t('office.studio.applyAndSaveProposal')}</span>
            </button>
          </div>
        </div>
      )}

      {/* Workspace Body: Left Outline + Center A4 Paper + Right Inspector Drawer */}
      <div className="docx-studio__body">
        {showOutline && outline.length > 0 && (
          <aside className={`docx-studio__outline${isFullscreen ? '' : ' docx-studio__outline--overlay'}`}>
            <div className="docx-studio__outline-head">
              <span>{t('office.word.outlineTitle')}</span>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                onClick={() => setShowOutline(false)}
              >
                <X size={12} />
              </button>
            </div>
            <div className="docx-studio__outline-list">
              {outline.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={`docx-studio__outline-item${item.level === 2 ? ' docx-studio__outline-item--lvl2' : item.level >= 3 ? ' docx-studio__outline-item--lvl3' : ''}${activeParagraphId === item.id ? ' docx-studio__outline-item--active' : ''}`}
                  title={item.text}
                  onClick={() => {
                    setActiveParagraphId(item.id);
                    scrollToParagraph(item.id);
                    if (!isFullscreen) setShowOutline(false);
                  }}
                >
                  {item.text}
                </button>
              ))}
            </div>
          </aside>
        )}

        {/* Center A4 Paper Canvas */}
        <div
          ref={canvasRef}
          className="docx-studio__canvas"
          onMouseDown={() => {
            dragStartedInCanvasRef.current = true;
            justOpenedPillRef.current = false;
          }}
          onMouseUp={handleCanvasMouseUp}
          onScroll={() => setFloatPill(null)}
        >
          <article className="docx-studio__paper" aria-label={artifactName}>
            {studio.blocks.map((block) => {
              if (block.kind === 'paragraph') {
                return renderParagraph(block, false);
              }
              return (
                <div key={block.id} className="docx-studio__table-wrap">
                  <table className="docx-studio__table">
                    <tbody>
                      {block.rows.map((row, rIdx) => (
                        <tr key={`${block.id}_r${rIdx}`}>
                          {row.map((cell, cIdx) => (
                            <td
                              key={`${block.id}_r${rIdx}_c${cIdx}`}
                              style={{ backgroundColor: cell.bgColor || undefined }}
                            >
                              {cell.paragraphs.map((cp) => renderParagraph(cp, true))}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              );
            })}
          </article>
        </div>

        {/* Right Inspector Drawer: All Changes + Versions & Recovery */}
        {inspectorTab && (
          <aside className={`office-studio__drawer${isFullscreen ? '' : ' office-studio__drawer--overlay'}`}>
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
                  <div className="office-studio__empty">{t('office.word.noChangesYet')}</div>
                ) : (
                  <>
                    {studio.pendingProposal && pendingPreviewList.length > 0 && (
                      <div className="office-studio__proposal-section">
                        <div className="office-studio__proposal-section-head">
                          <div className="office-studio__group">
                            <ShieldCheck size={14} />
                            <span>
                              {t('office.studio.pendingProposalDrawerTitle', {
                                count: pendingPreviewList.length,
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
                            key={item.paragraphId}
                            className="office-studio__card office-studio__card--clickable"
                            onClick={() => {
                              setActiveParagraphId(item.paragraphId);
                              scrollToParagraph(item.paragraphId);
                            }}
                          >
                            <div className="office-studio__card-head">
                              <span>{item.paragraphId}</span>
                              <div className="docx-studio__para-review-actions">
                                <button
                                  type="button"
                                  className={`docx-studio__mini-btn docx-studio__mini-btn--accept${item.decision === 'accepted' ? ' docx-studio__mini-btn--accept-active' : ''}`}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setStudio((s) =>
                                      s ? setDocxProposalParagraphDecision(s, item.paragraphId, 'accepted') : s,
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
                                      s ? setDocxProposalParagraphDecision(s, item.paragraphId, 'rejected') : s,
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

                    {studio.pendingProposal && studio.changeLog.length > 0 && (
                      <div className="office-studio__drawer-section-label">
                        {t('office.studio.appliedChangesSection', { count: studio.changeLog.length })}
                      </div>
                    )}

                    {studio.changeLog.map((item) => (
                      <div
                        key={item.id}
                        className="office-studio__card office-studio__card--clickable"
                        onClick={() => {
                          setActiveParagraphId(item.paragraphId);
                          scrollToParagraph(item.paragraphId);
                        }}
                      >
                        <div className="office-studio__card-head">
                          <span>{item.paragraphId}</span>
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
                              onClick={(e) => {
                                e.stopPropagation();
                                handleRevertParagraph(item.paragraphId);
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
                          <div className="docx-compare__inline">
                            {renderGitInlineDiff(item.beforeText, item.afterText)}
                          </div>
                        )}
                      </div>
                    ))}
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
                      onClick={() => handleOpenVersionModal(ver.fileVersion, 'single')}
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
                              handleOpenVersionModal(ver.fileVersion, 'compare');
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

      {/* Bottom Authentic Word Status Bar */}
      <div className="office-studio__footer">
        <div className="office-studio__group">
          <span>{t('office.word.statusStats', { paragraphs: stats.paragraphCount, words: stats.wordCount })}</span>
          {activeParagraphId && <span className="opacity-70">· {activeParagraphId}</span>}
        </div>
        <div className="office-studio__group">
          {selectedSnippet && (
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--ghost"
              onClick={(e) => {
                const targetIds =
                  selectedParagraphIds.length > 0
                    ? selectedParagraphIds
                    : activeParagraphId
                      ? [activeParagraphId]
                      : [];
                if (targetIds.length === 0) return;
                const rect = e.currentTarget.getBoundingClientRect();
                setFloatPill(null);
                setAiPopover({
                  x: Math.max(16, Math.min(rect.right - 340, window.innerWidth - 360)),
                  y: Math.max(16, rect.top - 96),
                  paragraphIds: targetIds,
                  snippet: selectedSnippet,
                });
              }}
            >
              <MessageSquarePlus size={12} />
              <span>{t('office.studio.markRevisionComment')}</span>
            </button>
          )}
          <span>{t('office.studio.revisionLabel', { rev: studio.revision })}</span>
        </div>
      </div>

      {/* Floating QwenWork-style "标记修改意见" Pill on Paragraph Click or Text Drag-Selection */}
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
            data-testid="docx-float-comment-pill"
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
            }}
          >
            <button
              type="button"
              className="office-float-pill__trigger"
              onClick={() => {
                setAiPopover({
                  x: floatPill.x,
                  y: floatPill.y,
                  paragraphIds: floatPill.paragraphIds,
                  snippet: floatPill.snippet,
                });
                setFloatPill(null);
              }}
            >
              <MessageSquarePlus size={14} />
              <span>{t('office.studio.markRevisionComment')}</span>
            </button>
            {floatPill.paragraphIds.length === 1 && changeByParagraphId.has(floatPill.paragraphIds[0]) && (
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
                title={t('office.studio.revertSingle')}
                aria-label={t('office.studio.revertSingle')}
                onClick={() => {
                  handleRevertParagraph(floatPill.paragraphIds[0]);
                  setFloatPill(null);
                }}
              >
                <RotateCcw size={12} />
              </button>
            )}
          </div>,
          document.body,
        )}

      {/* Unified AI Revision Comment Capsule (shared with Excel SelectionCommentPopover via Portal) */}
      {aiPopover && (
        <SelectionCommentPopover
          anchor={{ x: aiPopover.x, y: aiPopover.y }}
          placeholderRange={formatParagraphTargetLabel(aiPopover.paragraphIds)}
          targetLabels={
            aiPopover.snippet
              ? [
                  `${formatParagraphTargetLabel(aiPopover.paragraphIds)} · 「${aiPopover.snippet.slice(0, 22)}${aiPopover.snippet.length > 22 ? '…' : ''}」`,
                ]
              : aiPopover.paragraphIds.length > 1
                ? [formatParagraphTargetLabel(aiPopover.paragraphIds)]
                : undefined
          }
          submitting={false}
          testId="docx-ai-comment-popover"
          onSubmit={(comment) => handleSubmitAiComment(comment)}
          onClose={() => setAiPopover(null)}
        />
      )}

      {/* Unified Single-Version Preview & Dual-Pane Side-by-Side Compare Modal */}
      {versionModal && binding && (
        <DocxVersionCompareModal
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
