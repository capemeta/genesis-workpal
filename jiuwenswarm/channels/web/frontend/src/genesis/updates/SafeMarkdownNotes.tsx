import type { ReactNode } from 'react';

/**
 * 受限安全 Markdown 渲染器（用于客户端更新日志 What's New）。
 * 仅解析标题、无序/有序列表、加粗、行内代码与分隔线，不解析原始 HTML 或链接脚本，
 * 100% 向后兼容纯文本更新说明。
 */

function renderInline(text: string): ReactNode[] {
  const tokens: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      tokens.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith('**') && token.endsWith('**')) {
      tokens.push(
        <strong key={key++} className="font-semibold text-text">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith('`') && token.endsWith('`')) {
      tokens.push(
        <code
          key={key++}
          className="rounded border border-border/70 bg-panel-strong px-1.5 py-0.5 font-mono text-[0.85em] text-text"
        >
          {token.slice(1, -1)}
        </code>,
      );
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    tokens.push(text.slice(lastIndex));
  }
  return tokens;
}

export { extractNotesSummary } from './useWorkpalUpdatesStore';

interface SafeMarkdownNotesProps {
  content: string;
  className?: string;
}

export function SafeMarkdownNotes({ content, className }: SafeMarkdownNotesProps) {
  const lines = content.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];
  let listOrdered = false;
  let blockKey = 0;

  const flushList = () => {
    if (listItems.length === 0) return;
    const items = listItems;
    listItems = [];
    if (listOrdered) {
      blocks.push(
        <ol key={blockKey++} className="list-decimal space-y-1 pl-5 text-sm leading-relaxed text-text">
          {items.map((item, idx) => (
            <li key={idx}>{renderInline(item)}</li>
          ))}
        </ol>,
      );
    } else {
      blocks.push(
        <ul key={blockKey++} className="list-disc space-y-1 pl-5 text-sm leading-relaxed text-text">
          {items.map((item, idx) => (
            <li key={idx}>{renderInline(item)}</li>
          ))}
        </ul>,
      );
    }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      flushList();
      continue;
    }
    if (/^---+$/.test(trimmed)) {
      flushList();
      blocks.push(<hr key={blockKey++} className="my-2 border-border/70" />);
      continue;
    }
    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      flushList();
      const level = headingMatch[1].length;
      const headingClass =
        level === 1
          ? 'text-sm font-semibold text-text'
          : level === 2
            ? 'text-xs font-semibold uppercase tracking-wide text-text'
            : 'text-xs font-semibold text-text-muted';
      blocks.push(
        <h4 key={blockKey++} className={`pt-1 ${headingClass}`}>
          {renderInline(headingMatch[2])}
        </h4>,
      );
      continue;
    }
    const ulMatch = trimmed.match(/^[-*+]\s+(.+)$/);
    if (ulMatch) {
      if (listItems.length > 0 && listOrdered) flushList();
      listOrdered = false;
      listItems.push(ulMatch[1]);
      continue;
    }
    const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
    if (olMatch) {
      if (listItems.length > 0 && !listOrdered) flushList();
      listOrdered = true;
      listItems.push(olMatch[1]);
      continue;
    }
    flushList();
    blocks.push(
      <p key={blockKey++} className="text-sm leading-relaxed text-text">
        {renderInline(trimmed)}
      </p>,
    );
  }

  flushList();

  return <div className={`space-y-2 ${className ?? ''}`}>{blocks}</div>;
}
