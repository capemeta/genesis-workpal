/**
 * Unified PowerPoint (.pptx) Single-Version Preview & Dual-Pane Synchronized Compare Modal.
 *
 * Reuses OfficeVersionModalShell so outer chrome, selectors, scrollbars, diff jump chips,
 * and Restore actions are 100% identical to Excel (VersionCompareModal) and Word (DocxVersionCompareModal).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BarChart3, Layers } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  comparePptxVersionsApi,
  type HydratedPptxPresentation,
  type HydratedPptxSlide,
  type OfficeVersionItem,
  type PptxVersionCompareResponse,
  type PptxVersionDiffItem,
} from '../core/officeApi';
import { computeInlineGitDiff } from '../core/docxEditorModel';
import {
  OfficeVersionModalShell,
  type OfficeVersionDiffChip,
  type SharedVersionModalMode,
} from './OfficeVersionModalShell';

export type PptxVersionModalMode = SharedVersionModalMode;

export interface PptxVersionCompareModalProps {
  documentId: string;
  artifactName: string;
  currentVersion: string;
  versions: OfficeVersionItem[];
  initialLeftVersion: string;
  initialMode: PptxVersionModalMode;
  restoring: boolean;
  onRestoreVersion: (fileVersion: string) => void;
  onClose: () => void;
}

function renderGitInline(before: string, after: string) {
  return computeInlineGitDiff(before, after).map((seg, idx) => {
    if (seg.kind === 'removed') {
      return (
        <del key={idx} className="docx-diff-del">
          {seg.text}
        </del>
      );
    }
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

function MiniSlideSnapshot({
  presentation,
  slide,
  highlightShapeIds,
}: {
  presentation: HydratedPptxPresentation;
  slide: HydratedPptxSlide;
  highlightShapeIds: Set<string>;
}) {
  const targetWidth = 440;
  const scale = targetWidth / Math.max(1, presentation.widthPx);
  const targetHeight = Math.round(presentation.heightPx * scale);

  return (
    <div
      className="pptx-studio__canvas-wrap"
      style={{ width: `${targetWidth}px`, height: `${targetHeight}px` }}
    >
      <div
        className="pptx-studio__slide"
        style={{
          width: `${presentation.widthPx}px`,
          height: `${presentation.heightPx}px`,
          transform: `scale(${scale})`,
          backgroundColor: slide.backgroundColor || '#FFFFFF',
        }}
      >
        {slide.shapes.map((sh) => {
          const isChanged = highlightShapeIds.has(sh.shapeId);
          return (
            <div
              key={sh.shapeId}
              className={`pptx-studio__shape${isChanged ? ' pptx-studio__shape--modified' : ''}`}
              style={{
                left: `${sh.x * 100}%`,
                top: `${sh.y * 100}%`,
                width: `${sh.width * 100}%`,
                height: `${sh.height * 100}%`,
                transform: sh.rotation ? `rotate(${sh.rotation}deg)` : undefined,
                backgroundColor: sh.fillColor || undefined,
                border: sh.strokeColor ? `1px solid ${sh.strokeColor}` : undefined,
              }}
            >
              {sh.kind === 'image' && sh.imageDataUrl ? (
                <img src={sh.imageDataUrl} alt={sh.name} className="pptx-studio__shape-img" />
              ) : sh.kind === 'table' && sh.table ? (
                <table className="pptx-studio__shape-table">
                  <tbody>
                    {sh.table.rows.map((row, ri) => (
                      <tr key={ri}>
                        {row.map((cell, ci) => (
                          <td key={ci} style={{ backgroundColor: cell.bgColor || undefined }}>
                            {cell.text}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : sh.kind === 'chart' || sh.kind === 'group' ? (
                <div className="pptx-studio__shape-readonly-card">
                  {sh.kind === 'chart' ? <BarChart3 size={18} /> : <Layers size={18} />}
                  <span>{sh.text || sh.name}</span>
                </div>
              ) : (
                <div
                  className={`pptx-studio__shape-inner${sh.verticalAlign === 'middle' ? ' pptx-studio__shape-inner--middle' : sh.verticalAlign === 'bottom' ? ' pptx-studio__shape-inner--bottom' : ''}`}
                >
                  <div
                    className="pptx-studio__shape-text"
                    style={{
                      textAlign: sh.align,
                      fontWeight: sh.bold ? 700 : undefined,
                      fontStyle: sh.italic ? 'italic' : undefined,
                      textDecoration: sh.underline ? 'underline' : undefined,
                      fontSize: `${sh.fontSize}px`,
                      fontFamily: sh.fontFamily || undefined,
                      color: sh.textColor || '#0F172A',
                    }}
                  >
                    {sh.text}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function PptxVersionCompareModal({
  documentId,
  artifactName,
  currentVersion,
  versions,
  initialLeftVersion,
  initialMode,
  restoring,
  onRestoreVersion,
  onClose,
}: PptxVersionCompareModalProps) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<PptxVersionModalMode>(initialMode);
  const [leftVersion, setLeftVersion] = useState(initialLeftVersion);
  const [rightVersion, setRightVersion] = useState<string>('current');
  const [onlyDiffs, setOnlyDiffs] = useState(false);
  const [focusedSlideId, setFocusedSlideId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<PptxVersionCompareResponse | null>(null);

  const leftScrollRef = useRef<HTMLDivElement>(null);
  const rightScrollRef = useRef<HTMLDivElement>(null);
  const syncingRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void comparePptxVersionsApi(documentId, leftVersion, rightVersion)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch(() => {
        if (!cancelled) setError(t('office.error.requestFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, leftVersion, rightVersion, t]);

  const diffsBySlideId = useMemo(() => {
    const map = new Map<string, PptxVersionDiffItem[]>();
    if (!data) return map;
    for (const d of data.diffs) {
      const list = map.get(d.slideId) ?? [];
      list.push(d);
      map.set(d.slideId, list);
    }
    return map;
  }, [data]);

  const syncScroll = useCallback((source: 'left' | 'right') => {
    if (syncingRef.current) return;
    const from = source === 'left' ? leftScrollRef.current : rightScrollRef.current;
    const to = source === 'left' ? rightScrollRef.current : leftScrollRef.current;
    if (!from || !to) return;
    syncingRef.current = true;
    to.scrollTop = from.scrollTop;
    window.requestAnimationFrame(() => {
      syncingRef.current = false;
    });
  }, []);

  const jumpToSlide = useCallback((slideId: string) => {
    setFocusedSlideId(slideId);
    for (const container of [leftScrollRef.current, rightScrollRef.current]) {
      const el = container?.querySelector<HTMLElement>(`[data-compare-slide="${slideId}"]`);
      el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, []);

  const diffChips = useMemo<OfficeVersionDiffChip[]>(() => {
    if (!data || mode !== 'compare') return [];
    return data.diffs.map((d, idx) => ({
      key: `${d.slideId}:${d.shapeId}:${idx}`,
      refLabel: `P${d.slideIndex} · ${d.shapeName}`,
      summary: d.styleOnly ? t('office.studio.sourceStyle') : (d.rightText || d.leftText).slice(0, 26),
      active: focusedSlideId === d.slideId,
      onClick: () => jumpToSlide(d.slideId),
    }));
  }, [data, mode, focusedSlideId, jumpToSlide, t]);

  const renderSlideList = (pres: HydratedPptxPresentation | undefined, side: 'left' | 'right') => {
    if (!pres) return null;
    const visibleSlides =
      mode === 'compare' && onlyDiffs
        ? pres.slides.filter((sl) => (diffsBySlideId.get(sl.slideId)?.length ?? 0) > 0)
        : pres.slides;

    if (visibleSlides.length === 0) {
      return <div className="office-studio__empty">{t('office.pptx.versionsIdentical')}</div>;
    }

    return (
      <div className="pptx-compare__list">
        {visibleSlides.map((slide) => {
          const slideDiffs = diffsBySlideId.get(slide.slideId) ?? [];
          const highlightIds = new Set(mode === 'compare' ? slideDiffs.map((d) => d.shapeId) : []);
          return (
            <div
              key={`${side}:${slide.slideId}`}
              data-compare-slide={slide.slideId}
              className={`pptx-compare__slide-card${highlightIds.size > 0 ? ' pptx-compare__slide-card--diff' : ''}`}
            >
              <div className="pptx-compare__slide-head">
                <span>
                  {t('office.pptx.slideLabel', { index: slide.index })} · {slide.title}
                </span>
                {highlightIds.size > 0 && (
                  <span className="office-studio__badge office-studio__badge--dirty">
                    {t('office.pptx.changedShapesCount', { count: slideDiffs.length })}
                  </span>
                )}
              </div>
              <div className="pptx-compare__slide-stage">
                <MiniSlideSnapshot
                  presentation={pres}
                  slide={slide}
                  highlightShapeIds={highlightIds}
                />
              </div>
              {mode === 'compare' && side === 'right' && slideDiffs.length > 0 && (
                <div className="pptx-compare__diff-list">
                  {slideDiffs.map((d, idx) => (
                    <div key={`${d.shapeId}:${idx}`}>
                      <div className="text-xs font-medium text-text-secondary mb-0.5">
                        {d.shapeName} ({d.shapeId})
                        {d.styleOnly ? ` · ${t('office.studio.sourceStyle')}` : ''}
                      </div>
                      {d.styleOnly ? (
                        <div className="text-xs text-text-muted">{t('office.studio.styleUpdatedNote')}</div>
                      ) : (
                        <div className="docx-compare__inline">{renderGitInline(d.leftText, d.rightText)}</div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    );
  };

  return (
    <OfficeVersionModalShell
      ariaLabel={artifactName}
      testId="pptx-version-compare-modal"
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
      onlyDiffsLabel={t('office.pptx.onlyDiffSlides')}
      onToggleOnlyDiffs={() => setOnlyDiffs((v) => !v)}
      restoring={restoring}
      onRestoreVersion={onRestoreVersion}
      onClose={onClose}
      diffChips={diffChips}
      loading={loading}
      error={error}
      leftPaneHeader={
        mode === 'single'
          ? t('office.studio.previewingVersionPane', { version: data?.leftVersion ?? leftVersion })
          : t('office.studio.historicalVersionPane', { version: data?.leftVersion ?? leftVersion })
      }
      leftPaneMeta={
        data ? t('office.pptx.slideCountSummary', { count: data.leftPresentation.slideCount }) : undefined
      }
      leftPaneContent={renderSlideList(data?.leftPresentation, 'left')}
      leftPaneRef={leftScrollRef}
      onLeftPaneScroll={mode === 'compare' ? () => syncScroll('left') : undefined}
      rightPaneHeader={
        mode === 'compare'
          ? t('office.studio.comparedVersionPane', { version: data?.rightVersion ?? rightVersion })
          : undefined
      }
      rightPaneMeta={
        mode === 'compare' && data
          ? t('office.pptx.slideCountSummary', { count: data.rightPresentation.slideCount })
          : undefined
      }
      rightPaneContent={mode === 'compare' ? renderSlideList(data?.rightPresentation, 'right') : undefined}
      rightPaneRef={rightScrollRef}
      onRightPaneScroll={mode === 'compare' ? () => syncScroll('right') : undefined}
    />
  );
}
