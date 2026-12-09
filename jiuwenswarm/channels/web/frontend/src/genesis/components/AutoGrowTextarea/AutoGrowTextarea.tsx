import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { Maximize2, Minimize2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import './AutoGrowTextarea.css';

export interface AutoGrowTextareaProps {
  id?: string;
  label?: ReactNode;
  required?: boolean;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  hint?: ReactNode;
  maxLength?: number;
  minRows?: number;
  /** Maximum height (px) before inner scrolling activates in default state. */
  maxHeight?: number;
  /** Maximum height (px) when user clicks the expand toggle for long text. */
  expandedMaxHeight?: number;
  /** Allow users to toggle a taller editing view when text grows long. */
  expandable?: boolean;
  expandLabel?: string;
  collapseLabel?: string;
  disabled?: boolean;
  invalid?: boolean;
  className?: string;
  onKeyDown?: (event: KeyboardEvent<HTMLTextAreaElement>) => void;
  testId?: string;
}

const DEFAULT_LINE_HEIGHT_PX = 22;
const VERTICAL_PADDING_PX = 20;

/**
 * Reusable long-text textarea with smooth auto-growth, overflow detection,
 * an inline expand/collapse view toggle for very long content, and a non-overlapping
 * character counter in the field header.
 */
export function AutoGrowTextarea({
  id,
  label,
  required = false,
  value,
  onChange,
  placeholder,
  hint,
  maxLength,
  minRows = 3,
  maxHeight = 200,
  expandedMaxHeight = 440,
  expandable = true,
  expandLabel,
  collapseLabel,
  disabled = false,
  invalid = false,
  className,
  onKeyDown,
  testId,
}: AutoGrowTextareaProps) {
  const { t } = useTranslation();
  const generatedId = useId();
  const textareaId = id ?? generatedId;
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [hasOverflow, setHasOverflow] = useState(false);

  const minHeight = Math.max(56, minRows * DEFAULT_LINE_HEIGHT_PX + VERTICAL_PADDING_PX);
  const activeMaxHeight = expanded ? expandedMaxHeight : maxHeight;

  const syncHeight = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const naturalHeight = el.scrollHeight;
    const clampedHeight = Math.min(Math.max(naturalHeight, minHeight), activeMaxHeight);
    el.style.height = `${clampedHeight}px`;
    el.style.overflowY = naturalHeight > activeMaxHeight ? 'auto' : 'hidden';
    setHasOverflow(naturalHeight > maxHeight - 8);
  }, [minHeight, activeMaxHeight, maxHeight]);

  useLayoutEffect(() => {
    syncHeight();
  }, [value, syncHeight]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      syncHeight();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [syncHeight]);

  const charCount = value.length;
  const isNearLimit = maxLength !== undefined && charCount >= Math.floor(maxLength * 0.9);
  const isAtLimit = maxLength !== undefined && charCount >= maxLength;
  const showExpandButton = expandable && (expanded || hasOverflow || charCount >= 120);

  return (
    <div className={`genesis-ag-field${className ? ` ${className}` : ''}`} data-testid={testId}>
      {label || maxLength !== undefined || showExpandButton ? (
        <div className="genesis-ag-field__head">
          {label ? (
            <label className="genesis-ag-field__label" htmlFor={textareaId}>
              <span>{label}</span>
              {required ? (
                <span className="genesis-ag-field__required" aria-hidden="true">
                  *
                </span>
              ) : null}
            </label>
          ) : (
            <span />
          )}
          <div className="genesis-ag-field__meta">
            {showExpandButton ? (
              <button
                type="button"
                className="genesis-ag-field__expand-btn"
                onClick={() => setExpanded((prev) => !prev)}
                aria-expanded={expanded}
                data-testid={testId ? `${testId}-expand` : undefined}
              >
                {expanded ? <Minimize2 size={12} aria-hidden="true" /> : <Maximize2 size={12} aria-hidden="true" />}
                <span>
                  {expanded
                    ? (collapseLabel ?? t('genesis.editor.collapse'))
                    : (expandLabel ?? t('genesis.editor.expand'))}
                </span>
              </button>
            ) : null}
            {maxLength !== undefined ? (
              <span
                className={`genesis-ag-field__counter${
                  isAtLimit ? ' is-limit' : isNearLimit ? ' is-near' : ''
                }`}
                data-testid={testId ? `${testId}-counter` : undefined}
              >
                {charCount} / {maxLength}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}

      <div
        className={`genesis-ag-field__box${invalid ? ' is-invalid' : ''}${
          disabled ? ' is-disabled' : ''
        }${expanded ? ' is-expanded' : ''}`}
      >
        <textarea
          ref={textareaRef}
          id={textareaId}
          className="genesis-ag-field__textarea"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={placeholder}
          maxLength={maxLength}
          disabled={disabled}
          aria-invalid={invalid || undefined}
          rows={minRows}
          style={{ minHeight: `${minHeight}px` }}
          data-testid={testId ? `${testId}-input` : undefined}
        />
      </div>

      {hint ? <div className="genesis-ag-field__hint">{hint}</div> : null}
    </div>
  );
}
