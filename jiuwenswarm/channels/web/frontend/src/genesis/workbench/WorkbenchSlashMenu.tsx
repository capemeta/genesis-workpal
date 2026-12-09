/**
 * Slash-triggered & button-triggered explicit skill picker popover for WorkbenchAiDrawer (M2/P1).
 * Groups skills by: Current App -> General Workbench & Office -> Other Apps.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Layers, Puzzle, Sparkles, Zap } from 'lucide-react';
import type { WorkbenchExplicitSkillSelection } from './types';

export interface WorkbenchSlashMenuItem extends WorkbenchExplicitSkillSelection {
  group: 'current_app' | 'general' | 'other_app';
  badge?: string;
}

interface WorkbenchSlashMenuProps {
  open: boolean;
  query: string;
  items: WorkbenchSlashMenuItem[];
  onSelect: (item: WorkbenchSlashMenuItem) => void;
  onClose: () => void;
}

const GROUP_LABELS: Record<WorkbenchSlashMenuItem['group'], string> = {
  current_app: '当前系统技能',
  general: '通用与办公技能',
  other_app: '其他系统技能',
};

export function filterWorkbenchSlashItems(
  items: WorkbenchSlashMenuItem[],
  query: string,
): WorkbenchSlashMenuItem[] {
  const q = query.trim().toLowerCase();
  if (!q) return items;
  return items.filter((item) => {
    const haystack = [item.name, item.slug, item.description, item.app_name || '']
      .join(' ')
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function WorkbenchSlashMenu({
  open,
  query,
  items,
  onSelect,
  onClose,
}: WorkbenchSlashMenuProps) {
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLDivElement | null>(null);

  const filtered = useMemo(() => filterWorkbenchSlashItems(items, query), [items, query]);

  const orderedGroups = useMemo(() => {
    const buckets: Record<WorkbenchSlashMenuItem['group'], WorkbenchSlashMenuItem[]> = {
      current_app: [],
      general: [],
      other_app: [],
    };
    for (const item of filtered) {
      buckets[item.group].push(item);
    }
    const groups: Array<{ key: WorkbenchSlashMenuItem['group']; label: string; items: WorkbenchSlashMenuItem[] }> = [];
    (['current_app', 'general', 'other_app'] as const).forEach((key) => {
      if (buckets[key].length > 0) {
        groups.push({ key, label: GROUP_LABELS[key], items: buckets[key] });
      }
    });
    return groups;
  }, [filtered]);

  const flatItems = useMemo(() => orderedGroups.flatMap((g) => g.items), [orderedGroups]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query, open]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        return;
      }
      if (flatItems.length === 0) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveIndex((prev) => (prev + 1) % flatItems.length);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveIndex((prev) => (prev - 1 + flatItems.length) % flatItems.length);
      } else if (e.key === 'Enter' || e.key === 'Tab') {
        const chosen = flatItems[activeIndex];
        if (chosen) {
          e.preventDefault();
          onSelect(chosen);
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    return () => window.removeEventListener('keydown', handleKeyDown, true);
  }, [open, flatItems, activeIndex, onSelect, onClose]);

  useEffect(() => {
    if (!open || !listRef.current) return;
    const el = listRef.current.querySelector<HTMLElement>(`[data-slash-idx="${activeIndex}"]`);
    el?.scrollIntoView({ block: 'nearest' });
  }, [activeIndex, open]);

  if (!open) return null;

  let runningIndex = 0;

  return (
    <div className="gwb-slash-menu" role="listbox" aria-label="选择要显式调用的技能" ref={listRef}>
      <div className="gwb-slash-menu__head">
        <span className="gwb-slash-menu__title">
          <Sparkles size={11} />
          显式调用技能
          {query.trim() ? <span className="gwb-slash-menu__query">“{query.trim()}”</span> : null}
        </span>
        <span className="gwb-slash-menu__hint">↑↓ 选择 · Enter 确认 · Esc 关闭</span>
      </div>

      {flatItems.length === 0 ? (
        <div className="gwb-slash-menu__empty">未找到匹配的技能，试试其他关键词或在「技能」页录制沉淀</div>
      ) : (
        <div className="gwb-slash-menu__body">
          {orderedGroups.map((group) => (
            <div key={group.key} className="gwb-slash-menu__group">
              <div className="gwb-slash-menu__group-label">{group.label}</div>
              {group.items.map((item) => {
                const idx = runningIndex++;
                const isActive = idx === activeIndex;
                return (
                  <button
                    key={`${item.kind}-${item.slug}`}
                    type="button"
                    role="option"
                    aria-selected={isActive}
                    data-slash-idx={idx}
                    className={`gwb-slash-menu__item${isActive ? ' is-active' : ''}`}
                    onMouseEnter={() => setActiveIndex(idx)}
                    onMouseDown={(e) => {
                      e.preventDefault();
                      onSelect(item);
                    }}
                  >
                    <span className="gwb-slash-menu__item-icon">
                      {item.kind === 'compiled' ? (
                        <Zap size={12} />
                      ) : item.kind === 'recorded' ? (
                        <Layers size={12} />
                      ) : (
                        <Puzzle size={12} />
                      )}
                    </span>
                    <span className="gwb-slash-menu__item-main">
                      <span className="gwb-slash-menu__item-row">
                        <span className="gwb-slash-menu__item-name">{item.name}</span>
                        {item.badge ? <span className="gwb-slash-menu__item-badge">{item.badge}</span> : null}
                        {item.params_schema && item.params_schema.length > 0 ? (
                          <span className="gwb-slash-menu__item-badge gwb-slash-menu__item-badge--param">
                            {item.params_schema.length} 参数
                          </span>
                        ) : null}
                      </span>
                      {item.description ? (
                        <span className="gwb-slash-menu__item-desc">{item.description}</span>
                      ) : null}
                    </span>
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
