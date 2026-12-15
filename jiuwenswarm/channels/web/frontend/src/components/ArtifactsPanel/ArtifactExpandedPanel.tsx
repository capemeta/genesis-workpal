import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  BookOpen,
  ChevronDown,
  Copy,
  Download,
  ExternalLink,
  Eye,
  FileText,
  FolderOpen,
  Maximize2,
  Minimize2,
  Pencil,
  RefreshCw,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useSessionArtifacts, ArtifactList } from '.';
import { FileIcon } from '../FileIcon';
import { FilePreview } from './FilePreview';
import { resolvePreviewableArtifact } from './artifactPreviewRegistry';
import { artifactTextPreviewUrl, decodeTextBytes, previewKind } from './filePreviewModel';
import { gatewayFetch } from '../../services/gatewayFetch';
import { writeClipboard } from '../../utils/writeClipboard';
import { toast } from '../ui/Toast/toastStore';
import {
  canUseLocalFileActions,
  downloadArtifactFile,
  openArtifactLocally,
  revealArtifactInFolder,
} from '../../genesis/office/localFileActions';
import {
  clearLiveStudioCache,
  hasUnsavedLiveStudioChanges,
  XlsxStudioWorkspace,
} from '../../genesis/office/studio/XlsxStudioWorkspace';
import {
  clearLiveDocxStudioCache,
  DocxStudioWorkspace,
  hasUnsavedLiveDocxChanges,
} from '../../genesis/office/studio/DocxStudioWorkspace';
import {
  clearLivePdfStudyCache,
  PdfStudyWorkspace,
} from '../../genesis/office/studio/PdfStudyWorkspace';
import {
  clearLivePptxStudioCache,
  hasUnsavedLivePptxChanges,
  PptxStudioWorkspace,
} from '../../genesis/office/studio/PptxStudioWorkspace';
import BackIcon from '../../assets/work-mode/back.svg?react';
import ArrowLeftIcon from '../../assets/work-mode/arrow-left.svg?react';
import ArrowRightIcon from '../../assets/work-mode/arrow-right.svg?react';
import '../../genesis/office/ArtifactWorkspace.css';

const COPYABLE_TEXT_KINDS = new Set(['markdown', 'text', 'code', 'json', 'jsonl']);

export function ArtifactExpandedPanel({
  selectedArtifactId,
  onSelectArtifact,
}: {
  selectedArtifactId?: string;
  onSelectArtifact: (artifactId: string) => void;
}) {
  const { t } = useTranslation();
  const artifacts = useSessionArtifacts();
  // 素材（session assets）不一定在消息产物里：只有走过 send_file_to_user 的才会进
  // buildArtifacts。点素材时先把它登记进 registry，这里查不到列表就回退查 registry，
  // 素材于是也能像产物一样打开预览。prev/next 只在命中列表时可用，避免跳到不相关的产物。
  const listedArtifact = artifacts.find(a => a.id === selectedArtifactId) ?? null;
  const selectedArtifact = listedArtifact ?? resolvePreviewableArtifact(selectedArtifactId);
  const selectedIndex = listedArtifact ? artifacts.findIndex(a => a.id === listedArtifact.id) : -1;
  const hasPrev = selectedIndex > 0;
  const hasNext = Boolean(listedArtifact) && selectedIndex < artifacts.length - 1;
  const [, setInvalidPresentationIds] = useState<Set<string>>(() => new Set());
  const [moreOpen, setMoreOpen] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [editMode, setEditMode] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [editorReloadSignal, setEditorReloadSignal] = useState(0);
  const moreMenuRef = useRef<HTMLDivElement>(null);

  const handlePresentationStructureInvalidChange = useCallback((artifactId: string, invalid: boolean) => {
    setInvalidPresentationIds(current => {
      if (current.has(artifactId) === invalid) return current;
      const next = new Set(current);
      if (invalid) next.add(artifactId);
      else next.delete(artifactId);
      return next;
    });
  }, []);

  // Reset transient toolbar overlays when switching active artifact.
  useEffect(() => {
    setMoreOpen(false);
    setEditMode(false);
    setRefreshTick(0);
    setEditorReloadSignal(0);
    clearLiveStudioCache();
    clearLivePdfStudyCache();
    clearLivePptxStudioCache();
  }, [selectedArtifact?.id]);

  // Close more menu on outside pointerdown.
  useEffect(() => {
    if (!moreOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (!moreMenuRef.current?.contains(event.target as Node)) {
        setMoreOpen(false);
      }
    };
    document.addEventListener('pointerdown', handlePointerDown);
    return () => document.removeEventListener('pointerdown', handlePointerDown);
  }, [moreOpen]);

  // Escape closes fullscreen modal or dropdown cleanly.
  useEffect(() => {
    if (!fullscreen && !moreOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      if (moreOpen) {
        setMoreOpen(false);
      } else if (fullscreen) {
        setFullscreen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [fullscreen, moreOpen]);

  const localActionsAvailable = useMemo(
    () => canUseLocalFileActions(selectedArtifact),
    [selectedArtifact],
  );

  const isTextCopyable = useMemo(() => {
    if (!selectedArtifact) return false;
    return COPYABLE_TEXT_KINDS.has(previewKind(selectedArtifact));
  }, [selectedArtifact]);

  const resolvedOfficeTarget = useMemo<{
    path: string;
    source: 'workspace' | 'library' | 'artifact';
    format: 'xlsx' | 'docx' | 'pptx' | 'pdf';
  } | null>(() => {
    if (!selectedArtifact) return null;
    const isXlsxName = /\.xlsx$/i.test(selectedArtifact.name) || /\.xlsx$/i.test(selectedArtifact.path ?? '');
    const isDocxName = /\.docx$/i.test(selectedArtifact.name) || /\.docx$/i.test(selectedArtifact.path ?? '');
    const isPptxName = /\.pptx$/i.test(selectedArtifact.name) || /\.pptx$/i.test(selectedArtifact.path ?? '');
    const isPdfName = /\.pdf$/i.test(selectedArtifact.name) || /\.pdf$/i.test(selectedArtifact.path ?? '');
    if (!isXlsxName && !isDocxName && !isPptxName && !isPdfName) return null;
    const format: 'xlsx' | 'docx' | 'pptx' | 'pdf' = isDocxName
      ? 'docx'
      : isPptxName
        ? 'pptx'
        : isPdfName
          ? 'pdf'
          : 'xlsx';
    if (selectedArtifact.path) {
      return { path: selectedArtifact.path, source: 'artifact', format };
    }
    if (selectedArtifact.downloadUrl) {
      try {
        const u = new URL(selectedArtifact.downloadUrl, window.location.origin);
        const qp = u.searchParams.get('path');
        const qs = u.searchParams.get('source');
        if (qp) {
          const src = qs === 'library' ? 'library' : 'artifact';
          return { path: qp, source: src, format };
        }
      } catch {
        return null;
      }
    }
    return null;
  }, [selectedArtifact]);

  const isOfficeEditable = Boolean(resolvedOfficeTarget);

  // Use live on-disk .xlsx/.docx stream instead of send_file_to_user's frozen staged snapshot token
  // so Preview & Save As immediately reflect online edits, version restores, and external edits.
  const liveOfficeRawUrl = useMemo(() => {
    if (!resolvedOfficeTarget) return null;
    return `/api/genesis/office/raw?path=${encodeURIComponent(resolvedOfficeTarget.path)}&source=${encodeURIComponent(resolvedOfficeTarget.source)}&v=${refreshTick}`;
  }, [resolvedOfficeTarget, refreshTick]);

  const handleDownload = useCallback(async () => {
    if (!selectedArtifact) return;
    const target = liveOfficeRawUrl ? { ...selectedArtifact, downloadUrl: liveOfficeRawUrl } : selectedArtifact;
    const outcome = await downloadArtifactFile(target);
    if (outcome === 'failed') {
      toast.open({ content: t('artifacts.downloadFailed', { name: selectedArtifact.name }), variant: 'error' });
    }
  }, [selectedArtifact, liveOfficeRawUrl, t]);

  const handleOpenLocal = useCallback(async () => {
    if (!selectedArtifact) return;
    const result = await openArtifactLocally(selectedArtifact);
    if (result.ok) {
      toast.open({ content: t('artifacts.office.openedLocally', { name: selectedArtifact.name }), variant: 'success' });
    } else if (result.error === 'executable_blocked') {
      toast.open({ content: t('artifacts.office.openBlockedExecutable'), variant: 'warning' });
    } else {
      toast.open({ content: t('artifacts.office.openLocalFailed'), variant: 'error' });
    }
  }, [selectedArtifact, t]);

  const handleRevealInFolder = useCallback(async () => {
    if (!selectedArtifact) return;
    const result = await revealArtifactInFolder(selectedArtifact);
    if (!result.ok) {
      toast.open({ content: t('artifacts.office.revealFailed'), variant: 'error' });
    }
  }, [selectedArtifact, t]);

  const handleCopyPath = useCallback(async () => {
    if (!selectedArtifact?.path) return;
    setMoreOpen(false);
    const copied = await writeClipboard(selectedArtifact.path);
    if (copied) {
      toast.open({ content: t('artifacts.office.pathCopied'), variant: 'success' });
    }
  }, [selectedArtifact, t]);

  const handleCopyContent = useCallback(async () => {
    if (!selectedArtifact) return;
    setMoreOpen(false);
    const url = artifactTextPreviewUrl(selectedArtifact, window.location.origin);
    if (!url) {
      toast.open({ content: t('artifacts.office.copyContentFailed'), variant: 'error' });
      return;
    }
    try {
      const response = await gatewayFetch(url, { cache: 'no-store' });
      if (!response.ok) throw new Error('fetch_failed');
      const content = decodeTextBytes(await response.arrayBuffer());
      const copied = await writeClipboard(content);
      if (copied) {
        toast.open({ content: t('artifacts.office.contentCopied'), variant: 'success' });
      }
    } catch {
      toast.open({ content: t('artifacts.office.copyContentFailed'), variant: 'error' });
    }
  }, [selectedArtifact, t]);

  const handleReloadLatest = useCallback(() => {
    setMoreOpen(false);
    setRefreshTick(n => n + 1);
    if (editMode && resolvedOfficeTarget) {
      setEditorReloadSignal(n => n + 1);
    }
    toast.open({ content: t('office.studio.reloadedLatest'), variant: 'info' });
  }, [editMode, resolvedOfficeTarget, t]);

  const renderPreviewWorkspace = (isModal: boolean) => {
    if (!selectedArtifact) return null;
    const canDownload = Boolean(selectedArtifact.downloadUrl || selectedArtifact.path);
    const previewKey = `${selectedArtifact.id}:${selectedArtifact.downloadUrl ?? selectedArtifact.path ?? ''}:${refreshTick}`;

    return (
      <>
        <div
          className="office-artifact-toolbar shrink-0"
          data-testid={isModal ? 'artifact-fullscreen-toolbar' : 'artifact-preview-toolbar'}
        >
          <div className="office-artifact-toolbar__left">
            {!isModal ? (
              <button
                type="button"
                className="office-artifact-icon-btn shrink-0"
                data-testid="artifact-back"
                title={t('artifacts.office.backToList')}
                aria-label={t('artifacts.office.backToList')}
                onClick={() => onSelectArtifact('')}
              >
                <BackIcon width={15} height={15} />
              </button>
            ) : null}
            {!isModal ? <div className="office-artifact-toolbar__divider" /> : null}
            <div className="office-artifact-toolbar__title" data-testid={isModal ? undefined : 'artifact-preview-name'}>
              <FileIcon fileName={selectedArtifact.name} size={16} className="shrink-0" />
              <span className="office-artifact-toolbar__name" title={selectedArtifact.path || selectedArtifact.name}>
                {selectedArtifact.name}
              </span>
            </div>
          </div>

          <div className="office-artifact-toolbar__actions">
            {isOfficeEditable && (
              <div className="office-mode-segment" role="group" aria-label={t('office.studio.modeSwitcher')}>
                <button
                  type="button"
                  className={`office-mode-segment__btn${!editMode ? ' office-mode-segment__btn--active' : ''}`}
                  data-testid={isModal ? 'artifact-fullscreen-mode-preview' : 'artifact-mode-preview'}
                  onClick={() => {
                    if (editMode && resolvedOfficeTarget && resolvedOfficeTarget.format !== 'pdf') {
                      const dirty =
                        resolvedOfficeTarget.format === 'docx'
                          ? hasUnsavedLiveDocxChanges(resolvedOfficeTarget.path, resolvedOfficeTarget.source)
                          : resolvedOfficeTarget.format === 'pptx'
                            ? hasUnsavedLivePptxChanges(resolvedOfficeTarget.path, resolvedOfficeTarget.source)
                            : hasUnsavedLiveStudioChanges(resolvedOfficeTarget.path, resolvedOfficeTarget.source);
                      if (dirty) {
                        toast.open({ content: t('office.studio.previewShowsLastSavedHint'), variant: 'info' });
                      }
                    }
                    setEditMode(false);
                  }}
                >
                  <Eye size={12} />
                  <span>{t('office.studio.modePreview')}</span>
                </button>
                <button
                  type="button"
                  className={`office-mode-segment__btn${editMode ? ' office-mode-segment__btn--active' : ''}`}
                  data-testid={isModal ? 'artifact-fullscreen-mode-edit' : 'artifact-mode-edit'}
                  onClick={() => setEditMode(true)}
                >
                  {resolvedOfficeTarget?.format === 'pdf' ? <BookOpen size={12} /> : <Pencil size={12} />}
                  <span>
                    {resolvedOfficeTarget?.format === 'pdf' ? t('office.pdf.modeStudy') : t('office.studio.modeEdit')}
                  </span>
                </button>
              </div>
            )}

            {/* Unified QwenWork-style "Open ▾" split button grouping open/reveal/download/more cleanly */}
            <div className="office-open-split" ref={isModal ? undefined : moreMenuRef}>
              <button
                type="button"
                className="office-open-split__main"
                data-testid={isModal ? 'artifact-fullscreen-open-local' : 'artifact-open-local'}
                title={localActionsAvailable ? t('artifacts.office.openLocally') : t('artifacts.download')}
                disabled={!localActionsAvailable && !canDownload}
                onClick={() => {
                  setMoreOpen(false);
                  if (localActionsAvailable) {
                    void handleOpenLocal();
                  } else {
                    void handleDownload();
                  }
                }}
              >
                <FileIcon fileName={selectedArtifact.name} size={14} className="shrink-0" />
                <span>{localActionsAvailable ? t('office.studio.openAction') : t('artifacts.download')}</span>
              </button>
              <button
                type="button"
                className="office-open-split__caret"
                data-testid={isModal ? 'artifact-fullscreen-more' : 'artifact-more-actions'}
                title={t('artifacts.office.moreActions')}
                aria-label={t('artifacts.office.moreActions')}
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(open => !open)}
              >
                <ChevronDown size={13} />
              </button>

              {moreOpen && (
                <div className="office-open-split__menu" role="menu" data-testid="artifact-more-menu">
                  {localActionsAvailable && (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        className="office-open-split__item"
                        onClick={() => {
                          setMoreOpen(false);
                          void handleOpenLocal();
                        }}
                      >
                        <ExternalLink size={14} />
                        <span>{t('office.studio.openWithDefaultApp')}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="office-open-split__item"
                        data-testid={isModal ? 'artifact-fullscreen-reveal' : 'artifact-reveal-folder'}
                        onClick={() => {
                          setMoreOpen(false);
                          void handleRevealInFolder();
                        }}
                      >
                        <FolderOpen size={14} />
                        <span>{t('artifacts.office.openFolder')}</span>
                      </button>
                    </>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    className="office-open-split__item"
                    data-testid={isModal ? 'artifact-fullscreen-download' : 'artifact-download'}
                    disabled={!canDownload}
                    onClick={() => {
                      setMoreOpen(false);
                      void handleDownload();
                    }}
                  >
                    <Download size={14} />
                    <span>{t('office.studio.saveAsDownload')}</span>
                  </button>
                  <div className="office-open-split__sep" />
                  {selectedArtifact.path && (
                    <button
                      type="button"
                      role="menuitem"
                      className="office-open-split__item"
                      onClick={() => void handleCopyPath()}
                    >
                      <Copy size={14} />
                      <span>{t('artifacts.office.copyPath')}</span>
                    </button>
                  )}
                  {isTextCopyable && (
                    <button
                      type="button"
                      role="menuitem"
                      className="office-open-split__item"
                      onClick={() => void handleCopyContent()}
                    >
                      <FileText size={14} />
                      <span>{t('artifacts.office.copyContent')}</span>
                    </button>
                  )}
                  {(hasPrev || hasNext) && <div className="office-open-split__sep" />}
                  {hasPrev && (
                    <button
                      type="button"
                      role="menuitem"
                      className="office-open-split__item"
                      onClick={() => {
                        setMoreOpen(false);
                        onSelectArtifact(artifacts[selectedIndex - 1].id);
                      }}
                    >
                      <ArrowLeftIcon width={14} height={14} />
                      <span>{t('artifacts.office.prevArtifact')}</span>
                    </button>
                  )}
                  {hasNext && (
                    <button
                      type="button"
                      role="menuitem"
                      className="office-open-split__item"
                      onClick={() => {
                        setMoreOpen(false);
                        onSelectArtifact(artifacts[selectedIndex + 1].id);
                      }}
                    >
                      <ArrowRightIcon width={14} height={14} />
                      <span>{t('artifacts.office.nextArtifact')}</span>
                    </button>
                  )}
                </div>
              )}
            </div>

            <button
              type="button"
              className="office-artifact-icon-btn"
              data-testid={isModal ? 'artifact-fullscreen-reload' : 'artifact-reload'}
              title={t('office.studio.reloadFileTooltip')}
              aria-label={t('office.studio.reloadFileTooltip')}
              onClick={handleReloadLatest}
            >
              <RefreshCw size={14} />
            </button>

            <button
              type="button"
              className="office-artifact-icon-btn"
              data-testid={isModal ? 'artifact-exit-fullscreen' : 'artifact-enter-fullscreen'}
              title={isModal ? t('artifacts.office.exitFullscreen') : t('artifacts.office.fullscreen')}
              aria-label={isModal ? t('artifacts.office.exitFullscreen') : t('artifacts.office.fullscreen')}
              onClick={() => setFullscreen(v => !v)}
            >
              {isModal ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
            </button>

            {!isModal && (
              <>
                <div className="office-artifact-toolbar__divider" />
                <button
                  type="button"
                  className="office-artifact-icon-btn shrink-0"
                  data-testid="artifact-prev"
                  title={t('artifacts.office.prevArtifact')}
                  aria-label={t('artifacts.office.prevArtifact')}
                  disabled={!hasPrev}
                  onClick={() => hasPrev && onSelectArtifact(artifacts[selectedIndex - 1].id)}
                >
                  <ArrowLeftIcon width={15} height={15} />
                </button>
                <button
                  type="button"
                  className="office-artifact-icon-btn shrink-0"
                  data-testid="artifact-next"
                  title={t('artifacts.office.nextArtifact')}
                  aria-label={t('artifacts.office.nextArtifact')}
                  disabled={!hasNext}
                  onClick={() => hasNext && onSelectArtifact(artifacts[selectedIndex + 1].id)}
                >
                  <ArrowRightIcon width={15} height={15} />
                </button>
              </>
            )}
          </div>
        </div>

        <div
          className={isModal ? 'office-artifact-fullscreen-body' : 'min-h-0 flex-1 overflow-hidden bg-transparent p-3'}
          data-testid={isModal ? 'artifact-fullscreen-surface' : 'artifact-preview-surface'}
        >
          {editMode && resolvedOfficeTarget ? (
            !isModal && fullscreen ? (
              <div className="flex h-full min-h-[240px] items-center justify-center p-6 text-sm text-text-muted">
                {t('office.studio.editingInFullscreenNotice')}
              </div>
            ) : resolvedOfficeTarget.format === 'pdf' ? (
              <PdfStudyWorkspace
                key={`study:${selectedArtifact.id}:${resolvedOfficeTarget.source}:${resolvedOfficeTarget.path}`}
                artifactName={selectedArtifact.name}
                artifactPath={resolvedOfficeTarget.path}
                source={resolvedOfficeTarget.source}
                isFullscreen={isModal}
                reloadSignal={editorReloadSignal}
                onFallbackToPreview={() => {
                  clearLivePdfStudyCache(resolvedOfficeTarget.path, resolvedOfficeTarget.source);
                  setEditMode(false);
                }}
              />
            ) : resolvedOfficeTarget.format === 'pptx' ? (
              <PptxStudioWorkspace
                key={`edit:${selectedArtifact.id}:${resolvedOfficeTarget.source}:${resolvedOfficeTarget.path}`}
                artifactName={selectedArtifact.name}
                artifactPath={resolvedOfficeTarget.path}
                source={resolvedOfficeTarget.source}
                isFullscreen={isModal}
                reloadSignal={editorReloadSignal}
                onFallbackToPreview={() => {
                  clearLivePptxStudioCache(resolvedOfficeTarget.path, resolvedOfficeTarget.source);
                  setEditMode(false);
                }}
                onSaved={() => setRefreshTick((n) => n + 1)}
              />
            ) : resolvedOfficeTarget.format === 'docx' ? (
              <DocxStudioWorkspace
                key={`edit:${selectedArtifact.id}:${resolvedOfficeTarget.source}:${resolvedOfficeTarget.path}`}
                artifactName={selectedArtifact.name}
                artifactPath={resolvedOfficeTarget.path}
                source={resolvedOfficeTarget.source}
                isFullscreen={isModal}
                reloadSignal={editorReloadSignal}
                onFallbackToPreview={() => {
                  clearLiveDocxStudioCache(resolvedOfficeTarget.path, resolvedOfficeTarget.source);
                  setEditMode(false);
                }}
                onSaved={() => setRefreshTick((n) => n + 1)}
              />
            ) : (
              <XlsxStudioWorkspace
                key={`edit:${selectedArtifact.id}:${resolvedOfficeTarget.source}:${resolvedOfficeTarget.path}`}
                artifactName={selectedArtifact.name}
                artifactPath={resolvedOfficeTarget.path}
                source={resolvedOfficeTarget.source}
                isFullscreen={isModal}
                reloadSignal={editorReloadSignal}
                onFallbackToPreview={() => {
                  clearLiveStudioCache(resolvedOfficeTarget.path, resolvedOfficeTarget.source);
                  setEditMode(false);
                }}
                onSaved={() => setRefreshTick((n) => n + 1)}
              />
            )
          ) : (
            <FilePreview
              key={previewKey}
              artifact={
                liveOfficeRawUrl
                  ? { ...selectedArtifact, downloadUrl: liveOfficeRawUrl }
                  : selectedArtifact
              }
              onPresentationStructureInvalidChange={handlePresentationStructureInvalidChange}
            />
          )}
        </div>
      </>
    );
  };

  if (selectedArtifact) {
    return (
      <>
        <div data-variant="artifacts-preview" className="flex min-w-0 flex-1 flex-col overflow-hidden">
          {renderPreviewWorkspace(false)}
        </div>
        {fullscreen &&
          createPortal(
            <div
              className="office-artifact-fullscreen-backdrop"
              role="dialog"
              aria-modal="true"
              aria-label={selectedArtifact.name}
              data-testid="artifact-fullscreen-modal"
              onClick={event => {
                if (event.target === event.currentTarget) setFullscreen(false);
              }}
            >
              <div className="office-artifact-fullscreen-shell">{renderPreviewWorkspace(true)}</div>
            </div>,
            document.body,
          )}
      </>
    );
  }

  return (
    <div data-variant="artifacts" className="flex min-w-0 flex-1 flex-col overflow-hidden px-6 pb-6">
      <div className="flex h-8 items-center justify-between gap-3 my-6">
        <h2 className="text-sm font-semibold leading-5 text-text-strong" data-testid="tool-panel-artifacts-title">
          {t('artifacts.title')}
        </h2>
      </div>
      {/* 负 margin 让滚动容器延伸到面板右缘，滚动条贴到最右侧；pr-6 保持列表内容与滚动条之间原有的右侧间距 */}
      <ArtifactList selectedArtifactId={selectedArtifactId} onSelectArtifact={onSelectArtifact} className="-mr-6 flex-1 pr-6" />
    </div>
  );
}
