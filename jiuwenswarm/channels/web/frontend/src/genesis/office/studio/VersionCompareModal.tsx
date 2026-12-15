/**
 * Unified Version Viewer & Side-by-Side Compare Modal ("单版预览 ↔ 双栏对比").
 *
 * Clicking a historical version opens it cleanly for full inspection, with a 1-click
 * toggle into synchronized dual-pane diff comparison against the current version or
 * any other saved snapshot, plus direct one-click restore.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { indexToColLetters, toA1Ref } from '../core/formulaEval';
import {
  compareOfficeVersions,
  type HydratedSheet,
  type OfficeVersionItem,
  type VersionCompareResponse,
} from '../core/officeApi';
import {
  OfficeVersionModalShell,
  type OfficeVersionDiffChip,
  type SharedVersionModalMode,
} from './OfficeVersionModalShell';

export type VersionModalMode = SharedVersionModalMode;

export interface VersionCompareModalProps {
  documentId: string;
  currentVersion: string;
  versions: OfficeVersionItem[];
  initialLeftVersion: string;
  initialMode: VersionModalMode;
  restoring: boolean;
  onRestoreVersion: (targetVersion: string) => void;
  onClose: () => void;
}

function renderSheetTable(
  sheet: HydratedSheet | undefined,
  diffKindByRef: Map<string, 'changed' | 'added' | 'removed'>,
  side: 'left' | 'right',
  focusedRef: string | null,
  onlyDiffRows: boolean,
  emptyLabel: string,
) {
  if (!sheet) {
    return <div className="office-studio__empty">{emptyLabel}</div>;
  }

  const allRows = Array.from({ length: sheet.rowCount }, (_, i) => i).filter(
    (r) => !sheet.hiddenRows.includes(r),
  );
  const diffRows = new Set<number>();
  if (onlyDiffRows) {
    for (const ref of diffKindByRef.keys()) {
      const m = /^[A-Z]+([0-9]+)$/.exec(ref);
      if (m) diffRows.add(Number(m[1]) - 1);
    }
  }
  const visibleRows = onlyDiffRows
    ? allRows.filter((r) => r === 0 || diffRows.has(r))
    : allRows;
  const visibleCols = Array.from({ length: sheet.colCount }, (_, i) => i).filter(
    (c) => !sheet.hiddenCols.includes(c),
  );

  if (onlyDiffRows && diffRows.size === 0) {
    return <div className="office-studio__empty">{emptyLabel}</div>;
  }

  return (
    <table className="office-studio__table office-studio__table--compact">
      <thead>
        <tr>
          <th className="office-studio__th-corner" />
          {visibleCols.map((c) => (
            <th key={c} className="office-studio__th-col">
              {indexToColLetters(c)}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {visibleRows.map((r) => (
          <tr key={r}>
            <th className="office-studio__th-row">{r + 1}</th>
            {visibleCols.map((c) => {
              const ref = toA1Ref(r, c);
              const cell = sheet.cells[ref];
              const diffKind = diffKindByRef.get(ref);
              const classes = ['office-studio__cell'];
              if (cell?.bold) classes.push('office-studio__cell--bold');
              if (cell?.italic) classes.push('office-studio__cell--italic');
              if (cell?.align === 'right') classes.push('office-studio__cell--right');
              if (cell?.align === 'center') classes.push('office-studio__cell--center');
              if (diffKind) {
                classes.push(
                  side === 'left'
                    ? 'office-studio__cell--diff-left'
                    : 'office-studio__cell--diff-right',
                );
              }
              if (focusedRef === ref) {
                classes.push('office-studio__cell--selected');
              }
              return (
                <td
                  key={c}
                  className={classes.join(' ')}
                  style={{
                    fontFamily: cell?.fontFamily ?? undefined,
                    fontSize: cell?.fontSize ? `${cell.fontSize}px` : undefined,
                    color: cell?.textColor ?? undefined,
                    backgroundColor: !diffKind && cell?.bgColor ? cell.bgColor : undefined,
                    whiteSpace: cell?.wrapText ? 'pre-wrap' : undefined,
                  }}
                  title={cell?.formula ?? cell?.display ?? ''}
                >
                  {cell?.display ?? ''}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function VersionCompareModal({
  documentId,
  currentVersion,
  versions,
  initialLeftVersion,
  initialMode,
  restoring,
  onRestoreVersion,
  onClose,
}: VersionCompareModalProps) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<VersionModalMode>(initialMode);
  const [leftVersion, setLeftVersion] = useState(initialLeftVersion);
  const [rightVersion, setRightVersion] = useState<string>('current');
  const [onlyDiffRows, setOnlyDiffRows] = useState(false);
  const [activeSheetName, setActiveSheetName] = useState<string>('');
  const [focusedRef, setFocusedRef] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<VersionCompareResponse | null>(null);

  const loadComparison = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await compareOfficeVersions(documentId, leftVersion, rightVersion);
      setData(res);
      const firstName = res.leftWorkbook.sheets[0]?.name ?? res.rightWorkbook.sheets[0]?.name ?? '';
      setActiveSheetName((prev) =>
        res.leftWorkbook.sheets.some((s) => s.name === prev) ||
        res.rightWorkbook.sheets.some((s) => s.name === prev)
          ? prev
          : firstName,
      );
    } catch {
      setError(t('office.studio.versionLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [documentId, leftVersion, rightVersion, t]);

  useEffect(() => {
    void loadComparison();
  }, [loadComparison]);

  const leftPaneRef = useRef<HTMLDivElement>(null);
  const rightPaneRef = useRef<HTMLDivElement>(null);
  const syncingScrollRef = useRef<'left' | 'right' | null>(null);

  const handlePaneScroll = useCallback((source: 'left' | 'right') => {
    if (syncingScrollRef.current && syncingScrollRef.current !== source) return;
    const from = source === 'left' ? leftPaneRef.current : rightPaneRef.current;
    const to = source === 'left' ? rightPaneRef.current : leftPaneRef.current;
    if (!from || !to) return;
    syncingScrollRef.current = source;
    to.scrollTop = from.scrollTop;
    to.scrollLeft = from.scrollLeft;
    window.requestAnimationFrame(() => {
      syncingScrollRef.current = null;
    });
  }, []);

  const sheetNames = useMemo(() => {
    if (!data) return [];
    const names = new Set<string>();
    data.leftWorkbook.sheets.forEach((s) => names.add(s.name));
    data.rightWorkbook.sheets.forEach((s) => names.add(s.name));
    return Array.from(names);
  }, [data]);

  const leftSheet = useMemo(
    () => data?.leftWorkbook.sheets.find((s) => s.name === activeSheetName),
    [data, activeSheetName],
  );
  const rightSheet = useMemo(
    () => data?.rightWorkbook.sheets.find((s) => s.name === activeSheetName),
    [data, activeSheetName],
  );

  const sheetDiffs = useMemo(
    () => (data?.diffs ?? []).filter((d) => d.sheetName === activeSheetName),
    [data, activeSheetName],
  );

  const diffKindByRef = useMemo(() => {
    const map = new Map<string, 'changed' | 'added' | 'removed'>();
    for (const d of sheetDiffs) {
      map.set(d.ref, d.kind);
    }
    return map;
  }, [sheetDiffs]);

  const diffChips: OfficeVersionDiffChip[] = useMemo(
    () =>
      (data?.diffs ?? []).slice(0, 40).map((item) => ({
        key: `${item.sheetName}:${item.ref}`,
        refLabel: `${item.sheetName}!${item.ref}`,
        summary: `${item.leftDisplay || '∅'} → ${item.rightDisplay || '∅'}`,
        active: focusedRef === item.ref && activeSheetName === item.sheetName,
        onClick: () => {
          setActiveSheetName(item.sheetName);
          setFocusedRef(item.ref);
        },
      })),
    [data, focusedRef, activeSheetName],
  );

  return (
    <OfficeVersionModalShell
      ariaLabel={t('office.studio.versionModalTitle')}
      testId="xlsx-version-compare-modal"
      mode={mode}
      onModeChange={setMode}
      versions={versions}
      currentVersion={currentVersion}
      leftVersion={leftVersion}
      onLeftVersionChange={setLeftVersion}
      rightVersion={rightVersion}
      onRightVersionChange={setRightVersion}
      diffCount={data ? data.diffs.length : null}
      onlyDiffs={onlyDiffRows}
      onlyDiffsLabel={t('office.studio.onlyDiffRows')}
      onToggleOnlyDiffs={() => setOnlyDiffRows((v) => !v)}
      restoring={restoring}
      onRestoreVersion={(targetVer) => {
        onRestoreVersion(targetVer);
        onClose();
      }}
      onClose={onClose}
      diffChips={diffChips}
      loading={loading}
      error={error || (!loading && !data ? t('office.studio.versionLoadFailed') : null)}
      leftPaneHeader={
        mode === 'single'
          ? t('office.studio.viewingVersionHeader', { version: data?.leftVersion ?? leftVersion })
          : t('office.studio.leftPaneLabel', { version: data?.leftVersion ?? leftVersion })
      }
      leftPaneContent={renderSheetTable(
        leftSheet,
        mode === 'single' ? new Map() : diffKindByRef,
        'left',
        focusedRef,
        mode === 'compare' && onlyDiffRows,
        t('office.studio.noDiffInSheet'),
      )}
      leftPaneRef={leftPaneRef}
      onLeftPaneScroll={mode === 'compare' ? () => handlePaneScroll('left') : undefined}
      rightPaneHeader={t('office.studio.rightPaneLabel', { version: data?.rightVersion ?? rightVersion })}
      rightPaneContent={renderSheetTable(
        rightSheet,
        diffKindByRef,
        'right',
        focusedRef,
        onlyDiffRows,
        t('office.studio.noDiffInSheet'),
      )}
      rightPaneRef={rightPaneRef}
      onRightPaneScroll={mode === 'compare' ? () => handlePaneScroll('right') : undefined}
      footer={
        sheetNames.length > 0 ? (
          <footer className="office-studio__footer">
            <div className="office-studio__sheet-tabs" role="tablist">
              {sheetNames.map((name) => (
                <button
                  key={name}
                  type="button"
                  role="tab"
                  aria-selected={name === activeSheetName}
                  className={`office-studio__sheet-tab${name === activeSheetName ? ' office-studio__sheet-tab--active' : ''}`}
                  onClick={() => {
                    setActiveSheetName(name);
                    setFocusedRef(null);
                  }}
                >
                  {name}
                </button>
              ))}
            </div>
            <span className="text-xs text-text-muted">
              {t('office.studio.diffInActiveSheet', { count: sheetDiffs.length })}
            </span>
          </footer>
        ) : undefined
      }
    />
  );
}
