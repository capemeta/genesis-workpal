import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  BookOpen,
  Check,
  ChevronDown,
  Columns2,
  Download,
  ExternalLink,
  Eye,
  FolderOpen,
  Maximize2,
  MessageSquarePlus,
  Minimize2,
  Pencil,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Star,
  Tag,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FilePreview, type PreviewArtifact } from '../../components/ArtifactsPanel/FilePreview';
import { MarkdownRenderer } from '../../components/MarkdownRenderer';
import { toast } from '../../components/ui/Toast/toastStore';
import { downloadArtifactFile } from '../office/localFileActions';
import {
  clearLiveStudioCache,
  hasUnsavedLiveStudioChanges,
  XlsxStudioWorkspace,
} from '../office/studio/XlsxStudioWorkspace';
import {
  clearLiveDocxStudioCache,
  DocxStudioWorkspace,
  hasUnsavedLiveDocxChanges,
} from '../office/studio/DocxStudioWorkspace';
import {
  clearLivePdfStudyCache,
  PdfStudyWorkspace,
} from '../office/studio/PdfStudyWorkspace';
import {
  clearLivePptxStudioCache,
  hasUnsavedLivePptxChanges,
  PptxStudioWorkspace,
} from '../office/studio/PptxStudioWorkspace';
import { FileTypeBadge } from './FileTypeBadge';
import { getCategoryLabel, tLib } from './i18n';
import {
  buildRawFileUrl,
  fetchLibraryTextContent,
  formatFileSize,
  formatRelativeTime,
  revealLibraryEntry,
  saveLibraryTextContent,
  type EditableLibraryCategory,
  type LibraryItem,
} from './libraryApi';
import { dispatchOpenSourceSession } from './libraryChatBridge';

interface LibraryPreviewPaneProps {
  lang: string;
  item: LibraryItem;
  siblings: LibraryItem[];
  onClose: () => void;
  onSelectSibling: (item: LibraryItem) => void;
  onToggleFavorite: (item: LibraryItem) => void;
  onAddToChat: (items: LibraryItem[], mode: 'current' | 'new', promptPrefix?: string) => void;
  onArchiveArtifact?: (item: LibraryItem) => void;
  onContentSaved?: (updated: LibraryItem) => void;
  onChangeCategory?: (item: LibraryItem, nextCategory: EditableLibraryCategory | null) => void;
  initialOfficeEdit?: boolean;
}

const EDITABLE_CATEGORIES: EditableLibraryCategory[] = [
  'document',
  'sheet_slide',
  'media_web',
  'code',
  'other',
];

type EditorMode = 'read' | 'edit' | 'split';

export function LibraryPreviewPane({
  lang,
  item,
  siblings,
  onClose,
  onSelectSibling,
  onToggleFavorite,
  onAddToChat,
  onArchiveArtifact,
  onContentSaved,
  onChangeCategory,
  initialOfficeEdit = false,
}: LibraryPreviewPaneProps) {
  const { t } = useTranslation();
  const [editorMode, setEditorMode] = useState<EditorMode>('read');
  const [xlsxEditMode, setXlsxEditMode] = useState(initialOfficeEdit);
  const [draftContent, setDraftContent] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [loadingText, setLoadingText] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveTick, setSaveTick] = useState(0);
  const [xlsxReloadSignal, setXlsxReloadSignal] = useState(0);
  const [fullscreen, setFullscreen] = useState(false);
  const [aiMenuOpen, setAiMenuOpen] = useState(false);
  const [categoryMenuOpen, setCategoryMenuOpen] = useState(false);

  const fileSiblings = useMemo(() => siblings.filter((s) => !s.is_dir), [siblings]);
  const isDirty = editorMode !== 'read' && draftContent !== savedContent;
  const isMarkdown = item.file_type === 'markdown';
  const canEdit = item.source === 'library' && item.editable;
  const canEditXlsx =
    !item.is_dir &&
    /\.xlsx$/i.test(item.name) &&
    (item.source === 'library' || item.source === 'artifact');
  const canEditDocx =
    !item.is_dir &&
    /\.docx$/i.test(item.name) &&
    (item.source === 'library' || item.source === 'artifact');
  const canEditPptx =
    !item.is_dir &&
    /\.pptx$/i.test(item.name) &&
    (item.source === 'library' || item.source === 'artifact');
  const canStudyPdf =
    !item.is_dir &&
    /\.pdf$/i.test(item.name) &&
    (item.source === 'library' || item.source === 'artifact');
  const canEditOffice = canEditXlsx || canEditDocx || canEditPptx || canStudyPdf;

  // Reset editor state whenever active item changes.
  useEffect(() => {
    setEditorMode('read');
    setXlsxEditMode(Boolean(initialOfficeEdit && (canEditXlsx || canEditDocx || canEditPptx)));
    setDraftContent('');
    setSavedContent('');
    setXlsxReloadSignal(0);
    setAiMenuOpen(false);
    setCategoryMenuOpen(false);
    clearLiveStudioCache();
    clearLiveDocxStudioCache(item.path, item.source === 'library' ? 'library' : 'artifact');
    clearLivePptxStudioCache(item.path, item.source === 'library' ? 'library' : 'artifact');
    clearLivePdfStudyCache(item.path, item.source === 'library' ? 'library' : 'artifact');
  }, [item.key, initialOfficeEdit, canEditXlsx, canEditDocx, canEditPptx]);

  // Load text content when entering edit/split mode.
  useEffect(() => {
    if (editorMode === 'read' || !canEdit) return;
    let cancelled = false;
    setLoadingText(true);
    fetchLibraryTextContent(item.source, item.path)
      .then((res) => {
        if (cancelled) return;
        setDraftContent(res.content);
        setSavedContent(res.content);
      })
      .catch(() => {
        // Keep empty draft on failure.
      })
      .finally(() => {
        if (!cancelled) setLoadingText(false);
      });
    return () => {
      cancelled = true;
    };
  }, [editorMode, canEdit, item.source, item.path]);

  const handleSave = useCallback(async () => {
    if (!canEdit || saving || draftContent === savedContent) return;
    setSaving(true);
    try {
      const res = await saveLibraryTextContent(item.path, draftContent);
      setSavedContent(draftContent);
      setSaveTick((n) => n + 1);
      onContentSaved?.(res.item);
    } finally {
      setSaving(false);
    }
  }, [canEdit, saving, draftContent, savedContent, item.path, onContentSaved]);

  // Keyboard navigation: Escape to return, Up/Down to switch sibling files (when not typing), Ctrl+S to save.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        if (editorMode !== 'read' && canEdit) {
          e.preventDefault();
          void handleSave();
        }
        return;
      }
      const tag = (document.activeElement?.tagName || '').toLowerCase();
      const typing = tag === 'textarea' || tag === 'input';
      if (e.key === 'Escape') {
        if (fullscreen) {
          setFullscreen(false);
        } else if (xlsxEditMode) {
          setXlsxEditMode(false);
        } else if (editorMode !== 'read') {
          setEditorMode('read');
        } else {
          onClose();
        }
        return;
      }
      if (typing || xlsxEditMode) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        const idx = fileSiblings.findIndex((s) => s.key === item.key);
        if (idx < 0 || fileSiblings.length <= 1) return;
        e.preventDefault();
        const nextIdx =
          e.key === 'ArrowDown'
            ? (idx + 1) % fileSiblings.length
            : (idx - 1 + fileSiblings.length) % fileSiblings.length;
        onSelectSibling(fileSiblings[nextIdx]);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [editorMode, xlsxEditMode, canEdit, fullscreen, fileSiblings, item.key, handleSave, onClose, onSelectSibling]);

  const previewArtifact: PreviewArtifact = useMemo(() => {
    // Append saveTick to cache-bust FilePreview immediately after inline Markdown save.
    const rawUrl = buildRawFileUrl(item.source, item.path);
    const cacheBusted = saveTick > 0 ? `${rawUrl}&v=${saveTick}` : rawUrl;
    return {
      id: item.key,
      name: item.name,
      mimeType: item.mime_type,
      downloadUrl: cacheBusted,
      size: item.size,
    };
  }, [item.key, item.name, item.mime_type, item.source, item.path, item.size, saveTick]);

  const handleReload = useCallback(() => {
    setSaveTick((n) => n + 1);
    if (canEditOffice && xlsxEditMode) {
      setXlsxReloadSignal((n) => n + 1);
    }
    toast.open({ content: t('office.studio.reloadedLatest'), variant: 'info' });
  }, [canEditOffice, xlsxEditMode, t]);

  const handleDownload = () => {
    void downloadArtifactFile({
      name: item.name,
      path: item.path,
      downloadUrl: buildRawFileUrl(item.source, item.path, true),
    });
  };

  const handleReveal = () => {
    void revealLibraryEntry(item.source, item.path).catch(() => {});
  };

  const triggerAiAction = (promptKey: 'aiPromptSummarize' | 'aiPromptRewrite' | 'aiPromptChart' | 'aiPromptAsk') => {
    setAiMenuOpen(false);
    onAddToChat([item], 'new', tLib(promptKey, lang));
  };

  return (
    <div
      className={`gl-preview-shell${fullscreen ? ' is-fullscreen' : ''}`}
      onClick={() => {
        setAiMenuOpen(false);
        setCategoryMenuOpen(false);
      }}
    >
      {!fullscreen && (
        <aside className="gl-sibling-rail">
          <div className="gl-sibling-rail-header">
            <button type="button" className="gl-back-btn" onClick={onClose}>
              <ArrowLeft size={15} />
              <span>{tLib('backToList', lang)}</span>
            </button>
          </div>
          <div className="gl-sibling-rail-caption">
            {tLib('siblingFiles', lang, { count: fileSiblings.length })}
          </div>
          <div className="gl-sibling-rail-list">
            {fileSiblings.map((sib) => (
              <button
                key={sib.key}
                type="button"
                className={`gl-sibling-item${sib.key === item.key ? ' is-active' : ''}`}
                onClick={() => onSelectSibling(sib)}
              >
                <FileTypeBadge fileType={sib.file_type} name={sib.name} size="sm" />
                <span className="gl-sibling-item-name" title={sib.name}>
                  {sib.name}
                </span>
              </button>
            ))}
          </div>
        </aside>
      )}

      <section className="gl-preview-stage">
        <header className="gl-preview-toolbar">
          <div className="gl-preview-title-block">
            {fullscreen && (
              <button type="button" className="gl-icon-btn" onClick={() => setFullscreen(false)} title={tLib('exitFullscreen', lang)}>
                <ArrowLeft size={16} />
              </button>
            )}
            <FileTypeBadge fileType={item.file_type} name={item.name} size="sm" />
            <div className="gl-preview-title-meta">
              <div className="gl-preview-filename" title={item.name}>
                {item.name}
              </div>
              <div className="gl-preview-subpath">
                {item.source === 'library' ? `${tLib('myFiles', lang)} / ${item.path}` : item.source_session_title || tLib('taskArtifacts', lang)}
              </div>
            </div>
          </div>

          <div className="gl-preview-actions">
            {canEditOffice && (
              <div className="gl-segmented" role="group" aria-label={t('office.studio.modeSwitcher')}>
                <button
                  type="button"
                  className={`gl-segmented-btn${!xlsxEditMode ? ' is-active' : ''}`}
                  data-testid="library-xlsx-mode-preview"
                  onClick={() => {
                    const src = item.source === 'library' ? 'library' : 'artifact';
                    const dirty = canStudyPdf
                      ? false
                      : canEditDocx
                        ? hasUnsavedLiveDocxChanges(item.path, src)
                        : canEditPptx
                          ? hasUnsavedLivePptxChanges(item.path, src)
                          : hasUnsavedLiveStudioChanges(item.path, src);
                    if (xlsxEditMode && dirty) {
                      toast.open({ content: t('office.studio.previewShowsLastSavedHint'), variant: 'info' });
                    }
                    setXlsxEditMode(false);
                  }}
                >
                  <Eye size={13} />
                  <span>{t('office.studio.modePreview')}</span>
                </button>
                <button
                  type="button"
                  className={`gl-segmented-btn${xlsxEditMode ? ' is-active' : ''}`}
                  data-testid="library-xlsx-mode-edit"
                  onClick={() => setXlsxEditMode(true)}
                >
                  {canStudyPdf ? <BookOpen size={13} /> : <Pencil size={13} />}
                  <span>{canStudyPdf ? t('office.pdf.modeStudy') : t('office.studio.modeEdit')}</span>
                </button>
              </div>
            )}

            {canEdit && (
              <div className="gl-segmented">
                <button
                  type="button"
                  className={`gl-segmented-btn${editorMode === 'read' ? ' is-active' : ''}`}
                  onClick={() => setEditorMode('read')}
                >
                  <Eye size={13} />
                  <span>{tLib('readMode', lang)}</span>
                </button>
                <button
                  type="button"
                  className={`gl-segmented-btn${editorMode === 'edit' ? ' is-active' : ''}`}
                  onClick={() => setEditorMode('edit')}
                >
                  <Pencil size={13} />
                  <span>{tLib('editMode', lang)}</span>
                </button>
                {isMarkdown && (
                  <button
                    type="button"
                    className={`gl-segmented-btn${editorMode === 'split' ? ' is-active' : ''}`}
                    onClick={() => setEditorMode('split')}
                  >
                    <Columns2 size={13} />
                    <span>{tLib('splitMode', lang)}</span>
                  </button>
                )}
              </div>
            )}

            {canEdit && editorMode !== 'read' && (
              <button
                type="button"
                className={`gl-secondary-btn${isDirty ? ' gl-secondary-btn--accent' : ''}`}
                disabled={!isDirty || saving}
                onClick={() => void handleSave()}
              >
                {saving ? <Save size={14} /> : isDirty ? <Save size={14} /> : <Check size={14} />}
                <span>{saving ? tLib('saving', lang) : isDirty ? tLib('save', lang) : tLib('saved', lang)}</span>
              </button>
            )}

            <div className="gl-ai-menu-wrap" onClick={(e) => e.stopPropagation()}>
              <button
                type="button"
                className="gl-ai-pill-btn"
                onClick={() => setAiMenuOpen((o) => !o)}
              >
                <Sparkles size={14} />
                <span>{tLib('aiActions', lang)}</span>
                <ChevronDown size={13} />
              </button>
              {aiMenuOpen && (
                <div className="gl-dropdown gl-ai-dropdown">
                  <button type="button" className="gl-dropdown-item" onClick={() => triggerAiAction('aiPromptSummarize')}>
                    <Sparkles size={14} />
                    <span>{tLib('aiSummarize', lang)}</span>
                  </button>
                  <button type="button" className="gl-dropdown-item" onClick={() => triggerAiAction('aiPromptRewrite')}>
                    <Pencil size={14} />
                    <span>{tLib('aiRewrite', lang)}</span>
                  </button>
                  <button type="button" className="gl-dropdown-item" onClick={() => triggerAiAction('aiPromptChart')}>
                    <Columns2 size={14} />
                    <span>{tLib('aiChart', lang)}</span>
                  </button>
                  <div className="gl-dropdown-sep" />
                  <button type="button" className="gl-dropdown-item" onClick={() => triggerAiAction('aiPromptAsk')}>
                    <MessageSquarePlus size={14} />
                    <span>{tLib('aiAsk', lang)}</span>
                  </button>
                </div>
              )}
            </div>

            <button
              type="button"
              className="gl-primary-btn"
              onClick={() => onAddToChat([item], 'current')}
            >
              <MessageSquarePlus size={14} />
              <span>{tLib('addToChat', lang)}</span>
            </button>

            {item.source === 'artifact' && onArchiveArtifact && !item.archived_rel_path && (
              <button
                type="button"
                className="gl-secondary-btn"
                onClick={() => onArchiveArtifact(item)}
              >
                <FolderOpen size={14} />
                <span>{tLib('archiveToLibrary', lang)}</span>
              </button>
            )}

            <button
              type="button"
              className={`gl-icon-btn${item.is_favorite ? ' is-starred' : ''}`}
              title={item.is_favorite ? tLib('unstar', lang) : tLib('star', lang)}
              onClick={() => onToggleFavorite(item)}
            >
              <Star size={15} fill={item.is_favorite ? 'currentColor' : 'none'} />
            </button>
            <button
              type="button"
              className="gl-icon-btn"
              data-testid="library-preview-reload"
              title={t('office.studio.reloadFileTooltip')}
              aria-label={t('office.studio.reloadFileTooltip')}
              onClick={handleReload}
            >
              <RefreshCw size={15} />
            </button>
            <button type="button" className="gl-icon-btn" title={tLib('download', lang)} onClick={handleDownload}>
              <Download size={15} />
            </button>
            <button type="button" className="gl-icon-btn" title={tLib('revealInExplorer', lang)} onClick={handleReveal}>
              <FolderOpen size={15} />
            </button>
            <button
              type="button"
              className="gl-icon-btn"
              title={fullscreen ? tLib('exitFullscreen', lang) : tLib('fullscreen', lang)}
              onClick={() => setFullscreen((f) => !f)}
            >
              {fullscreen ? <Minimize2 size={15} /> : <Maximize2 size={15} />}
            </button>
          </div>
        </header>

        <div className="gl-preview-body">
          {canEditOffice && xlsxEditMode ? (
            <div className="gl-preview-full-wrap">
              {canStudyPdf ? (
                <PdfStudyWorkspace
                  key={`lib-study:${item.key}:${item.source}:${item.path}`}
                  artifactName={item.name}
                  artifactPath={item.path}
                  source={item.source === 'library' ? 'library' : 'artifact'}
                  isFullscreen={fullscreen}
                  reloadSignal={xlsxReloadSignal}
                  onFallbackToPreview={() => {
                    clearLivePdfStudyCache(item.path, item.source === 'library' ? 'library' : 'artifact');
                    setXlsxEditMode(false);
                  }}
                  onDispatchCitationPrompt={(prompt) => onAddToChat([item], 'current', prompt)}
                />
              ) : canEditPptx ? (
                <PptxStudioWorkspace
                  key={`lib-edit:${item.key}:${item.source}:${item.path}`}
                  artifactName={item.name}
                  artifactPath={item.path}
                  source={item.source === 'library' ? 'library' : 'artifact'}
                  isFullscreen={fullscreen}
                  reloadSignal={xlsxReloadSignal}
                  onFallbackToPreview={() => {
                    clearLivePptxStudioCache(item.path, item.source === 'library' ? 'library' : 'artifact');
                    setXlsxEditMode(false);
                  }}
                  onSaved={() => setSaveTick((n) => n + 1)}
                />
              ) : canEditDocx ? (
                <DocxStudioWorkspace
                  key={`lib-edit:${item.key}:${item.source}:${item.path}`}
                  artifactName={item.name}
                  artifactPath={item.path}
                  source={item.source === 'library' ? 'library' : 'artifact'}
                  isFullscreen={fullscreen}
                  reloadSignal={xlsxReloadSignal}
                  onFallbackToPreview={() => {
                    clearLiveDocxStudioCache(item.path, item.source === 'library' ? 'library' : 'artifact');
                    setXlsxEditMode(false);
                  }}
                  onSaved={() => setSaveTick((n) => n + 1)}
                />
              ) : (
                <XlsxStudioWorkspace
                  key={`lib-edit:${item.key}:${item.source}:${item.path}`}
                  artifactName={item.name}
                  artifactPath={item.path}
                  source={item.source === 'library' ? 'library' : 'artifact'}
                  isFullscreen={fullscreen}
                  reloadSignal={xlsxReloadSignal}
                  onFallbackToPreview={() => {
                    clearLiveStudioCache(item.path, item.source === 'library' ? 'library' : 'artifact');
                    setXlsxEditMode(false);
                  }}
                  onSaved={() => setSaveTick((n) => n + 1)}
                />
              )}
            </div>
          ) : editorMode === 'read' ? (
            <div className={isMarkdown ? 'gl-preview-prose-wrap' : 'gl-preview-full-wrap'}>
              <FilePreview artifact={previewArtifact} />
            </div>
          ) : loadingText ? (
            <div className="gl-empty-state">...</div>
          ) : editorMode === 'edit' ? (
            <textarea
              className="gl-code-editor"
              value={draftContent}
              onChange={(e) => setDraftContent(e.target.value)}
              spellCheck={false}
            />
          ) : (
            <div className="gl-split-editor">
              <textarea
                className="gl-code-editor gl-split-editor-left"
                value={draftContent}
                onChange={(e) => setDraftContent(e.target.value)}
                spellCheck={false}
              />
              <div className="gl-split-editor-right">
                <MarkdownRenderer content={draftContent} className="chat-text chat-markdown" />
              </div>
            </div>
          )}
        </div>

        <footer className="gl-preview-footer">
          <span>{formatFileSize(item.size)}</span>
          <span>·</span>
          <span>{formatRelativeTime(item.mtime_ms, lang)}</span>
          {onChangeCategory && !item.is_dir && (
            <>
              <span>·</span>
              <div className="gl-footer-category-wrap" onClick={(e) => e.stopPropagation()}>
                <button
                  type="button"
                  className={`gl-footer-category-btn${item.category_custom ? ' is-custom' : ''}`}
                  title={tLib('changeCategory', lang)}
                  onClick={() => setCategoryMenuOpen((o) => !o)}
                >
                  <Tag size={12} />
                  <span>{getCategoryLabel(item.category, lang)}</span>
                  <ChevronDown size={11} />
                </button>
                {categoryMenuOpen && (
                  <div className="gl-dropdown gl-footer-category-menu">
                    {EDITABLE_CATEGORIES.map((cat) => {
                      const active = item.category === cat;
                      return (
                        <button
                          key={cat}
                          type="button"
                          className={`gl-dropdown-item${active ? ' gl-dropdown-item--primary' : ''}`}
                          onClick={() => {
                            setCategoryMenuOpen(false);
                            if (item.category !== cat || !item.category_custom) {
                              onChangeCategory(item, cat);
                            }
                          }}
                        >
                          <span className="gl-dropdown-item-label">{getCategoryLabel(cat, lang)}</span>
                          {active && <Check size={13} />}
                        </button>
                      );
                    })}
                    {item.category_custom && (
                      <>
                        <div className="gl-dropdown-sep" />
                        <button
                          type="button"
                          className="gl-dropdown-item"
                          onClick={() => {
                            setCategoryMenuOpen(false);
                            onChangeCategory(item, null);
                          }}
                        >
                          <RotateCcw size={13} />
                          <span>{tLib('resetAutoCategory', lang)}</span>
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            </>
          )}
          {item.source_session_id && (
            <>
              <span>·</span>
              <button
                type="button"
                className="gl-provenance-link"
                onClick={() => dispatchOpenSourceSession(item.source_session_id!)}
              >
                <ExternalLink size={12} />
                <span>
                  {tLib('viewSourceTask', lang)}: {item.source_session_title || item.source_session_id}
                </span>
              </button>
            </>
          )}
        </footer>
      </section>
    </div>
  );
}
