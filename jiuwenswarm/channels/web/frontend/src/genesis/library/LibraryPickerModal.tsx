import { useEffect, useState } from 'react';
import { Clock, Folder, Search, Sparkles, Star, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { FileTypeBadge } from './FileTypeBadge';
import { tLib } from './i18n';
import {
  dispatchFilesToColleague,
  fetchColleagueArtifacts,
  fetchLibraryList,
  fetchTaskArtifacts,
  formatFileSize,
  prepareLibraryAttachments,
  type LibraryItem,
} from './libraryApi';
import type { LocalFilePick } from '../../features/workspace/localFilePicker';
import './library.css';

interface LibraryPickerModalProps {
  open: boolean;
  onClose: () => void;
  onConfirm?: (picks: LocalFilePick[]) => void;
  /** When set, copies picked files into this colleague's workspace inbox and returns prompt text. */
  colleagueId?: string;
  onConfirmColleaguePrompt?: (promptText: string) => void;
}

type PickerTab = 'recent' | 'folder' | 'artifacts' | 'favorites';

export function LibraryPickerModal({
  open,
  onClose,
  onConfirm,
  colleagueId,
  onConfirmColleaguePrompt,
}: LibraryPickerModalProps) {
  const { i18n } = useTranslation();
  const lang = i18n.language || 'zh';
  const [tab, setTab] = useState<PickerTab>('folder');
  const [folderPath, setFolderPath] = useState('');
  const [query, setQuery] = useState('');
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedMap, setSelectedMap] = useState<Map<string, LibraryItem>>(() => new Map());
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!open) {
      setSelectedMap(new Map());
      setQuery('');
      return;
    }
    let cancelled = false;
    setLoading(true);
    const run = async () => {
      try {
        if (tab === 'artifacts') {
          if (colleagueId) {
            const res = await fetchColleagueArtifacts({ q: query, flow: 'output' });
            if (!cancelled) setItems(res.items);
          } else {
            const res = await fetchTaskArtifacts({ q: query });
            if (!cancelled) setItems(res.items);
          }
        } else {
          const res = await fetchLibraryList({
            view: tab,
            path: tab === 'folder' ? folderPath : '',
            q: query,
          });
          if (!cancelled) setItems(res.items as LibraryItem[]);
        }
      } catch {
        if (!cancelled) setItems([]);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void run();
    return () => {
      cancelled = true;
    };
  }, [open, tab, folderPath, query]);

  if (!open) return null;

  const toggleItem = (item: LibraryItem) => {
    if (item.is_dir) {
      setFolderPath(item.path);
      return;
    }
    setSelectedMap((prev) => {
      const next = new Map(prev);
      if (next.has(item.key)) next.delete(item.key);
      else next.set(item.key, item);
      return next;
    });
  };

  const handleConfirm = async () => {
    if (selectedMap.size === 0 || submitting) return;
    setSubmitting(true);
    try {
      const list = Array.from(selectedMap.values());
      if (colleagueId && onConfirmColleaguePrompt) {
        const res = await dispatchFilesToColleague({
          colleagueId,
          items: list.map((item) => ({ source: item.source, path: item.path })),
        });
        onConfirmColleaguePrompt(res.prompt_text);
      } else if (onConfirm) {
        const res = await prepareLibraryAttachments({
          items: list.map((item) => ({
            source: item.source,
            path: item.path,
            session_id: item.source_session_id,
            session_title: item.source_session_title,
          })),
        });
        if (res.picks.length > 0) {
          onConfirm(res.picks);
        }
      }
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  const crumbs = folderPath ? folderPath.split('/').filter(Boolean) : [];

  return (
    <div className="gl-modal-backdrop" onClick={onClose}>
      <div className="gl-modal gl-picker-modal" onClick={(e) => e.stopPropagation()}>
        <header className="gl-modal-header">
          <h3 className="gl-modal-title">{tLib('pickerTitle', lang)}</h3>
          <button type="button" className="gl-icon-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </header>

        <div className="gl-picker-body">
          <nav className="gl-picker-nav">
            <button
              type="button"
              className={`gl-nav-item${tab === 'folder' ? ' is-active' : ''}`}
              onClick={() => { setTab('folder'); setFolderPath(''); }}
            >
              <Folder size={15} />
              <span>{tLib('myFiles', lang)}</span>
            </button>
            <button
              type="button"
              className={`gl-nav-item${tab === 'artifacts' ? ' is-active' : ''}`}
              onClick={() => setTab('artifacts')}
            >
              <Sparkles size={15} />
              <span>{tLib('taskArtifacts', lang)}</span>
            </button>
            <button
              type="button"
              className={`gl-nav-item${tab === 'recent' ? ' is-active' : ''}`}
              onClick={() => setTab('recent')}
            >
              <Clock size={15} />
              <span>{tLib('recent', lang)}</span>
            </button>
            <button
              type="button"
              className={`gl-nav-item${tab === 'favorites' ? ' is-active' : ''}`}
              onClick={() => setTab('favorites')}
            >
              <Star size={15} />
              <span>{tLib('favorites', lang)}</span>
            </button>
          </nav>

          <div className="gl-picker-main">
            <div className="gl-picker-toolbar">
              {tab === 'folder' && crumbs.length > 0 && (
                <div className="gl-picker-crumbs">
                  <button type="button" className="gl-crumb" onClick={() => setFolderPath('')}>
                    {tLib('myFiles', lang)}
                  </button>
                  {crumbs.map((seg, idx) => (
                    <span key={seg + idx} className="gl-crumb-pair">
                      <span>/</span>
                      <button
                        type="button"
                        className="gl-crumb"
                        onClick={() => setFolderPath(crumbs.slice(0, idx + 1).join('/'))}
                      >
                        {seg}
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <div className="gl-search-box gl-search-box--full">
                <Search size={14} />
                <input
                  type="text"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={tLib('searchPlaceholder', lang)}
                />
              </div>
            </div>

            <div className="gl-picker-list">
              {loading ? (
                <div className="gl-empty-state">...</div>
              ) : items.length === 0 ? (
                <div className="gl-empty-state">{tLib('emptyFolderTitle', lang)}</div>
              ) : (
                items.map((item) => {
                  const checked = selectedMap.has(item.key);
                  return (
                    <div
                      key={item.key}
                      className={`gl-picker-row${checked ? ' is-selected' : ''}`}
                      onClick={() => toggleItem(item)}
                    >
                      {item.is_dir ? (
                        <span className="gl-picker-check-spacer" />
                      ) : (
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleItem(item)}
                          onClick={(e) => e.stopPropagation()}
                        />
                      )}
                      <FileTypeBadge fileType={item.file_type} isDir={item.is_dir} name={item.name} size="sm" />
                      <span className="gl-picker-name" title={item.name}>
                        {item.name}
                      </span>
                      {item.artifact_role === 'intermediate' && (
                        <span className="gl-role-pill--intermediate">{tLib('intermediateTag', lang)}</span>
                      )}
                      <span className="gl-picker-size">
                        {item.is_dir ? '' : formatFileSize(item.size)}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>

        <footer className="gl-modal-footer">
          <button type="button" className="gl-secondary-btn" onClick={onClose}>
            {tLib('cancel', lang)}
          </button>
          <button
            type="button"
            className="gl-primary-btn"
            disabled={selectedMap.size === 0 || submitting}
            onClick={() => void handleConfirm()}
          >
            {tLib('pickerConfirm', lang, { count: selectedMap.size })}
          </button>
        </footer>
      </div>
    </div>
  );
}
