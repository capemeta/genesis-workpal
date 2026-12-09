import { useEffect, useState } from 'react';
import {
  Archive,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Filter,
  FolderCog,
  FolderOpen,
  Layers,
  List,
  MessageSquarePlus,
  RefreshCw,
  Search,
  Sparkles,
  Star,
  Tag,
} from 'lucide-react';
import { FileTypeBadge } from './FileTypeBadge';
import { LibrarySkeleton } from './LibrarySkeleton';
import { tLib } from './i18n';
import {
  formatFileSize,
  formatRelativeTime,
  revealLibraryEntry,
  type ArtifactGroup,
  type CategoryCounts,
  type LibraryCategory,
  type LibraryItem,
} from './libraryApi';
import { dispatchOpenSourceSession } from './libraryChatBridge';

interface TaskArtifactsViewProps {
  lang: string;
  groups: ArtifactGroup[];
  items: LibraryItem[];
  loading: boolean;
  hasLoaded?: boolean;
  query: string;
  category: LibraryCategory;
  categoryCounts?: CategoryCounts;
  includeIntermediate: boolean;
  intermediateTotal?: number;
  favoritesOnly: boolean;
  selectedKeys: Set<string>;
  headerSwitch?: React.ReactNode;
  onQueryChange: (q: string) => void;
  onCategoryChange: (cat: LibraryCategory) => void;
  onIncludeIntermediateChange: (val: boolean) => void;
  onFavoritesOnlyChange: (val: boolean) => void;
  onRefresh: () => void;
  onToggleSelect: (item: LibraryItem) => void;
  onOpenPreview: (item: LibraryItem) => void;
  onAddToChat: (items: LibraryItem[], mode: 'current' | 'new') => void;
  onArchiveArtifact: (item: LibraryItem) => void;
  onJumpToArchived: (relPath: string) => void;
  onToggleFavorite: (item: LibraryItem) => void;
  onRequestChangeCategory: (item: LibraryItem) => void;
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

export function TaskArtifactsView({
  lang,
  groups,
  items,
  loading,
  hasLoaded = true,
  query,
  category,
  categoryCounts,
  includeIntermediate,
  intermediateTotal = 0,
  favoritesOnly,
  selectedKeys,
  headerSwitch,
  onQueryChange,
  onCategoryChange,
  onIncludeIntermediateChange,
  onFavoritesOnlyChange,
  onRefresh,
  onToggleSelect,
  onOpenPreview,
  onAddToChat,
  onArchiveArtifact,
  onJumpToArchived,
  onToggleFavorite,
  onRequestChangeCategory,
}: TaskArtifactsViewProps) {
  const [displayMode, setDisplayMode] = useState<'grouped' | 'flat'>('grouped');
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(() => new Set());
  const [toggledIntermediateGroups, setToggledIntermediateGroups] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    setToggledIntermediateGroups(new Set());
  }, [includeIntermediate]);

  const toggleGroup = (sessionId: string) => {
    setCollapsedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(sessionId)) next.delete(sessionId);
      else next.add(sessionId);
      return next;
    });
  };

  const toggleIntermediateDrawer = (sessionId: string) => {
    setToggledIntermediateGroups((prev) => {
      const next = new Set(prev);
      if (next.has(sessionId)) next.delete(sessionId);
      else next.add(sessionId);
      return next;
    });
  };

  const renderArtifactRow = (item: LibraryItem, showTaskName: boolean) => {
    const isChecked = selectedKeys.has(item.key);
    const isIntermediate = item.artifact_role === 'intermediate';
    return (
      <div
        key={`${item.source_session_id || ''}:${item.key}`}
        className={`gl-list-row${isChecked ? ' is-selected' : ''}${isIntermediate ? ' gl-list-row--intermediate' : ''}`}
        onClick={() => onOpenPreview(item)}
      >
        <div className="gl-row-check" onClick={(e) => e.stopPropagation()}>
          <input
            type="checkbox"
            checked={isChecked}
            onChange={() => onToggleSelect(item)}
            aria-label={item.name}
          />
        </div>
        <FileTypeBadge fileType={item.file_type} name={item.name} size="md" />
        <div className="gl-row-main">
          <div className="gl-row-name-line">
            <span className="gl-row-name" title={item.name}>
              {item.name}
            </span>
            {isIntermediate && <span className="gl-role-pill--intermediate">{tLib('intermediateTag', lang)}</span>}
            {item.archived_rel_path && (
              <button
                type="button"
                className="gl-archived-pill"
                title={item.archived_rel_path}
                onClick={(e) => {
                  e.stopPropagation();
                  onJumpToArchived(item.archived_rel_path!);
                }}
              >
                <CheckCircle2 size={11} />
                <span>{tLib('archivedBadge', lang)}</span>
              </button>
            )}
          </div>
          {showTaskName && item.source_session_title && (
            <div className="gl-row-sub">
              <span>{item.source_session_title}</span>
              {item.project_name && <span className="gl-project-tag">{item.project_name}</span>}
            </div>
          )}
        </div>
        <div className="gl-row-meta gl-row-size">{formatFileSize(item.size)}</div>
        <div className="gl-row-meta gl-row-time">{formatRelativeTime(item.mtime_ms, lang)}</div>
        <div className="gl-row-actions" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="gl-row-action-pill"
            title={tLib('addToChat', lang)}
            onClick={() => onAddToChat([item], 'current')}
          >
            <MessageSquarePlus size={13} />
            <span>{tLib('addToChat', lang)}</span>
          </button>
          <button
            type="button"
            className="gl-icon-btn"
            title={tLib('changeCategory', lang)}
            onClick={() => onRequestChangeCategory(item)}
          >
            <Tag size={14} />
          </button>
          <button
            type="button"
            className="gl-icon-btn"
            title={tLib('archiveToLibrary', lang)}
            onClick={() => onArchiveArtifact(item)}
          >
            <Archive size={14} />
          </button>
          <button
            type="button"
            className={`gl-icon-btn${item.is_favorite ? ' is-starred' : ''}`}
            title={item.is_favorite ? tLib('unstar', lang) : tLib('star', lang)}
            onClick={() => onToggleFavorite(item)}
          >
            <Star size={14} fill={item.is_favorite ? 'currentColor' : 'none'} />
          </button>
          <button
            type="button"
            className="gl-icon-btn"
            title={tLib('revealInExplorer', lang)}
            onClick={() => void revealLibraryEntry('artifact', item.path).catch(() => {})}
          >
            <FolderOpen size={14} />
          </button>
        </div>
      </div>
    );
  };

  const hasActiveSearch = Boolean(query.trim());
  const isInitialLoading = loading && !hasLoaded && items.length === 0 && groups.length === 0;
  const isRevalidating = loading && !isInitialLoading;

  return (
    <div className="gl-browser">
      <header className="gl-browser-header">
        <div className="gl-header-top">
          <div className="gl-header-title-group">
            <Sparkles size={18} className="gl-header-accent-icon" />
            <h1 className="gl-page-title">{tLib('taskArtifacts', lang)}</h1>
            {isInitialLoading ? (
              <span className="gl-count-chip gl-count-chip--loading">
                <span className="gl-skeleton-pulse-dot" aria-hidden="true" />
                <span>{tLib('loadingShort', lang)}</span>
              </span>
            ) : (
              <span className="gl-count-chip">{tLib('itemsCount', lang, { count: items.length })}</span>
            )}
            {isRevalidating && (
              <span className="gl-sync-chip">
                <span className="gl-skeleton-pulse-dot" aria-hidden="true" />
                <span>{tLib('syncingShort', lang)}</span>
              </span>
            )}
            {headerSwitch}
          </div>
          <div className="gl-header-controls">
            <div className="gl-search-box">
              <Search size={14} />
              <input
                type="text"
                value={query}
                onChange={(e) => onQueryChange(e.target.value)}
                placeholder={tLib('searchArtifactsPlaceholder', lang)}
              />
            </div>
            <div className="gl-segmented">
              <button
                type="button"
                className={`gl-segmented-btn${displayMode === 'grouped' ? ' is-active' : ''}`}
                title={tLib('groupedView', lang)}
                onClick={() => setDisplayMode('grouped')}
              >
                <Layers size={14} />
              </button>
              <button
                type="button"
                className={`gl-segmented-btn${displayMode === 'flat' ? ' is-active' : ''}`}
                title={tLib('flatView', lang)}
                onClick={() => setDisplayMode('flat')}
              >
                <List size={14} />
              </button>
            </div>
            <button type="button" className="gl-icon-btn" title={tLib('refresh', lang)} onClick={onRefresh}>
              <RefreshCw size={15} className={loading ? 'gl-spin' : ''} />
            </button>
          </div>
        </div>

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
          <div className="gl-toggle-group">
            {intermediateTotal > 0 && (
              <label className="gl-fav-toggle">
                <input
                  type="checkbox"
                  checked={includeIntermediate}
                  onChange={(e) => onIncludeIntermediateChange(e.target.checked)}
                />
                <span>{tLib('includeIntermediate', lang)}</span>
                <span className="gl-toggle-count">{intermediateTotal}</span>
              </label>
            )}
            <label className="gl-fav-toggle">
              <input
                type="checkbox"
                checked={favoritesOnly}
                onChange={(e) => onFavoritesOnlyChange(e.target.checked)}
              />
              <span>{tLib('favoritesOnly', lang)}</span>
            </label>
          </div>
        </div>
      </header>
      {isRevalidating && <div className="gl-revalidating-bar" aria-hidden="true" />}

      <div className="gl-browser-scroll">
        {isInitialLoading ? (
          <LibrarySkeleton
            variant={displayMode === 'flat' ? 'list' : 'grouped'}
            caption={tLib('loadingTaskArtifacts', lang)}
          />
        ) : items.length === 0 && groups.length === 0 ? (
          <div className="gl-empty-state">
            <div className="gl-empty-icon">
              <Sparkles size={26} />
            </div>
            {!includeIntermediate && intermediateTotal > 0 ? (
              <>
                <div className="gl-empty-title">
                  {tLib('emptyDeliverablesWithIntermediate', lang, { count: intermediateTotal })}
                </div>
                <button
                  type="button"
                  className="gl-secondary-btn gl-secondary-btn--sm"
                  onClick={() => onIncludeIntermediateChange(true)}
                >
                  <FolderCog size={14} />
                  <span>{tLib('showIntermediateAction', lang)}</span>
                </button>
              </>
            ) : (
              <>
                <div className="gl-empty-title">{tLib('emptyArtifacts', lang)}</div>
                <div className="gl-empty-hint">{tLib('emptyArtifactsHint', lang)}</div>
              </>
            )}
          </div>
        ) : displayMode === 'flat' ? (
          <div className="gl-list-table">{items.map((item) => renderArtifactRow(item, true))}</div>
        ) : (
          <div className="gl-artifact-groups">
            {groups.map((group) => {
              const collapsed = collapsedGroups.has(group.session_id);
              const intermediateItems = group.intermediate_items ?? [];
              const hasDeliverables = group.items.length > 0;
              const hasIntermediates = intermediateItems.length > 0;
              const defaultIntermediateOpen =
                includeIntermediate || hasActiveSearch || favoritesOnly || !hasDeliverables;
              const isIntermediateOpen = toggledIntermediateGroups.has(group.session_id)
                ? !defaultIntermediateOpen
                : defaultIntermediateOpen;
              const headerCount = hasDeliverables ? group.items.length : intermediateItems.length;

              return (
                <section key={group.session_id} className="gl-artifact-group">
                  <div className="gl-artifact-group-header" onClick={() => toggleGroup(group.session_id)}>
                    <span className="gl-group-chevron">
                      {collapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                    </span>
                    <span className="gl-group-title" title={group.title}>
                      {group.title}
                    </span>
                    {group.project_name && <span className="gl-project-tag">{group.project_name}</span>}
                    <span className={`gl-group-count${hasDeliverables ? '' : ' gl-group-count--muted'}`}>
                      {headerCount}
                    </span>
                    {!hasDeliverables && hasIntermediates && (
                      <span className="gl-group-sub-pill">{tLib('onlyIntermediateHint', lang)}</span>
                    )}
                    <span className="gl-group-time">{formatRelativeTime(group.updated_at, lang)}</span>
                    <button
                      type="button"
                      className="gl-icon-btn gl-icon-btn--xs"
                      title={tLib('viewSourceTask', lang)}
                      onClick={(e) => {
                        e.stopPropagation();
                        dispatchOpenSourceSession(group.session_id);
                      }}
                    >
                      <ExternalLink size={13} />
                    </button>
                  </div>
                  {!collapsed && (
                    <div className="gl-artifact-group-body">
                      {hasDeliverables && group.items.map((item) => renderArtifactRow(item, false))}
                      {hasIntermediates && (
                        <div className={`gl-intermediate-drawer${hasDeliverables ? ' has-deliverables' : ''}`}>
                          {hasDeliverables && (
                            <button
                              type="button"
                              className="gl-intermediate-toggle"
                              aria-expanded={isIntermediateOpen}
                              onClick={() => toggleIntermediateDrawer(group.session_id)}
                            >
                              <span className="gl-intermediate-toggle-left">
                                {isIntermediateOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                                <FolderCog size={13} className="gl-intermediate-icon" />
                                <span>
                                  {tLib('intermediateDrawerTitle', lang, { count: intermediateItems.length })}
                                </span>
                              </span>
                              <span className="gl-intermediate-toggle-hint">
                                {isIntermediateOpen
                                  ? tLib('collapseIntermediate', lang)
                                  : tLib('expandIntermediate', lang)}
                              </span>
                            </button>
                          )}
                          {isIntermediateOpen && (
                            <div className="gl-intermediate-list">
                              {intermediateItems.map((item) => renderArtifactRow(item, false))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </section>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
