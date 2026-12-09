import { useState } from 'react';
import {
  Archive,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Filter,
  FolderOpen,
  Globe,
  List,
  MessageSquarePlus,
  RefreshCw,
  Search,
  Send,
  Star,
  Tag,
  Users,
} from 'lucide-react';
import { FileTypeBadge } from './FileTypeBadge';
import { LibrarySkeleton } from './LibrarySkeleton';
import { tLib } from './i18n';
import {
  formatFileSize,
  formatRelativeTime,
  revealLibraryEntry,
  type CategoryCounts,
  type ChannelGroup,
  type ColleagueArtifactItem,
  type ColleagueGroup,
  type ColleagueSummary,
  type LibraryCategory,
  type LibraryItem,
} from './libraryApi';
import { dispatchLibraryToColleague } from './libraryChatBridge';

interface ColleagueArtifactsViewProps {
  lang: string;
  isDigitalEmployeeMode: boolean;
  colleagues: ColleagueSummary[];
  byColleague: ColleagueGroup[];
  byChannel: ChannelGroup[];
  items: ColleagueArtifactItem[];
  loading: boolean;
  hasLoaded?: boolean;
  query: string;
  colleagueFilter: string;
  channelFilter: string;
  category: LibraryCategory;
  categoryCounts?: CategoryCounts;
  includeImports: boolean;
  favoritesOnly: boolean;
  selectedKeys: Set<string>;
  headerSwitch?: React.ReactNode;
  onQueryChange: (q: string) => void;
  onColleagueFilterChange: (id: string) => void;
  onChannelFilterChange: (ch: string) => void;
  onCategoryChange: (cat: LibraryCategory) => void;
  onIncludeImportsChange: (val: boolean) => void;
  onFavoritesOnlyChange: (val: boolean) => void;
  onRefresh: () => void;
  onToggleSelect: (item: LibraryItem) => void;
  onOpenPreview: (item: LibraryItem) => void;
  onPrimaryAction: (items: LibraryItem[]) => void;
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

const CHANNELS: Array<{ id: string; labelKey: 'allChannels' | 'channelWeb' | 'channelFeishu' | 'channelDingtalk' | 'channelWelink' }> = [
  { id: 'all', labelKey: 'allChannels' },
  { id: 'web', labelKey: 'channelWeb' },
  { id: 'feishu', labelKey: 'channelFeishu' },
  { id: 'dingtalk', labelKey: 'channelDingtalk' },
  { id: 'welink', labelKey: 'channelWelink' },
];

function channelBadgeClass(channel: string): string {
  switch (channel) {
    case 'feishu':
      return 'gl-channel-pill gl-channel-pill--feishu';
    case 'dingtalk':
      return 'gl-channel-pill gl-channel-pill--dingtalk';
    case 'welink':
      return 'gl-channel-pill gl-channel-pill--welink';
    default:
      return 'gl-channel-pill gl-channel-pill--web';
  }
}

function channelDisplayName(channel: string, lang: string): string {
  switch (channel) {
    case 'feishu':
      return tLib('channelFeishu', lang);
    case 'dingtalk':
      return tLib('channelDingtalk', lang);
    case 'welink':
      return tLib('channelWelink', lang);
    default:
      return tLib('channelWeb', lang);
  }
}

export function ColleagueArtifactsView({
  lang,
  isDigitalEmployeeMode,
  colleagues,
  byColleague,
  byChannel,
  items,
  loading,
  hasLoaded = true,
  query,
  colleagueFilter,
  channelFilter,
  category,
  categoryCounts,
  includeImports,
  favoritesOnly,
  selectedKeys,
  headerSwitch,
  onQueryChange,
  onColleagueFilterChange,
  onChannelFilterChange,
  onCategoryChange,
  onIncludeImportsChange,
  onFavoritesOnlyChange,
  onRefresh,
  onToggleSelect,
  onOpenPreview,
  onPrimaryAction,
  onArchiveArtifact,
  onJumpToArchived,
  onToggleFavorite,
  onRequestChangeCategory,
}: ColleagueArtifactsViewProps) {
  const [groupBy, setGroupBy] = useState<'colleague' | 'channel' | 'flat'>('colleague');
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  const toggleGroup = (key: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const renderRow = (item: ColleagueArtifactItem, showEmployee: boolean, showChannel: boolean) => {
    const isChecked = selectedKeys.has(item.key);
    return (
      <div
        key={`${item.colleague_id}:${item.key}`}
        className={`gl-list-row${isChecked ? ' is-selected' : ''}`}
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
            {showChannel && (
              <span className={channelBadgeClass(item.channel)}>
                {channelDisplayName(item.channel, lang)}
              </span>
            )}
            {item.flow === 'imports' && (
              <span className="gl-flow-pill">{tLib('importTag', lang)}</span>
            )}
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
          {showEmployee && (
            <div className="gl-row-sub">
              <span>{item.colleague_name}</span>
            </div>
          )}
        </div>
        <div className="gl-row-meta gl-row-size">{formatFileSize(item.size)}</div>
        <div className="gl-row-meta gl-row-time">{formatRelativeTime(item.mtime_ms, lang)}</div>
        <div className="gl-row-actions" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="gl-row-action-pill"
            onClick={() => onPrimaryAction([item])}
          >
            {isDigitalEmployeeMode ? <Send size={12} /> : <MessageSquarePlus size={13} />}
            <span>{isDigitalEmployeeMode ? tLib('dispatchToEmployee', lang) : tLib('addToChat', lang)}</span>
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

  const isInitialLoading = loading && !hasLoaded && items.length === 0;
  const isRevalidating = loading && !isInitialLoading;

  return (
    <div className="gl-browser">
      <header className="gl-browser-header">
        <div className="gl-header-top">
          <div className="gl-header-title-group">
            <Users size={18} className="gl-header-accent-icon" />
            <h1 className="gl-page-title">{tLib('colleagueArtifacts', lang)}</h1>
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
            <select
              className="gl-select-pill"
              value={colleagueFilter}
              onChange={(e) => onColleagueFilterChange(e.target.value)}
              aria-label={tLib('allEmployees', lang)}
            >
              <option value="">{tLib('allEmployees', lang)}</option>
              {colleagues.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>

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
                className={`gl-segmented-btn${groupBy === 'colleague' ? ' is-active' : ''}`}
                title={tLib('groupByEmployee', lang)}
                onClick={() => setGroupBy('colleague')}
              >
                <Users size={14} />
              </button>
              <button
                type="button"
                className={`gl-segmented-btn${groupBy === 'channel' ? ' is-active' : ''}`}
                title={tLib('groupByChannel', lang)}
                onClick={() => setGroupBy('channel')}
              >
                <Globe size={14} />
              </button>
              <button
                type="button"
                className={`gl-segmented-btn${groupBy === 'flat' ? ' is-active' : ''}`}
                title={tLib('flatView', lang)}
                onClick={() => setGroupBy('flat')}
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
            {CHANNELS.map((ch) => (
              <button
                key={ch.id}
                type="button"
                className={`gl-filter-chip${channelFilter === ch.id ? ' is-active' : ''}`}
                onClick={() => onChannelFilterChange(ch.id)}
              >
                {tLib(ch.labelKey, lang)}
              </button>
            ))}
            <span className="gl-chip-divider" />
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
            <label className="gl-fav-toggle">
              <input
                type="checkbox"
                checked={includeImports}
                onChange={(e) => onIncludeImportsChange(e.target.checked)}
              />
              <span>{tLib('includeImports', lang)}</span>
            </label>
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
            variant={groupBy === 'flat' ? 'list' : 'grouped'}
            caption={tLib('loadingColleagueArtifacts', lang)}
          />
        ) : items.length === 0 ? (
          <div className="gl-empty-state">
            <div className="gl-empty-icon">
              <Users size={26} />
            </div>
            <div className="gl-empty-title">{tLib('emptyColleagueArtifacts', lang)}</div>
            <div className="gl-empty-hint">{tLib('emptyColleagueArtifactsHint', lang)}</div>
          </div>
        ) : groupBy === 'flat' ? (
          <div className="gl-list-table">{items.map((item) => renderRow(item, true, true))}</div>
        ) : groupBy === 'channel' ? (
          <div className="gl-artifact-groups">
            {byChannel.map((group) => {
              const key = `ch:${group.channel}`;
              const isCollapsed = collapsed.has(key);
              return (
                <section key={key} className="gl-artifact-group">
                  <div className="gl-artifact-group-header" onClick={() => toggleGroup(key)}>
                    <span className="gl-group-chevron">
                      {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                    </span>
                    <span className={channelBadgeClass(group.channel)}>
                      {channelDisplayName(group.channel, lang)}
                    </span>
                    <span className="gl-group-count">{group.items.length}</span>
                    <span className="gl-group-time">{formatRelativeTime(group.updated_at, lang)}</span>
                  </div>
                  {!isCollapsed && (
                    <div className="gl-artifact-group-body">
                      {group.items.map((item) => renderRow(item, true, false))}
                    </div>
                  )}
                </section>
              );
            })}
          </div>
        ) : (
          <div className="gl-artifact-groups">
            {byColleague.map((group) => {
              const key = `col:${group.colleague_id}`;
              const isCollapsed = collapsed.has(key);
              const initial = (group.colleague_name || '?').slice(0, 1);
              return (
                <section key={key} className="gl-artifact-group">
                  <div className="gl-artifact-group-header" onClick={() => toggleGroup(key)}>
                    <span className="gl-group-chevron">
                      {isCollapsed ? <ChevronRight size={15} /> : <ChevronDown size={15} />}
                    </span>
                    <span
                      className="gl-colleague-avatar"
                      style={{
                        background: `linear-gradient(135deg, hsl(${group.avatar_hue} 78% 54%), hsl(${(group.avatar_hue + 32) % 360} 78% 46%))`,
                      }}
                    >
                      {initial}
                    </span>
                    <span className="gl-group-title">{group.colleague_name}</span>
                    <div className="gl-group-channels">
                      {group.channels.map((ch) => (
                        <span key={ch} className={channelBadgeClass(ch)}>
                          {channelDisplayName(ch, lang)}
                        </span>
                      ))}
                    </div>
                    <span className="gl-group-count">{group.items.length}</span>
                    <span className="gl-group-time">{formatRelativeTime(group.updated_at, lang)}</span>
                    {isDigitalEmployeeMode && (
                      <button
                        type="button"
                        className="gl-icon-btn gl-icon-btn--xs"
                        title={tLib('goToEmployeeChat', lang)}
                        onClick={(e) => {
                          e.stopPropagation();
                          dispatchLibraryToColleague({ colleagueId: group.colleague_id });
                        }}
                      >
                        <ExternalLink size={13} />
                      </button>
                    )}
                  </div>
                  {!isCollapsed && (
                    <div className="gl-artifact-group-body">
                      {group.items.map((item) => renderRow(item, false, true))}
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
