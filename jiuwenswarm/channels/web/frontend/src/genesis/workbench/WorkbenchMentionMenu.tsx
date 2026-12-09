import { useEffect, useMemo, useRef, useState } from 'react';
import { AtSign, Check, Globe } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { filterMentionableTabs } from './mentionUtils';

export interface WorkbenchMentionItem {
  kind: 'tab' | 'app';
  id: string;
  title: string;
  url: string;
}

interface WorkbenchMentionMenuProps {
  open: boolean;
  query: string;
  tabs: WorkbenchMentionItem[];
  referencedTabIds: string[];
  onSelect: (tab: WorkbenchMentionItem) => void;
  onClose: () => void;
}

function formatShortHost(rawUrl: string): string {
  const val = (rawUrl || '').trim();
  if (!val) return '';
  try {
    const parsed = new URL(val);
    return parsed.host + parsed.pathname;
  } catch {
    return val;
  }
}

export function WorkbenchMentionMenu({
  open,
  query,
  tabs,
  referencedTabIds,
  onSelect,
  onClose,
}: WorkbenchMentionMenuProps) {
  const { t } = useTranslation();
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLDivElement | null>(null);

  const filtered = useMemo(() => filterMentionableTabs(tabs, query), [tabs, query]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query, open, tabs.length]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (filtered.length === 0) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveIndex((prev) => (prev + 1) % filtered.length);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveIndex((prev) => (prev - 1 + filtered.length) % filtered.length);
      } else if (e.key === 'Enter' || e.key === 'Tab') {
        const chosen = filtered[activeIndex];
        if (chosen) {
          e.preventDefault();
          onSelect(chosen);
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    return () => window.removeEventListener('keydown', handleKeyDown, true);
  }, [open, filtered, activeIndex, onSelect, onClose]);

  useEffect(() => {
    if (!open || !listRef.current) return;
    const el = listRef.current.querySelector<HTMLElement>(`[data-mention-idx="${activeIndex}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [activeIndex, open]);

  if (!open) return null;

  return (
    <div
      className="gwb-slash-menu gwb-mention-menu"
      role="listbox"
      aria-label={t('workbenchTabs.mentionTitle')}
      data-testid="workbench-mention-menu"
      ref={listRef}
    >
      <div className="gwb-slash-menu__head">
        <span className="gwb-slash-menu__title">
          <AtSign size={11} />
          {t('workbenchTabs.mentionTitle')}
          {query.trim() ? <span className="gwb-slash-menu__query">“{query.trim()}”</span> : null}
        </span>
        <span className="gwb-slash-menu__hint">↑↓ 选择 · Enter 确认 · Esc 关闭</span>
      </div>

      {filtered.length === 0 ? (
        <div className="gwb-slash-menu__empty">{t('workbenchTabs.mentionEmpty')}</div>
      ) : (
        <div className="gwb-slash-menu__body">
          <div className="gwb-slash-menu__group">
            {filtered.map((item, idx) => {
              const isActive = idx === activeIndex;
              const isLinked = item.kind === 'tab' && referencedTabIds.includes(item.id);
              const host = formatShortHost(item.url);
              return (
                <button
                  key={`${item.kind}:${item.id}`}
                  type="button"
                  role="option"
                  aria-selected={isActive}
                  data-mention-idx={idx}
                  className={`gwb-slash-menu__item${isActive ? ' is-active' : ''}`}
                  onMouseEnter={() => setActiveIndex(idx)}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    onSelect(item);
                  }}
                >
                  <span className="gwb-slash-menu__item-icon">
                    <Globe size={12} />
                  </span>
                  <span className="gwb-slash-menu__item-main">
                    <span className="gwb-slash-menu__item-row">
                      <span className="gwb-slash-menu__item-name">@{item.title}</span>
                      {isLinked ? (
                        <span className="gwb-slash-menu__item-badge">
                          <Check size={10} /> 已联动
                        </span>
                      ) : null}
                      {item.kind === 'app' ? (
                        <span className="gwb-slash-menu__item-badge">{t('workbenchTabs.mentionOpensApp')}</span>
                      ) : null}
                    </span>
                    {host ? <span className="gwb-slash-menu__item-desc">{host}</span> : null}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
