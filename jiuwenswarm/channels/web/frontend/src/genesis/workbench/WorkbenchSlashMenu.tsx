import { useTranslation } from 'react-i18next';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Puzzle, Sparkles, Zap } from 'lucide-react';
import type { WorkbenchExplicitSkillSelection } from './types';

export type WorkbenchSlashMenuItem = { description: string; badge: string } & (
  | {
      kind: 'recipe';
      slug: string;
      name: string;
      recipeId: string;
      originalPrompt: string;
      menuPath?: string[];
      metricLabels?: string[];
    }
  | { kind: 'read'; slug: string; name: string }
  | ({ kind: 'method' } & WorkbenchExplicitSkillSelection)
);

export function removeSlashQuery(text: string, start: number, query: string): string {
  if (text.slice(start, start + query.length + 1) !== '/' + query) return text;
  return (text.slice(0, start) + text.slice(start + query.length + 1)).trimStart();
}

interface WorkbenchSlashMenuProps {
  open: boolean;
  state: 'loading' | 'ready' | 'error';
  query: string;
  items: WorkbenchSlashMenuItem[];
  onSelect: (item: WorkbenchSlashMenuItem) => void;
  onClose: () => void;
}

export function filterWorkbenchSlashItems(
  items: WorkbenchSlashMenuItem[],
  query: string,
): WorkbenchSlashMenuItem[] {
  const q = query.trim().toLowerCase();
  if (!q) return items;
  return items.filter((item) => {
    const haystack = [item.name, item.slug, item.description]
      .join(' ')
      .toLowerCase();
    return haystack.includes(q);
  });
}

export function WorkbenchSlashMenu({
  open,
  state,
  query,
  items,
  onSelect,
  onClose,
}: WorkbenchSlashMenuProps) {
  const { t } = useTranslation();
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLDivElement | null>(null);

  const filtered = useMemo(() => filterWorkbenchSlashItems(items, query), [items, query]);

  const orderedGroups = useMemo(() => (['recipe', 'read', 'method'] as const).map((kind) => ({
    key: kind,
    label: t(
      kind === 'recipe'
        ? 'workbenchRecipe.listTitle'
        : kind === 'read'
          ? 'workbenchSkills.flows'
          : 'workbenchSkills.methods',
    ),
    items: filtered.filter((item) => item.kind === kind),
  })).filter((group) => group.items.length), [filtered, t]);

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
    <div className="gwb-slash-menu" role="listbox" aria-label={t('workbenchSkills.pick')} ref={listRef}>
      <div className="gwb-slash-menu__head">
        <span className="gwb-slash-menu__title">
          <Sparkles size={11} />
          {t('workbenchSkills.pick')}
          {query.trim() ? <span className="gwb-slash-menu__query">“{query.trim()}”</span> : null}
        </span>
        <span className="gwb-slash-menu__hint">{t('workbenchSkills.keys')}</span>
      </div>

      {flatItems.length === 0 ? (
        <div className="gwb-slash-menu__empty">{
          t(state === 'error' ? 'workbenchSkills.changed' : state === 'loading' ? 'workbenchSkills.loading' : 'workbenchSkills.none')
        }</div>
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
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => onSelect(item)}
                  >
                    <span className="gwb-slash-menu__item-icon">
                      {item.kind === 'read' || item.kind === 'recipe' ? <Zap size={12} /> : <Puzzle size={12} />}
                    </span>
                    <span className="gwb-slash-menu__item-main">
                      <span className="gwb-slash-menu__item-row">
                        <span className="gwb-slash-menu__item-name">{item.name}</span>
                        {item.badge ? <span className="gwb-slash-menu__item-badge">{item.badge}</span> : null}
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
