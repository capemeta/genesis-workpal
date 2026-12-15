import { useState, type DragEvent } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Clock,
  FilePlus2,
  FileSpreadsheet,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  MessageSquarePlus,
  MoreHorizontal,
  Pencil,
  Plus,
  Presentation,
  Sparkles,
  Star,
  Trash2,
  Upload,
} from 'lucide-react';
import { tLib } from './i18n';
import {
  formatFileSize,
  type LibraryFolderNode,
  type LibraryStats,
  type LibraryViewMode,
} from './libraryApi';

interface LibrarySidebarProps {
  lang: string;
  isDigitalEmployeeMode?: boolean;
  view: LibraryViewMode;
  currentFolder: string;
  folders: LibraryFolderNode[];
  stats: LibraryStats;
  artifactsCount: number;
  onSelectView: (view: LibraryViewMode, folderPath?: string) => void;
  onStartCreateFolder: (parentPath: string) => void;
  onStartCreateMarkdown: (parentPath: string) => void;
  onStartCreateOffice?: (format: 'xlsx' | 'docx' | 'pptx', parentPath: string) => void;
  onTriggerUpload: (targetFolder: string) => void;
  onChatWithFolder: (folderPath: string) => void;
  onRenameFolder: (folderPath: string, currentName: string) => void;
  onTrashFolder: (folderPath: string) => void;
  onDropEntriesToFolder: (paths: string[], targetFolder: string) => void;
  onDropLocalFilesToFolder: (files: FileList, targetFolder: string) => void;
}

export function LibrarySidebar({
  lang,
  isDigitalEmployeeMode = false,
  view,
  currentFolder,
  folders,
  stats,
  artifactsCount,
  onSelectView,
  onStartCreateFolder,
  onStartCreateMarkdown,
  onStartCreateOffice,
  onTriggerUpload,
  onChatWithFolder,
  onRenameFolder,
  onTrashFolder,
  onDropEntriesToFolder,
  onDropLocalFilesToFolder,
}: LibrarySidebarProps) {
  const [newMenuOpen, setNewMenuOpen] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [dragOverFolder, setDragOverFolder] = useState<string | null>(null);
  const [menuFolder, setMenuFolder] = useState<string | null>(null);

  const activeTargetFolder = view === 'folder' ? currentFolder : '';

  const toggleExpand = (path: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const handleDragOver = (e: DragEvent, folderPath: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOverFolder(folderPath);
  };

  const handleDrop = (e: DragEvent, folderPath: string) => {
    e.preventDefault();
    e.stopPropagation();
    setDragOverFolder(null);
    const internalRaw = e.dataTransfer.getData('application/x-genesis-library-paths');
    if (internalRaw) {
      try {
        const parsed = JSON.parse(internalRaw) as string[];
        if (Array.isArray(parsed) && parsed.length > 0) {
          onDropEntriesToFolder(parsed, folderPath);
        }
      } catch {
        // Ignore malformed drag payload.
      }
      return;
    }
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      onDropLocalFilesToFolder(e.dataTransfer.files, folderPath);
    }
  };

  const renderFolderNode = (node: LibraryFolderNode, depth: number) => {
    const isSelected = view === 'folder' && currentFolder === node.path;
    const isOpen = expanded.has(node.path) || (currentFolder.startsWith(`${node.path}/`));
    const hasChildren = node.children.length > 0;
    const isDropTarget = dragOverFolder === node.path;

    return (
      <div key={node.path} className="gl-tree-branch">
        <div
          className={`gl-tree-row${isSelected ? ' is-active' : ''}${isDropTarget ? ' is-drop-target' : ''}`}
          style={{ paddingLeft: `${10 + depth * 14}px` }}
          onClick={() => {
            setMenuFolder(null);
            onSelectView('folder', node.path);
          }}
          onDragOver={(e) => handleDragOver(e, node.path)}
          onDragLeave={() => setDragOverFolder((cur) => (cur === node.path ? null : cur))}
          onDrop={(e) => handleDrop(e, node.path)}
        >
          <button
            type="button"
            className={`gl-tree-chevron${hasChildren ? '' : ' is-empty'}`}
            onClick={(e) => {
              e.stopPropagation();
              if (hasChildren) toggleExpand(node.path);
            }}
            aria-label="Toggle folder"
          >
            {hasChildren ? (isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />) : null}
          </button>
          <span className="gl-tree-folder-icon">
            {isSelected || isOpen ? (
              <FolderOpen size={15} strokeWidth={1.85} />
            ) : (
              <Folder size={15} strokeWidth={1.85} />
            )}
          </span>
          <span className="gl-tree-label" title={node.name}>
            {node.name}
          </span>
          {node.item_count > 0 && <span className="gl-tree-count">{node.item_count}</span>}
          <button
            type="button"
            className="gl-tree-more-btn"
            title={tLib('myFiles', lang)}
            onClick={(e) => {
              e.stopPropagation();
              setMenuFolder((cur) => (cur === node.path ? null : node.path));
            }}
          >
            <MoreHorizontal size={14} />
          </button>
          {menuFolder === node.path && (
            <div className="gl-dropdown gl-tree-context-menu" onClick={(e) => e.stopPropagation()}>
              <button
                type="button"
                className="gl-dropdown-item gl-dropdown-item--primary"
                onClick={() => {
                  setMenuFolder(null);
                  onChatWithFolder(node.path);
                }}
              >
                <MessageSquarePlus size={14} />
                <span>{tLib('chatWithFolder', lang)}</span>
              </button>
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setMenuFolder(null);
                  setExpanded((prev) => new Set(prev).add(node.path));
                  onSelectView('folder', node.path);
                  onStartCreateFolder(node.path);
                }}
              >
                <FolderPlus size={14} />
                <span>{tLib('newFolder', lang)}</span>
              </button>
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setMenuFolder(null);
                  onRenameFolder(node.path, node.name);
                }}
              >
                <Pencil size={14} />
                <span>{tLib('rename', lang)}</span>
              </button>
              <div className="gl-dropdown-sep" />
              <button
                type="button"
                className="gl-dropdown-item gl-dropdown-item--danger"
                onClick={() => {
                  setMenuFolder(null);
                  onTrashFolder(node.path);
                }}
              >
                <Trash2 size={14} />
                <span>{tLib('delete', lang)}</span>
              </button>
            </div>
          )}
        </div>
        {hasChildren && isOpen && (
          <div className="gl-tree-children">{node.children.map((child) => renderFolderNode(child, depth + 1))}</div>
        )}
      </div>
    );
  };

  return (
    <aside className="gl-sidebar" onClick={() => { setNewMenuOpen(false); setMenuFolder(null); }}>
      <div className="gl-sidebar-header">
        <h2 className="gl-sidebar-title">{tLib('navTitle', lang)}</h2>
        <div className="gl-new-menu-wrap" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="gl-primary-btn gl-new-btn"
            onClick={() => setNewMenuOpen((o) => !o)}
          >
            <Plus size={15} strokeWidth={2.2} />
            <span>{tLib('newButton', lang)}</span>
            <ChevronDown size={13} />
          </button>
          {newMenuOpen && (
            <div className="gl-dropdown gl-new-dropdown">
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setNewMenuOpen(false);
                  onSelectView('folder', activeTargetFolder);
                  onStartCreateFolder(activeTargetFolder);
                }}
              >
                <FolderPlus size={15} />
                <span>{tLib('newFolder', lang)}</span>
              </button>
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setNewMenuOpen(false);
                  onSelectView('folder', activeTargetFolder);
                  onStartCreateMarkdown(activeTargetFolder);
                }}
              >
                <FilePlus2 size={15} />
                <span>{tLib('newMarkdown', lang)}</span>
              </button>
              {onStartCreateOffice && (
                <>
                  <div className="gl-dropdown-sep" />
                  <button
                    type="button"
                    className="gl-dropdown-item"
                    data-testid="library-new-xlsx"
                    onClick={() => {
                      setNewMenuOpen(false);
                      onSelectView('folder', activeTargetFolder);
                      onStartCreateOffice('xlsx', activeTargetFolder);
                    }}
                  >
                    <FileSpreadsheet size={15} />
                    <span>{tLib('newXlsx', lang)}</span>
                  </button>
                  <button
                    type="button"
                    className="gl-dropdown-item"
                    data-testid="library-new-docx"
                    onClick={() => {
                      setNewMenuOpen(false);
                      onSelectView('folder', activeTargetFolder);
                      onStartCreateOffice('docx', activeTargetFolder);
                    }}
                  >
                    <FileText size={15} />
                    <span>{tLib('newDocx', lang)}</span>
                  </button>
                  <button
                    type="button"
                    className="gl-dropdown-item"
                    data-testid="library-new-pptx"
                    onClick={() => {
                      setNewMenuOpen(false);
                      onSelectView('folder', activeTargetFolder);
                      onStartCreateOffice('pptx', activeTargetFolder);
                    }}
                  >
                    <Presentation size={15} />
                    <span>{tLib('newPptx', lang)}</span>
                  </button>
                </>
              )}
              <div className="gl-dropdown-sep" />
              <button
                type="button"
                className="gl-dropdown-item"
                onClick={() => {
                  setNewMenuOpen(false);
                  onTriggerUpload(activeTargetFolder);
                }}
              >
                <Upload size={15} />
                <span>{tLib('uploadFiles', lang)}</span>
              </button>
            </div>
          )}
        </div>
      </div>

      <nav className="gl-nav-list">
        <button
          type="button"
          className={`gl-nav-item${view === 'recent' ? ' is-active' : ''}`}
          onClick={() => onSelectView('recent')}
        >
          <Clock size={16} strokeWidth={1.8} />
          <span className="gl-nav-item-label">{tLib('recent', lang)}</span>
        </button>

        <button
          type="button"
          className={`gl-nav-item${view === 'artifacts' ? ' is-active' : ''}`}
          onClick={() => onSelectView('artifacts')}
        >
          <Sparkles size={16} strokeWidth={1.8} />
          <span className="gl-nav-item-label">
            {isDigitalEmployeeMode ? tLib('colleagueArtifacts', lang) : tLib('taskArtifacts', lang)}
          </span>
          {artifactsCount > 0 && <span className="gl-nav-pill">{artifactsCount}</span>}
        </button>

        <button
          type="button"
          className={`gl-nav-item${view === 'favorites' ? ' is-active' : ''}`}
          onClick={() => onSelectView('favorites')}
        >
          <Star size={16} strokeWidth={1.8} />
          <span className="gl-nav-item-label">{tLib('favorites', lang)}</span>
          {stats.favorites_count > 0 && <span className="gl-nav-pill">{stats.favorites_count}</span>}
        </button>
      </nav>

      <div className="gl-sidebar-divider" />

      <div className="gl-tree-section">
        <div
          className={`gl-tree-section-header${view === 'folder' && currentFolder === '' ? ' is-active' : ''}${dragOverFolder === '' ? ' is-drop-target' : ''}`}
          onClick={() => onSelectView('folder', '')}
          onDragOver={(e) => handleDragOver(e, '')}
          onDragLeave={() => setDragOverFolder((cur) => (cur === '' ? null : cur))}
          onDrop={(e) => handleDrop(e, '')}
        >
          <span className="gl-tree-section-title">{tLib('myFiles', lang)}</span>
          <button
            type="button"
            className="gl-icon-btn gl-icon-btn--xs"
            title={tLib('newFolder', lang)}
            onClick={(e) => {
              e.stopPropagation();
              onSelectView('folder', '');
              onStartCreateFolder('');
            }}
          >
            <Plus size={14} />
          </button>
        </div>

        <div className="gl-tree-scroll">
          {folders.map((node) => renderFolderNode(node, 0))}
        </div>
      </div>

      <div className="gl-sidebar-footer">
        <button
          type="button"
          className={`gl-nav-item gl-nav-item--subtle${view === 'trash' ? ' is-active' : ''}`}
          onClick={() => onSelectView('trash')}
        >
          <Trash2 size={15} strokeWidth={1.8} />
          <span className="gl-nav-item-label">{tLib('trash', lang)}</span>
          {stats.trash_count > 0 && <span className="gl-nav-pill">{stats.trash_count}</span>}
        </button>
        <div className="gl-storage-summary">
          <span>{tLib('filesTotal', lang, { count: stats.total_files })}</span>
          <span>·</span>
          <span>{formatFileSize(stats.total_bytes)}</span>
        </div>
      </div>
    </aside>
  );
}
