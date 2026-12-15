/**
 * Shared Outer Shell for WorkPal Office Version Viewer & Side-by-Side Compare Modals.
 *
 * Reused by Excel, Word, and future PPT studios so the backdrop, header bar,
 * mode switcher ("单版预览 ↔ 双栏对比"), version pickers, diff badge, filter toggle,
 * restore action, diff jump strip, dual-pane headers, and scrollable pane containers
 * stay 100% visually and behaviorally identical across every document format.
 */

import { useEffect, useMemo, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Columns2, Eye, Filter, LoaderCircle, RotateCcw, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { OfficeVersionItem } from '../core/officeApi';

export type SharedVersionModalMode = 'single' | 'compare';

export interface OfficeVersionDiffChip {
  key: string;
  refLabel: string;
  summary: string;
  active: boolean;
  onClick: () => void;
}

export interface OfficeVersionModalShellProps {
  ariaLabel: string;
  testId: string;
  mode: SharedVersionModalMode;
  onModeChange: (mode: SharedVersionModalMode) => void;
  versions: OfficeVersionItem[];
  currentVersion: string;
  leftVersion: string;
  onLeftVersionChange: (version: string) => void;
  rightVersion: string;
  onRightVersionChange: (version: string) => void;
  diffCount: number | null;
  onlyDiffs: boolean;
  onlyDiffsLabel: string;
  onToggleOnlyDiffs: () => void;
  restoring: boolean;
  onRestoreVersion: (targetVersion: string) => void;
  onClose: () => void;
  diffChips?: OfficeVersionDiffChip[];
  loading: boolean;
  error: string | null;
  leftPaneHeader: ReactNode;
  leftPaneMeta?: ReactNode;
  leftPaneContent: ReactNode;
  leftPaneRef?: React.RefObject<HTMLDivElement>;
  onLeftPaneScroll?: () => void;
  rightPaneHeader?: ReactNode;
  rightPaneMeta?: ReactNode;
  rightPaneContent?: ReactNode;
  rightPaneRef?: React.RefObject<HTMLDivElement>;
  onRightPaneScroll?: () => void;
  paneBodyClassName?: string;
  footer?: ReactNode;
}

export function OfficeVersionModalShell({
  ariaLabel,
  testId,
  mode,
  onModeChange,
  versions,
  currentVersion,
  leftVersion,
  onLeftVersionChange,
  rightVersion,
  onRightVersionChange,
  diffCount,
  onlyDiffs,
  onlyDiffsLabel,
  onToggleOnlyDiffs,
  restoring,
  onRestoreVersion,
  onClose,
  diffChips = [],
  loading,
  error,
  leftPaneHeader,
  leftPaneMeta,
  leftPaneContent,
  leftPaneRef,
  onLeftPaneScroll,
  rightPaneHeader,
  rightPaneMeta,
  rightPaneContent,
  rightPaneRef,
  onRightPaneScroll,
  paneBodyClassName = '',
  footer,
}: OfficeVersionModalShellProps) {
  const { t } = useTranslation();

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [onClose]);

  const orderedVersions = useMemo(() => [...versions].reverse(), [versions]);

  return createPortal(
    <div
      className="office-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={ariaLabel}
      data-testid={testId}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="office-modal-shell" onClick={(e) => e.stopPropagation()}>
        <div className="office-modal-header">
          <div className="office-studio__group">
            <div className="office-mode-segment" role="group">
              <button
                type="button"
                className={`office-mode-segment__btn${mode === 'single' ? ' office-mode-segment__btn--active' : ''}`}
                data-testid="version-modal-mode-single"
                onClick={() => onModeChange('single')}
              >
                <Eye size={12} />
                <span>{t('office.studio.versionModeSingle')}</span>
              </button>
              <button
                type="button"
                className={`office-mode-segment__btn${mode === 'compare' ? ' office-mode-segment__btn--active' : ''}`}
                data-testid="version-modal-mode-compare"
                onClick={() => onModeChange('compare')}
              >
                <Columns2 size={12} />
                <span>{t('office.studio.versionModeCompare')}</span>
              </button>
            </div>

            <select
              className="office-studio__select"
              aria-label={t('office.studio.selectLeftVersion')}
              value={leftVersion}
              onChange={(e) => onLeftVersionChange(e.target.value)}
            >
              {orderedVersions.map((v) => (
                <option key={v.fileVersion} value={v.fileVersion}>
                  {v.fileVersion}
                  {v.fileVersion === currentVersion ? ` (${t('office.studio.currentVersion')})` : ''}
                </option>
              ))}
            </select>

            {mode === 'compare' && (
              <>
                <span className="text-xs text-text-muted">vs</span>
                <select
                  className="office-studio__select"
                  aria-label={t('office.studio.selectRightVersion')}
                  value={rightVersion}
                  onChange={(e) => onRightVersionChange(e.target.value)}
                >
                  <option value="current">
                    {t('office.studio.currentVersionOption', { version: currentVersion })}
                  </option>
                  {orderedVersions.map((v) => (
                    <option key={v.fileVersion} value={v.fileVersion}>
                      {v.fileVersion}
                    </option>
                  ))}
                </select>
              </>
            )}

            {mode === 'compare' && diffCount !== null && (
              <span
                className={`office-studio__badge${diffCount > 0 ? ' office-studio__badge--dirty' : ' office-studio__badge--saved'}`}
                data-testid="version-modal-diff-badge"
              >
                {diffCount > 0
                  ? t('office.studio.diffCountBadge', { count: diffCount })
                  : t('office.studio.noDiffBadge')}
              </span>
            )}
          </div>

          <div className="office-studio__group">
            {mode === 'compare' && (
              <button
                type="button"
                className={`office-studio__btn office-studio__btn--sm${onlyDiffs ? ' office-studio__btn--active' : ''}`}
                data-testid="version-modal-only-diffs"
                onClick={onToggleOnlyDiffs}
              >
                <Filter size={12} />
                <span>{onlyDiffsLabel}</span>
              </button>
            )}

            {leftVersion !== currentVersion && (
              <button
                type="button"
                className="office-studio__btn office-studio__btn--sm office-studio__btn--primary"
                disabled={restoring}
                data-testid="version-modal-restore"
                onClick={() => onRestoreVersion(leftVersion)}
              >
                {restoring ? <LoaderCircle className="animate-spin" size={12} /> : <RotateCcw size={12} />}
                <span>{t('office.studio.restoreSelectedVersion', { version: leftVersion })}</span>
              </button>
            )}

            <button
              type="button"
              className="office-studio__btn office-studio__btn--sm office-studio__btn--icon"
              aria-label={t('office.studio.closeInspector')}
              onClick={onClose}
            >
              <X size={14} />
            </button>
          </div>
        </div>

        {mode === 'compare' && diffChips.length > 0 && (
          <div className="office-modal-diff-strip">
            {diffChips.map((chip) => (
              <button
                key={chip.key}
                type="button"
                className={`office-modal-diff-chip${chip.active ? ' is-active' : ''}`}
                onClick={chip.onClick}
              >
                <span className="office-modal-diff-chip__ref">{chip.refLabel}</span>
                <span className="office-modal-diff-chip__val">{chip.summary}</span>
              </button>
            ))}
          </div>
        )}

        <div className="office-modal-body">
          {loading ? (
            <div className="office-studio__state w-full">
              <LoaderCircle className="animate-spin" size={18} />
              <span>{t('office.studio.loadingVersion')}</span>
            </div>
          ) : error ? (
            <div className="office-studio__state office-studio__state--error w-full">
              <span>{error}</span>
            </div>
          ) : mode === 'single' ? (
            <div className="office-modal-pane">
              <div className="office-modal-pane__header">
                <span>{leftPaneHeader}</span>
                {leftPaneMeta && <span className="office-modal-pane__meta">{leftPaneMeta}</span>}
              </div>
              <div
                ref={leftPaneRef}
                className={`office-modal-pane__grid${paneBodyClassName ? ` ${paneBodyClassName}` : ''}`}
              >
                {leftPaneContent}
              </div>
            </div>
          ) : (
            <div className="office-modal-split">
              <div className="office-modal-pane">
                <div className="office-modal-pane__header">
                  <span>{leftPaneHeader}</span>
                  {leftPaneMeta && <span className="office-modal-pane__meta">{leftPaneMeta}</span>}
                </div>
                <div
                  ref={leftPaneRef}
                  className={`office-modal-pane__grid${paneBodyClassName ? ` ${paneBodyClassName}` : ''}`}
                  onScroll={onLeftPaneScroll}
                >
                  {leftPaneContent}
                </div>
              </div>
              <div className="office-modal-pane">
                <div className="office-modal-pane__header">
                  <span>{rightPaneHeader}</span>
                  {rightPaneMeta && <span className="office-modal-pane__meta">{rightPaneMeta}</span>}
                </div>
                <div
                  ref={rightPaneRef}
                  className={`office-modal-pane__grid${paneBodyClassName ? ` ${paneBodyClassName}` : ''}`}
                  onScroll={onRightPaneScroll}
                >
                  {rightPaneContent}
                </div>
              </div>
            </div>
          )}
        </div>

        {footer}
      </div>
    </div>,
    document.body,
  );
}
