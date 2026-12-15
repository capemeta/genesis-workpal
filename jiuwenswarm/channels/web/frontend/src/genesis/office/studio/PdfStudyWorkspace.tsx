/**
 * WorkPal PDF Study & Anchored Citation Workspace (§8.4, office.pdfStudy, pure read-only).
 *
 * Visually & structurally unified with XlsxStudioWorkspace and DocxStudioWorkspace:
 * - Same .office-studio shell, single-row .office-studio__topbar, .office-studio__drawer, .office-studio__footer
 * - Same Portal-rendered .office-float-pill & SelectionCommentPopover for zero-friction citation Q&A
 * - Supports both native Text Selection (文本划选) and Region Box Selection (区域框选 / Alt+Drag)
 * - Strictly sends ONLY the selected excerpt/region + page anchor (never dumps full pages to the LLM)
 * - Virtualized lazy page rendering via IntersectionObserver for smooth multi-page scrolling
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
  BookmarkCheck,
  BookmarkPlus,
  BookOpen,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Copy,
  Crop,
  ListTree,
  LoaderCircle,
  MessageSquarePlus,
  Search,
  Send,
  Trash2,
  Type,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../../components/ui/Toast/toastStore';
import { useChatStore } from '../../../stores';
import { writeClipboard } from '../../../utils/writeClipboard';
import type { OfficeBinding } from '../core/contract';
import {
  buildPdfPageImageUrl,
  extractPdfRegion,
  fetchPdfPageText,
  OfficeApiError,
  openOfficeSession,
  searchPdfDocument,
  type OfficeDocumentSource,
  type PdfDocumentMeta,
  type PdfDocumentReport,
  type PdfPageDimension,
  type PdfSearchHit,
  type PdfTextSpan,
} from '../core/officeApi';
import {
  buildPdfCitationImagePicks,
  buildPdfCitationPrompt,
  computeZoomStep,
  formatBoxPercent,
  formatPdfAnchorChip,
  normalizeRegionBox,
  type PdfBox,
  type PdfCitationAnchor,
} from '../core/pdfStudyModel';
import { fillOfficeComposerDraft, sendOfficePrompt } from '../officeChatBridge';
import { SelectionCommentPopover } from './SelectionCommentPopover';
import './XlsxStudioWorkspace.css';
import './DocxStudioWorkspace.css';
import './PdfStudyWorkspace.css';

type StudyInteractionMode = 'text' | 'region';

interface ActiveDraftSelection {
  x: number;
  y: number;
  anchor: PdfCitationAnchor;
}

interface LivePdfStudyCacheEntry {
  binding: OfficeBinding;
  etag: string;
  meta: PdfDocumentMeta;
  report: PdfDocumentReport | null;
  citations: PdfCitationAnchor[];
  currentPage: number;
  zoom: number;
  textByPage: Record<number, PdfTextSpan[]>;
}

const LIVE_PDF_STUDY_CACHE = new Map<string, LivePdfStudyCacheEntry>();

export function clearLivePdfStudyCache(path?: string, source?: OfficeDocumentSource): void {
  if (!path) {
    LIVE_PDF_STUDY_CACHE.clear();
    return;
  }
  LIVE_PDF_STUDY_CACHE.delete(`${source ?? 'workspace'}:${path}`);
}

export interface PdfStudyWorkspaceProps {
  artifactName: string;
  artifactPath: string;
  source?: OfficeDocumentSource;
  isFullscreen: boolean;
  reloadSignal?: number;
  onFallbackToPreview?: () => void;
  /** Optional hook for Library view where no chat composer is currently visible. */
  onDispatchCitationPrompt?: (prompt: string) => void;
}

function makeCitationId(): string {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().replace(/-/g, '').slice(0, 10)
      : Math.random().toString(36).slice(2, 12);
  return `cite_${rand}`;
}

export function PdfStudyWorkspace({
  artifactName,
  artifactPath,
  source = 'workspace',
  isFullscreen,
  reloadSignal = 0,
  onFallbackToPreview,
  onDispatchCitationPrompt,
}: PdfStudyWorkspaceProps) {
  const { t } = useTranslation();
  const activeChatSessionId = useChatStore((s) => s.activeSessionId);

  const cacheKey = `${source}:${artifactPath}`;
  const cachedInitial = LIVE_PDF_STUDY_CACHE.get(cacheKey) ?? null;

  const [loading, setLoading] = useState(!cachedInitial);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [binding, setBinding] = useState<OfficeBinding | null>(cachedInitial?.binding ?? null);
  const [etag, setEtag] = useState<string>(cachedInitial?.etag ?? '');
  const [meta, setMeta] = useState<PdfDocumentMeta | null>(cachedInitial?.meta ?? null);
  const [report, setReport] = useState<PdfDocumentReport | null>(cachedInitial?.report ?? null);

  const [mode, setMode] = useState<StudyInteractionMode>('text');
  const [zoom, setZoom] = useState<number>(cachedInitial?.zoom ?? 1.0);
  const [currentPage, setCurrentPage] = useState<number>(cachedInitial?.currentPage ?? 1);
  const [pageInput, setPageInput] = useState<string>(String(cachedInitial?.currentPage ?? 1));

  const [showOutline, setShowOutline] = useState<boolean>(
    isFullscreen && Boolean(cachedInitial?.meta?.outline?.length),
  );
  const [showCitationsDrawer, setShowCitationsDrawer] = useState<boolean>(false);
  const [showSearchBar, setShowSearchBar] = useState<boolean>(false);

  const [searchQuery, setSearchQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [searchHits, setSearchHits] = useState<PdfSearchHit[]>([]);
  const [activeHitIdx, setActiveHitIdx] = useState(0);

  const [visiblePages, setVisiblePages] = useState<Set<number>>(() => new Set([1, 2, 3]));
  const [textByPage, setTextByPage] = useState<Record<number, PdfTextSpan[]>>(
    cachedInitial?.textByPage ?? {},
  );
  const [citations, setCitations] = useState<PdfCitationAnchor[]>(cachedInitial?.citations ?? []);
  const [selectedCitationIds, setSelectedCitationIds] = useState<Set<string>>(() => new Set());
  const [flashAnchorId, setFlashAnchorId] = useState<string | null>(null);

  const [floatSelection, setFloatSelection] = useState<ActiveDraftSelection | null>(null);
  const [askPopover, setAskPopover] = useState<ActiveDraftSelection | null>(null);
  const [attachRegionImage, setAttachRegionImage] = useState<boolean>(false);
  const [extractingRegion, setExtractingRegion] = useState<boolean>(false);

  // Active region marquee drag state
  const [dragState, setDragState] = useState<{
    page: number;
    startX: number;
    startY: number;
    curX: number;
    curY: number;
  } | null>(null);

  const canvasRef = useRef<HTMLDivElement>(null);
  const pageNodeRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const fetchedTextPagesRef = useRef<Set<number>>(
    new Set(Object.keys(cachedInitial?.textByPage ?? {}).map(Number)),
  );
  const lastReloadSignalRef = useRef<number>(reloadSignal);
  const [canvasWidth, setCanvasWidth] = useState<number>(680);

  // Persist live study state across right-panel <-> fullscreen handoff
  useEffect(() => {
    if (binding && meta) {
      LIVE_PDF_STUDY_CACHE.set(cacheKey, {
        binding,
        etag,
        meta,
        report,
        citations,
        currentPage,
        zoom,
        textByPage,
      });
    }
  }, [cacheKey, binding, etag, meta, report, citations, currentPage, zoom, textByPage]);

  // Measure canvas width cleanly for crisp fit-width page scaling
  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    const updateWidth = () => {
      const next = Math.max(280, el.clientWidth - 40);
      setCanvasWidth(next);
    };
    updateWidth();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(updateWidth);
    ro.observe(el);
    return () => ro.disconnect();
  }, [showOutline, showCitationsDrawer, isFullscreen]);

  // Open read-only PDF Study session
  const loadSession = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await openOfficeSession({
        path: artifactPath,
        source,
        associationId: activeChatSessionId || 'chat_default',
      });
      if (!res.pdf) {
        throw new Error('Missing PDF metadata in session response');
      }
      setBinding(res.session.binding);
      setEtag(res.etag);
      setMeta(res.pdf);
      setReport((res.report as PdfDocumentReport | undefined) ?? null);
      setCurrentPage(1);
      setPageInput('1');
      setTextByPage({});
      fetchedTextPagesRef.current.clear();
      setVisiblePages(new Set([1, 2, 3].filter((p) => p <= res.pdf!.pageCount)));
      if (isFullscreen && res.pdf.outline.length > 0) {
        setShowOutline(true);
      }
    } catch (err) {
      const key = err instanceof OfficeApiError ? err.problem.detail_key : 'office.error.loadFailed';
      setLoadError(t(key, { defaultValue: t('office.error.loadFailed') }));
    } finally {
      setLoading(false);
    }
  }, [artifactPath, source, activeChatSessionId, isFullscreen, t]);

  useEffect(() => {
    if (cachedInitial && reloadSignal === lastReloadSignalRef.current) {
      return;
    }
    lastReloadSignalRef.current = reloadSignal;
    void loadSession();
  }, [cachedInitial, reloadSignal, loadSession]);

  // IntersectionObserver virtualized lazy rendering + current page tracking
  useEffect(() => {
    const root = canvasRef.current;
    if (!root || !meta) return;

    const visibilityObserver = new IntersectionObserver(
      (entries) => {
        setVisiblePages((prev) => {
          let changed = false;
          const next = new Set(prev);
          for (const entry of entries) {
            const pNum = Number((entry.target as HTMLElement).dataset.pdfPage);
            if (!Number.isFinite(pNum)) continue;
            if (entry.isIntersecting) {
              for (const neighbor of [pNum - 1, pNum, pNum + 1]) {
                if (neighbor >= 1 && neighbor <= meta.pageCount && !next.has(neighbor)) {
                  next.add(neighbor);
                  changed = true;
                }
              }
            }
          }
          return changed ? next : prev;
        });
      },
      { root, rootMargin: '640px 0px', threshold: 0.01 },
    );

    const activeObserver = new IntersectionObserver(
      (entries) => {
        let bestPage: number | null = null;
        let bestRatio = 0;
        for (const entry of entries) {
          if (entry.isIntersecting && entry.intersectionRatio > bestRatio) {
            const pNum = Number((entry.target as HTMLElement).dataset.pdfPage);
            if (Number.isFinite(pNum)) {
              bestRatio = entry.intersectionRatio;
              bestPage = pNum;
            }
          }
        }
        if (bestPage !== null) {
          setCurrentPage(bestPage);
          setPageInput(String(bestPage));
        }
      },
      { root, threshold: [0.25, 0.55] },
    );

    pageNodeRefs.current.forEach((node) => {
      visibilityObserver.observe(node);
      activeObserver.observe(node);
    });

    return () => {
      visibilityObserver.disconnect();
      activeObserver.disconnect();
    };
  }, [meta]);

  // Lazy-load positioned text spans only for visible pages (never eager-load whole PDF)
  useEffect(() => {
    if (!binding || !meta) return;
    const docId = binding.documentId;
    visiblePages.forEach((pageNum) => {
      if (fetchedTextPagesRef.current.has(pageNum)) return;
      fetchedTextPagesRef.current.add(pageNum);
      void fetchPdfPageText(docId, pageNum)
        .then((res) => {
          setTextByPage((prev) => ({ ...prev, [pageNum]: res.spans }));
        })
        .catch(() => {
          fetchedTextPagesRef.current.delete(pageNum);
        });
    });
  }, [binding, meta, visiblePages]);

  // Dismiss floating pill on outside click
  useEffect(() => {
    if (!floatSelection) return;
    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('[data-testid="pdf-float-cite-pill"]')) return;
      if (canvasRef.current?.contains(target)) return;
      setFloatSelection(null);
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [floatSelection]);

  const scrollToPage = useCallback(
    (pageNum: number) => {
      if (!meta) return;
      const clamped = Math.max(1, Math.min(meta.pageCount, pageNum));
      setCurrentPage(clamped);
      setPageInput(String(clamped));
      setVisiblePages((prev) => {
        const next = new Set(prev);
        for (const n of [clamped - 1, clamped, clamped + 1]) {
          if (n >= 1 && n <= meta.pageCount) next.add(n);
        }
        return next;
      });
      const node = pageNodeRefs.current.get(clamped);
      if (node) {
        node.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    },
    [meta],
  );

  const jumpToCitation = useCallback(
    (anchor: PdfCitationAnchor) => {
      scrollToPage(anchor.page);
      setFlashAnchorId(anchor.id);
      window.setTimeout(() => {
        setFlashAnchorId((cur) => (cur === anchor.id ? null : cur));
      }, 1300);
    },
    [scrollToPage],
  );

  const pinCitation = useCallback(
    (anchor: PdfCitationAnchor, silent = false) => {
      setCitations((prev) => {
        if (prev.some((c) => c.id === anchor.id)) return prev;
        return [anchor, ...prev];
      });
      if (!silent) {
        toast.open({ content: t('office.pdf.pinnedCitationToast', { page: anchor.page }), variant: 'success' });
      }
    },
    [t],
  );

  const dispatchCitationsToChat = useCallback(
    (targets: PdfCitationAnchor[], question: string, includeCropImage: boolean) => {
      if (targets.length === 0) return;
      const prompt = buildPdfCitationPrompt(artifactName, targets, question, {
        attachRegionImage: includeCropImage,
      });

      // Record all referenced anchors in the right study drawer for one-click jump-back
      targets.forEach((item) => pinCitation(item, true));

      if (onDispatchCitationPrompt) {
        onDispatchCitationPrompt(prompt);
        setAskPopover(null);
        setFloatSelection(null);
        toast.open({ content: t('office.pdf.sentCitationToast'), variant: 'success' });
        return;
      }

      const imagePicks = includeCropImage ? buildPdfCitationImagePicks(artifactName, targets) : [];
      if (imagePicks.length > 0) {
        // Explicit region screenshot: populate composer with cropped PNG chip + anchored question
        fillOfficeComposerDraft({ text: prompt, replace: true, picks: imagePicks });
        toast.open({ content: t('office.pdf.filledComposerWithCropToast'), variant: 'success' });
      } else {
        const sent = sendOfficePrompt({ text: prompt });
        toast.open({
          content: sent ? t('office.pdf.sentCitationToast') : t('office.pdf.filledComposerToast'),
          variant: 'success',
        });
      }
      setAskPopover(null);
      setFloatSelection(null);
    },
    [artifactName, onDispatchCitationPrompt, pinCitation, t],
  );

  // Text selection mouseup handler on a specific PDF page
  const handlePageTextMouseUp = useCallback(
    (pageNum: number, e: ReactMouseEvent<HTMLDivElement>) => {
      if (mode === 'region' || e.altKey) return;
      const sel = window.getSelection();
      const text = sel?.toString().trim() ?? '';
      if (!text || !sel || sel.rangeCount === 0) {
        return;
      }
      const range = sel.getRangeAt(0);
      const rect = range.getBoundingClientRect();
      const pageEl = pageNodeRefs.current.get(pageNum);
      let normBox: PdfBox | undefined;
      if (pageEl && (rect.width > 0 || rect.height > 0)) {
        const pageRect = pageEl.getBoundingClientRect();
        if (pageRect.width > 0 && pageRect.height > 0) {
          const computed = normalizeRegionBox(
            (rect.left - pageRect.left) / pageRect.width,
            (rect.top - pageRect.top) / pageRect.height,
            (rect.right - pageRect.left) / pageRect.width,
            (rect.bottom - pageRect.top) / pageRect.height,
          );
          if (computed) normBox = computed;
        }
      }

      const anchorX =
        rect.width > 0 || rect.height > 0
          ? rect.left + Math.min(Math.max(0, rect.width / 2 - 90), 180)
          : e.clientX - 60;
      const anchorY =
        rect.width > 0 || rect.height > 0
          ? rect.top >= 68
            ? rect.top - 46
            : rect.bottom + 8
          : e.clientY - 46;

      const anchor: PdfCitationAnchor = {
        id: makeCitationId(),
        page: pageNum,
        kind: 'text',
        text,
        box: normBox,
        createdAt: new Date().toLocaleTimeString(),
      };
      setFloatSelection({
        x: Math.max(16, Math.min(anchorX, window.innerWidth - 240)),
        y: Math.max(12, Math.min(anchorY, window.innerHeight - 60)),
        anchor,
      });
    },
    [mode],
  );

  // Region box selection (active in 'region' mode OR anytime with Alt+Drag!)
  const handlePageMouseDown = useCallback(
    (pageNum: number, e: ReactMouseEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      if (mode !== 'region' && !e.altKey) return;
      const frame = e.currentTarget;
      const rect = frame.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      e.preventDefault();
      window.getSelection()?.removeAllRanges();
      setFloatSelection(null);
      setAskPopover(null);
      const sx = (e.clientX - rect.left) / rect.width;
      const sy = (e.clientY - rect.top) / rect.height;
      setDragState({ page: pageNum, startX: sx, startY: sy, curX: sx, curY: sy });
    },
    [mode],
  );

  const handlePageMouseMove = useCallback(
    (pageNum: number, e: ReactMouseEvent<HTMLDivElement>) => {
      if (!dragState || dragState.page !== pageNum) return;
      const rect = e.currentTarget.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      setDragState((prev) =>
        prev
          ? {
              ...prev,
              curX: (e.clientX - rect.left) / rect.width,
              curY: (e.clientY - rect.top) / rect.height,
            }
          : null,
      );
    },
    [dragState],
  );

  const finalizeRegionDrag = useCallback(
    async (pageNum: number, frameEl: HTMLDivElement) => {
      if (!dragState || dragState.page !== pageNum || !binding) {
        setDragState(null);
        return;
      }
      const box = normalizeRegionBox(dragState.startX, dragState.startY, dragState.curX, dragState.curY);
      setDragState(null);
      if (!box) return;

      const frameRect = frameEl.getBoundingClientRect();
      const anchorX = frameRect.left + box[0] * frameRect.width;
      const anchorY = frameRect.top + box[1] * frameRect.height;

      setExtractingRegion(true);
      try {
        const { region } = await extractPdfRegion(binding.documentId, {
          page: pageNum,
          box,
          includeImage: true,
          scale: 2.0,
        });
        const anchor: PdfCitationAnchor = {
          id: makeCitationId(),
          page: pageNum,
          kind: 'region',
          text: region.text,
          box: region.box,
          cropBase64: region.cropBase64,
          cropDataUrl: region.cropDataUrl,
          cropByteSize: region.cropByteSize,
          isLikelyImageOnly: region.isLikelyImageOnly,
          createdAt: new Date().toLocaleTimeString(),
        };
        setAttachRegionImage(Boolean(region.isLikelyImageOnly));
        setFloatSelection({
          x: Math.max(16, Math.min(anchorX, window.innerWidth - 240)),
          y: Math.max(12, Math.min(anchorY >= 68 ? anchorY - 46 : anchorY + 12, window.innerHeight - 60)),
          anchor,
        });
      } catch {
        toast.open({ content: t('office.pdf.regionExtractFailed'), variant: 'error' });
      } finally {
        setExtractingRegion(false);
      }
    },
    [dragState, binding, t],
  );

  // Full-document keyword search
  const runSearch = useCallback(async () => {
    const q = searchQuery.trim();
    if (!binding || !q) {
      setSearchHits([]);
      setActiveHitIdx(0);
      return;
    }
    setSearching(true);
    try {
      const res = await searchPdfDocument(binding.documentId, q);
      setSearchHits(res.hits);
      setActiveHitIdx(0);
      if (res.hits.length > 0) {
        scrollToPage(res.hits[0].page);
      } else {
        toast.open({ content: t('office.pdf.noSearchMatches'), variant: 'info' });
      }
    } catch {
      toast.open({ content: t('office.error.requestFailed'), variant: 'error' });
    } finally {
      setSearching(false);
    }
  }, [binding, searchQuery, scrollToPage, t]);

  const stepSearchHit = useCallback(
    (delta: number) => {
      if (searchHits.length === 0) return;
      const next = (activeHitIdx + delta + searchHits.length) % searchHits.length;
      setActiveHitIdx(next);
      scrollToPage(searchHits[next].page);
    },
    [searchHits, activeHitIdx, scrollToPage],
  );

  const handleRootKeyDown = useCallback(
    (e: KeyboardEvent<HTMLDivElement>) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
        e.preventDefault();
        setShowSearchBar(true);
      } else if (e.key === 'Escape') {
        setFloatSelection(null);
        setAskPopover(null);
        setDragState(null);
        if (showSearchBar) setShowSearchBar(false);
      }
    },
    [showSearchBar],
  );

  const hitsByPage = useMemo(() => {
    const map = new Map<number, Array<{ hit: PdfSearchHit; index: number }>>();
    searchHits.forEach((hit, index) => {
      const list = map.get(hit.page) ?? [];
      list.push({ hit, index });
      map.set(hit.page, list);
    });
    return map;
  }, [searchHits]);

  const citationsByPage = useMemo(() => {
    const map = new Map<number, PdfCitationAnchor[]>();
    citations.forEach((item) => {
      if (!item.box) return;
      const list = map.get(item.page) ?? [];
      list.push(item);
      map.set(item.page, list);
    });
    return map;
  }, [citations]);

  const renderPageWidth = useCallback(
    (dim: PdfPageDimension): { width: number; height: number } => {
      const baseWidth = Math.min(Math.max(320, canvasWidth), 860);
      const width = Math.round(baseWidth * zoom);
      const ratio = dim.widthPt > 0 ? dim.heightPt / dim.widthPt : 1.414;
      return { width, height: Math.round(width * ratio) };
    },
    [canvasWidth, zoom],
  );

  const handleBatchAskCitations = useCallback(() => {
    const picked = citations.filter((c) => selectedCitationIds.has(c.id));
    if (picked.length === 0) return;
    const hasRegionImage = picked.some((c) => c.kind === 'region' && c.cropBase64 && c.isLikelyImageOnly);
    dispatchCitationsToChat(picked, t('office.pdf.batchAskDefaultQuestion'), hasRegionImage);
    setSelectedCitationIds(new Set());
  }, [citations, selectedCitationIds, dispatchCitationsToChat, t]);

  if (loading && !meta) {
    return (
      <div className="office-studio items-center justify-center gap-2 text-sm text-text-muted" data-testid="pdf-study-loading">
        <LoaderCircle className="animate-spin" size={18} />
        <span>{t('office.pdf.loadingDocument')}</span>
      </div>
    );
  }

  if (loadError || !meta || !binding) {
    return (
      <div className="office-studio items-center justify-center gap-3 p-6 text-center" data-testid="pdf-study-error">
        <AlertTriangle size={22} className="text-amber-500" />
        <div className="text-sm text-text-primary">{loadError ?? t('office.error.loadFailed')}</div>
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

  const renderScale = Math.max(1.4, Math.min(2.4, zoom * 1.6));
  const askPresets =
    askPopover?.anchor.kind === 'region' && askPopover.anchor.isLikelyImageOnly
      ? [
          { label: t('office.pdf.presetExplainChart'), prompt: t('office.pdf.presetExplainChartPrompt') },
          { label: t('office.pdf.presetExtractData'), prompt: t('office.pdf.presetExtractDataPrompt') },
        ]
      : [
          { label: t('office.pdf.presetExplain'), prompt: t('office.pdf.presetExplainPrompt') },
          { label: t('office.pdf.presetSummarize'), prompt: t('office.pdf.presetSummarizePrompt') },
          { label: t('office.pdf.presetTranslate'), prompt: t('office.pdf.presetTranslatePrompt') },
        ];

  return (
    <div
      className="office-studio"
      tabIndex={-1}
      data-testid="pdf-study-workspace"
      onKeyDown={handleRootKeyDown}
    >
      {/* Unified Single-Row Topbar matching Excel & Word Studio */}
      <div className="office-studio__topbar">
        <div className="office-studio__group">
          <span
            className="office-studio__badge office-studio__badge--saved"
            title={t('office.pdf.readOnlyStudyTooltip')}
            data-testid="pdf-study-readonly-badge"
          >
            <BookOpen size={11} />
            <span>{t('office.pdf.readOnlyBadge')}</span>
          </span>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost${showOutline ? ' office-studio__btn--active' : ''}`}
            title={t('office.pdf.outlineToggle')}
            aria-label={t('office.pdf.outlineToggle')}
            onClick={() => setShowOutline((v) => !v)}
          >
            <ListTree size={13} />
          </button>

          <div className="office-studio__sep" />

          <div className="pdf-studio__mode-seg" role="group" aria-label={t('office.pdf.selectionModeLabel')}>
            <button
              type="button"
              className={`pdf-studio__mode-btn${mode === 'text' ? ' pdf-studio__mode-btn--active' : ''}`}
              title={t('office.pdf.textSelectTip')}
              data-testid="pdf-mode-text"
              onClick={() => {
                setMode('text');
                setDragState(null);
              }}
            >
              <Type size={12} />
              <span className="pdf-studio__mode-label">{t('office.pdf.modeTextSelect')}</span>
            </button>
            <button
              type="button"
              className={`pdf-studio__mode-btn${mode === 'region' ? ' pdf-studio__mode-btn--active' : ''}`}
              title={t('office.pdf.regionSelectTip')}
              data-testid="pdf-mode-region"
              onClick={() => {
                setMode('region');
                window.getSelection()?.removeAllRanges();
                setFloatSelection(null);
              }}
            >
              <Crop size={12} />
              <span className="pdf-studio__mode-label">{t('office.pdf.modeRegionSelect')}</span>
            </button>
          </div>
        </div>

        <div className="office-studio__group">
          <div className="pdf-studio__pager">
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
              disabled={currentPage <= 1}
              title={t('office.pdf.prevPage')}
              aria-label={t('office.pdf.prevPage')}
              onClick={() => scrollToPage(currentPage - 1)}
            >
              <ChevronLeft size={13} />
            </button>
            <input
              type="text"
              inputMode="numeric"
              className="pdf-studio__page-input"
              aria-label={t('office.pdf.jumpPage')}
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value.replace(/[^0-9]/g, ''))}
              onBlur={() => {
                const parsed = Number(pageInput);
                if (Number.isFinite(parsed) && parsed >= 1) {
                  scrollToPage(parsed);
                } else {
                  setPageInput(String(currentPage));
                }
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  const parsed = Number(pageInput);
                  if (Number.isFinite(parsed) && parsed >= 1) {
                    scrollToPage(parsed);
                  }
                }
              }}
            />
            <span>/ {meta.pageCount}</span>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
              disabled={currentPage >= meta.pageCount}
              title={t('office.pdf.nextPage')}
              aria-label={t('office.pdf.nextPage')}
              onClick={() => scrollToPage(currentPage + 1)}
            >
              <ChevronRight size={13} />
            </button>
          </div>

          <div className="office-studio__sep" />

          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomOut')}
            aria-label={t('office.pdf.zoomOut')}
            onClick={() => setZoom((z) => computeZoomStep(z, 'out'))}
          >
            <ZoomOut size={13} />
          </button>
          <span className="pdf-studio__zoom-label">{Math.round(zoom * 100)}%</span>
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
            title={t('office.pdf.zoomIn')}
            aria-label={t('office.pdf.zoomIn')}
            onClick={() => setZoom((z) => computeZoomStep(z, 'in'))}
          >
            <ZoomIn size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost${showSearchBar ? ' office-studio__btn--active' : ''}`}
            title={t('office.pdf.searchToggle')}
            aria-label={t('office.pdf.searchToggle')}
            onClick={() => setShowSearchBar((v) => !v)}
          >
            <Search size={13} />
          </button>

          <button
            type="button"
            className={`office-studio__btn office-studio__btn--sm office-studio__btn--ghost${showCitationsDrawer ? ' office-studio__btn--active' : ''}`}
            data-testid="pdf-citations-drawer-toggle"
            title={t('office.pdf.citationsDrawerTitle')}
            onClick={() => setShowCitationsDrawer((v) => !v)}
          >
            <BookmarkCheck size={13} />
            <span className="pdf-studio__btn-label">{t('office.pdf.citationsButton')}</span>
            {citations.length > 0 && <span className="office-studio__count">{citations.length}</span>}
          </button>
        </div>
      </div>

      {/* Collapsible In-Document Search Bar */}
      {showSearchBar && (
        <div className="pdf-studio__search-bar" data-testid="pdf-search-bar">
          <Search size={13} className="text-text-muted shrink-0" />
          <input
            type="text"
            autoFocus
            className="pdf-studio__search-input"
            placeholder={t('office.pdf.searchPlaceholder')}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                if (searchHits.length > 0 && e.shiftKey) stepSearchHit(-1);
                else void runSearch();
              }
            }}
          />
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm"
            disabled={searching || !searchQuery.trim()}
            onClick={() => void runSearch()}
          >
            {searching ? <LoaderCircle className="animate-spin" size={11} /> : t('office.pdf.searchAction')}
          </button>
          {searchHits.length > 0 && (
            <>
              <span className="pdf-studio__search-count">
                {activeHitIdx + 1} / {searchHits.length}
              </span>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                aria-label={t('office.pdf.prevMatch')}
                onClick={() => stepSearchHit(-1)}
              >
                <ChevronUp size={13} />
              </button>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                aria-label={t('office.pdf.nextMatch')}
                onClick={() => stepSearchHit(1)}
              >
                <ChevronDown size={13} />
              </button>
            </>
          )}
          <button
            type="button"
            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost ml-auto"
            aria-label={t('common.close')}
            onClick={() => {
              setShowSearchBar(false);
              setSearchHits([]);
              setSearchQuery('');
            }}
          >
            <X size={13} />
          </button>
        </div>
      )}

      {/* Workspace Body: Left Outline/Pages Rail + Center Virtualized PDF Pages + Right Citations Drawer */}
      <div className="docx-studio__body">
        {showOutline && (
          <aside className={`docx-studio__outline${isFullscreen ? '' : ' docx-studio__outline--overlay'}`}>
            <div className="docx-studio__outline-head">
              <span>{meta.outline.length > 0 ? t('office.pdf.outlineTitle') : t('office.pdf.pagesTitle')}</span>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                onClick={() => setShowOutline(false)}
              >
                <X size={12} />
              </button>
            </div>
            <div className="docx-studio__outline-list">
              {meta.outline.length > 0
                ? meta.outline.map((item, idx) => (
                    <button
                      key={`${item.page}:${idx}`}
                      type="button"
                      className={`docx-studio__outline-item${item.level === 1 ? ' docx-studio__outline-item--lvl2' : item.level >= 2 ? ' docx-studio__outline-item--lvl3' : ''}${currentPage === item.page ? ' docx-studio__outline-item--active' : ''}`}
                      title={`${item.title} (P${item.page})`}
                      onClick={() => {
                        scrollToPage(item.page);
                        if (!isFullscreen) setShowOutline(false);
                      }}
                    >
                      {item.title}
                    </button>
                  ))
                : meta.pages.map((p) => (
                    <button
                      key={p.page}
                      type="button"
                      className={`docx-studio__outline-item${currentPage === p.page ? ' docx-studio__outline-item--active' : ''}`}
                      onClick={() => {
                        scrollToPage(p.page);
                        if (!isFullscreen) setShowOutline(false);
                      }}
                    >
                      {t('office.pdf.pageNumberLabel', { page: p.page })}
                    </button>
                  ))}
            </div>
          </aside>
        )}

        {/* Center Virtualized PDF Page Stream */}
        <div
          ref={canvasRef}
          className="pdf-studio__canvas"
          onScroll={() => setFloatSelection(null)}
        >
          {meta.pages.map((dim) => {
            const pNum = dim.page;
            const isRendered = visiblePages.has(pNum);
            const { width, height } = renderPageWidth(dim);
            const spans = textByPage[pNum] ?? [];
            const pageHits = hitsByPage.get(pNum) ?? [];
            const pageCitations = citationsByPage.get(pNum) ?? [];
            const isDraggingThisPage = dragState?.page === pNum;
            const liveDragBox = isDraggingThisPage
              ? normalizeRegionBox(dragState.startX, dragState.startY, dragState.curX, dragState.curY)
              : null;

            return (
              <div key={pNum} className="pdf-studio__page-shell">
                <div
                  ref={(el) => {
                    if (el) pageNodeRefs.current.set(pNum, el);
                    else pageNodeRefs.current.delete(pNum);
                  }}
                  data-pdf-page={pNum}
                  className={`pdf-studio__page-frame${mode === 'region' ? ' pdf-studio__page-frame--region' : ''}`}
                  style={{ width: `${width}px`, height: `${height}px` }}
                  onMouseDown={(e) => handlePageMouseDown(pNum, e)}
                  onMouseMove={(e) => handlePageMouseMove(pNum, e)}
                  onMouseUp={(e) => {
                    if (dragState?.page === pNum) {
                      void finalizeRegionDrag(pNum, e.currentTarget);
                    } else {
                      handlePageTextMouseUp(pNum, e);
                    }
                  }}
                >
                  {isRendered ? (
                    <img
                      src={buildPdfPageImageUrl(binding.documentId, pNum, renderScale, etag)}
                      alt={t('office.pdf.pageNumberLabel', { page: pNum })}
                      className="pdf-studio__page-img"
                      draggable={false}
                      loading="lazy"
                    />
                  ) : (
                    <div className="pdf-studio__page-placeholder">
                      <span>{t('office.pdf.pageNumberLabel', { page: pNum })}</span>
                    </div>
                  )}

                  {/* Pixel-aligned interactive text layer */}
                  {isRendered && spans.length > 0 && (
                    <div
                      className={`pdf-studio__text-layer${mode === 'region' ? ' pdf-studio__text-layer--disabled' : ''}`}
                      data-testid={`pdf-text-layer-${pNum}`}
                    >
                      {spans.map((sp) => {
                        const spanW = Math.max(0.002, sp.box[2] - sp.box[0]);
                        const spanH = Math.max(0.004, sp.box[3] - sp.box[1]);
                        const fontPx = Math.max(8, Math.round(spanH * height * 0.86));
                        return (
                          <span
                            key={sp.id}
                            className="pdf-studio__text-span"
                            style={{
                              left: `${sp.box[0] * 100}%`,
                              top: `${sp.box[1] * 100}%`,
                              width: `${spanW * 100}%`,
                              height: `${spanH * 100}%`,
                              fontSize: `${fontPx}px`,
                            }}
                          >
                            {sp.text}
                          </span>
                        );
                      })}
                    </div>
                  )}

                  {/* Search hits + Saved citation anchor highlights */}
                  <div className="pdf-studio__overlay-layer">
                    {pageHits.map(({ hit, index }) =>
                      hit.rects.map((r, ri) => (
                        <div
                          key={`hit:${index}:${ri}`}
                          className={`pdf-studio__search-hit${index === activeHitIdx ? ' pdf-studio__search-hit--active' : ''}`}
                          style={{
                            left: `${r[0] * 100}%`,
                            top: `${r[1] * 100}%`,
                            width: `${(r[2] - r[0]) * 100}%`,
                            height: `${(r[3] - r[1]) * 100}%`,
                          }}
                        />
                      )),
                    )}

                    {pageCitations.map((cite) => {
                      if (!cite.box) return null;
                      return (
                        <div
                          key={cite.id}
                          className={`pdf-studio__anchor-box${flashAnchorId === cite.id ? ' pdf-studio__anchor-box--flash' : ''}`}
                          title={formatPdfAnchorChip(cite)}
                          style={{
                            left: `${cite.box[0] * 100}%`,
                            top: `${cite.box[1] * 100}%`,
                            width: `${(cite.box[2] - cite.box[0]) * 100}%`,
                            height: `${(cite.box[3] - cite.box[1]) * 100}%`,
                          }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setShowCitationsDrawer(true);
                          }}
                        />
                      );
                    })}
                  </div>

                  {/* Live region marquee rectangle */}
                  {liveDragBox && (
                    <div
                      className="pdf-studio__marquee"
                      style={{
                        left: `${liveDragBox[0] * 100}%`,
                        top: `${liveDragBox[1] * 100}%`,
                        width: `${(liveDragBox[2] - liveDragBox[0]) * 100}%`,
                        height: `${(liveDragBox[3] - liveDragBox[1]) * 100}%`,
                      }}
                    >
                      <span className="pdf-studio__marquee-tag">
                        P{pNum} · {Math.round((liveDragBox[2] - liveDragBox[0]) * 100)}%×
                        {Math.round((liveDragBox[3] - liveDragBox[1]) * 100)}%
                      </span>
                    </div>
                  )}
                </div>
                <div className="pdf-studio__page-caption">
                  <span>{t('office.pdf.pageNumberLabel', { page: pNum })}</span>
                </div>
              </div>
            );
          })}
        </div>

        {/* Unified Right Citations Drawer (matching Excel & Word .office-studio__drawer) */}
        {showCitationsDrawer && (
          <aside className="office-studio__drawer" data-testid="pdf-citations-drawer">
            <div className="office-studio__drawer-header">
              <div className="office-studio__group text-xs font-semibold text-text-primary">
                <BookmarkCheck size={13} />
                <span>{t('office.pdf.citationsDrawerTitle')}</span>
                <span className="office-studio__count">{citations.length}</span>
              </div>
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                aria-label={t('common.close')}
                onClick={() => setShowCitationsDrawer(false)}
              >
                <X size={13} />
              </button>
            </div>

            <div className="office-studio__drawer-body">
              {citations.length === 0 ? (
                <div className="office-studio__empty">{t('office.pdf.noCitationsYet')}</div>
              ) : (
                citations.map((item) => {
                  const isChecked = selectedCitationIds.has(item.id);
                  return (
                    <div
                      key={item.id}
                      className="office-studio__card office-studio__card--clickable"
                      onClick={() => jumpToCitation(item)}
                    >
                      <div className="office-studio__card-head">
                        <label
                          className="office-studio__group cursor-pointer"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="checkbox"
                            checked={isChecked}
                            onChange={(e) => {
                              const checked = e.target.checked;
                              setSelectedCitationIds((prev) => {
                                const next = new Set(prev);
                                if (checked) next.add(item.id);
                                else next.delete(item.id);
                                return next;
                              });
                            }}
                          />
                          <span className="office-studio__badge">
                            P{item.page} · {item.kind === 'region' ? t('office.pdf.tagRegion') : t('office.pdf.tagText')}
                          </span>
                        </label>
                        <div className="office-studio__group">
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm"
                            onClick={(e) => {
                              e.stopPropagation();
                              const rect = e.currentTarget.getBoundingClientRect();
                              setAttachRegionImage(Boolean(item.kind === 'region' && item.isLikelyImageOnly));
                              setAskPopover({
                                x: Math.max(16, rect.left - 280),
                                y: Math.max(16, rect.top),
                                anchor: item,
                              });
                            }}
                          >
                            <MessageSquarePlus size={11} />
                            <span>{t('office.pdf.askAction')}</span>
                          </button>
                          <button
                            type="button"
                            className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                            title={t('common.delete')}
                            aria-label={t('common.delete')}
                            onClick={(e) => {
                              e.stopPropagation();
                              setCitations((prev) => prev.filter((c) => c.id !== item.id));
                              setSelectedCitationIds((prev) => {
                                const next = new Set(prev);
                                next.delete(item.id);
                                return next;
                              });
                            }}
                          >
                            <Trash2 size={11} />
                          </button>
                        </div>
                      </div>
                      {item.cropDataUrl && (
                        <img
                          src={item.cropDataUrl}
                          alt={formatPdfAnchorChip(item)}
                          className="pdf-studio__citation-thumb"
                        />
                      )}
                      {item.text ? (
                        <div className="pdf-studio__citation-excerpt">{item.text}</div>
                      ) : (
                        <div className="text-xs text-text-muted">
                          {item.box ? formatBoxPercent(item.box) : t('office.pdf.imageRegionNote')}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>

            {selectedCitationIds.size > 0 && (
              <div className="pdf-studio__drawer-footer">
                <span className="text-xs text-text-secondary">
                  {t('office.pdf.selectedCitationsCount', { count: selectedCitationIds.size })}
                </span>
                <button
                  type="button"
                  className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
                  onClick={handleBatchAskCitations}
                >
                  <Send size={11} />
                  <span>{t('office.pdf.askSelectedCitations')}</span>
                </button>
              </div>
            )}
          </aside>
        )}
      </div>

      {/* Unified Bottom Status Bar matching Excel & Word */}
      <div className="office-studio__footer">
        <div className="office-studio__group">
          <span>
            {t('office.pdf.footerStatus', { current: currentPage, total: meta.pageCount })}
          </span>
          {extractingRegion && (
            <span className="inline-flex items-center gap-1 text-text-link">
              <LoaderCircle className="animate-spin" size={11} />
              <span>{t('office.pdf.extractingRegion')}</span>
            </span>
          )}
        </div>
        <div className="office-studio__group">
          <span className="hidden sm:inline opacity-80">
            {mode === 'region' ? t('office.pdf.footerRegionHint') : t('office.pdf.footerTextHint')}
          </span>
          {report && !report.searchable && (
            <span className="office-studio__badge">{t('office.pdf.scannedBadge')}</span>
          )}
        </div>
      </div>

      {/* Unified Floating Action Pill on Text Selection or Region Box Selection (Portal) */}
      {floatSelection &&
        !askPopover &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="office-float-pill"
            style={{
              left: `${Math.max(16, Math.min(floatSelection.x, window.innerWidth - 260))}px`,
              top: `${Math.max(12, Math.min(floatSelection.y, window.innerHeight - 60))}px`,
            }}
            data-testid="pdf-float-cite-pill"
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
            }}
          >
            <button
              type="button"
              className="office-float-pill__trigger"
              data-testid="pdf-float-cite-ask"
              onClick={() => {
                setAttachRegionImage(
                  Boolean(floatSelection.anchor.kind === 'region' && floatSelection.anchor.isLikelyImageOnly),
                );
                setAskPopover(floatSelection);
                setFloatSelection(null);
              }}
            >
              <MessageSquarePlus size={14} />
              <span>{t('office.pdf.citeAndAsk')}</span>
            </button>
            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
              title={t('office.pdf.pinToCitations')}
              aria-label={t('office.pdf.pinToCitations')}
              onClick={() => {
                pinCitation(floatSelection.anchor);
                setShowCitationsDrawer(true);
                setFloatSelection(null);
              }}
            >
              <BookmarkPlus size={13} />
            </button>
            {floatSelection.anchor.text && (
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--icon office-studio__btn--ghost"
                title={t('common.copy')}
                aria-label={t('common.copy')}
                onClick={() => {
                  void writeClipboard(floatSelection.anchor.text).then((ok) => {
                    if (ok) toast.open({ content: t('office.pdf.copiedExcerptToast'), variant: 'success' });
                  });
                  setFloatSelection(null);
                }}
              >
                <Copy size={12} />
              </button>
            )}
          </div>,
          document.body,
        )}

      {/* Unified In-Place Ask Capsule (100% shared SelectionCommentPopover via Portal) */}
      {askPopover && (
        <SelectionCommentPopover
          anchor={{ x: askPopover.x, y: askPopover.y }}
          targetLabels={[formatPdfAnchorChip(askPopover.anchor)]}
          placeholderText={t('office.pdf.askCapsulePlaceholder', { page: askPopover.anchor.page })}
          submitTitle={t('office.pdf.sendCitationPrompt')}
          presets={askPresets}
          extraContent={
            askPopover.anchor.kind === 'region' && askPopover.anchor.cropDataUrl ? (
              <div className="pdf-studio__crop-bar">
                <img
                  src={askPopover.anchor.cropDataUrl}
                  alt={formatPdfAnchorChip(askPopover.anchor)}
                  className="pdf-studio__crop-thumb"
                />
                <div className="flex flex-col gap-0.5 min-w-0">
                  <label className="pdf-studio__crop-toggle">
                    <input
                      type="checkbox"
                      checked={attachRegionImage}
                      onChange={(e) => setAttachRegionImage(e.target.checked)}
                    />
                    <span>{t('office.pdf.attachRegionCropLabel')}</span>
                  </label>
                  <span className="pdf-studio__crop-hint">
                    {askPopover.anchor.isLikelyImageOnly
                      ? t('office.pdf.imageOnlyRegionHint')
                      : t('office.pdf.textRegionHint', { count: askPopover.anchor.text.length })}
                  </span>
                </div>
              </div>
            ) : undefined
          }
          submitting={false}
          testId="pdf-ai-cite-popover"
          onSubmit={(question) =>
            dispatchCitationsToChat([askPopover.anchor], question, attachRegionImage)
          }
          onClose={() => setAskPopover(null)}
        />
      )}
    </div>
  );
}
