/**
 * Pure utilities for @-mentioning currently opened Workbench tabs in the AI drawer composer.
 * Mirrors backend resolve_mentioned_open_tabs() in jiuwenswarm/genesis_workbench/history_store.py.
 */

import type { WorkbenchOpenTab } from './types';

export interface AtMentionTrigger {
  triggerStart: number;
  query: string;
}

const AFTER_BOUNDARY_RE = /^[\s,，.。;；:：!！?？、()（）[\]【】"'<>]/;

/**
 * Detect an active `@query` mention immediately preceding the textarea cursor.
 * Ignores email-like sequences where an ASCII identifier character precedes `@`.
 */
export function findAtMentionTrigger(value: string, selectionStart: number): AtMentionTrigger | null {
  const beforeCursor = value.slice(0, Math.max(0, selectionStart));
  const atIdx = beforeCursor.lastIndexOf('@');
  if (atIdx < 0) return null;
  if (atIdx > 0 && /[a-zA-Z0-9._-]/.test(beforeCursor[atIdx - 1])) {
    return null;
  }
  const tail = beforeCursor.slice(atIdx + 1);
  if (/\s/.test(tail)) return null;
  return { triggerStart: atIdx, query: tail };
}

/** Filter available page targets by title or URL. */
export function filterMentionableTabs<T extends Pick<WorkbenchOpenTab, 'title' | 'url'>>(tabs: T[], query: string): T[] {
  const q = query.trim().toLowerCase();
  if (!q) return tabs;
  return tabs.filter((tab) => {
    const title = (tab.title || '').toLowerCase();
    const url = (tab.url || '').toLowerCase();
    return title.includes(q) || url.includes(q);
  });
}

/** Replace the active `@query` span with `@<tabTitle> ` and return the updated text and cursor index. */
export function applyAtMentionSelection(
  value: string,
  triggerStart: number,
  selectionStart: number,
  tabTitle: string,
): { nextValue: string; nextCursor: number } {
  const safeStart = Math.max(0, Math.min(triggerStart, value.length));
  const safeEnd = Math.max(safeStart, Math.min(selectionStart, value.length));
  const cleanTitle = (tabTitle || '').trim();
  const inserted = `@${cleanTitle} `;
  const before = value.slice(0, safeStart);
  const after = value.slice(safeEnd).replace(/^\s/, '');
  const nextValue = `${before}${inserted}${after}`;
  return { nextValue, nextCursor: before.length + inserted.length };
}

/**
 * Extract all currently opened tabs mentioned via `@<system_name>` in the prompt.
 * Strictly matches only tabs present in `openTabs` (never closed/unopened systems).
 */
export function extractMentionedOpenTabs(
  prompt: string,
  openTabs: WorkbenchOpenTab[],
  currentTabId = '',
): WorkbenchOpenTab[] {
  const text = String(prompt || '');
  if (!text || !text.includes('@') || !openTabs.length) return [];

  const candidates = openTabs
    .filter((tab) => tab.tabId !== currentTabId && tab.url && (tab.title || '').trim().length > 0)
    .sort((a, b) => b.title.trim().length - a.title.trim().length);

  if (!candidates.length) return [];

  const lowerText = text.toLowerCase();
  const mentioned: WorkbenchOpenTab[] = [];
  const seen = new Set<string>();

  let pos = 0;
  while (pos < lowerText.length) {
    const atIdx = lowerText.indexOf('@', pos);
    if (atIdx < 0) break;
    if (atIdx > 0 && /[a-zA-Z0-9._-]/.test(text[atIdx - 1])) {
      pos = atIdx + 1;
      continue;
    }
    const restLower = lowerText.slice(atIdx + 1);
    let matched: WorkbenchOpenTab | null = null;
    for (const cand of candidates) {
      const cleanTitle = cand.title.trim();
      if (restLower.startsWith(cleanTitle.toLowerCase())) {
        const endIdx = atIdx + 1 + cleanTitle.length;
        const nextChar = text.slice(endIdx, endIdx + 1);
        if (!nextChar || AFTER_BOUNDARY_RE.test(nextChar) || nextChar.charCodeAt(0) > 127) {
          matched = cand;
          break;
        }
      }
    }
    if (matched) {
      const sameTitleCount = candidates.filter((tab) => tab.title.trim().toLowerCase() === matched?.title.trim().toLowerCase()).length;
      if (sameTitleCount === 1 && !seen.has(matched.tabId)) {
        seen.add(matched.tabId);
        mentioned.push(matched);
      }
      pos = atIdx + 1 + matched.title.trim().length;
    } else {
      pos = atIdx + 1;
    }
  }
  return mentioned;
}
