/**
 * Unified Word (.docx) Version Viewer & Synchronized Side-by-Side Compare Modal ("单版预览 ↔ 双栏对比").
 *
 * Renders full structured DOCX blocks (paragraphs with embedded images + real HTML tables with
 * original cell shading) inside the shared OfficeVersionModalShell.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { computeInlineGitDiff } from '../core/docxEditorModel';
import {
  compareDocxVersionsApi,
  type DocxVersionCompareResponse,
  type DocxVersionDiffItem,
  type HydratedDocxBlock,
  type HydratedDocxDocument,
  type HydratedDocxParagraph,
  type OfficeVersionItem,
} from '../core/officeApi';
import {
  OfficeVersionModalShell,
  type OfficeVersionDiffChip,
  type SharedVersionModalMode,
} from './OfficeVersionModalShell';

export type DocxVersionModalMode = SharedVersionModalMode;

export interface DocxVersionCompareModalProps {
  documentId: string;
  artifactName: string;
  currentVersion: string;
  versions: OfficeVersionItem[];
  initialLeftVersion: string;
  initialMode: DocxVersionModalMode;
  restoring: boolean;
  onRestoreVersion: (targetVersion: string) => void;
  onClose: () => void;
}

function paragraphCssStyle(para: HydratedDocxParagraph | undefined): React.CSSProperties {
  if (!para) return {};
  return {
    textAlign: para.align,
    fontWeight: para.bold ? 700 : undefined,
    fontStyle: para.italic ? 'italic' : undefined,
    textDecoration: para.underline ? 'underline' : undefined,
    fontFamily: para.fontFamily || undefined,
    fontSize: para.fontSize ? `${para.fontSize}px` : undefined,
    color: para.textColor || undefined,
    backgroundColor: para.highlightColor || undefined,
  };
}

function paragraphHeadingClass(para: HydratedDocxParagraph | undefined): string {
  if (!para) return 'docx-studio__para-content';
  if (para.style === 'heading1') return 'docx-studio__para-content docx-studio__para-content--heading1';
  if (para.style === 'heading2') return 'docx-studio__para-content docx-studio__para-content--heading2';
  if (para.style === 'heading3') return 'docx-studio__para-content docx-studio__para-content--heading3';
  return 'docx-studio__para-content';
}

function renderSideDiffText(leftText: string, rightText: string, side: 'left' | 'right') {
  const segs = computeInlineGitDiff(leftText, rightText);
  return segs.map((seg, idx) => {
    if (side === 'left') {
      if (seg.kind === 'added') return null;
      if (seg.kind === 'removed') {
        return (
          <del key={idx} className="docx-diff-del">
            {seg.text}
          </del>
        );
      }
      return <span key={idx}>{seg.text}</span>;
    }
    if (seg.kind === 'removed') return null;
    if (seg.kind === 'added') {
      return (
        <ins key={idx} className="docx-diff-ins">
          {seg.text}
        </ins>
      );
    }
    return <span key={idx}>{seg.text}</span>;
  });
}

function tableHasDiff(block: Extract<HydratedDocxBlock, { kind: 'table' }>, diffByPid: Map<string, DocxVersionDiffItem>): boolean {
  for (const row of block.rows) {
    for (const cell of row) {
      for (const cp of cell.paragraphs) {
        if (diffByPid.has(cp.id)) return true;
      }
    }
  }
  return false;
}

export function DocxVersionCompareModal({
  documentId,
  artifactName,
  currentVersion,
  versions,
  initialLeftVersion,
  initialMode,
  restoring,
  onRestoreVersion,
  onClose,
}: DocxVersionCompareModalProps) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<DocxVersionModalMode>(initialMode);
  const [leftVersion, setLeftVersion] = useState(initialLeftVersion);
  const [rightVersion, setRightVersion] = useState('current');
  const [onlyDiffs, setOnlyDiffs] = useState(false);
  const [focusedPid, setFocusedPid] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<DocxVersionCompareResponse | null>(null);

  const leftPaneRef = useRef<HTMLDivElement>(null);
  const rightPaneRef = useRef<HTMLDivElement>(null);
  const syncingScrollRef = useRef<'left' | 'right' | null>(null);

  const loadComparison = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await compareDocxVersionsApi(documentId, leftVersion, rightVersion);
      setData(res);
      setFocusedPid(res.diffs[0]?.paragraphId ?? null);
    } catch {
      setError(t('office.studio.versionLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [documentId, leftVersion, rightVersion, t]);

  useEffect(() => {
    void loadComparison();
  }, [loadComparison]);

  const diffByPid = useMemo(() => {
    const map = new Map<string, DocxVersionDiffItem>();
    for (const d of data?.diffs ?? []) {
      map.set(d.paragraphId, d);
    }
    return map;
  }, [data]);

  const scrollBothToParagraph = useCallback((pid: string) => {
    setFocusedPid(pid);
    for (const container of [leftPaneRef.current, rightPaneRef.current]) {
      const target = container?.querySelector<HTMLElement>(`[data-compare-pid="${CSS.escape(pid)}"]`);
      target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, []);

  const handlePaneScroll = useCallback((source: 'left' | 'right') => {
    if (syncingScrollRef.current && syncingScrollRef.current !== source) return;
    const from = source === 'left' ? leftPaneRef.current : rightPaneRef.current;
    const to = source === 'left' ? rightPaneRef.current : leftPaneRef.current;
    if (!from || !to) return;
    syncingScrollRef.current = source;
    to.scrollTop = from.scrollTop;
    window.requestAnimationFrame(() => {
      syncingScrollRef.current = null;
    });
  }, []);

  const diffChips: OfficeVersionDiffChip[] = useMemo(
    () =>
      (data?.diffs ?? []).slice(0, 40).map((d) => ({
        key: `${d.index}_${d.paragraphId}`,
        refLabel: d.paragraphId,
        summary: d.styleOnly ? t('office.studio.sourceStyle') : (d.rightText || d.leftText).slice(0, 26),
        active: focusedPid === d.paragraphId,
        onClick: () => scrollBothToParagraph(d.paragraphId),
      })),
    [data, focusedPid, scrollBothToParagraph, t],
  );

  const renderParagraphNode = (para: HydratedDocxParagraph, side: 'left' | 'right', compact = false) => {
    const diff = mode === 'compare' ? diffByPid.get(para.id) : undefined;
    const isFocused = focusedPid === para.id;

    const rowClasses = ['docx-vmodal__para'];
    if (compact) rowClasses.push('docx-vmodal__para--compact');
    if (diff) {
      if (diff.styleOnly) {
        rowClasses.push('docx-vmodal__para--style');
      } else if (side === 'left') {
        rowClasses.push(diff.status === 'added' ? 'docx-vmodal__para--empty-slot' : 'docx-vmodal__para--left-diff');
      } else {
        rowClasses.push(
          diff.status === 'removed' ? 'docx-vmodal__para--empty-slot' : 'docx-vmodal__para--right-diff',
        );
      }
    }
    if (isFocused) rowClasses.push('docx-vmodal__para--focused');

    return (
      <div
        key={`${side}_${para.id}`}
        data-compare-pid={para.id}
        className={rowClasses.join(' ')}
        onClick={() => setFocusedPid(para.id)}
      >
        {diff && (
          <div className="docx-vmodal__para-meta">
            <span className="docx-vmodal__pid">{para.id}</span>
            <span className="office-studio__badge">
              {diff.styleOnly
                ? t('office.studio.sourceStyle')
                : diff.status === 'added'
                  ? t('office.word.diffAdded')
                  : diff.status === 'removed'
                    ? t('office.word.diffRemoved')
                    : t('office.word.diffModified')}
            </span>
          </div>
        )}
        {para.images && para.images.length > 0 && (
          <div className="docx-studio__image-wrap" style={{ textAlign: para.align }}>
            {para.images.map((img, imgIdx) => (
              <img
                key={img.rId ?? imgIdx}
                src={img.dataUrl}
                alt={img.alt || ''}
                className="docx-studio__inline-img"
                style={{ width: img.widthPx ? `${img.widthPx}px` : undefined }}
                draggable={false}
              />
            ))}
          </div>
        )}
        <div className={paragraphHeadingClass(para)} style={paragraphCssStyle(para)}>
          {diff && !diff.styleOnly && diff.status === 'modified'
            ? renderSideDiffText(diff.leftText, diff.rightText, side)
            : para.text || (para.images && para.images.length > 0 ? null : '\u00A0')}
        </div>
      </div>
    );
  };

  const renderDocumentBlocks = (doc: HydratedDocxDocument | undefined, side: 'left' | 'right') => {
    if (!doc) return <div className="office-studio__empty">{t('office.studio.versionLoadFailed')}</div>;
    const blocks =
      mode === 'compare' && onlyDiffs
        ? doc.blocks.filter((blk) =>
            blk.kind === 'paragraph' ? diffByPid.has(blk.id) : tableHasDiff(blk, diffByPid),
          )
        : doc.blocks;

    if (mode === 'compare' && onlyDiffs && blocks.length === 0) {
      return <div className="office-studio__empty">{t('office.word.versionsIdentical')}</div>;
    }

    return (
      <div className="docx-vmodal__paper">
        {blocks.map((blk) => {
          if (blk.kind === 'paragraph') {
            return renderParagraphNode(blk, side, false);
          }
          return (
            <div key={`${side}_${blk.id}`} className="docx-studio__table-wrap">
              <table className="docx-studio__table">
                <tbody>
                  {blk.rows.map((row, rIdx) => (
                    <tr key={`${blk.id}_r${rIdx}`}>
                      {row.map((cell, cIdx) => (
                        <td
                          key={`${blk.id}_r${rIdx}_c${cIdx}`}
                          style={{ backgroundColor: cell.bgColor || undefined }}
                        >
                          {cell.paragraphs.map((cp) => renderParagraphNode(cp, side, true))}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        })}
      </div>
    );
  };

  return (
    <OfficeVersionModalShell
      ariaLabel={`${artifactName} · ${t('office.studio.versionModalTitle')}`}
      testId="docx-version-compare-modal"
      mode={mode}
      onModeChange={setMode}
      versions={versions}
      currentVersion={currentVersion}
      leftVersion={leftVersion}
      onLeftVersionChange={setLeftVersion}
      rightVersion={rightVersion}
      onRightVersionChange={setRightVersion}
      diffCount={data ? data.diffCount : null}
      onlyDiffs={onlyDiffs}
      onlyDiffsLabel={t('office.word.onlyDiffParagraphs')}
      onToggleOnlyDiffs={() => setOnlyDiffs((v) => !v)}
      restoring={restoring}
      onRestoreVersion={onRestoreVersion}
      onClose={onClose}
      diffChips={diffChips}
      loading={loading}
      error={error || (!loading && !data ? t('office.studio.versionLoadFailed') : null)}
      leftPaneHeader={
        mode === 'single'
          ? t('office.studio.viewingVersionHeader', { version: data?.leftVersion ?? leftVersion })
          : t('office.studio.leftPaneLabel', { version: data?.leftVersion ?? leftVersion })
      }
      leftPaneMeta={t('office.word.statusStats', {
        paragraphs: data?.leftDocument.paragraphCount ?? 0,
        words: data?.leftDocument.wordCount ?? 0,
      })}
      leftPaneContent={renderDocumentBlocks(data?.leftDocument, 'left')}
      leftPaneRef={leftPaneRef}
      onLeftPaneScroll={mode === 'compare' ? () => handlePaneScroll('left') : undefined}
      rightPaneHeader={t('office.studio.rightPaneLabel', {
        version: data?.rightVersion ?? rightVersion,
      })}
      rightPaneMeta={t('office.word.statusStats', {
        paragraphs: data?.rightDocument.paragraphCount ?? 0,
        words: data?.rightDocument.wordCount ?? 0,
      })}
      rightPaneContent={renderDocumentBlocks(data?.rightDocument, 'right')}
      rightPaneRef={rightPaneRef}
      onRightPaneScroll={mode === 'compare' ? () => handlePaneScroll('right') : undefined}
      paneBodyClassName="docx-vmodal__pane-canvas"
    />
  );
}
