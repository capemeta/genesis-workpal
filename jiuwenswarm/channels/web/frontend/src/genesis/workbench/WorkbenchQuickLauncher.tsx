import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRight,
  Command,
  LayoutGrid,
  Plus,
  Search,
  Sparkles,
  Wrench,
  X,
} from 'lucide-react';
import { dispatchLibraryToChat } from '../library/libraryChatBridge';
import { WorkbenchAppIcon } from './WorkbenchAppIcon';
import {
  resolveEffectiveIcon,
  useWorkbenchStore,
} from './useWorkbenchStore';
import './workbench.css';

interface LauncherEntry {
  id: string;
  kind: 'tab' | 'app' | 'skill' | 'action';
  title: string;
  subtitle: string;
  badge: string;
  onSelect: () => void;
  iconAppId?: string;
}

const IS_MAC = typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent || '');
const PRIMARY_SHORTCUT_LABEL = IS_MAC ? '⌥Space' : 'Alt+Space';
const SECONDARY_SHORTCUT_LABEL = IS_MAC ? '⌘K' : 'Ctrl+K';

/**
 * Global Spotlight Quick Launcher (Alt+Space in Electron desktop, Ctrl+K / Alt+Space in web).
 * Suspends native WebContentsView via pushOverlay/popOverlay to guarantee zero z-index occlusion.
 */
export function WorkbenchQuickLauncher() {
  const open = useWorkbenchStore((s) => s.quickLauncherOpen);
  const setOpen = useWorkbenchStore((s) => s.setQuickLauncherOpen);
  const toggleOpen = useWorkbenchStore((s) => s.toggleQuickLauncher);
  const orgApps = useWorkbenchStore((s) => s.orgApps);
  const personalApps = useWorkbenchStore((s) => s.personalApps);
  const openTabs = useWorkbenchStore((s) => s.openTabs);
  const activeTabId = useWorkbenchStore((s) => s.activeTabId);
  const recordedSkills = useWorkbenchStore((s) => s.recordedSkills);
  const preferences = useWorkbenchStore((s) => s.preferences);
  const openApp = useWorkbenchStore((s) => s.openApp);
  const ensureElectronListeners = useWorkbenchStore((s) => s.ensureElectronListeners);
  const focusWorkbenchTab = useWorkbenchStore((s) => s.focusWorkbenchTab);
  const setAiDrawerOpen = useWorkbenchStore((s) => s.setAiDrawerOpen);
  const runAiAnalysis = useWorkbenchStore((s) => s.runAiAnalysis);
  const hideAllEmbeddedViews = useWorkbenchStore((s) => s.hideAllEmbeddedViews);
  const pushOverlay = useWorkbenchStore((s) => s.pushOverlay);
  const popOverlay = useWorkbenchStore((s) => s.popOverlay);

  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  // Bind global Electron workbench listeners (including Alt+Space) on app startup.
  useEffect(() => {
    ensureElectronListeners();
  }, [ensureElectronListeners]);

  // In-window keyboard shortcut fallback (Alt+Space or Ctrl/Cmd+K) for web & desktop renderer focus.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const isAltSpace = event.altKey && !event.ctrlKey && !event.metaKey && event.code === 'Space';
      const isCmdK = (event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k';
      if (isAltSpace || isCmdK) {
        event.preventDefault();
        toggleOpen();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [toggleOpen]);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setActiveIndex(0);
    void pushOverlay();
    const timer = window.setTimeout(() => inputRef.current?.focus(), 20);
    return () => {
      window.clearTimeout(timer);
      popOverlay();
    };
  }, [open, pushOverlay, popOverlay]);

  const allAppsById = useMemo(
    () => new Map([...orgApps, ...personalApps].map((a) => [a.app_id, a])),
    [orgApps, personalApps],
  );

  const entries = useMemo<LauncherEntry[]>(() => {
    const q = query.trim().toLowerCase();
    const list: LauncherEntry[] = [];

    for (const tab of openTabs) {
      if (q && !tab.title.toLowerCase().includes(q) && !tab.url.toLowerCase().includes(q)) continue;
      list.push({
        id: `tab:${tab.tabId}`,
        kind: 'tab',
        title: tab.title,
        subtitle: tab.url,
        badge: '已打开标签',
        iconAppId: tab.appId ?? undefined,
        onSelect: () => {
          setOpen(false);
          focusWorkbenchTab(tab.tabId);
        },
      });
    }

    for (const app of [...orgApps, ...personalApps]) {
      if (openTabs.some((t) => t.appId === app.app_id)) continue;
      if (
        q &&
        !app.name.toLowerCase().includes(q) &&
        !app.group.toLowerCase().includes(q) &&
        !app.url.toLowerCase().includes(q)
      ) {
        continue;
      }
      list.push({
        id: `app:${app.app_id}`,
        kind: 'app',
        title: app.name,
        subtitle: app.description || app.url,
        badge: app.source === 'org' ? '企业系统' : '个人应用',
        iconAppId: app.app_id,
        onSelect: () => {
          setOpen(false);
          void openApp(app, { navigateToPage: true });
        },
      });
    }

    for (const skill of recordedSkills) {
      if (
        q &&
        !skill.name.toLowerCase().includes(q) &&
        !skill.description.toLowerCase().includes(q) &&
        !skill.app_name.toLowerCase().includes(q)
      ) {
        continue;
      }
      list.push({
        id: `skill:${skill.slug}`,
        kind: 'skill',
        title: skill.name,
        subtitle: `${skill.app_name || '业务流程'} · ${skill.step_count} 个录制步骤`,
        badge: '录制技能',
        onSelect: () => {
          setOpen(false);
          if (activeTabId) {
            focusWorkbenchTab(activeTabId);
            setAiDrawerOpen(true);
            const appId = openTabs.find((tab) => tab.tabId === activeTabId)?.appId;
            const app = appId ? allAppsById.get(appId) ?? null : null;
            void runAiAnalysis(
              activeTabId,
              app,
              `请参考已录制的技能「${skill.name}」（${skill.description}），结合当前页面表单和附件协助执行预填与核验。`,
            );
          } else {
            void hideAllEmbeddedViews();
            dispatchLibraryToChat({
              mode: 'new',
              picks: [],
              initialPrompt: `请调用录制技能「${skill.name}」（${skill.slug}）协助完成业务操作。`,
            });
          }
        },
      });
    }

    if (!q || '新任务 对话 multi-agent chat'.includes(q)) {
      list.push({
        id: 'action:new-task',
        kind: 'action',
        title: '发起新多智能体任务',
        subtitle: '切换至 WorkPal 主会话并开启复杂协作任务',
        badge: '快捷指令',
        onSelect: () => {
          setOpen(false);
          void hideAllEmbeddedViews();
          dispatchLibraryToChat({ mode: 'new', picks: [] });
        },
      });
    }

    return list.slice(0, 14);
  }, [
    query,
    openTabs,
    orgApps,
    personalApps,
    recordedSkills,
    activeTabId,
    allAppsById,
    setOpen,
    focusWorkbenchTab,
    openApp,
    setAiDrawerOpen,
    runAiAnalysis,
    hideAllEmbeddedViews,
  ]);

  if (!open) return null;

  const safeIndex = entries.length > 0 ? Math.min(activeIndex, entries.length - 1) : 0;

  return (
    <div
      className="gwb-spotlight-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="应用中心极速唤起框"
      onClick={(e) => {
        if (e.target === e.currentTarget) setOpen(false);
      }}
    >
      <div className="gwb-spotlight">
        <div className="gwb-spotlight__input-row">
          <Search size={16} className="gwb-spotlight__search-icon" />
          <input
            ref={inputRef}
            className="gwb-spotlight__input"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.preventDefault();
                setOpen(false);
              } else if (e.key === 'ArrowDown') {
                e.preventDefault();
                setActiveIndex((prev) => (entries.length ? (prev + 1) % entries.length : 0));
              } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveIndex((prev) => (entries.length ? (prev - 1 + entries.length) % entries.length : 0));
              } else if (e.key === 'Enter' && entries[safeIndex]) {
                e.preventDefault();
                entries[safeIndex].onSelect();
              }
            }}
            placeholder="搜索企业系统、个人应用、已打开标签或录制技能…"
          />
          <span className="gwb-spotlight__kbd">
            <Command size={11} />
            {PRIMARY_SHORTCUT_LABEL}
          </span>
          <button
            type="button"
            className="gwb-icon-btn"
            aria-label="关闭极速唤起框"
            onClick={() => setOpen(false)}
          >
            <X size={15} />
          </button>
        </div>

        <div className="gwb-spotlight__list">
          {entries.length === 0 ? (
            <div className="gwb-spotlight__empty">未找到匹配的应用、标签或技能</div>
          ) : (
            entries.map((entry, idx) => {
              const app = entry.iconAppId ? allAppsById.get(entry.iconAppId) : null;
              return (
                <button
                  key={entry.id}
                  type="button"
                  className={`gwb-spotlight__item${idx === safeIndex ? ' gwb-spotlight__item--active' : ''}`}
                  onMouseEnter={() => setActiveIndex(idx)}
                  onClick={entry.onSelect}
                >
                  <div className="gwb-spotlight__item-icon">
                    {app ? (
                      <WorkbenchAppIcon
                        icon={resolveEffectiveIcon(app, preferences)}
                        fallbackText={app.short_name || app.name}
                        size="xs"
                      />
                    ) : entry.kind === 'skill' ? (
                      <Wrench size={14} />
                    ) : entry.kind === 'action' ? (
                      <Plus size={14} />
                    ) : (
                      <LayoutGrid size={14} />
                    )}
                  </div>
                  <div className="gwb-spotlight__item-body">
                    <div className="gwb-spotlight__item-title">{entry.title}</div>
                    <div className="gwb-spotlight__item-sub">{entry.subtitle}</div>
                  </div>
                  <span className="gwb-spotlight__item-badge">{entry.badge}</span>
                  <ArrowRight size={13} className="gwb-spotlight__item-arrow" />
                </button>
              );
            })
          )}
        </div>

        <div className="gwb-spotlight__foot">
          <span>
            <Sparkles size={12} /> ↑↓ 切换 · Enter 直达 · Esc 关闭
          </span>
          <span>桌面常驻热键 {PRIMARY_SHORTCUT_LABEL} / {SECONDARY_SHORTCUT_LABEL}</span>
        </div>
      </div>
    </div>
  );
}
