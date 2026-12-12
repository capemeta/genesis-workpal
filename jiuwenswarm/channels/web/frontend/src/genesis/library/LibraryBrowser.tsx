import { useState, type DragEvent } from 'react';
import {
  ChevronRight,
  Download,
  ExternalLink,
  Filter,
  FolderInput,
  FolderOpen,
  FolderPlus,
  LayoutGrid,
  List,
  MessageSquarePlus,
  MoreHorizontal,
  Pencil,
  RotateCcw,
  Search,
  Sparkles,
  Star,
  Tag,
  Trash2,
  Upload,
} from 'lucide-react';
import { useWorkbenchStore } from '../workbench/useWorkbenchStore';
import { FileTypeBadge } from './FileTypeBadge';
import { LibrarySkeleton } from './LibrarySkeleton';
import { tLib } from './i18n';
import {
  buildRawFileUrl,
  formatFileSize,
  formatRelativeTime,
  revealLibraryEntry,
  type CategoryCounts,
  type LibraryCategory,
  type LibraryItem,
  type LibraryOrigin,
  type LibraryViewMode,
  type TrashItem,
} from './libraryApi';
import { dispatchOpenSourceSession } from './libraryChatBridge';

interface LibraryBrowserProps {
  lang: string;
  view: Exclude<LibraryViewMode, 'artifacts'>;
  currentFolder: string;
  items: LibraryItem[];
  trashItems: TrashItem[];
  loading?: boolean;
  hasLoaded?: boolean;
  query: string;
  category: LibraryCategory;
  categoryCounts?: CategoryCounts;
  originFilter: LibraryOrigin;
  selectedKeys: Set<string>;
  onQueryChange: (q: string) => void;
  onCategoryChange: (cat: LibraryCategory) => void;
  onOriginFilterChange: (origin: LibraryOrigin) => void;
  onNavigateFolder: (folderPath: string) => void;
  onToggleSelect: (item: LibraryItem) => void;
  onOpenItem: (item: LibraryItem) => void;
  onTriggerUpload: (targetFolder: string) => void;
  onStartRename: (path: string, currentName: string) => void;
  onRequestChangeCategory: (item: LibraryItem) => void;
  onAddToChat: (items: LibraryItem[], mode: 'current' | 'new') => void;
  onChatWithFolder: (folderPath: string) => void;
  onToggleFavorite: (item: LibraryItem) => void;
  onRequestMove: (paths: string[]) => void;
  onMoveToTrash: (paths: string[]) => void;
  onRestoreTrash: (trashIds: string[]) => void;
  onPurgeTrash: (trashId?: string) => void;
  onDropEntriesToFolder: (paths: string[], targetFolder: string) => void;
}

const CATEGORIES: Array<{
  id: LibraryCategory;
  labelKey: 'catAll' | 'catDocument' | 'catSheetSlide' | 'catMediaWeb' | 'catCode' | 'catOther';
}> = [
  { id: 'all', labelKey: 'catAll' },
  { id: 'document', labelKey: 'catDocument' },
  { id: 'sheet_slide', labelKey: 'catSheetSlide' },
  { id: 'media_web', labelKey: 'catMediaWeb' },
  { id: 'code', labelKey: 'catCode' },
  { id: 'other', labelKey: 'catOther' },
];

const ORIGINS: Array<{ id: LibraryOrigin; labelKey: 'originAll' | 'originLibrary' | 'originTask' | 'originColleague' }> = [
  { id: 'all', labelKey: 'originAll' },
  { id: 'library', labelKey: 'originLibrary' },
  { id: 'task', labelKey: 'originTask' },
  { id: 'colleague', labelKey: 'originColleague' },
];

export function LibraryBrowser({
  lang,
  view,
  currentFolder,
  items,
  trashItems,
  loading = false,
  hasLoaded = true,
  query,
  category,
  categoryCounts,
  originFilter,
  selectedKeys,
  onQueryChange,
  onCategoryChange,
  onOriginFilterChange,
  onNavigateFolder,
  onToggleSelect,
  onOpenItem,
  onTriggerUpload,
  onStartRename,
  onRequestChangeCategory,
  onAddToChat,
  onChatWithFolder,
  onToggleFavorite,
  onRequestMove,
  onMoveToTrash,
  onRestoreTrash,
  onPurgeTrash,
  onDropEntriesToFolder,
}: LibraryBrowserProps) {
  const [layout, setLayout] = useState<'list' | 'grid'>('list');
  const [openMenuKey, setOpenMenuKey] = useState<string | null>(null);
  const [dropFolderPath, setDropFolderPath] = useState<string | null>(null);

  const breadcrumbs = currentFolder ? currentFolder.split('/').filter(Boolean) : [];

  const titleText =
    view === 'recent'
      ? tLib('recent', lang)
      : view === 'favorites'
        ? tLib('favorites', lang)
        : view === 'trash'
          ? tLib('trash', lang)
          : tLib('myFiles', lang);

  const handleRowDragStart = (e: DragEvent, item: LibraryItem) => {
    if (item.source !== 'library') return;
    const paths = selectedKeys.has(item.key)
      ? items.filter((i) => selectedKeys.has(i.key) && i.source === 'library').map((i) => i.path)
      : [item.path];
    e.dataTransfer.setData('application/x-genesis-library-paths', JSON.stringify(paths));
    e.dataTransfer.effectAllowed = 'move';
  };

  const handleFolderDrop = (e: DragEvent, targetFolder: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDropFolderPath(null);
    const raw = e.dataTransfer.getData('application/x-genesis-library-paths');
    if (!raw) return;
    try {
      const paths = JSON.parse(raw) as string[];
      if (Array.isArray(paths) && paths.length > 0) {
        onDropEntriesToFolder(paths, targetFolder);
      }
    } catch {
      // Ignore invalid payload.
    }
  };

  const handleDownload = (item: LibraryItem) => {
    const link = document.createElement('a');
    link.href = buildRawFileUrl(item.source, item.path, true);
    link.download = item.name;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const renderContextMenu = (item: LibraryItem) => {
    if (openMenuKey !== item.key) return null;
    return (
      <div className="gl-dropdown gl-row-context-menu" onClick={(e) => e.stopPropagation()}>
        {item.is_dir ? (
          <button
            type="button"
            className="gl-dropdown-item gl-dropdown-item--primary"
            onClick={() => {
              setOpenMenuKey(null);
              onChatWithFolder(item.path);
            }}
          >
            <MessageSquarePlus size={14} />
            <span>{tLib('chatWithFolder', lang)}</span>
          </button>
        ) : (
          <>
            <button
              type="button"
              className="gl-dropdown-item gl-dropdown-item--primary"
              onClick={() => {
                setOpenMenuKey(null);
                onAddToChat([item], 'current');
              }}
            >
              <MessageSquarePlus size={14} />
              <span>{tLib('addToCurrentChat', lang)}</span>
            </button>
            <button
              type="button"
              className="gl-dropdown-item"
              onClick={() => {
                setOpenMenuKey(null);
                onAddToChat([item], 'new');
              }}
            >
              <MessageSquarePlus size={14} />
              <span>{tLib('newTaskWithFiles', lang)}</span>
            </button>
            {item.source === 'library' ? (
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setOpenMenuKey(null);
                  void useWorkbenchStore.getState().sendLibraryFileToWorkbench(item.path, item.name);
                }}
              >
                <Sparkles size={14} />
                <span>发往应用中心 AI 填表</span>
              </button>
            ) : null}
          </>
        )}
        <div className="gl-dropdown-sep" />
        {item.source === 'library' && (
          <>
            <button
              type="button"
              className="gl-dropdown-item"
              onClick={() => {
                setOpenMenuKey(null);
                onStartRename(item.path, item.name);
              }}
            >
              <Pencil size={14} />
              <span>{tLib('rename', lang)}</span>
            </button>
            <button
              type="button"
              className="gl-dropdown-item"
              onClick={() => {
                setOpenMenuKey(null);
                onRequestMove([item.path]);
              }}
            >
              <FolderInput size={14} />
              <span>{tLib('moveTo', lang)}</span>
            </button>
          </>
        )}
        {!item.is_dir && (
          <button
            type="button"
            className="gl-dropdown-item"
            onClick={() => {
              setOpenMenuKey(null);
              onRequestChangeCategory(item);
            }}
          >
            <Tag size={14} />
            <span>{tLib('changeCategory', lang)}</span>
          </button>
        )}
        {!item.is_dir && (
          <button
            type="button"
            className="gl-dropdown-item"
            onClick={() => {
              setOpenMenuKey(null);
              handleDownload(item);
            }}
          >
            <Download size={14} />
            <span>{tLib('download', lang)}</span>
          </button>
        )}
        <button
          type="button"
          className="gl-dropdown-item"
          onClick={() => {
            setOpenMenuKey(null);
            void revealLibraryEntry(item.source, item.path).catch(() => {});
          }}
        >
          <FolderOpen size={14} />
          <span>{tLib('revealInExplorer', lang)}</span>
        </button>
        {item.source_session_id && (
          <button
            type="button"
            className="gl-dropdown-item"
            onClick={() => {
              setOpenMenuKey(null);
              dispatchOpenSourceSession(item.source_session_id!);
            }}
          >
            <ExternalLink size={14} />
            <span>{tLib('viewSourceTask', lang)}</span>
          </button>
        )}
        {item.source === 'library' && (
          <>
            <div className="gl-dropdown-sep" />
            <button
              type="button"
              className="gl-dropdown-item gl-dropdown-item--danger"
              onClick={() => {
                setOpenMenuKey(null);
                onMoveToTrash([item.path]);
              }}
            >
              <Trash2 size={14} />
              <span>{tLib('delete', lang)}</span>
            </button>
          </>
        )}
      </div>
    );
  };

  return (
    <div className="gl-browser" onClick={() => setOpenMenuKey(null)}>
      <header className="gl-browser-header">
        <div className="gl-header-top">
          <div className="gl-breadcrumbs">
            {view === 'folder' ? (
              <>
                <button
                  type="button"
                  className={`gl-crumb${breadcrumbs.length === 0 ? ' is-current' : ''}`}
                  onClick={() => onNavigateFolder('')}
                >
                  {tLib('myFiles', lang)}
                </button>
                {breadcrumbs.map((seg, idx) => {
                  const segPath = breadcrumbs.slice(0, idx + 1).join('/');
                  const isLast = idx === breadcrumbs.length - 1;
                  return (
                    <span key={segPath} className="gl-crumb-pair">
                      <ChevronRight size={14} className="gl-crumb-sep" />
                      <button
                        type="button"
                        className={`gl-crumb${isLast ? ' is-current' : ''}`}
                        onClick={() => onNavigateFolder(segPath)}
                      >
                        {seg}
                      </button>
                    </span>
                  );
                })}
              </>
            ) : (
              <div className="gl-header-title-group">
                <h1 className="gl-page-title">{titleText}</h1>
                {(view === 'recent' || view === 'favorites') && (
                  <div className="gl-segmented gl-scope-switch">
                    {ORIGINS.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        className={`gl-segmented-btn${originFilter === opt.id ? ' is-active' : ''}`}
                        onClick={() => onOriginFilterChange(opt.id)}
                      >
                        <span>{tLib(opt.labelKey, lang)}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="gl-header-controls">
            <div className="gl-search-box">
              <Search size={14} />
              <input
                type="text"
                value={query}
                onChange={(e) => onQueryChange(e.target.value)}
                placeholder={tLib('searchPlaceholder', lang)}
              />
            </div>

            {view === 'folder' && (
              <button
                type="button"
                className="gl-secondary-btn"
                onClick={() => onTriggerUpload(currentFolder)}
              >
                <Upload size={14} />
                <span>{tLib('uploadFiles', lang)}</span>
              </button>
            )}

            {view === 'trash' && trashItems.length > 0 && (
              <button
                type="button"
                className="gl-secondary-btn gl-secondary-btn--danger"
                onClick={() => {
                  if (window.confirm(tLib('confirmEmptyTrash', lang))) {
                    onPurgeTrash();
                  }
                }}
              >
                <Trash2 size={14} />
                <span>{tLib('emptyTrash', lang)}</span>
              </button>
            )}

            {view !== 'trash' && (
              <div className="gl-segmented">
                <button
                  type="button"
                  className={`gl-segmented-btn${layout === 'list' ? ' is-active' : ''}`}
                  title={tLib('listView', lang)}
                  onClick={() => setLayout('list')}
                >
                  <List size={14} />
                </button>
                <button
                  type="button"
                  className={`gl-segmented-btn${layout === 'grid' ? ' is-active' : ''}`}
                  title={tLib('gridView', lang)}
                  onClick={() => setLayout('grid')}
                >
                  <LayoutGrid size={14} />
                </button>
              </div>
            )}
          </div>
        </div>

        {view !== 'trash' && (
          <div className="gl-filter-bar">
            <div className="gl-chip-row">
              <Filter size={13} className="gl-filter-lead-icon" aria-hidden="true" />
              {CATEGORIES.filter(
                (cat) => cat.id !== 'other' || category === 'other' || (categoryCounts?.other ?? 0) > 0,
              ).map((cat) => {
                const count = categoryCounts?.[cat.id] ?? 0;
                return (
                  <button
                    key={cat.id}
                    type="button"
                    className={`gl-filter-chip${category === cat.id ? ' is-active' : ''}`}
                    onClick={() => onCategoryChange(cat.id)}
                  >
                    <span>{tLib(cat.labelKey, lang)}</span>
                    {count > 0 && <span className="gl-chip-count">{count}</span>}
                  </button>
                );
              })}
            </div>
            {view === 'folder' && currentFolder && (
              <button
                type="button"
                className="gl-folder-chat-chip"
                onClick={() => onChatWithFolder(currentFolder)}
              >
                <MessageSquarePlus size={13} />
                <span>{tLib('chatWithFolder', lang)}</span>
              </button>
            )}
          </div>
        )}
      </header>
      {loading && hasLoaded && <div className="gl-revalidating-bar" aria-hidden="true" />}

      <div className="gl-browser-scroll">
        {loading && !hasLoaded && (view === 'trash' ? trashItems.length === 0 : items.length === 0) ? (
          <LibrarySkeleton
            variant={view === 'trash' ? 'list' : layout}
            caption={tLib('loadingFiles', lang)}
          />
        ) : view === 'trash' ? (
          trashItems.length === 0 ? (
            <div className="gl-empty-state">
              <div className="gl-empty-icon">
                <Trash2 size={26} />
              </div>
              <div className="gl-empty-title">{tLib('emptyTrashState', lang)}</div>
            </div>
          ) : (
            <div className="gl-list-table">
              {trashItems.map((tItem) => (
                <div key={tItem.trash_id} className="gl-list-row">
                  <FileTypeBadge fileType={tItem.file_type} isDir={tItem.is_dir} name={tItem.name} size="md" />
                  <div className="gl-row-main">
                    <div className="gl-row-name">{tItem.name}</div>
                    <div className="gl-row-sub">{tItem.original_path}</div>
                  </div>
                  <div className="gl-row-meta gl-row-size">{tItem.is_dir ? '—' : formatFileSize(tItem.size)}</div>
                  <div className="gl-row-meta gl-row-time">{formatRelativeTime(tItem.deleted_at, lang)}</div>
                  <div className="gl-row-actions gl-row-actions--always">
                    <button
                      type="button"
                      className="gl-secondary-btn gl-secondary-btn--sm"
                      onClick={() => onRestoreTrash([tItem.trash_id])}
                    >
                      <RotateCcw size={13} />
                      <span>{tLib('restore', lang)}</span>
                    </button>
                    <button
                      type="button"
                      className="gl-icon-btn gl-icon-btn--danger"
                      title={tLib('deleteForever', lang)}
                      onClick={() => onPurgeTrash(tItem.trash_id)}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )
        ) : items.length === 0 ? (
          <div className="gl-empty-state">
            <div className="gl-empty-icon">
              <FolderPlus size={26} />
            </div>
            <div className="gl-empty-title">
              {view === 'recent'
                ? tLib('emptyRecent', lang)
                : view === 'favorites'
                  ? tLib('emptyFavorites', lang)
                  : tLib('emptyFolderTitle', lang)}
            </div>
            {view === 'folder' && <div className="gl-empty-hint">{tLib('emptyFolderHint', lang)}</div>}
          </div>
        ) : layout === 'grid' ? (
          <div className="gl-grid">
            {items.map((item) => {
              const isChecked = selectedKeys.has(item.key);
              const isDropTarget = item.is_dir && dropFolderPath === item.path;
              return (
                <div
                  key={item.key}
                  className={`gl-grid-card${isChecked ? ' is-selected' : ''}${isDropTarget ? ' is-drop-target' : ''}`}
                  draggable={item.source === 'library'}
                  onDragStart={(e) => handleRowDragStart(e, item)}
                  onDragOver={
                    item.is_dir
                      ? (e) => {
                          e.preventDefault();
                          setDropFolderPath(item.path);
                        }
                      : undefined
                  }
                  onDragLeave={item.is_dir ? () => setDropFolderPath(null) : undefined}
                  onDrop={item.is_dir ? (e) => handleFolderDrop(e, item.path) : undefined}
                  onClick={() => onOpenItem(item)}
                >
                  <div className="gl-grid-card-top" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      checked={isChecked}
                      onChange={() => onToggleSelect(item)}
                      aria-label={item.name}
                    />
                    <div className="gl-grid-card-actions">
                      {!item.is_dir && (
                        <button
                          type="button"
                          className={`gl-icon-btn gl-icon-btn--xs${item.is_favorite ? ' is-starred' : ''}`}
                          onClick={() => onToggleFavorite(item)}
                        >
                          <Star size={13} fill={item.is_favorite ? 'currentColor' : 'none'} />
                        </button>
                      )}
                      <button
                        type="button"
                        className="gl-icon-btn gl-icon-btn--xs"
                        onClick={() => setOpenMenuKey((k) => (k === item.key ? null : item.key))}
                      >
                        <MoreHorizontal size={14} />
                      </button>
                    </div>
                  </div>
                  <div className="gl-grid-card-visual">
                    <FileTypeBadge
                      fileType={item.file_type}
                      isDir={item.is_dir}
                      size="lg"
                      source={item.source}
                      path={item.path}
                      name={item.name}
                      showThumbnail
                    />
                  </div>
                  <div className="gl-grid-card-name" title={item.name}>
                    {item.name}
                  </div>
                  <div className="gl-grid-card-meta">
                    <span>
                      {item.is_dir
                        ? tLib('itemsCount', lang, { count: item.child_count ?? 0 })
                        : formatFileSize(item.size)}
                    </span>
                    <span>·</span>
                    <span>{formatRelativeTime(item.accessed_at || item.mtime_ms, lang)}</span>
                  </div>
                  {renderContextMenu(item)}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="gl-list-table">
            {items.map((item) => {
              const isChecked = selectedKeys.has(item.key);
              const isDropTarget = item.is_dir && dropFolderPath === item.path;
              return (
                <div
                  key={item.key}
                  className={`gl-list-row${isChecked ? ' is-selected' : ''}${isDropTarget ? ' is-drop-target' : ''}`}
                  draggable={item.source === 'library'}
                  onDragStart={(e) => handleRowDragStart(e, item)}
                  onDragOver={
                    item.is_dir
                      ? (e) => {
                          e.preventDefault();
                          setDropFolderPath(item.path);
                        }
                      : undefined
                  }
                  onDragLeave={item.is_dir ? () => setDropFolderPath(null) : undefined}
                  onDrop={item.is_dir ? (e) => handleFolderDrop(e, item.path) : undefined}
                  onClick={() => onOpenItem(item)}
                >
                  <div className="gl-row-check" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      checked={isChecked}
                      onChange={() => onToggleSelect(item)}
                      aria-label={item.name}
                    />
                  </div>
                  <FileTypeBadge fileType={item.file_type} isDir={item.is_dir} name={item.name} size="md" />
                  <div className="gl-row-main">
                    <div className="gl-row-name-line">
                      <span className="gl-row-name" title={item.name}>
                        {item.name}
                      </span>
                      {(view === 'recent' || view === 'favorites') && item.origin && (
                        <span className={`gl-origin-pill gl-origin-pill--${item.origin}`}>
                          {item.origin === 'colleague'
                            ? tLib('originColleague', lang)
                            : item.origin === 'task'
                              ? tLib('originTask', lang)
                              : tLib('originLibrary', lang)}
                        </span>
                      )}
                      {item.source_session_title && (
                        <span className="gl-source-tag" title={item.source_session_title}>
                          {item.source_session_title}
                        </span>
                      )}
                    </div>
                    {view !== 'folder' && item.parent_path && (
                      <div className="gl-row-sub">
                        {tLib('myFiles', lang)} / {item.parent_path}
                      </div>
                    )}
                  </div>
                  <div className="gl-row-meta gl-row-size">
                    {item.is_dir
                      ? tLib('itemsCount', lang, { count: item.child_count ?? 0 })
                      : formatFileSize(item.size)}
                  </div>
                  <div className="gl-row-meta gl-row-time">
                    {formatRelativeTime(item.accessed_at || item.mtime_ms, lang)}
                  </div>
                  <div className="gl-row-actions" onClick={(e) => e.stopPropagation()}>
                    {item.is_dir ? (
                      <button
                        type="button"
                        className="gl-row-action-pill"
                        onClick={() => onChatWithFolder(item.path)}
                      >
                        <MessageSquarePlus size={13} />
                        <span>{tLib('chatWithFolder', lang)}</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="gl-row-action-pill"
                        onClick={() => onAddToChat([item], 'current')}
                      >
                        <MessageSquarePlus size={13} />
                        <span>{tLib('addToChat', lang)}</span>
                      </button>
                    )}
                    {!item.is_dir && (
                      <button
                        type="button"
                        className={`gl-icon-btn${item.is_favorite ? ' is-starred' : ''}`}
                        title={item.is_favorite ? tLib('unstar', lang) : tLib('star', lang)}
                        onClick={() => onToggleFavorite(item)}
                      >
                        <Star size={14} fill={item.is_favorite ? 'currentColor' : 'none'} />
                      </button>
                    )}
                    <button
                      type="button"
                      className="gl-icon-btn"
                      onClick={() => setOpenMenuKey((k) => (k === item.key ? null : item.key))}
                    >
                      <MoreHorizontal size={15} />
                    </button>
                    {renderContextMenu(item)}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
