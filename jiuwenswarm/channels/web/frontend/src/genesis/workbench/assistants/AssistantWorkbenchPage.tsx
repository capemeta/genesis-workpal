/**
 * P6.1 App Assistant Assembly Workbench Page mounted inside Capability Hub.
 * Features adaptive 3-column wide / 2-column + compact readiness bar layout,
 * zero-trust risk/egress visualization, versioned revisions, and regression testing.
 */

import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  Inbox,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightOpen,
  Play,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { AssistantAssembleTab } from './AssistantAssembleTab';
import { AssistantDistributeTab } from './AssistantDistributeTab';
import { AssistantInboxPanel } from './AssistantInboxPanel';
import { AssistantReadinessPanel } from './AssistantReadinessPanel';
import { AssistantTestTab } from './AssistantTestTab';
import { AssistantVersionsTab } from './AssistantVersionsTab';
import { CreateAssistantDialog } from './CreateAssistantDialog';
import {
  buildReadinessChecklist,
  filterAssistantSummaries,
  groupAssistantsByApp,
  isOwnLocalAppAssistant,
  resolveLocalized,
  sanitizeKebabKey,
  type AssistantFilterKey,
} from './assistantUxHelpers';
import type { AssistantWorkbenchTab } from './types';
import { useAssistantWorkbenchStore } from './useAssistantWorkbenchStore';
import {
  consumePendingAssistantsIntent,
  dispatchOpenWorkbenchApp,
  OPEN_ASSISTANTS_WORKBENCH_EVENT,
  type OpenAssistantsWorkbenchDetail,
} from '../workbenchBridgeEvents';
import './assistantWorkbench.css';

interface AssistantWorkbenchPageProps {
  isActive: boolean;
}

export function AssistantWorkbenchPage({ isActive }: AssistantWorkbenchPageProps) {
  const { t, i18n } = useTranslation();
  const {
    loadingList,
    loadingDetail,
    saving,
    runningTests,
    error,
    conflictDetected,
    assistants,
    policy,
    partsCatalog,
    selectedKey,
    detail,
    previousDerived,
    activeTab,
    testTarget,
    filter,
    searchQuery,
    diffPayload,
    loadInitial,
    selectAssistant,
    setActiveTab,
    setTestTarget,
    setFilter,
    setSearchQuery,
    clearError,
    createAssistant,
    saveDraft,
    freezeRevision,
    loadDiff,
    rollbackToRevision,
    saveTests,
    runTests,
    deleteAssistant,
  } = useAssistantWorkbenchStore();

  const [createOpen, setCreateOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [readinessDrawerOpen, setReadinessDrawerOpen] = useState(false);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [viewMode, setViewMode] = useState<'assemble' | 'inbox'>('assemble');
  const [pendingShareCount, setPendingShareCount] = useState(0);

  useEffect(() => {
    const applyIntent = (evDetail: OpenAssistantsWorkbenchDetail | null | undefined) => {
      if (!evDetail) return;
      setViewMode('assemble');
      if (evDetail.packageKey) {
        void selectAssistant(evDetail.packageKey);
      } else {
        void loadInitial();
      }
      if (evDetail.tab) {
        setActiveTab(evDetail.tab);
      }
    };
    applyIntent(consumePendingAssistantsIntent());
    const handler = (event: Event) => {
      const evDetail = (event as CustomEvent<OpenAssistantsWorkbenchDetail | undefined>).detail;
      consumePendingAssistantsIntent();
      applyIntent(evDetail ?? {});
    };
    window.addEventListener(OPEN_ASSISTANTS_WORKBENCH_EVENT, handler);
    return () => window.removeEventListener(OPEN_ASSISTANTS_WORKBENCH_EVENT, handler);
  }, [loadInitial, selectAssistant, setActiveTab]);

  useEffect(() => {
    if (!readinessDrawerOpen && !confirmDeleteOpen) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === 'Escape') {
        setReadinessDrawerOpen(false);
        setConfirmDeleteOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [readinessDrawerOpen, confirmDeleteOpen]);

  useEffect(() => {
    if (isActive && !partsCatalog && !loadingList) {
      void loadInitial();
    }
  }, [isActive, partsCatalog, loadingList, loadInitial]);

  const filteredAssistants = useMemo(
    () => filterAssistantSummaries(assistants, filter, searchQuery, i18n.language),
    [assistants, filter, searchQuery, i18n.language],
  );

  const groupedAssistants = useMemo(
    () =>
      groupAssistantsByApp(
        filteredAssistants,
        partsCatalog?.apps ?? [],
        t('workbenchAssistants.scope.general'),
      ),
    [filteredAssistants, partsCatalog?.apps, t],
  );

  const canCreatePersonal = Boolean(policy?.capabilities.personal.allowed || policy?.capabilities.enterprise_dev.allowed);
  const canEnterpriseDev = Boolean(policy?.capabilities.enterprise_dev.allowed);

  const handleTryInApp = () => {
    if (!detail) return;
    const firstBinding = detail.workspace.local_target_bindings[0];
    const matchedApp = firstBinding
      ? (partsCatalog?.apps ?? []).find((a) => a.app_instance_id === firstBinding.app_instance_id)
      : undefined;
    dispatchOpenWorkbenchApp({
      appId: matchedApp?.app_id,
      agentId: detail.workspace.draft_body.expert.expert_id,
      drawerIntent: 'chat',
    });
  };

  const handleForkCurrent = async () => {
    if (!detail || !canCreatePersonal) return;
    const srcBody = detail.workspace.draft_body;
    const forkKey = sanitizeKebabKey(
      `${srcBody.package_key}-copy-${Date.now().toString(36).slice(-4)}`,
      `assistant-copy-${Date.now().toString(36).slice(-4)}`,
    );
    const suffixZh = t('workbenchAssistants.actions.forkSuffix');
    const srcNameZh = srcBody.name.zh || srcBody.package_key;
    const forkedZh = `${srcNameZh.slice(0, Math.max(1, 64 - suffixZh.length))}${suffixZh}`;
    const forkedEn = srcBody.name.en ? `${srcBody.name.en.slice(0, 57)} (Copy)` : undefined;
    const latestDigest = detail.revisions[0]?.content_digest ?? '0'.repeat(64);
    const rawOrigin = detail.workspace.origin as string;
    const forkSource: 'official' | 'shared' | 'mine' =
      rawOrigin === 'official' ? 'official' : rawOrigin === 'shared' ? 'shared' : 'mine';
    await createAssistant({
      origin: 'mine',
      draft_body: {
        ...srcBody,
        package_key: forkKey,
        name: {
          zh: forkedZh,
          ...(forkedEn ? { en: forkedEn } : {}),
        },
        provenance: {
          forked_from: {
            source: forkSource,
            package_key: srcBody.package_key,
            content_digest: latestDigest,
          },
        },
      },
      local_target_bindings: detail.workspace.local_target_bindings,
      local_slot_bindings: detail.workspace.local_slot_bindings,
    });
  };

  const canEditCurrent = useMemo(() => {
    if (!detail || !policy) return false;
    if (detail.workspace.origin === 'dev') return policy.capabilities.enterprise_dev.allowed;
    return isOwnLocalAppAssistant(detail.workspace)
      ? policy.capabilities.local_app.allowed
      : policy.capabilities.personal.allowed;
  }, [detail, policy]);

  const readinessSummary = useMemo(() => {
    if (!detail) return null;
    const checks = buildReadinessChecklist(detail);
    return {
      passed: checks.filter((c) => c.status === 'pass').length,
      total: checks.length,
    };
  }, [detail]);

  const filterOptions: Array<{ key: AssistantFilterKey; labelKey: string }> = [
    { key: 'all', labelKey: 'workbenchAssistants.filters.all' },
    { key: 'mine', labelKey: 'workbenchAssistants.filters.mine' },
    { key: 'general', labelKey: 'workbenchAssistants.filters.general' },
    ...(canEnterpriseDev ? [{ key: 'dev' as const, labelKey: 'workbenchAssistants.filters.dev' }] : []),
  ];

  const tabs: Array<{ key: AssistantWorkbenchTab; labelKey: string }> = [
    { key: 'assemble', labelKey: 'workbenchAssistants.tabs.assemble' },
    { key: 'test', labelKey: 'workbenchAssistants.tabs.test' },
    { key: 'versions', labelKey: 'workbenchAssistants.tabs.versions' },
    { key: 'distribute', labelKey: 'workbenchAssistants.tabs.distribute' },
  ];

  return (
    <div
      className={`aw-shell${sidebarCollapsed ? ' is-left-collapsed' : ''}`}
      data-testid="assistant-workbench-page"
    >
      {/* Left assistant catalog rail */}
      <aside className="aw-left" aria-label={t('workbenchAssistants.list.ariaLabel')}>
        <div className="aw-left__head">
          {!sidebarCollapsed && <h2>{t('workbenchAssistants.title')}</h2>}
          <div className="aw-left__head-actions">
            {!sidebarCollapsed && (
              <button
                type="button"
                className="aw-btn aw-btn--primary aw-btn--sm"
                disabled={!canCreatePersonal}
                title={canCreatePersonal ? undefined : t('workbenchAssistants.policy.noCreatePermission')}
                onClick={() => setCreateOpen(true)}
              >
                <Plus size={14} aria-hidden />
                {t('workbenchAssistants.actions.new')}
              </button>
            )}
            <button
              type="button"
              className="aw-icon-btn"
              onClick={() => setSidebarCollapsed((v) => !v)}
              aria-label={
                sidebarCollapsed
                  ? t('workbenchAssistants.actions.expandList')
                  : t('workbenchAssistants.actions.collapseList')
              }
            >
              {sidebarCollapsed ? <PanelLeftOpen size={15} aria-hidden /> : <PanelLeftClose size={15} aria-hidden />}
            </button>
          </div>
        </div>

        {!sidebarCollapsed && (
          <>
            <div className="aw-mode-switch" role="tablist" aria-label={t('workbenchAssistants.modeSwitch.ariaLabel')}>
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === 'assemble'}
                className={`aw-mode-btn${viewMode === 'assemble' ? ' is-active' : ''}`}
                onClick={() => setViewMode('assemble')}
              >
                {t('workbenchAssistants.modeSwitch.mine')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === 'inbox'}
                className={`aw-mode-btn${viewMode === 'inbox' ? ' is-active' : ''}`}
                onClick={() => setViewMode('inbox')}
              >
                <Inbox size={13} aria-hidden />
                <span>{t('workbenchAssistants.modeSwitch.inbox')}</span>
                {pendingShareCount > 0 && (
                  <span className="aw-pill aw-pill--warn aw-tabular">{pendingShareCount}</span>
                )}
              </button>
            </div>

            <div className="aw-search-box">
              <Search size={14} aria-hidden />
              <input
                type="search"
                placeholder={t('workbenchAssistants.list.searchPlaceholder')}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                aria-label={t('workbenchAssistants.list.searchPlaceholder')}
              />
            </div>

            <div className="aw-filter-chips" role="group" aria-label={t('workbenchAssistants.list.filterAria')}>
              {filterOptions.map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  className={`aw-chip${filter === opt.key ? ' is-active' : ''}`}
                  aria-pressed={filter === opt.key}
                  onClick={() => setFilter(opt.key)}
                >
                  {t(opt.labelKey)}
                </button>
              ))}
            </div>

            <div className="aw-list-scroll">
              {loadingList ? (
                <p className="aw-muted aw-pad-sm">{t('common.loading')}</p>
              ) : filteredAssistants.length === 0 ? (
                <div className="aw-empty-inline">
                  <p>{t('workbenchAssistants.list.empty')}</p>
                  {canCreatePersonal && (
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      onClick={() => setCreateOpen(true)}
                    >
                      <Plus size={13} aria-hidden />
                      {t('workbenchAssistants.actions.createFirst')}
                    </button>
                  )}
                </div>
              ) : (
                groupedAssistants.map((bucket) => (
                  <div key={bucket.groupKey} className="aw-list-group">
                    <div className="aw-group-heading">
                      <span>{bucket.label}</span>
                      {bucket.isOwnLocalApp ? (
                        <span className="aw-pill aw-pill--neutral">{t('workbenchAssistants.origin.localApp')}</span>
                      ) : (
                        <span className="aw-tabular">{bucket.items.length}</span>
                      )}
                    </div>
                    {bucket.items.map((item) => {
                      const selected = item.package_key === selectedKey;
                      const tone = item.origin === 'dev' ? 'dev' : 'mine';
                      return (
                        <button
                          key={item.package_key}
                          type="button"
                          className={`aw-list-card aw-list-card--${tone}${selected && viewMode === 'assemble' ? ' is-selected' : ''}`}
                          onClick={() => {
                            setViewMode('assemble');
                            void selectAssistant(item.package_key);
                          }}
                        >
                          <div className="aw-list-card__top">
                            <strong>{resolveLocalized(item.name, i18n.language)}</strong>
                          </div>
                          <div className="aw-list-card__tags">
                            <span className="aw-pill aw-pill--neutral">
                              {item.origin === 'dev'
                                ? t('workbenchAssistants.origin.dev')
                                : item.scope === 'general'
                                  ? t('workbenchAssistants.scope.general')
                                  : t('workbenchAssistants.origin.mine')}
                            </span>
                            <span
                              className={`aw-pill aw-tabular aw-pill--${
                                item.latest_revision_no > 0 && !item.has_unfrozen_changes ? 'safe' : 'warn'
                              }`}
                            >
                              {item.latest_revision_no > 0
                                ? `r${item.latest_revision_no}${item.has_unfrozen_changes ? '*' : ''}`
                                : t('workbenchAssistants.state.draft')}
                            </span>
                          </div>
                          <small className="aw-list-card__desc">
                            {resolveLocalized(item.description, i18n.language)}
                          </small>
                        </button>
                      );
                    })}
                  </div>
                ))
              )}
            </div>

            {policy && (
              <footer className="aw-policy-foot">
                <span>
                  {policy.authenticated
                    ? t('workbenchAssistants.policy.managedFoot')
                    : t('workbenchAssistants.policy.localFoot')}
                </span>
                {policy.offline_expired && (
                  <strong className="aw-tone-warn">
                    {t('workbenchAssistants.policy.offlineExpired')}
                  </strong>
                )}
              </footer>
            )}
          </>
        )}
      </aside>

      {/* Center workspace */}
      <section className="aw-center" aria-label={t('workbenchAssistants.detail.ariaLabel')}>
        {error && (
          <div className="aw-banner aw-banner--danger aw-banner--flush" role="alert">
            <AlertTriangle size={15} aria-hidden />
            <span className="aw-grow">{error}</span>
            {conflictDetected && selectedKey && (
              <button
                type="button"
                className="aw-btn aw-btn--secondary aw-btn--sm"
                onClick={() => void selectAssistant(selectedKey)}
              >
                <RefreshCw size={13} aria-hidden />
                {t('workbenchAssistants.actions.reloadLatest')}
              </button>
            )}
            <button type="button" className="aw-btn aw-btn--ghost aw-btn--sm" onClick={clearError}>
              {t('common.close')}
            </button>
          </div>
        )}

        {viewMode === 'inbox' ? (
          <AssistantInboxPanel onPendingCountChange={setPendingShareCount} />
        ) : !detail ? (
          <div className="aw-empty-stage">
            <div className="aw-empty-stage__mark">
              <Sparkles size={26} aria-hidden />
            </div>
            <h3>{loadingDetail ? t('common.loading') : t('workbenchAssistants.emptyStage.title')}</h3>
            <p className="aw-muted">{t('workbenchAssistants.emptyStage.desc')}</p>
            {canCreatePersonal && !loadingDetail && (
              <button
                type="button"
                className="aw-btn aw-btn--primary"
                onClick={() => setCreateOpen(true)}
              >
                <Plus size={15} aria-hidden />
                {t('workbenchAssistants.actions.createFirst')}
              </button>
            )}
          </div>
        ) : (
          <>
            <header className="aw-center__head">
              <div className="aw-center__title-row">
                <div className="aw-grow">
                  <div className="aw-inline-status">
                    <h1>{resolveLocalized(detail.workspace.draft_body.name, i18n.language)}</h1>
                    <span className="aw-pill aw-pill--neutral aw-mono">
                      {detail.workspace.package_key}
                    </span>
                  </div>
                  <p className="aw-muted">
                    {resolveLocalized(detail.workspace.draft_body.description, i18n.language)}
                  </p>
                </div>
                <div className="aw-row-actions">
                  {canCreatePersonal && (
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm"
                      disabled={saving}
                      onClick={() => void handleForkCurrent()}
                    >
                      <Copy size={13} aria-hidden />
                      {t('workbenchAssistants.actions.forkAsMine')}
                    </button>
                  )}
                  <button
                    type="button"
                    className="aw-btn aw-btn--primary aw-btn--sm"
                    onClick={handleTryInApp}
                  >
                    <Play size={13} aria-hidden />
                    {t('workbenchAssistants.actions.tryInApp')}
                  </button>
                  {readinessSummary && (
                    <button
                      type="button"
                      className="aw-btn aw-btn--secondary aw-btn--sm aw-compact-readiness-btn"
                      onClick={() => setReadinessDrawerOpen(true)}
                    >
                      <CheckCircle2 size={14} aria-hidden />
                      <span className="aw-tabular">
                        {t('workbenchAssistants.readiness.compactBtn', readinessSummary)}
                      </span>
                      <PanelRightOpen size={14} aria-hidden />
                    </button>
                  )}
                  {canEditCurrent && (
                    <button
                      type="button"
                      className="aw-icon-btn"
                      disabled={saving}
                      title={t('workbenchAssistants.actions.deleteAssistant')}
                      aria-label={t('workbenchAssistants.actions.deleteAssistant')}
                      onClick={() => setConfirmDeleteOpen(true)}
                    >
                      <Trash2 size={15} aria-hidden />
                    </button>
                  )}
                </div>
              </div>

              <div className="aw-tabs" role="tablist" aria-label={t('workbenchAssistants.tabs.ariaLabel')}>
                {tabs.map((tab) => {
                  const active = activeTab === tab.key;
                  return (
                    <button
                      key={tab.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      className={`aw-tab${active ? ' is-active' : ''}`}
                      onClick={() => setActiveTab(tab.key)}
                    >
                      {t(tab.labelKey)}
                    </button>
                  );
                })}
              </div>
            </header>

            <div className="aw-center__body">
              {activeTab === 'assemble' && (
                <AssistantAssembleTab
                  detail={detail}
                  previousDerived={previousDerived}
                  partsCatalog={partsCatalog}
                  canEdit={canEditCurrent}
                  saving={saving}
                  onSaveDraft={saveDraft}
                  onFreezeRevision={freezeRevision}
                />
              )}
              {activeTab === 'test' && (
                <AssistantTestTab
                  detail={detail}
                  testTarget={testTarget}
                  canEdit={canEditCurrent}
                  canEnterpriseStaging={canEnterpriseDev}
                  running={runningTests}
                  saving={saving}
                  onChangeTarget={setTestTarget}
                  onSaveSuite={saveTests}
                  onRunTests={runTests}
                />
              )}
              {activeTab === 'versions' && (
                <AssistantVersionsTab
                  detail={detail}
                  diffPayload={diffPayload}
                  canEdit={canEditCurrent}
                  saving={saving}
                  onCompare={loadDiff}
                  onRollback={rollbackToRevision}
                />
              )}
              {activeTab === 'distribute' && (
                <AssistantDistributeTab
                  detail={detail}
                  onPolicyRefreshed={() => {
                    void selectAssistant(detail.workspace.package_key, testTarget);
                  }}
                />
              )}
            </div>
          </>
        )}
      </section>

      {/* Docked right readiness rail on wide viewports (>=1440px) */}
      {viewMode === 'assemble' && detail && (
        <div className="aw-right-dock">
          <AssistantReadinessPanel
            detail={detail}
            testTarget={testTarget}
            onSelectTab={(tab) => setActiveTab(tab)}
          />
        </div>
      )}

      {/* Slide-out readiness drawer for standard laptop viewports (<1440px) */}
      {detail && readinessDrawerOpen && (
        <div
          className="aw-drawer-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={t('workbenchAssistants.readiness.ariaLabel')}
          onClick={() => setReadinessDrawerOpen(false)}
        >
          <div className="aw-drawer-panel" onClick={(e) => e.stopPropagation()}>
            <AssistantReadinessPanel
              detail={detail}
              testTarget={testTarget}
              asDrawer
              onSelectTab={(tab) => {
                setActiveTab(tab);
                setReadinessDrawerOpen(false);
              }}
              onClose={() => setReadinessDrawerOpen(false)}
            />
          </div>
        </div>
      )}

      {detail && confirmDeleteOpen && (
        <div
          className="aw-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="aw-delete-title"
          onClick={() => setConfirmDeleteOpen(false)}
        >
          <div className="aw-modal" onClick={(e) => e.stopPropagation()}>
            <header className="aw-modal__header">
              <div>
                <h2 id="aw-delete-title">{t('workbenchAssistants.deleteConfirm.title')}</h2>
                <p className="aw-muted">
                  {t('workbenchAssistants.deleteConfirm.desc', {
                    name: resolveLocalized(detail.workspace.draft_body.name, i18n.language),
                  })}
                </p>
              </div>
            </header>
            <div className="aw-modal__body">
              <footer className="aw-modal__footer">
                <button
                  type="button"
                  className="aw-btn aw-btn--secondary"
                  onClick={() => setConfirmDeleteOpen(false)}
                >
                  {t('common.cancel')}
                </button>
                <button
                  type="button"
                  className="aw-btn aw-btn--primary"
                  disabled={saving}
                  onClick={async () => {
                    const ok = await deleteAssistant(detail.workspace.package_key);
                    if (ok) setConfirmDeleteOpen(false);
                  }}
                >
                  {t('workbenchAssistants.deleteConfirm.confirm')}
                </button>
              </footer>
            </div>
          </div>
        </div>
      )}

      <CreateAssistantDialog
        open={createOpen}
        saving={saving}
        canDevEnterprise={canEnterpriseDev}
        partsCatalog={partsCatalog}
        onClose={() => setCreateOpen(false)}
        onSubmit={async (payload) => {
          await createAssistant(payload);
        }}
      />
    </div>
  );
}
