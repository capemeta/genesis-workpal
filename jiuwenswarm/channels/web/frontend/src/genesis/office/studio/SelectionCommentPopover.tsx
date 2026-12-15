/**
 * Direct-Manipulation Selection AI Comment Capsule ("点击/框选即浮出 → 就地圆角输入 + 确认勾").
 *
 * Mirrors QwenWork's airy in-place revision capsule while supporting multi-range
 * selections (Ctrl/Cmd drag) and scoped server authorization on submit.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Check, LoaderCircle, ShieldCheck, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toA1Ref } from '../core/formulaEval';
import type { CellRangeRect } from '../core/officeEditorModel';

export interface SelectionCommentPreset {
  label: string;
  prompt: string;
}

export interface SelectionCommentPopoverProps {
  sheetName?: string;
  ranges?: CellRangeRect[];
  targetLabels?: string[];
  placeholderRange?: string;
  placeholderText?: string;
  submitTitle?: string;
  presets?: SelectionCommentPreset[];
  extraContent?: ReactNode;
  anchor: { x: number; y: number };
  submitting: boolean;
  onRemoveRange?: (index: number) => void;
  onSubmit: (comment: string) => void;
  onClose: () => void;
  testId?: string;
}

export function formatRangeLabel(range: CellRangeRect): string {
  const start = toA1Ref(range.rowStart, range.colStart);
  if (range.rowEnd - range.rowStart === 1 && range.colEnd - range.colStart === 1) {
    return start;
  }
  const end = toA1Ref(range.rowEnd - 1, range.colEnd - 1);
  return `${start}:${end}`;
}

export function SelectionCommentPopover({
  sheetName = '',
  ranges = [],
  targetLabels = [],
  placeholderRange,
  placeholderText,
  submitTitle,
  presets,
  extraContent,
  anchor,
  submitting,
  onRemoveRange,
  onSubmit,
  onClose,
  testId = 'xlsx-ai-comment-popover',
}: SelectionCommentPopoverProps) {
  const { t } = useTranslation();
  const [comment, setComment] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    const handlePointerDown = (e: MouseEvent) => {
      if (!popoverRef.current?.contains(e.target as Node)) {
        onClose();
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [onClose]);

  const hasMultiRanges = ranges.length > 1;
  const hasCustomTargets = targetLabels.length > 0;
  const hasChips = hasMultiRanges || hasCustomTargets;
  const hasPresets = Boolean(presets && presets.length > 0);
  const hasExtra = Boolean(extraContent);
  const hasAnyTarget = ranges.length > 0 || hasCustomTargets || Boolean(placeholderRange) || Boolean(placeholderText);
  const resolvedRangeLabel =
    placeholderRange ??
    (ranges.length > 0
      ? `${sheetName}!${formatRangeLabel(ranges[0])}${hasMultiRanges ? ` +${ranges.length - 1}` : ''}`
      : targetLabels[0] ?? '');

  const estimatedHeight = 68 + (hasChips ? 30 : 0) + (hasPresets ? 32 : 0) + (hasExtra ? 68 : 0);
  const clampedLeft = Math.max(16, Math.min(anchor.x, window.innerWidth - 368));
  const clampedTop = Math.max(16, Math.min(anchor.y, window.innerHeight - estimatedHeight));

  const handleSubmit = (overrideText?: string) => {
    const trimmed = (overrideText ?? comment).trim();
    if (!trimmed || !hasAnyTarget || submitting) return;
    onSubmit(trimmed);
  };

  const popoverNode = (
    <div
      ref={popoverRef}
      className="office-comment-capsule"
      style={{ left: `${clampedLeft}px`, top: `${clampedTop}px` }}
      role="dialog"
      aria-label={t('office.studio.aiCommentTitle')}
      data-testid={testId}
      onMouseDown={(e) => e.stopPropagation()}
    >
      {hasMultiRanges && (
        <div className="office-ai-popover__ranges">
          {ranges.map((rng, idx) => (
            <span
              key={`${rng.rowStart}:${rng.colStart}:${rng.rowEnd}:${rng.colEnd}:${idx}`}
              className="office-ai-popover__chip"
            >
              <ShieldCheck size={10} />
              <span>
                {sheetName}!{formatRangeLabel(rng)}
              </span>
              {onRemoveRange && (
                <button
                  type="button"
                  className="office-ai-popover__chip-x"
                  aria-label={t('office.studio.removeSelectionRange')}
                  onClick={() => onRemoveRange(idx)}
                >
                  <X size={10} />
                </button>
              )}
            </span>
          ))}
        </div>
      )}

      {!hasMultiRanges && hasCustomTargets && (
        <div className="office-ai-popover__ranges">
          {targetLabels.map((label, idx) => (
            <span key={`${label}:${idx}`} className="office-ai-popover__chip" title={label}>
              <ShieldCheck size={10} className="shrink-0" />
              <span className="truncate">{label}</span>
            </span>
          ))}
        </div>
      )}

      {extraContent}

      <div className="office-comment-capsule__row">
        <input
          ref={inputRef}
          type="text"
          className="office-comment-capsule__input"
          value={comment}
          placeholder={
            placeholderText ??
            t('office.studio.aiCapsulePlaceholder', {
              range: resolvedRangeLabel,
            })
          }
          onChange={(e) => setComment(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSubmit();
            }
          }}
        />
        <button
          type="button"
          className="office-comment-capsule__confirm"
          disabled={!comment.trim() || !hasAnyTarget || submitting}
          title={submitTitle ?? t('office.studio.aiAuthorizeAndSend')}
          aria-label={submitTitle ?? t('office.studio.aiAuthorizeAndSend')}
          onClick={() => handleSubmit()}
        >
          {submitting ? <LoaderCircle className="animate-spin" size={14} /> : <Check size={15} />}
        </button>
      </div>

      {hasPresets && (
        <div className="office-ai-popover__presets">
          {presets!.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className="office-ai-popover__preset"
              disabled={submitting}
              onClick={() => handleSubmit(preset.prompt)}
            >
              {preset.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(popoverNode, document.body) : popoverNode;
}
