import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  ExternalLink,
  Eye,
  Loader2,
  Paperclip,
  Pencil,
  Search,
  Star,
  Trash2,
  X,
} from 'lucide-react';
import { FileIcon, resolveFileIconType } from '../../components/FileIcon';
import type {
  WorkbenchBindingSource,
  WorkbenchSessionDeliverableItem,
  WorkbenchSessionsStorageSummary,
  WorkbenchSessionSummary,
} from './types';
import { fetchWorkbenchDeliverablesApi } from './workbenchApi';
import { resolveBindingSourceLabelKey } from './assistants/assistantUxHelpers';
import { size as formatStorageSize, WorkbenchStorage } from './WorkbenchStorage';

interface WorkbenchHistoryViewProps {
  tabId: string;
  appId: string;
  sessions: WorkbenchSessionSummary[];
  total: number;
  hasMore: boolean;
  loading: boolean;
  storageSummary?: WorkbenchSessionsStorageSummary;
  activeSessionId: string | null;
  previewSessionId: string | null;
  analyzing: boolean;
  deletingSessionIds: Record<string, boolean>;
  onSelectSession: (wbSessionId: string) => void;
  onDeleteSession: (wbSessionId: string) => void;
  onPatchSession: (wbSessionId: string, payload: { title?: string; pinned?: boolean }) => Promise<boolean>;
  onReload: (options: {
    q?: string;
    bindingSource?: WorkbenchBindingSource | '';
    hasFiles?: boolean;
    append?: boolean;
  }) => void;
  onPreviewDeliverable?: (item: WorkbenchSessionDeliverableItem) => void;
  onOpenDeliverableLocal?: (item: WorkbenchSessionDeliverableItem) => void;
  formatTime: (timestampMs: number) => string;
  compact?: boolean;
}

type HistorySubView = 'sessions' | 'deliverables';

function resolveTimeGroupKey(timestampMs: number): 'today' | 'yesterday' | 'week' | 'older' {
  if (!timestampMs) return 'older';
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startYesterday = startToday - 86_400_000;
  const startWeek = startToday - 6 * 86_400_000;
  if (timestampMs >= startToday) return 'today';
  if (timestampMs >= startYesterday) return 'yesterday';
  if (timestampMs >= startWeek) return 'week';
  return 'older';
}

export function WorkbenchHistoryView({
  tabId,
  appId,
  sessions,
  total,
  hasMore,
  loading,
  storageSummary,
  activeSessionId,
  previewSessionId,
  analyzing,
  deletingSessionIds,
  onSelectSession,
  onDeleteSession,
  onPatchSession,
  onReload,
  onPreviewDeliverable,
  onOpenDeliverableLocal,
  formatTime,
  compact = false,
}: WorkbenchHistoryViewProps) {
  const { t } = useTranslation();
  const [subView, setSubView] = useState<HistorySubView>('sessions');
  const [query, setQuery] = useState('');
  const [sourceFilter, setSourceFilter] = useState<WorkbenchBindingSource | ''>('');
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [deliverables, setDeliverables] = useState<WorkbenchSessionDeliverableItem[]>([]);
  const [deliverablesTotal, setDeliverablesTotal] = useState(0);
  const [deliverablesLoading, setDeliverablesLoading] = useState(false);
  const renameInputRef = useRef<HTMLInputElement | null>(null);
  const queryTimerRef = useRef<number | null>(null);
  const didMountFilterRef = useRef(false);

  // Debounced server-side query / source filter for sessions
  useEffect(() => {
    if (!didMountFilterRef.current) {
      didMountFilterRef.current = true;
      return;
    }
    if (queryTimerRef.current !== null) window.clearTimeout(queryTimerRef.current);
    queryTimerRef.current = window.setTimeout(() => {
      onReload({ q: query, bindingSource: sourceFilter, append: false });
    }, 180);
    return () => {
      if (queryTimerRef.current !== null) window.clearTimeout(queryTimerRef.current);
    };
  }, [query, sourceFilter, onReload]);

  // Load deliverables view on demand
  useEffect(() => {
    if (subView !== 'deliverables' || !appId) return;
    const controller = new AbortController();
    setDeliverablesLoading(true);
    void fetchWorkbenchDeliverablesApi(appId, {
      limit: 60,
      offset: 0,
      q: query,
      bindingSource: sourceFilter,
      signal: controller.signal,
    })
      .then((res) => {
        if (controller.signal.aborted) return;
        setDeliverables(Array.isArray(res.deliverables) ? res.deliverables : []);
        setDeliverablesTotal(typeof res.total === 'number' ? res.total : 0);
      })
      .catch(() => {
        if (!controller.signal.aborted) setDeliverables([]);
      })
      .finally(() => {
        if (!controller.signal.aborted) setDeliverablesLoading(false);
      });
    return () => controller.abort();
  }, [subView, appId, query, sourceFilter, sessions.length]);

  useEffect(() => {
    if (renamingId) {
      window.setTimeout(() => {
        renameInputRef.current?.focus();
        renameInputRef.current?.select();
      }, 0);
    }
  }, [renamingId]);

  const groupedSessions = useMemo(() => {
    const pinned = sessions.filter((s) => Boolean(s.pinned));
    const unpinned = sessions.filter((s) => !s.pinned);
    const groups: Array<{ key: string; label: string; items: WorkbenchSessionSummary[] }> = [];
    if (pinned.length > 0) {
      groups.push({ key: 'pinned', label: t('workbenchHistory.groupPinned'), items: pinned });
    }
    const buckets: Record<'today' | 'yesterday' | 'week' | 'older', WorkbenchSessionSummary[]> = {
      today: [],
      yesterday: [],
      week: [],
      older: [],
    };
    for (const item of unpinned) {
      buckets[resolveTimeGroupKey(item.updated_at)].push(item);
    }
    const order: Array<{ key: 'today' | 'yesterday' | 'week' | 'older'; labelKey: string }> = [
      { key: 'today', labelKey: 'workbenchHistory.groupToday' },
      { key: 'yesterday', labelKey: 'workbenchHistory.groupYesterday' },
      { key: 'week', labelKey: 'workbenchHistory.groupWeek' },
      { key: 'older', labelKey: 'workbenchHistory.groupOlder' },
    ];
    for (const entry of order) {
      if (buckets[entry.key].length > 0) {
        groups.push({ key: entry.key, label: t(entry.labelKey), items: buckets[entry.key] });
      }
    }
    return groups;
  }, [sessions, t]);

  const commitRename = async (wbSessionId: string) => {
    const trimmed = renameDraft.trim();
    setRenamingId(null);
    if (!trimmed) return;
    await onPatchSession(wbSessionId, { title: trimmed });
  };

  return (
    <div
      className={`gwb-hist-view${compact ? ' gwb-hist-view--compact' : ''}`}
      data-testid="workbench-history-panel"
      data-tab-id={tabId}
    >
      <div className="gwb-hist-view__top">
        <div className="gwb-hist-seg" role="tablist" aria-label={t('workbenchHistory.subViewAria')}>
          <button
            type="button"
            role="tab"
            aria-selected={subView === 'sessions'}
            className={`gwb-hist-seg__btn${subView === 'sessions' ? ' is-active' : ''}`}
            data-testid="workbench-history-subview-sessions"
            onClick={() => setSubView('sessions')}
          >
            {t('workbenchHistory.tabSessions', { count: total })}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subView === 'deliverables'}
            className={`gwb-hist-seg__btn${subView === 'deliverables' ? ' is-active' : ''}`}
            data-testid="workbench-history-subview-deliverables"
            onClick={() => setSubView('deliverables')}
          >
            {t('workbenchHistory.tabDeliverables')}
            {subView === 'deliverables' && deliverablesTotal > 0 ? ` (${deliverablesTotal})` : ''}
          </button>
        </div>

        <div className="gwb-hist-search">
          <Search size={13} className="gwb-hist-search__icon" aria-hidden="true" />
          <input
            type="text"
            className="gwb-hist-search__input"
            data-testid="workbench-history-search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape' && query) {
                e.preventDefault();
                e.stopPropagation();
                setQuery('');
              }
            }}
            placeholder={
              subView === 'deliverables'
                ? t('workbenchHistory.searchDeliverablesPlaceholder')
                : t('workbenchHistory.searchPlaceholder')
            }
            aria-label={t('workbenchHistory.searchPlaceholder')}
          />
          {query ? (
            <button
              type="button"
              className="gwb-hist-search__clear"
              aria-label={t('workbenchHistory.clearSearch')}
              onClick={() => setQuery('')}
            >
              <X size={12} />
            </button>
          ) : null}
        </div>

        <div className="gwb-hist-filters" role="group" aria-label={t('workbenchHistory.filterSourceAria')}>
          {(['', 'official', 'shared', 'personal'] as const).map((src) => (
            <button
              key={src || 'all'}
              type="button"
              className={`gwb-hist-chip${sourceFilter === src ? ' is-active' : ''}`}
              onClick={() => setSourceFilter(src)}
            >
              {src === ''
                ? t('workbenchHistory.sourceAll')
                : t(resolveBindingSourceLabelKey(src))}
            </button>
          ))}
        </div>
      </div>

      <div className="gwb-hist-view__body">
        {subView === 'deliverables' ? (
          deliverablesLoading && deliverables.length === 0 ? (
            <div className="gwb-hist-empty">
              <Loader2 size={14} className="gwb-spin" />
              <span>{t('workbenchHistory.loading')}</span>
            </div>
          ) : deliverables.length === 0 ? (
            <div className="gwb-hist-empty">{t('workbenchHistory.emptyDeliverables')}</div>
          ) : (
            <div className="gwb-hist-deliv-list">
              {deliverables.map((item, idx) => {
                const missing = item.file_exists === false;
                const canPreview = !missing && Boolean(onPreviewDeliverable && item.download_url);
                const canOpenLocal = !missing && Boolean(onOpenDeliverableLocal && (item.file_path || item.download_url));
                const iconType = resolveFileIconType(item.filename || item.file_path || '');

                return (
                  <div
                    key={`${item.wb_session_id}-${item.filename}-${idx}`}
                    className={`gwb-hist-deliv-card${missing ? ' gwb-hist-deliv-card--missing' : ''}`}
                    data-testid="workbench-deliverable-card"
                  >
                    <div className="gwb-hist-deliv-card__top">
                      <button
                        type="button"
                        className="gwb-hist-deliv-card__identity"
                        disabled={!canPreview}
                        title={
                          missing
                            ? t('workbenchLightbox.fileMissing')
                            : canPreview
                              ? t('workbenchLightbox.clickToPreview', { filename: item.filename })
                              : item.filename
                        }
                        onClick={() => {
                          if (canPreview && onPreviewDeliverable) {
                            onPreviewDeliverable(item);
                          }
                        }}
                      >
                        <span className="gwb-hist-deliv-card__icon" aria-hidden="true">
                          <FileIcon iconType={iconType} size={22} />
                        </span>
                        <span className="gwb-hist-deliv-card__info">
                          <span className="gwb-hist-deliv-card__name" title={item.filename}>
                            {item.filename}
                          </span>
                          <span className="gwb-hist-deliv-card__sub">
                            {item.size_bytes ? `${formatStorageSize(item.size_bytes)} · ` : ''}
                            {formatTime(item.updated_at)}
                            {item.agent_name ? ` · ${item.agent_name}` : ''}
                            {missing ? (
                              <span className="gwb-hist-deliv-card__missing-tag">
                                {t('workbenchFileCard.missingTag')}
                              </span>
                            ) : null}
                          </span>
                        </span>
                      </button>

                      {canPreview || canOpenLocal ? (
                        <div className="gwb-hist-deliv-card__top-actions">
                          {canPreview ? (
                            <button
                              type="button"
                              className="gwb-file-card__icon-btn gwb-file-card__icon-btn--primary"
                              title={t('workbenchLightbox.previewFile')}
                              aria-label={t('workbenchLightbox.previewFileAria', { filename: item.filename })}
                              data-testid="workbench-deliverable-preview"
                              onClick={() => onPreviewDeliverable?.(item)}
                            >
                              <Eye size={15} />
                            </button>
                          ) : null}
                          {canOpenLocal ? (
                            <button
                              type="button"
                              className="gwb-file-card__icon-btn"
                              title={t('workbenchHistory.openLocally')}
                              aria-label={t('workbenchFileCard.openLocallyAria', { filename: item.filename })}
                              data-testid="workbench-deliverable-open"
                              onClick={() => onOpenDeliverableLocal?.(item)}
                            >
                              <ExternalLink size={15} />
                            </button>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                    <div className="gwb-hist-deliv-card__foot">
                      <span className={`gwb-role-badge gwb-role-badge--${item.binding_source}`}>
                        {t(resolveBindingSourceLabelKey(item.binding_source))}
                      </span>
                      <div className="gwb-hist-deliv-card__actions">
                        <button
                          type="button"
                          className="gwb-hist-mini-btn"
                          onClick={() => onSelectSession(item.wb_session_id)}
                        >
                          {t('workbenchHistory.openSourceSession')}
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )
        ) : loading && sessions.length === 0 ? (
          <div className="gwb-hist-empty">
            <Loader2 size={14} className="gwb-spin" />
            <span>{t('workbenchHistory.loading')}</span>
          </div>
        ) : sessions.length === 0 ? (
          <div className="gwb-hist-empty">
            {query || sourceFilter ? t('workbenchHistory.emptyFiltered') : t('workbenchHistory.empty')}
          </div>
        ) : (
          <div className="gwb-hist-groups">
            {groupedSessions.map((group) => (
              <div key={group.key} className="gwb-hist-group">
                <div className="gwb-hist-group__label">
                  <span>{group.label}</span>
                  <span className="gwb-num">{group.items.length}</span>
                </div>
                {group.items.map((item) => {
                  const isPreviewing = previewSessionId === item.wb_session_id;
                  const isCurrent = !previewSessionId && activeSessionId === item.wb_session_id;
                  const source = item.binding_identity?.binding_source || 'personal';
                  const totalFiles =
                    (item.attachment_count || 0) +
                    (item.artifact_count || 0) +
                    (item.screenshot_count || 0);
                  const isRenaming = renamingId === item.wb_session_id;
                  const isConfirmingDel = confirmDeleteId === item.wb_session_id;
                  const isDeleting = Boolean(deletingSessionIds[item.wb_session_id]);
                  const previews = item.deliverable_previews || [];

                  return (
                    <div
                      key={item.wb_session_id}
                      className={`gwb-hist-card${isCurrent || isPreviewing ? ' is-active' : ''}${isConfirmingDel ? ' is-confirming' : ''}`}
                    >
                      <div
                        className="gwb-hist-card__main"
                        role="button"
                        tabIndex={0}
                        onClick={() => {
                          if (isRenaming || isConfirmingDel) return;
                          onSelectSession(item.wb_session_id);
                        }}
                        onKeyDown={(e) => {
                          if (isRenaming || isConfirmingDel) return;
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            onSelectSession(item.wb_session_id);
                          }
                        }}
                      >
                        <div className="gwb-hist-card__row">
                          {isRenaming ? (
                            <input
                              ref={renameInputRef}
                              type="text"
                              className="gwb-hist-rename-input"
                              value={renameDraft}
                              maxLength={120}
                              onClick={(e) => e.stopPropagation()}
                              onChange={(e) => setRenameDraft(e.target.value)}
                              onBlur={() => void commitRename(item.wb_session_id)}
                              onKeyDown={(e) => {
                                e.stopPropagation();
                                if (e.key === 'Enter') void commitRename(item.wb_session_id);
                                if (e.key === 'Escape') {
                                  e.preventDefault();
                                  setRenamingId(null);
                                }
                              }}
                            />
                          ) : (
                            <span className="gwb-hist-card__title" title={item.title}>
                              {item.pinned ? (
                                <Star size={11} className="gwb-hist-card__star" fill="currentColor" aria-hidden="true" />
                              ) : null}
                              {item.title || t('workbenchHistory.untitled')}
                            </span>
                          )}
                          {!isRenaming ? (
                            <span className="gwb-hist-card__time gwb-num">{formatTime(item.updated_at)}</span>
                          ) : null}
                        </div>

                        <div className="gwb-hist-card__meta">
                          <span className={`gwb-role-badge gwb-role-badge--${source}`}>
                            {t(resolveBindingSourceLabelKey(source))}
                          </span>
                          {item.agent_name ? (
                            <span className="gwb-hist-card__agent">{item.agent_name}</span>
                          ) : null}
                          {isPreviewing ? (
                            <span className="gwb-ai-history-item__status">{t('workbenchHistory.statusPreview')}</span>
                          ) : isCurrent ? (
                            <span className="gwb-ai-history-item__status">{t('workbenchHistory.statusCurrent')}</span>
                          ) : null}
                          <span className="gwb-num">
                            {t('workbenchHistory.messageCount', { count: item.message_count })}
                          </span>
                          {totalFiles > 0 && previews.length === 0 ? (
                            <span className="gwb-ai-history-item__tag">
                              <Paperclip size={10} />
                              {t('workbenchHistory.fileCount', { count: totalFiles })}
                            </span>
                          ) : null}
                        </div>

                        {previews.length > 0 ? (
                          <div className="gwb-hist-card__files">
                            {previews.slice(0, 2).map((p, idx) => (
                              <span key={`${p.filename}-${idx}`} className="gwb-hist-file-chip" title={p.filename}>
                                <Paperclip size={10} aria-hidden="true" />
                                <span>{p.filename}</span>
                              </span>
                            ))}
                            {previews.length > 2 ? (
                              <span className="gwb-hist-file-chip">+{previews.length - 2}</span>
                            ) : null}
                          </div>
                        ) : null}
                      </div>

                      {!isRenaming ? (
                        <div className="gwb-hist-card__ops" onClick={(e) => e.stopPropagation()}>
                          {isDeleting ? (
                            <span className="gwb-ai-history-item__deleting" role="status">
                              <Loader2 size={12} className="gwb-spin" />
                            </span>
                          ) : isConfirmingDel ? (
                            <span className="gwb-ai-history-item__confirm" role="alertdialog" aria-label={t('workbenchHistory.confirmDelete')}>
                              <button
                                type="button"
                                className="gwb-ai-history-item__confirm-yes"
                                onClick={() => {
                                  setConfirmDeleteId(null);
                                  onDeleteSession(item.wb_session_id);
                                }}
                              >
                                {t('workbenchHistory.confirmDelete')}
                              </button>
                              <button
                                type="button"
                                className="gwb-ai-history-item__confirm-no"
                                onClick={() => setConfirmDeleteId(null)}
                              >
                                {t('workbenchHistory.cancel')}
                              </button>
                            </span>
                          ) : (
                            <>
                              <button
                                type="button"
                                className={`gwb-hist-op-btn${item.pinned ? ' is-pinned' : ''}`}
                                title={item.pinned ? t('workbenchHistory.unpin') : t('workbenchHistory.pin')}
                                aria-label={item.pinned ? t('workbenchHistory.unpin') : t('workbenchHistory.pin')}
                                onClick={() => void onPatchSession(item.wb_session_id, { pinned: !item.pinned })}
                              >
                                <Star size={12} fill={item.pinned ? 'currentColor' : 'none'} />
                              </button>
                              <button
                                type="button"
                                className="gwb-hist-op-btn"
                                title={t('workbenchHistory.rename')}
                                aria-label={t('workbenchHistory.rename')}
                                onClick={() => {
                                  setConfirmDeleteId(null);
                                  setRenamingId(item.wb_session_id);
                                  setRenameDraft(item.title || '');
                                }}
                              >
                                <Pencil size={12} />
                              </button>
                              <button
                                type="button"
                                className="gwb-hist-op-btn gwb-hist-op-btn--danger"
                                title={t('workbenchHistory.delete')}
                                aria-label={t('workbenchHistory.delete')}
                                onClick={() => setConfirmDeleteId(item.wb_session_id)}
                              >
                                <Trash2 size={12} />
                              </button>
                            </>
                          )}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ))}

            {hasMore ? (
              <button
                type="button"
                className="gwb-hist-load-more"
                disabled={loading}
                data-testid="workbench-history-load-more"
                onClick={() => onReload({ q: query, bindingSource: sourceFilter, append: true })}
              >
                {loading ? <Loader2 size={12} className="gwb-spin" /> : null}
                <span>{t('workbenchHistory.loadMore', { shown: sessions.length, total })}</span>
              </button>
            ) : null}
          </div>
        )}
      </div>

      <div className="gwb-hist-view__foot">
        <div className="gwb-hist-view__summary gwb-num">
          <span>
            {t('workbenchHistory.storageFoot', {
              count: total,
              size: formatStorageSize(storageSummary?.app_total_bytes ?? 0),
              retention: storageSummary?.retention_days
                ? t('workbenchStorage.days', { days: storageSummary.retention_days })
                : t('workbenchStorage.keep'),
            })}
          </span>
        </div>
        {(() => {
          const storageSessionId =
            previewSessionId || activeSessionId || sessions[0]?.wb_session_id || null;
          return storageSessionId ? (
            <WorkbenchStorage key={storageSessionId} sessionId={storageSessionId} busy={analyzing} />
          ) : null;
        })()}
      </div>
    </div>
  );
}
