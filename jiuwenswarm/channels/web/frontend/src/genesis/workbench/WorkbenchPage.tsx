import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Building2,
  Command,
  ExternalLink,
  Pencil,
  Pin,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Star,
  Trash2,
  Upload,
} from 'lucide-react';
import { AppMarketPanel, type AppMarketEditTarget } from '../../components/AppMarketPanel';
import { webRequest } from '../../services/webClient';
import { useGenesisAuthStore } from '../auth/useGenesisAuthStore';
import { StorageManager } from './StorageManager';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import { WorkbenchAppModal } from './WorkbenchAppModal';
import { WorkbenchEmbeddedView } from './WorkbenchEmbeddedView';
import type { WorkbenchApp, WorkbenchHubTab } from './types';
import {
  resolveEffectiveIcon,
  resolveEffectiveOpenMode,
  useWorkbenchStore,
} from './useWorkbenchStore';
import './workbench.css';

export interface WorkbenchPageProps {
  isActive: boolean;
  onEditApp: (target: AppMarketEditTarget, isCurrent: () => boolean) => Promise<void>;
}

interface LocalAiAppSummary {
  app_id: string;
  name: string;
  version?: string;
  description?: string;
  icon_url?: string;
  source?: string;
}

export function WorkbenchPage({ isActive, onEditApp }: WorkbenchPageProps) {
  const authenticated = useWorkbenchStore((s) => s.authenticated);
  const orgName = useWorkbenchStore((s) => s.orgName);
  const syncError = useWorkbenchStore((s) => s.syncError);
  const loading = useWorkbenchStore((s) => s.loading);
  const refreshing = useWorkbenchStore((s) => s.refreshing);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const maxDockItems = useWorkbenchStore((s) => s.maxDockItems);
  const activeHubTab = useWorkbenchStore((s) => s.activeHubTab);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const ssoUnsupportedAppIds = useWorkbenchStore((s) => s.ssoUnsupportedAppIds);

  const loadCatalog = useWorkbenchStore((s) => s.loadCatalog);
  const toggleQuickLauncher = useWorkbenchStore((s) => s.toggleQuickLauncher);
  const refreshPlatform = useWorkbenchStore((s) => s.refreshPlatform);
  const setActiveHubTab = useWorkbenchStore((s) => s.setActiveHubTab);
  const toggleFavorite = useWorkbenchStore((s) => s.toggleFavorite);
  const toggleDock = useWorkbenchStore((s) => s.toggleDock);
  const deletePersonalApp = useWorkbenchStore((s) => s.deletePersonalApp);
  const importBookmarks = useWorkbenchStore((s) => s.importBookmarks);
  const openApp = useWorkbenchStore((s) => s.openApp);

  const openLoginDialog = useGenesisAuthStore((s) => s.openLoginDialog);
  const authStoreAuthenticated = useGenesisAuthStore((s) => s.authenticated);
  const storageOwner = useGenesisAuthStore(({ session }) =>
    JSON.stringify([session?.issuer, session?.user?.tenant_id, session?.user?.sub]));
  const authStoreOrgName = useGenesisAuthStore((s) => s.session?.user?.tenant_name || null);

  const [searchQuery, setSearchQuery] = useState('');
  const [selectedOrgGroup, setSelectedOrgGroup] = useState('全部');
  const [modalOpen, setModalOpen] = useState(false);
  const [editingApp, setEditingApp] = useState<WorkbenchApp | null>(null);
  const [localAiApps, setLocalAiApps] = useState<LocalAiAppSummary[]>([]);
  const [aiHeaderActionsSlot, setAiHeaderActionsSlot] = useState<HTMLDivElement | null>(null);
  const bookmarkInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (isActive) {
      void loadCatalog(true);
      void webRequest<{ apps?: LocalAiAppSummary[] }>('app_market.list', {})
        .then((res) => {
          setLocalAiApps(Array.isArray(res?.apps) ? res.apps : []);
        })
        .catch(() => {
          // Local app market may be unavailable in pure dev/offline states.
        });
    }
  }, [isActive, authStoreAuthenticated, loadCatalog]);

  const allAppsById = useMemo(
    () => new Map([...orgApps, ...personalApps].map((app) => [app.app_id, app])),
    [orgApps, personalApps],
  );

  const normalizedQuery = searchQuery.trim().toLowerCase();

  const matchesSearch = (app: WorkbenchApp) => {
    if (!normalizedQuery) return true;
    return (
      app.name.toLowerCase().includes(normalizedQuery) ||
      app.description.toLowerCase().includes(normalizedQuery) ||
      app.group.toLowerCase().includes(normalizedQuery) ||
      app.url.toLowerCase().includes(normalizedQuery)
    );
  };

  const favoriteApps = useMemo(() => {
    return preferences.favorite_ids
      .map((id) => allAppsById.get(id))
      .filter((app): app is WorkbenchApp => Boolean(app))
      .filter(matchesSearch);
  }, [preferences.favorite_ids, allAppsById, normalizedQuery]);

  const orgGroups = useMemo(() => {
    const groups = Array.from(new Set(orgApps.map((app) => app.group).filter(Boolean)));
    return ['全部', ...groups];
  }, [orgApps]);

  const filteredOrgApps = useMemo(() => {
    return orgApps.filter((app) => {
      if (preferences.org_overrides[app.app_id]?.hidden) return false;
      if (selectedOrgGroup !== '全部' && app.group !== selectedOrgGroup) return false;
      return matchesSearch(app);
    });
  }, [orgApps, preferences.org_overrides, selectedOrgGroup, normalizedQuery]);

  const filteredPersonalApps = useMemo(
    () => personalApps.filter(matchesSearch),
    [personalApps, normalizedQuery],
  );

  const effectiveAuthenticated = authenticated || authStoreAuthenticated;
  const effectiveOrgName = orgName || authStoreOrgName;

  const filteredLocalAiApps = useMemo(() => {
    if (!normalizedQuery) return localAiApps;
    return localAiApps.filter(
      (app) =>
        (app.name || '').toLowerCase().includes(normalizedQuery) ||
        (app.description || '').toLowerCase().includes(normalizedQuery),
    );
  }, [localAiApps, normalizedQuery]);

  const handleBookmarkImport = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    const html = await file.text();
    await importBookmarks(html, '导入书签');
  };

  const openCreateModal = () => {
    setEditingApp(null);
    setModalOpen(true);
  };

  const openEditModal = (app: WorkbenchApp) => {
    setEditingApp(app);
    setModalOpen(true);
  };

  const renderBusinessTile = (app: WorkbenchApp) => {
    const isFav = preferences.favorite_ids.includes(app.app_id);
    const isDocked = preferences.dock_ids.includes(app.app_id);
    const icon = resolveEffectiveIcon(app, preferences);
    const mode = resolveEffectiveOpenMode(app, preferences);

    return (
      <div
        key={app.app_id}
        className="gwb-tile"
        role="button"
        tabIndex={0}
        onClick={() => void openApp(app, { navigateToPage: false })}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            void openApp(app, { navigateToPage: false });
          }
        }}
      >
        <WorkbenchAppIcon icon={icon} fallbackText={app.short_name || app.name} size="md" />
        <div className="gwb-tile__body">
          <div className="gwb-tile__title-row">
            <span className="gwb-tile__name">{app.name}</span>
            {app.badge_text ? <span className="gwb-tag gwb-tag--org">{app.badge_text}</span> : null}
            {typeof app.badge_count === 'number' && app.badge_count > 0 ? (
              <span className="gwb-count-pill">{app.badge_count > 99 ? '99+' : app.badge_count}</span>
            ) : null}
          </div>
          <div className="gwb-tile__desc" title={app.description || app.url}>
            {app.description || app.url}
          </div>
          <div className="gwb-tile__tags">
            <span className={`gwb-tag ${app.source === 'org' ? 'gwb-tag--org' : 'gwb-tag--personal'}`}>
              {app.source === 'org' ? '企业公共' : '个人添加'}
            </span>
            {app.source === 'org' && app.auth_mode === 'oidc_sso' && !ssoUnsupportedAppIds[app.app_id] ? (
              <span className="gwb-tag gwb-tag--sso">启元 SSO</span>
            ) : app.source === 'org' && app.auth_mode === 'gateway_ticket' && Boolean(app.sso_launch_url) ? (
              <span className="gwb-tag gwb-tag--sso">网关免登</span>
            ) : null}
            <span className="gwb-tag gwb-tag--muted">
              {mode === 'external' ? '系统浏览器' : '内置标签'}
            </span>
          </div>
        </div>

        <div className="gwb-tile__actions">
          <button
            type="button"
            className={`gwb-tile-act${isFav ? ' gwb-tile-act--fav' : ''}`}
            title={isFav ? '移出我的常用' : '收藏到我的常用'}
            onClick={(e) => {
              e.stopPropagation();
              void toggleFavorite(app.app_id);
            }}
          >
            <Star size={13} fill={isFav ? 'currentColor' : 'none'} />
          </button>
          <button
            type="button"
            className={`gwb-tile-act${isDocked ? ' gwb-tile-act--dock' : ''}`}
            title={isDocked ? '从左侧常用取消固定' : `固定到左侧常用（上限 ${maxDockItems}）`}
            onClick={(e) => {
              e.stopPropagation();
              void toggleDock(app.app_id);
            }}
          >
            <Pin size={13} />
          </button>
          <button
            type="button"
            className="gwb-tile-act"
            title="在系统浏览器打开"
            onClick={(e) => {
              e.stopPropagation();
              void openApp(app, { forceMode: 'external' });
            }}
          >
            <ExternalLink size={13} />
          </button>
          <button
            type="button"
            className="gwb-tile-act"
            title="自定义图标与配置"
            onClick={(e) => {
              e.stopPropagation();
              openEditModal(app);
            }}
          >
            <Pencil size={12} />
          </button>
          {app.source === 'personal' ? (
            <button
              type="button"
              className="gwb-tile-act gwb-tile-act--danger"
              title="删除个人应用"
              onClick={(e) => {
                e.stopPropagation();
                void deletePersonalApp(app.app_id);
              }}
            >
              <Trash2 size={12} />
            </button>
          ) : null}
        </div>
      </div>
    );
  };

  const tabs: Array<{ key: WorkbenchHubTab; label: string }> = [
    { key: 'all', label: '全部总览' },
    { key: 'business', label: '业务系统' },
    { key: 'ai', label: '小应用' },
  ];

  return (
    <div className="gwb-page" data-testid="genesis-workbench-page">
      <WorkbenchEmbeddedView isPageActive={isActive} allAppsById={allAppsById} />

      {activeTabId === null ? (
        <>
          {/* Unified Workbench Header (Aligned with CapabilityHubBar) */}
          <header className="gwb-header">
            <div className="gwb-header__left">
              <h1 className="gwb-header__title">应用中心</h1>
              <span className="gwb-header__vsep" aria-hidden="true" />
              <div className="gwb-seg-tabs" role="tablist" aria-label="应用中心视图切换">
                {tabs.map((tab) => (
                  <button
                    key={tab.key}
                    type="button"
                    role="tab"
                    aria-selected={activeHubTab === tab.key}
                    className={`gwb-seg-tab${activeHubTab === tab.key ? ' gwb-seg-tab--active' : ''}`}
                    onClick={() => setActiveHubTab(tab.key)}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            {activeHubTab === 'ai' ? (
              <div ref={setAiHeaderActionsSlot} className="gwb-header__right" />
            ) : (
              <div className="gwb-header__right">
                <StorageManager key={storageOwner} />
                <div className="gwb-search">
                  <Search size={14} className="gwb-search__icon" />
                  <input
                    className="gwb-search__input"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="搜索企业系统或常用网址…"
                  />
                </div>
                <button
                  type="button"
                  className="gwb-btn-secondary"
                  title={
                    typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent || '')
                      ? '全局极速唤起框（快捷键 ⌥Space / ⌘K）'
                      : '全局极速唤起框（快捷键 Alt+Space / Ctrl+K）'
                  }
                  onClick={toggleQuickLauncher}
                >
                  <Command size={13} />
                  {typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent || '')
                    ? '⌥Space'
                    : 'Alt+Space'}
                </button>
                <button
                  type="button"
                  className="gwb-btn-secondary"
                  title="同步企业应用中心目录"
                  disabled={refreshing}
                  onClick={() => void refreshPlatform()}
                >
                  <RefreshCw size={13} className={refreshing ? 'gwb-spin' : ''} />
                  刷新
                </button>
                <button type="button" className="gwb-btn-primary" onClick={openCreateModal}>
                  <Plus size={14} />
                  添加应用
                </button>
              </div>
            )}
          </header>

          {activeHubTab === 'ai' ? (
            <div className="gwb-ai-market-wrap">
              <AppMarketPanel
                onEdit={onEditApp}
                showPageHeader={false}
                resourceActionsPortalTarget={aiHeaderActionsSlot}
              />
            </div>
          ) : (
            <div className="gwb-scroll">
              {syncError ? (
                <div className="gwb-notice-bar" role="status">
                  <span>{syncError.message}</span>
                </div>
              ) : null}

              {/* Favorites Strip (Decoupled from Left Rail Dock) */}
              {activeHubTab === 'all' && favoriteApps.length > 0 ? (
                <section className="gwb-section">
                  <div className="gwb-section__head">
                    <div className="gwb-section__title-group">
                      <Star size={15} className="gwb-section__star" />
                      <h2 className="gwb-section__title">我的常用</h2>
                      <span className="gwb-section__sub">
                        应用中心高频收藏（与左侧「常用」独立管理，不限数量）
                      </span>
                    </div>
                  </div>
                  <div className="gwb-fav-grid">
                    {favoriteApps.map((app) => {
                      const isDocked = preferences.dock_ids.includes(app.app_id);
                      const icon = resolveEffectiveIcon(app, preferences);
                      return (
                        <div
                          key={app.app_id}
                          className="gwb-fav-card"
                          role="button"
                          tabIndex={0}
                          onClick={() => void openApp(app, { navigateToPage: false })}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              void openApp(app, { navigateToPage: false });
                            }
                          }}
                        >
                          <WorkbenchAppIcon icon={icon} fallbackText={app.short_name || app.name} size="sm" />
                          <div className="gwb-fav-card__meta">
                            <div className="gwb-fav-card__name">{app.name}</div>
                            <div className="gwb-fav-card__sub">
                              {isDocked ? '已固定左侧常用' : app.group}
                            </div>
                          </div>
                          <div className="gwb-fav-card__actions">
                            <button
                              type="button"
                              className="gwb-tile-act gwb-tile-act--fav"
                              title="移出我的常用"
                              onClick={(e) => {
                                e.stopPropagation();
                                void toggleFavorite(app.app_id);
                              }}
                            >
                              <Star size={12} fill="currentColor" />
                            </button>
                            <button
                              type="button"
                              className={`gwb-tile-act${isDocked ? ' gwb-tile-act--dock' : ''}`}
                              title={isDocked ? '移出左侧常用' : '固定到左侧常用'}
                              onClick={(e) => {
                                e.stopPropagation();
                                void toggleDock(app.app_id);
                              }}
                            >
                              <Pin size={12} />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              ) : null}

              {/* Organization Public Systems */}
              <section className="gwb-section">
                <div className="gwb-section__head">
                  <div className="gwb-section__title-group">
                    <Building2 size={15} className="gwb-section__org-icon" />
                    <h2 className="gwb-section__title">业务应用系统</h2>
                    {effectiveAuthenticated ? (
                      <span className="gwb-org-badge">
                        来自：{effectiveOrgName || '当前组织'}
                      </span>
                    ) : (
                      <span className="gwb-tag gwb-tag--muted">未连接企业</span>
                    )}
                  </div>
                  {effectiveAuthenticated && orgGroups.length > 1 ? (
                    <div className="gwb-chip-row">
                      {orgGroups.map((grp) => (
                        <button
                          key={grp}
                          type="button"
                          className={`gwb-chip${selectedOrgGroup === grp ? ' gwb-chip--active' : ''}`}
                          onClick={() => setSelectedOrgGroup(grp)}
                        >
                          {grp}
                        </button>
                      ))}
                    </div>
                  ) : null}
                </div>

                {!effectiveAuthenticated ? (
                  <div className="gwb-offline-banner">
                    <div>
                      <div className="gwb-offline-banner__title">
                        登录启元 AI 账号，同步业务应用系统与 SSO 单点登录
                      </div>
                      <div className="gwb-offline-banner__desc">
                        未登录时，下方个人添加的常用系统与本机小应用依然完全离线可用。
                      </div>
                    </div>
                    <button
                      type="button"
                      className="gwb-btn-primary"
                      onClick={() => openLoginDialog('login')}
                    >
                      登录启元 AI
                    </button>
                  </div>
                ) : loading && orgApps.length === 0 ? (
                  <div className="gwb-empty-card">正在同步企业应用中心应用…</div>
                ) : filteredOrgApps.length === 0 ? (
                  <div className="gwb-empty-card">
                    当前组织暂未配置业务应用系统，可在启元 Studio 配置后点右上角「刷新」同步。
                  </div>
                ) : (
                  <div className="gwb-tile-grid">{filteredOrgApps.map(renderBusinessTile)}</div>
                )}
              </section>

              {/* Personal Custom Apps */}
              <section className="gwb-section">
                <div className="gwb-section__head">
                  <div className="gwb-section__title-group">
                    <Sparkles size={15} className="gwb-section__personal-icon" />
                    <h2 className="gwb-section__title">个人添加</h2>
                    <span className="gwb-section__sub">
                      支持自动识别网址、自定义图标与固定至左侧常用
                    </span>
                  </div>
                  <div>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      onClick={() => bookmarkInputRef.current?.click()}
                    >
                      <Upload size={12} />
                      导入浏览器书签
                    </button>
                    <input
                      ref={bookmarkInputRef}
                      type="file"
                      accept=".html,.htm,text/html"
                      style={{ display: 'none' }}
                      onChange={handleBookmarkImport}
                    />
                  </div>
                </div>
                <div className="gwb-tile-grid">
                  {filteredPersonalApps.map(renderBusinessTile)}
                  <button type="button" className="gwb-add-tile" onClick={openCreateModal}>
                    <Plus size={16} />
                    <span>添加我的常用网址</span>
                  </button>
                </div>
              </section>

              {/* Installed Local AI Apps Preview in 'all' view */}
              {activeHubTab === 'all' ? (
                <section className="gwb-section">
                  <div className="gwb-section__head">
                    <div className="gwb-section__title-group">
                      <Sparkles size={15} className="gwb-section__org-icon" />
                      <h2 className="gwb-section__title">本机小应用</h2>
                      <span className="gwb-section__sub">
                        {localAiApps.length > 0
                          ? `已安装 ${localAiApps.length} 个交互式小应用 · 点击前往管理或运行`
                          : '独立安装运行型交互式 AI 软件，完整保留原应用中心管理与资源监控能力'}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="gwb-btn-secondary gwb-btn-sm"
                      onClick={() => setActiveHubTab('ai')}
                    >
                      管理全部小应用 →
                    </button>
                  </div>
                  {filteredLocalAiApps.length > 0 ? (
                    <div className="gwb-tile-grid">
                      {filteredLocalAiApps.slice(0, 8).map((item) => (
                        <div
                          key={item.app_id}
                          className="gwb-tile"
                          role="button"
                          tabIndex={0}
                          onClick={() => setActiveHubTab('ai')}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              setActiveHubTab('ai');
                            }
                          }}
                        >
                          <WorkbenchAppIcon
                            icon={
                              item.icon_url
                                ? { type: 'favicon', value: item.icon_url, color: '#2563EB' }
                                : { type: 'text', value: (item.name || 'AI').slice(0, 2), color: '#2563EB' }
                            }
                            fallbackText={item.name || 'AI'}
                            size="md"
                          />
                          <div className="gwb-tile__body">
                            <div className="gwb-tile__title-row">
                              <span className="gwb-tile__name">{item.name}</span>
                              {item.version ? (
                                <span className="gwb-tag gwb-tag--muted">v{item.version}</span>
                              ) : null}
                            </div>
                            <div className="gwb-tile__desc" title={item.description || ''}>
                              {item.description || '本机交互式小应用'}
                            </div>
                            <div className="gwb-tile__tags">
                              <span className="gwb-tag gwb-tag--org">小应用</span>
                              <span className="gwb-tag gwb-tag--muted">
                                {item.source === 'hub' ? 'Hub' : '本地'}
                              </span>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
            </div>
          )}
        </>
      ) : null}

      <WorkbenchAppModal
        open={modalOpen}
        editingApp={editingApp}
        onClose={() => setModalOpen(false)}
      />
    </div>
  );
}
