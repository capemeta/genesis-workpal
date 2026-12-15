/**
 * Typed HTTP client for /api/genesis/office/* endpoints.
 */

import { gatewayFetch } from '../../../services/gatewayFetch';
import type {
  OfficeAppliedMessage,
  OfficeApplyMessage,
  OfficeBinding,
  OfficeChange,
  OfficeFailedMessage,
  OfficeGrantedMessage,
  OfficeProblem,
  OfficeProposedMessage,
  OfficeRect,
  OfficeSavedMessage,
  OfficeSessionMessage,
} from './contract';

export interface CellStylePatch {
  bold?: boolean;
  italic?: boolean;
  fontFamily?: string | null;
  fontSize?: number | null;
  textColor?: string | null;
  bgColor?: string | null;
  wrapText?: boolean;
  align?: 'left' | 'center' | 'right';
  numberFormat?: string;
}

export interface CellStyleUpdate {
  sheetId: string;
  rowStart: number;
  rowEnd: number;
  colStart: number;
  colEnd: number;
  style: CellStylePatch;
}

export interface HydratedCell {
  row: number;
  col: number;
  ref: string;
  value: string | number | boolean | null;
  formula: string | null;
  display: string;
  numberFormat: string;
  bold: boolean;
  italic?: boolean;
  fontFamily?: string | null;
  fontSize?: number | null;
  textColor?: string | null;
  bgColor?: string | null;
  wrapText?: boolean;
  align: string;
}

export interface HydratedSheet {
  sheetId: string;
  name: string;
  rowCount: number;
  colCount: number;
  truncated: boolean;
  cells: Record<string, HydratedCell>;
  colWidths: Record<string, number>;
  mergedRanges: Array<{ rowStart: number; rowEnd: number; colStart: number; colEnd: number }>;
  hiddenRows: number[];
  hiddenCols: number[];
  freezePane: string | null;
}

export interface WorkbookPackageReport {
  editable: boolean;
  readOnlyReasons: string[];
  date1904: boolean;
  hasSharedStrings: boolean;
  hasStyles: boolean;
  hasCalcChain: boolean;
  chartCount: number;
  drawingCount: number;
  commentCount: number;
  totalUncompressedBytes: number;
}

export interface HydratedWorkbook {
  report: WorkbookPackageReport;
  sheets: HydratedSheet[];
}

export type DocxParagraphStyle = 'normal' | 'heading1' | 'heading2' | 'heading3';
export type DocxParagraphAlign = 'left' | 'center' | 'right' | 'justify';

export interface DocxPackageReport {
  editable: boolean;
  readOnlyReasons: string[];
  paragraphCount: number;
  tableCount: number;
  hasImages: boolean;
  hasHeadersFooters: boolean;
  byteSize: number;
}

export interface DocxInlineImage {
  rId?: string;
  dataUrl: string;
  widthPx: number | null;
  heightPx: number | null;
  alt?: string;
}

export interface HydratedDocxParagraph {
  id: string;
  partId: string;
  kind?: 'paragraph';
  text: string;
  textDigest: string;
  utf16Length: number;
  protected: boolean;
  hasDrawing: boolean;
  images?: DocxInlineImage[];
  style: DocxParagraphStyle;
  align: DocxParagraphAlign;
  listType: 'bullet' | 'ordered' | null;
  listLevel: number;
  bold: boolean;
  italic: boolean;
  underline: boolean;
  fontFamily: string | null;
  fontSize: number | null;
  textColor: string | null;
  highlightColor: string | null;
}

export interface HydratedDocxTableBlock {
  kind: 'table';
  id: string;
  partId: string;
  rows: Array<Array<{ bgColor?: string | null; paragraphs: HydratedDocxParagraph[] }>>;
}

export type HydratedDocxBlock =
  | (HydratedDocxParagraph & { kind: 'paragraph' })
  | HydratedDocxTableBlock;

export interface DocxOutlineItem {
  id: string;
  level: number;
  text: string;
}

export interface HydratedDocxDocument {
  partId: string;
  blocks: HydratedDocxBlock[];
  outline: DocxOutlineItem[];
  paragraphCount: number;
  tableCount: number;
  wordCount: number;
  charCount: number;
  truncated: boolean;
}

export interface DocxStylePatch {
  style?: DocxParagraphStyle;
  align?: DocxParagraphAlign;
  bold?: boolean;
  italic?: boolean;
  underline?: boolean;
  fontFamily?: string | null;
  fontSize?: number | null;
  textColor?: string | null;
  highlightColor?: string | null;
}

export interface DocxStyleUpdate extends DocxStylePatch {
  paragraphId: string;
}

export type DocxBlockOp =
  | {
      op: 'insert_after';
      afterParagraphId: string;
      newParagraphId: string;
      text: string;
      stylePatch?: DocxStylePatch;
    }
  | {
      op: 'delete';
      paragraphId: string;
    };

export interface DocxVersionDiffItem {
  index: number;
  paragraphId: string;
  status: 'added' | 'removed' | 'modified';
  styleOnly?: boolean;
  leftText: string;
  rightText: string;
}

export interface DocxVersionCompareResponse {
  format: 'docx';
  leftVersion: string;
  rightVersion: string;
  leftDocument: HydratedDocxDocument;
  rightDocument: HydratedDocxDocument;
  diffCount: number;
  diffs: DocxVersionDiffItem[];
}

export interface AiCollabStateResponse {
  enabled: boolean;
  associationId: string;
  active?: {
    fileName?: string;
    format?: 'xlsx' | 'docx' | string;
    editSessionId?: string;
  } | null;
}

export interface OfficeVersionItem {
  fileVersion: string;
  contentDigest: string;
  savedRevision: number;
  savedAt: string;
  principalId: string;
  restoredFrom?: string | null;
}

export interface OfficeFeatureFlags {
  'office.editor': boolean;
  'office.sheet': boolean;
  'office.word': boolean;
  'office.slides': boolean;
  'office.aiEdit': boolean;
  'office.pdfStudy': boolean;
}

export interface PdfPageDimension {
  page: number;
  widthPt: number;
  heightPt: number;
}

export interface PdfOutlineItem {
  title: string;
  page: number;
  level: number;
}

export interface PdfDocumentMeta {
  pageCount: number;
  pages: PdfPageDimension[];
  outline: PdfOutlineItem[];
  title: string;
  author: string;
  searchable: boolean;
}

export interface PdfDocumentReport {
  editable: false;
  pageCount: number;
  encrypted: boolean;
  searchable: boolean;
  title: string;
  author: string;
  readOnlyReasons: string[];
}

export interface PdfTextSpan {
  id: string;
  box: [number, number, number, number];
  text: string;
}

export interface PdfPageTextResponse {
  page: number;
  widthPt: number;
  heightPt: number;
  spanCount: number;
  spans: PdfTextSpan[];
}

export interface PdfRegionExtractResult {
  page: number;
  box: [number, number, number, number];
  text: string;
  charCount: number;
  truncated: boolean;
  isLikelyImageOnly: boolean;
  cropBase64?: string;
  cropDataUrl?: string;
  cropByteSize?: number;
  cropWidthPx?: number;
  cropHeightPx?: number;
}

export interface PdfSearchHit {
  page: number;
  snippet: string;
  rects: Array<[number, number, number, number]>;
}

export interface PdfSearchResponse {
  query: string;
  hits: PdfSearchHit[];
  totalHits: number;
  truncated: boolean;
}

export type PptxAlign = 'left' | 'center' | 'right' | 'justify';
export type PptxVerticalAlign = 'top' | 'middle' | 'bottom';

export interface PptxStylePatch {
  bold?: boolean;
  italic?: boolean;
  underline?: boolean;
  fontSize?: number;
  fontFamily?: string | null;
  textColor?: string | null;
  align?: PptxAlign;
}

export interface PptxStyleUpdate {
  slideId: string;
  shapeId: string;
  style: PptxStylePatch;
}

export interface PptxChartMeta {
  chartPart: string;
  title?: string;
  consistent: boolean;
  hasExternalLink: boolean;
  hasFormulaRef?: boolean;
  sharedWorkbook: boolean;
  missingWorkbook: boolean;
  embeddedWorkbook: string | null;
}

export type PptxLayoutOp =
  | {
      op: 'move_resize';
      slideId: string;
      shapeId: string;
      x: number;
      y: number;
      width: number;
      height: number;
    }
  | {
      op: 'add_textbox';
      slideId: string;
      x: number;
      y: number;
      width: number;
      height: number;
      text: string;
      style?: PptxStylePatch;
    }
  | {
      op: 'delete_shape';
      slideId: string;
      shapeId: string;
    };

export type PptxSlideOp =
  | {
      op: 'duplicate_slide';
      slideId: string;
      newSlideId?: string;
    }
  | {
      op: 'delete_slide';
      slideId: string;
    };

export interface HydratedPptxTableCell {
  text: string;
  bgColor?: string | null;
}

export interface HydratedPptxShape {
  shapeId: string;
  xmlId: string;
  name: string;
  kind: 'text' | 'shape' | 'image' | 'table' | 'chart' | 'group';
  placeholderType: string;
  x: number;
  y: number;
  width: number;
  height: number;
  rotation: number;
  fillColor: string | null;
  strokeColor: string | null;
  text: string;
  textDigest: string;
  utf16Length: number;
  editable: boolean;
  protected: boolean;
  align: PptxAlign;
  verticalAlign: PptxVerticalAlign;
  bold: boolean;
  italic: boolean;
  underline: boolean;
  fontSize: number;
  fontFamily: string | null;
  textColor: string | null;
  imageDataUrl?: string | null;
  table?: { rows: HydratedPptxTableCell[][] };
  chartMeta?: PptxChartMeta;
}

export interface HydratedPptxSlide {
  slideId: string;
  index: number;
  title: string;
  partPath: string;
  backgroundColor: string;
  notes: string;
  shapes: HydratedPptxShape[];
}

export interface HydratedPptxPresentation {
  widthPx: number;
  heightPx: number;
  slideCount: number;
  slides: HydratedPptxSlide[];
}

export interface PptxPackageReport {
  editable: boolean;
  slideCount: number;
  editableShapeCount: number;
  imageCount: number;
  tableCount: number;
  chartCount: number;
  groupCount: number;
  hasMacros: boolean;
  hasSignatures: boolean;
  readOnlyReasons: string[];
  chartConsistencyIssues?: string[];
}

export interface PptxVersionDiffItem {
  slideId: string;
  slideIndex: number;
  shapeId: string;
  shapeName: string;
  kind: 'modified' | 'added' | 'removed';
  leftText: string;
  rightText: string;
  styleOnly?: boolean;
}

export interface PptxVersionCompareResponse {
  format: 'pptx';
  leftVersion: string;
  rightVersion: string;
  leftPresentation: HydratedPptxPresentation;
  rightPresentation: HydratedPptxPresentation;
  diffCount: number;
  diffs: PptxVersionDiffItem[];
}

export interface OpenOfficeSessionResponse {
  session: OfficeSessionMessage;
  etag: string;
  locator: string;
  workbook: HydratedWorkbook;
  document?: HydratedDocxDocument;
  presentation?: HydratedPptxPresentation;
  pdf?: PdfDocumentMeta;
  report?: DocxPackageReport | WorkbookPackageReport | PdfDocumentReport | PptxPackageReport;
  versions: OfficeVersionItem[];
  flags?: OfficeFeatureFlags;
}

export interface LeaseRenewalResponse {
  lease: {
    editSessionId: string;
    bindingEpoch: number;
    leaseExpiresAt: string;
    renewIntervalSeconds: number;
  };
  flags: OfficeFeatureFlags;
  windingDown: boolean;
}

export interface ProposalSummaryItem {
  proposalId: string;
  proposalDigest: string;
  expectedRevision: number;
  status: 'pending' | 'granted' | 'applied' | 'rejected' | 'failed' | 'unknown_outcome' | 'expired';
  changeCount: number;
  summary?: string;
  createdAt?: string;
  expiresAt: string;
}

export interface ProposalListResponse {
  items: ProposalSummaryItem[];
  nextCursor: string | null;
}

export interface ProposalDetailResponse {
  proposal: {
    proposalId: string;
    proposalDigest: string;
    binding: OfficeBinding;
    expectedRevision: number;
    changes: OfficeChange[];
    summary?: string;
    createdAt?: string;
    expiresAt: string;
    status: 'pending' | 'granted' | 'applied' | 'rejected' | 'failed' | 'unknown_outcome' | 'expired';
  };
}

export interface ProposeChangesResponse {
  proposed: OfficeProposedMessage;
  summary?: string;
  requiresUserConfirmation?: boolean;
  changesPreview?: Array<{
    action: string;
    sheetId: string;
    a1: string;
    formula?: string;
    dependencies?: string[];
    values?: unknown[][];
  }>;
}

export interface SaveOfficeResponse {
  saved: OfficeSavedMessage;
  etag: string;
  workbook: HydratedWorkbook;
  document?: HydratedDocxDocument;
  presentation?: HydratedPptxPresentation;
  versions: OfficeVersionItem[];
  restoredFrom?: string;
}

export interface SaveCopyResponse {
  copy: {
    documentId: string;
    locator: string;
    fileVersion: string;
    etag: string;
    contentDigest: string;
  };
}

export interface VersionDiffItem {
  sheetId: string;
  sheetName: string;
  ref: string;
  row: number;
  col: number;
  kind: 'changed' | 'added' | 'removed';
  leftDisplay: string;
  rightDisplay: string;
  leftFormula: string | null;
  rightFormula: string | null;
  styleOnly: boolean;
}

export interface VersionCompareResponse {
  leftVersion: string;
  rightVersion: string;
  leftWorkbook: HydratedWorkbook;
  rightWorkbook: HydratedWorkbook;
  diffs: VersionDiffItem[];
}

export interface RecoveryDraftResponse {
  draft: {
    documentId: string;
    editSessionId: string;
    revision: number;
    baseFileVersion: string;
    savedAt: string;
    sourceDrifted?: boolean;
    draftState?: Record<string, unknown>;
  } | null;
}

export class OfficeApiError extends Error {
  readonly status: number;
  readonly problem: OfficeProblem;

  constructor(status: number, problem: OfficeProblem) {
    super(problem.detail_key || problem.code);
    this.name = 'OfficeApiError';
    this.status = status;
    this.problem = problem;
  }
}

async function requestJson<T>(url: string, init: RequestInit): Promise<T> {
  const response = await gatewayFetch(url, {
    ...init,
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/json',
      ...(init.headers ?? {}),
    },
  });

  const text = await response.text();
  let parsed: Record<string, unknown> = {};
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      parsed = {};
    }
  }

  if (!response.ok) {
    const rawError = parsed.error as OfficeProblem | undefined;
    const problem: OfficeProblem = rawError?.code
      ? rawError
      : {
          code: response.status === 412 ? 'SOURCE_CHANGED' : 'INVALID_REQUEST',
          detail_key: 'office.error.requestFailed',
          retryable: response.status >= 500,
        };
    throw new OfficeApiError(response.status, problem);
  }

  return parsed as T;
}

export type OfficeDocumentSource = 'workspace' | 'library' | 'artifact';

export function openOfficeSession(payload: {
  path: string;
  source?: OfficeDocumentSource;
  associationId?: string;
  editSessionId?: string;
  authorizedReadRanges?: OfficeRect[];
  authorizedWriteRanges?: OfficeRect[];
}): Promise<OpenOfficeSessionResponse> {
  return requestJson<OpenOfficeSessionResponse>('/api/genesis/office/sessions', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getOfficeFeatureFlags(): Promise<{ flags: OfficeFeatureFlags }> {
  return requestJson<{ flags: OfficeFeatureFlags }>('/api/genesis/office/flags', {
    method: 'GET',
  });
}

export function getOfficeAiCollab(associationId?: string): Promise<AiCollabStateResponse> {
  const qs = associationId ? `?associationId=${encodeURIComponent(associationId)}` : '';
  return requestJson<AiCollabStateResponse>(`/api/genesis/office/ai-collab${qs}`, {
    method: 'GET',
  });
}

export function setOfficeAiCollab(enabled: boolean, associationId?: string): Promise<AiCollabStateResponse> {
  return requestJson<AiCollabStateResponse>('/api/genesis/office/ai-collab', {
    method: 'PUT',
    body: JSON.stringify({ enabled, associationId: associationId || '__global__' }),
  });
}

export function renewOfficeLease(
  editSessionId: string,
  binding: OfficeBinding,
): Promise<LeaseRenewalResponse> {
  return requestJson<LeaseRenewalResponse>(
    `/api/genesis/office/sessions/${encodeURIComponent(editSessionId)}/lease`,
    {
      method: 'PUT',
      body: JSON.stringify({ binding }),
    },
  );
}

export function closeOfficeSession(
  editSessionId: string,
  binding: OfficeBinding,
): Promise<{ closed: boolean; editSessionId: string }> {
  return requestJson<{ closed: boolean; editSessionId: string }>(
    `/api/genesis/office/sessions/${encodeURIComponent(editSessionId)}`,
    {
      method: 'DELETE',
      body: JSON.stringify({ binding }),
    },
  );
}

export function listOfficeProposals(
  editSessionId: string,
  options?: { status?: string; cursor?: string; limit?: number },
): Promise<ProposalListResponse> {
  const params = new URLSearchParams();
  if (options?.status) params.set('status', options.status);
  if (options?.cursor) params.set('cursor', options.cursor);
  if (options?.limit) params.set('limit', String(options.limit));
  const qs = params.toString();
  return requestJson<ProposalListResponse>(
    `/api/genesis/office/sessions/${encodeURIComponent(editSessionId)}/proposals${qs ? `?${qs}` : ''}`,
    { method: 'GET' },
  );
}

export function rejectOfficeProposal(
  proposalId: string,
): Promise<{ rejected: { proposalId: string; status: string; proposalDigest: string } }> {
  return requestJson(
    `/api/genesis/office/proposals/${encodeURIComponent(proposalId)}/reject`,
    { method: 'POST', body: JSON.stringify({}) },
  );
}

export function updateOfficeScopes(
  documentId: string,
  binding: OfficeBinding,
  readRanges: OfficeRect[],
  writeRanges: OfficeRect[],
): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>(`/api/genesis/office/documents/${encodeURIComponent(documentId)}/scopes`, {
    method: 'POST',
    body: JSON.stringify({ binding, readRanges, writeRanges }),
  });
}

export function advanceOfficeRevision(
  documentId: string,
  binding: OfficeBinding,
  revision: number,
): Promise<{ revision: number }> {
  return requestJson<{ revision: number }>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/revision`,
    {
      method: 'POST',
      body: JSON.stringify({ binding, revision }),
    },
  );
}

export function proposeOfficeChanges(
  documentId: string,
  payload: {
    binding: OfficeBinding;
    expectedRevision: number;
    changes: OfficeChange[];
    operationId?: string;
    summary?: string;
  },
): Promise<ProposeChangesResponse> {
  return requestJson<ProposeChangesResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/proposals`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

export function getOfficeProposal(proposalId: string): Promise<ProposalDetailResponse> {
  return requestJson<ProposalDetailResponse>(`/api/genesis/office/proposals/${encodeURIComponent(proposalId)}`, {
    method: 'GET',
  });
}

export function grantOfficeApply(
  documentId: string,
  message: OfficeApplyMessage,
): Promise<{ granted: OfficeGrantedMessage }> {
  return requestJson<{ granted: OfficeGrantedMessage }>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/apply`,
    {
      method: 'POST',
      body: JSON.stringify(message),
    },
  );
}

export function ackOfficeApply(
  proposalId: string,
  ticket: string,
  receipt: OfficeAppliedMessage | OfficeFailedMessage,
): Promise<{
  receipt: OfficeAppliedMessage | OfficeFailedMessage;
  verification: { status: string; canProceedNextStep: boolean; changeCount: number };
}> {
  return requestJson(`/api/genesis/office/proposals/${encodeURIComponent(proposalId)}/ack`, {
    method: 'POST',
    body: JSON.stringify({ ticket, receipt }),
  });
}

export function saveOfficeDocument(
  documentId: string,
  payload: {
    binding: OfficeBinding;
    operationId: string;
    snapshotRevision: number;
    baseFileVersion: string;
    changes: OfficeChange[];
    styleUpdates?: CellStyleUpdate[] | DocxStyleUpdate[] | PptxStyleUpdate[];
    blockOps?: DocxBlockOp[];
    layoutOps?: PptxLayoutOp[];
    slideOps?: PptxSlideOp[];
  },
  etag: string,
): Promise<SaveOfficeResponse> {
  return requestJson<SaveOfficeResponse>(`/api/genesis/office/documents/${encodeURIComponent(documentId)}/save`, {
    method: 'POST',
    headers: { 'If-Match': etag },
    body: JSON.stringify(payload),
  });
}

export function saveOfficeCopy(
  documentId: string,
  payload: {
    binding: OfficeBinding;
    operationId: string;
    suggestedName: string;
    changes?: OfficeChange[];
    styleUpdates?: CellStyleUpdate[] | DocxStyleUpdate[] | PptxStyleUpdate[];
    blockOps?: DocxBlockOp[];
    layoutOps?: PptxLayoutOp[];
    slideOps?: PptxSlideOp[];
  },
): Promise<SaveCopyResponse> {
  return requestJson<SaveCopyResponse>(`/api/genesis/office/documents/${encodeURIComponent(documentId)}/copy`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function exportOfficeWorkbookBytes(
  documentId: string,
  payload?: {
    changes?: OfficeChange[];
    styleUpdates?: CellStyleUpdate[] | DocxStyleUpdate[] | PptxStyleUpdate[];
    blockOps?: DocxBlockOp[];
    layoutOps?: PptxLayoutOp[];
    slideOps?: PptxSlideOp[];
  },
): Promise<ArrayBuffer> {
  const response = await fetch(`/api/genesis/office/documents/${encodeURIComponent(documentId)}/export`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!response.ok) {
    let rawError: OfficeProblem | undefined;
    try {
      const parsed = (await response.json()) as { error?: OfficeProblem };
      rawError = parsed.error;
    } catch {
      rawError = undefined;
    }
    throw new OfficeApiError(
      response.status,
      rawError?.code
        ? rawError
        : {
            code: 'EXPORT_FAILED',
            detail_key: 'office.error.saveFailed',
            retryable: response.status >= 500,
          },
    );
  }
  return response.arrayBuffer();
}

export function compareOfficeVersions(
  documentId: string,
  leftVersion: string,
  against: string = 'current',
): Promise<VersionCompareResponse> {
  return requestJson<VersionCompareResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(leftVersion)}/compare?against=${encodeURIComponent(against)}`,
    {
      method: 'GET',
    },
  );
}

export function compareDocxVersionsApi(
  documentId: string,
  leftVersion: string,
  against: string = 'current',
): Promise<DocxVersionCompareResponse> {
  return requestJson<DocxVersionCompareResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(leftVersion)}/compare?against=${encodeURIComponent(against)}`,
    {
      method: 'GET',
    },
  );
}

export function comparePptxVersionsApi(
  documentId: string,
  leftVersion: string,
  against: string = 'current',
): Promise<PptxVersionCompareResponse> {
  return requestJson<PptxVersionCompareResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(leftVersion)}/compare?against=${encodeURIComponent(against)}`,
    {
      method: 'GET',
    },
  );
}

export function restoreOfficeVersion(
  documentId: string,
  targetVersion: string,
  payload: {
    binding: OfficeBinding;
    operationId: string;
    snapshotRevision: number;
    baseFileVersion: string;
  },
  etag: string,
): Promise<SaveOfficeResponse> {
  return requestJson<SaveOfficeResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(targetVersion)}/restore`,
    {
      method: 'POST',
      headers: { 'If-Match': etag },
      body: JSON.stringify(payload),
    },
  );
}

export function saveOfficeDraft(
  documentId: string,
  payload: {
    binding: OfficeBinding;
    revision: number;
    baseFileVersion: string;
    draftState: Record<string, unknown>;
  },
): Promise<RecoveryDraftResponse> {
  return requestJson<RecoveryDraftResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/drafts`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

export function loadOfficeDraft(documentId: string, editSessionId: string): Promise<RecoveryDraftResponse> {
  return requestJson<RecoveryDraftResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/drafts/${encodeURIComponent(editSessionId)}`,
    {
      method: 'GET',
    },
  );
}

export function loadLatestOfficeDraft(documentId: string): Promise<RecoveryDraftResponse> {
  return requestJson<RecoveryDraftResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/drafts/latest`,
    {
      method: 'GET',
    },
  );
}

export function clearOfficeDraft(documentId: string): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/drafts/latest`,
    {
      method: 'DELETE',
    },
  );
}

export function buildPdfPageImageUrl(
  documentId: string,
  page: number,
  scale = 1.6,
  cacheBust?: string | number,
): string {
  const base = `/api/genesis/office/documents/${encodeURIComponent(documentId)}/pdf/pages/${page}/image?scale=${scale.toFixed(2)}`;
  return cacheBust !== undefined ? `${base}&v=${encodeURIComponent(String(cacheBust))}` : base;
}

export function fetchPdfPageText(documentId: string, page: number): Promise<PdfPageTextResponse> {
  return requestJson<PdfPageTextResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/pdf/pages/${page}/text`,
    {
      method: 'GET',
    },
  );
}

export function extractPdfRegion(
  documentId: string,
  payload: {
    page: number;
    box: [number, number, number, number];
    includeImage?: boolean;
    scale?: number;
  },
): Promise<{ region: PdfRegionExtractResult }> {
  return requestJson<{ region: PdfRegionExtractResult }>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/pdf/region`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

export function searchPdfDocument(documentId: string, query: string): Promise<PdfSearchResponse> {
  return requestJson<PdfSearchResponse>(
    `/api/genesis/office/documents/${encodeURIComponent(documentId)}/pdf/search?q=${encodeURIComponent(query)}`,
    {
      method: 'GET',
    },
  );
}

export type BlankOfficeFormat = 'xlsx' | 'docx' | 'pptx';

export interface CreateBlankOfficeResponse {
  created: {
    name: string;
    path: string;
    source: 'library' | 'workspace';
    format: BlankOfficeFormat;
    size: number;
    mimeType: string;
  };
}

export function createBlankOfficeDocument(payload: {
  format: BlankOfficeFormat;
  source?: 'library' | 'workspace';
  folder?: string;
  name?: string;
  title?: string;
}): Promise<CreateBlankOfficeResponse> {
  return requestJson<CreateBlankOfficeResponse>('/api/genesis/office/create', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export interface OfficeTelemetryPayload {
  event:
    | 'session_open'
    | 'session_close'
    | 'save'
    | 'save_copy'
    | 'export'
    | 'restore_version'
    | 'compare_versions'
    | 'proposal_create'
    | 'proposal_apply'
    | 'proposal_reject'
    | 'create_blank'
    | 'pdf_render'
    | 'pdf_region'
    | 'conflict'
    | 'error';
  format: 'xlsx' | 'docx' | 'pptx' | 'pdf' | 'unknown';
  durationMs?: number;
  sizeBucket?: '<100KB' | '100KB-1MB' | '1MB-10MB' | '>10MB' | 'unknown';
  outcome?: 'ok' | 'conflict' | 'rejected' | 'degraded' | 'error';
  errorCode?: string;
  reasonCode?: string;
  sessionId?: string;
}

export function reportOfficeTelemetry(payload: OfficeTelemetryPayload): void {
  void requestJson('/api/genesis/office/telemetry', {
    method: 'POST',
    body: JSON.stringify(payload),
  }).catch(() => {
    // Telemetry is strictly best-effort and must never interrupt editing
  });
}
