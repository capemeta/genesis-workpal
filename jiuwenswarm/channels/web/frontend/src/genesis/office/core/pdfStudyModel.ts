/**
 * Pure domain helpers for WorkPal PDF Study & Anchored Citation (§8.4, office.pdfStudy).
 *
 * Enforces strict bounded excerpts & page-level anchors so PDF study never dumps
 * entire pages into the LLM context window.
 */

import type { LocalFilePick } from '../../../features/workspace/localFilePicker';

export type PdfBox = [number, number, number, number]; // normalized [x0, y0, x1, y1] top-left 0..1

export type PdfSelectionKind = 'text' | 'region';

export interface PdfCitationAnchor {
  id: string;
  page: number;
  kind: PdfSelectionKind;
  text: string;
  box?: PdfBox;
  cropBase64?: string;
  cropDataUrl?: string;
  cropByteSize?: number;
  isLikelyImageOnly?: boolean;
  createdAt: string;
}

export const MAX_SINGLE_CITATION_CHARS = 1800;
export const MAX_TOTAL_CITATION_CHARS = 4800;
export const MIN_REGION_BOX_SPAN = 0.012;

export function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

/**
 * Normalize raw drag start/end ratios into a valid [x0, y0, x1, y1] box.
 * Returns null if the drag was too small (accidental click).
 */
export function normalizeRegionBox(
  startX: number,
  startY: number,
  endX: number,
  endY: number,
): PdfBox | null {
  const x0 = clamp01(Math.min(startX, endX));
  const y0 = clamp01(Math.min(startY, endY));
  const x1 = clamp01(Math.max(startX, endX));
  const y1 = clamp01(Math.max(startY, endY));
  if (x1 - x0 < MIN_REGION_BOX_SPAN || y1 - y0 < MIN_REGION_BOX_SPAN) {
    return null;
  }
  return [
    Number(x0.toFixed(4)),
    Number(y0.toFixed(4)),
    Number(x1.toFixed(4)),
    Number(y1.toFixed(4)),
  ];
}

export function formatBoxPercent(box: PdfBox): string {
  const p = (v: number) => `${Math.round(clamp01(v) * 100)}%`;
  return `(${p(box[0])},${p(box[1])})-(${p(box[2])},${p(box[3])})`;
}

export function formatPdfAnchorChip(anchor: Pick<PdfCitationAnchor, 'page' | 'kind' | 'box' | 'text'>): string {
  const prefix = `P${anchor.page}`;
  if (anchor.kind === 'region') {
    const snippet = anchor.text.trim();
    if (snippet) {
      const short = snippet.length > 18 ? `${snippet.slice(0, 18)}…` : snippet;
      return `${prefix} 框选 · 「${short}」`;
    }
    return anchor.box ? `${prefix} 框选 ${formatBoxPercent(anchor.box)}` : `${prefix} 框选区域`;
  }
  const snippet = anchor.text.trim();
  if (!snippet) return `${prefix} 划选`;
  const short = snippet.length > 20 ? `${snippet.slice(0, 20)}…` : snippet;
  return `${prefix} · 「${short}」`;
}

export function clampExcerpt(text: string, maxChars = MAX_SINGLE_CITATION_CHARS): { text: string; truncated: boolean } {
  const normalized = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').trim();
  if (normalized.length <= maxChars) {
    return { text: normalized, truncated: false };
  }
  return { text: `${normalized.slice(0, maxChars).trimEnd()}…`, truncated: true };
}

export function buildPdfCitationPrompt(
  fileName: string,
  citations: PdfCitationAnchor[],
  question: string,
  options?: { attachRegionImage?: boolean },
): string {
  const cleanQuestion = question.trim();
  const safeName = fileName.trim() || 'document.pdf';
  const attachImage = Boolean(options?.attachRegionImage);

  let remainingBudget = MAX_TOTAL_CITATION_CHARS;
  const blocks: string[] = [];

  for (let i = 0; i < citations.length; i += 1) {
    const item = citations[i];
    const indexTag = citations.length > 1 ? `引用 #${i + 1} · ` : '';
    const kindLabel = item.kind === 'region' ? '区域框选' : '文本划选';
    const boxNote = item.kind === 'region' && item.box ? ` · 坐标 ${formatBoxPercent(item.box)}` : '';
    const header = `[${indexTag}PDF 引用：《${safeName}》 第 ${item.page} 页 · ${kindLabel}${boxNote}]`;

    const perItemCap = Math.max(200, Math.min(MAX_SINGLE_CITATION_CHARS, remainingBudget));
    const { text: excerpt } = clampExcerpt(item.text, perItemCap);
    remainingBudget = Math.max(0, remainingBudget - excerpt.length);

    if (excerpt) {
      const quoted = excerpt
        .split('\n')
        .map((line) => `> ${line}`)
        .join('\n');
      const imgHint =
        attachImage && item.kind === 'region' && item.cropBase64
          ? '\n（已附带该选区局部截图，请结合截图与上述定位回答，无需读取整页全文）'
          : '';
      blocks.push(`${header}\n${quoted}${imgHint}`);
    } else if (attachImage && item.cropBase64) {
      blocks.push(
        `${header}\n> （该框选区域为图表或扫描图像，已附带局部选区截图，请基于该截图与页码定位回答）`,
      );
    } else {
      blocks.push(`${header}\n> （该框选区域未检测到可复制文本层）`);
    }
  }

  const lines: string[] = [];
  if (blocks.length > 0) {
    lines.push(blocks.join('\n\n'));
  }
  if (cleanQuestion) {
    lines.push(`问题：${cleanQuestion}`);
  }
  lines.push('请仅基于以上引用片段与页码锚点作答，并在回答中保留页码引用（如 P3）。');
  return lines.join('\n\n');
}

export function buildPdfCitationImagePicks(
  fileName: string,
  citations: PdfCitationAnchor[],
): LocalFilePick[] {
  const baseStem = (fileName.replace(/\.pdf$/i, '').trim() || 'pdf').slice(0, 40);
  const picks: LocalFilePick[] = [];
  for (let i = 0; i < citations.length; i += 1) {
    const item = citations[i];
    if (item.kind !== 'region' || !item.cropBase64) continue;
    picks.push({
      path: '',
      filename: `${baseStem}_p${item.page}_region${citations.length > 1 ? `_${i + 1}` : ''}.png`,
      size: item.cropByteSize ?? Math.ceil((item.cropBase64.length * 3) / 4),
      mime_type: 'image/png',
      kind: 'image',
      base64: item.cropBase64,
    });
  }
  return picks;
}

export function computeZoomStep(currentZoom: number, direction: 'in' | 'out'): number {
  const steps = [0.75, 0.9, 1.0, 1.15, 1.3, 1.5, 1.75, 2.0];
  if (direction === 'in') {
    const next = steps.find((s) => s > currentZoom + 0.01);
    return next ?? steps[steps.length - 1];
  }
  for (let i = steps.length - 1; i >= 0; i -= 1) {
    if (steps[i] < currentZoom - 0.01) return steps[i];
  }
  return steps[0];
}
