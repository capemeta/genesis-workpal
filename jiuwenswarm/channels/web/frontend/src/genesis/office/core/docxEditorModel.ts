/**
 * Pure, immutable state model and Git-style inline diff engine for WorkPal Online Word Studio.
 *
 * Powers:
 * - Paragraph & table-cell text editing, Enter split/insert, Backspace merge
 * - Word formatting (Heading 1-3 / Normal, Bold / Italic / Underline, Font Size, Text & Highlight Color, Align)
 * - Git-style inline diff (CJK char-level + Latin word-level) for AI proposals & View Original
 * - Per-paragraph Accept/Reject AND single-step undoable batch apply
 * - Minimal differential OOXML save payload generation (`changes`, `styleUpdates`, `blockOps`)
 */

import { diffArrays } from 'diff';
import type { OfficeChange } from './contract';

export type OfficeDocxReplaceTextChange = Extract<OfficeChange, { action: 'docx.replace_text' }>;
import type {
  DocxBlockOp,
  DocxOutlineItem,
  DocxStylePatch,
  DocxStyleUpdate,
  HydratedDocxBlock,
  HydratedDocxDocument,
  HydratedDocxParagraph,
} from './officeApi';

export interface GitDiffSegment {
  kind: 'equal' | 'added' | 'removed';
  text: string;
}

export interface DocxChangeRecord {
  id: string;
  paragraphId: string;
  kind: 'modified' | 'added' | 'removed';
  source: 'manual' | 'ai';
  styleOnly: boolean;
  beforeText: string;
  afterText: string;
  timestamp: string;
}

export interface PendingDocxParagraphPreview {
  paragraphId: string;
  beforeText: string;
  afterText: string;
  change: OfficeDocxReplaceTextChange;
  decision: 'pending' | 'accepted' | 'rejected';
}

export interface PendingDocxProposalState {
  proposalId: string;
  proposalDigest: string;
  expectedRevision: number;
  expiresAt: string;
  summary: string;
  changes: OfficeDocxReplaceTextChange[];
  paragraphPreviews: Record<string, PendingDocxParagraphPreview>;
}

interface DocxSnapshotEntry {
  blocks: HydratedDocxBlock[];
  changeLog: DocxChangeRecord[];
}

export interface StudioDocxState {
  blocks: HydratedDocxBlock[];
  baselineBlocks: HydratedDocxBlock[];
  revision: number;
  savedRevision: number;
  changeLog: DocxChangeRecord[];
  undoStack: DocxSnapshotEntry[];
  redoStack: DocxSnapshotEntry[];
  pendingProposal: PendingDocxProposalState | null;
}

const CJK_OR_TOKEN_RE = /[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]|[A-Za-z0-9_]+|\s+|[^\sA-Za-z0-9_\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]/g;
const CJK_CHAR_RE = /[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]/g;
const LATIN_WORD_RE = /[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*/g;

/**
 * Compute crisp Git-style inline diff segments:
 * Chinese/CJK characters diff at single-character granularity while Latin words stay intact.
 */
export function computeInlineGitDiff(before: string, after: string): GitDiffSegment[] {
  if (before === after) {
    return before ? [{ kind: 'equal', text: before }] : [];
  }
  const leftTokens = before.match(CJK_OR_TOKEN_RE) ?? [];
  const rightTokens = after.match(CJK_OR_TOKEN_RE) ?? [];
  const parts = diffArrays(leftTokens, rightTokens);
  const segments: GitDiffSegment[] = [];
  for (const part of parts) {
    const joined = part.value.join('');
    if (!joined) continue;
    const kind: GitDiffSegment['kind'] = part.added ? 'added' : part.removed ? 'removed' : 'equal';
    const prev = segments[segments.length - 1];
    if (prev && prev.kind === kind) {
      prev.text += joined;
    } else {
      segments.push({ kind, text: joined });
    }
  }
  return segments;
}

function cloneParagraph(p: HydratedDocxParagraph): HydratedDocxParagraph {
  return { ...p };
}

export function cloneDocxBlocks(blocks: HydratedDocxBlock[]): HydratedDocxBlock[] {
  return blocks.map((blk) => {
    if (blk.kind === 'paragraph') {
      return { ...blk };
    }
    return {
      ...blk,
      rows: blk.rows.map((row) =>
        row.map((cell) => ({
          ...cell,
          paragraphs: cell.paragraphs.map(cloneParagraph),
        })),
      ),
    };
  });
}

export function flattenDocxParagraphs(blocks: HydratedDocxBlock[]): HydratedDocxParagraph[] {
  const out: HydratedDocxParagraph[] = [];
  for (const blk of blocks) {
    if (blk.kind === 'paragraph') {
      out.push(blk);
    } else {
      for (const row of blk.rows) {
        for (const cell of row) {
          for (const cp of cell.paragraphs) {
            out.push(cp);
          }
        }
      }
    }
  }
  return out;
}

export function findDocxParagraph(blocks: HydratedDocxBlock[], paragraphId: string): HydratedDocxParagraph | null {
  for (const blk of blocks) {
    if (blk.kind === 'paragraph') {
      if (blk.id === paragraphId) return blk;
    } else {
      for (const row of blk.rows) {
        for (const cell of row) {
          for (const cp of cell.paragraphs) {
            if (cp.id === paragraphId) return cp;
          }
        }
      }
    }
  }
  return null;
}

function mapDocxParagraph(
  blocks: HydratedDocxBlock[],
  paragraphId: string,
  updater: (p: HydratedDocxParagraph) => HydratedDocxParagraph,
): { blocks: HydratedDocxBlock[]; found: boolean } {
  let found = false;
  const next = blocks.map((blk) => {
    if (blk.kind === 'paragraph') {
      if (blk.id !== paragraphId) return blk;
      found = true;
      return { ...updater(blk), kind: 'paragraph' as const };
    }
    let tableMutated = false;
    const nextRows = blk.rows.map((row) =>
      row.map((cell) => {
        let cellMutated = false;
        const nextParas = cell.paragraphs.map((cp) => {
          if (cp.id !== paragraphId) return cp;
          found = true;
          tableMutated = true;
          cellMutated = true;
          return updater(cp);
        });
        return cellMutated ? { ...cell, paragraphs: nextParas } : cell;
      }),
    );
    return tableMutated ? { ...blk, rows: nextRows } : blk;
  });
  return { blocks: next, found };
}

function paragraphStyleEquals(a: HydratedDocxParagraph, b: HydratedDocxParagraph): boolean {
  return (
    a.style === b.style &&
    a.align === b.align &&
    a.bold === b.bold &&
    a.italic === b.italic &&
    a.underline === b.underline &&
    (a.fontFamily ?? null) === (b.fontFamily ?? null) &&
    (a.fontSize ?? null) === (b.fontSize ?? null) &&
    (a.textColor ?? null) === (b.textColor ?? null) &&
    (a.highlightColor ?? null) === (b.highlightColor ?? null)
  );
}

export function extractDocxOutline(blocks: HydratedDocxBlock[]): DocxOutlineItem[] {
  const out: DocxOutlineItem[] = [];
  for (const blk of blocks) {
    if (blk.kind !== 'paragraph') continue;
    if (
      (blk.style === 'heading1' || blk.style === 'heading2' || blk.style === 'heading3') &&
      blk.text.trim()
    ) {
      out.push({
        id: blk.id,
        level: Number(blk.style.slice(-1)),
        text: blk.text.trim().slice(0, 120),
      });
    }
  }
  return out;
}

export function computeDocxWordStats(blocks: HydratedDocxBlock[]): {
  paragraphCount: number;
  wordCount: number;
  charCount: number;
} {
  const paras = flattenDocxParagraphs(blocks);
  let words = 0;
  let chars = 0;
  for (const p of paras) {
    const trimmed = p.text.trim();
    if (!trimmed) continue;
    chars += p.text.replace(/[\r\n]/g, '').length;
    const cjk = trimmed.match(CJK_CHAR_RE)?.length ?? 0;
    const latin = trimmed.match(LATIN_WORD_RE)?.length ?? 0;
    words += cjk + latin;
  }
  return { paragraphCount: paras.length, wordCount: words, charCount: chars };
}

function rebuildDocxChangeLog(
  baselineBlocks: HydratedDocxBlock[],
  currentBlocks: HydratedDocxBlock[],
  prevLog: DocxChangeRecord[],
  sourceHint: Record<string, 'manual' | 'ai'>,
  nowIso: string,
): DocxChangeRecord[] {
  const prevMap = new Map(prevLog.map((item) => [item.paragraphId, item]));
  const baseParas = flattenDocxParagraphs(baselineBlocks);
  const curParas = flattenDocxParagraphs(currentBlocks);
  const baseById = new Map(baseParas.map((p) => [p.id, p]));
  const curById = new Map(curParas.map((p) => [p.id, p]));

  const nextLog: DocxChangeRecord[] = [];
  for (const cur of curParas) {
    const base = baseById.get(cur.id);
    if (!base) {
      nextLog.push({
        id: `chg_${cur.id}`,
        paragraphId: cur.id,
        kind: 'added',
        source: sourceHint[cur.id] ?? prevMap.get(cur.id)?.source ?? 'manual',
        styleOnly: false,
        beforeText: '',
        afterText: cur.text,
        timestamp: prevMap.get(cur.id)?.timestamp ?? nowIso,
      });
      continue;
    }
    const textChanged = base.text !== cur.text;
    const styleChanged = !paragraphStyleEquals(base, cur);
    if (textChanged || styleChanged) {
      nextLog.push({
        id: `chg_${cur.id}`,
        paragraphId: cur.id,
        kind: 'modified',
        source: sourceHint[cur.id] ?? prevMap.get(cur.id)?.source ?? 'manual',
        styleOnly: !textChanged && styleChanged,
        beforeText: base.text,
        afterText: cur.text,
        timestamp: textChanged ? nowIso : (prevMap.get(cur.id)?.timestamp ?? nowIso),
      });
    }
  }

  for (const base of baseParas) {
    if (!curById.has(base.id)) {
      nextLog.push({
        id: `chg_${base.id}`,
        paragraphId: base.id,
        kind: 'removed',
        source: prevMap.get(base.id)?.source ?? 'manual',
        styleOnly: false,
        beforeText: base.text,
        afterText: '',
        timestamp: prevMap.get(base.id)?.timestamp ?? nowIso,
      });
    }
  }
  return nextLog;
}

export function createInitialDocxStudioState(
  doc: HydratedDocxDocument,
  revision = 0,
  savedRevision = 0,
): StudioDocxState {
  const cloned = cloneDocxBlocks(doc.blocks);
  return {
    blocks: cloned,
    baselineBlocks: cloneDocxBlocks(doc.blocks),
    revision,
    savedRevision,
    changeLog: [],
    undoStack: [],
    redoStack: [],
    pendingProposal: null,
  };
}

export function applyManualParagraphEdit(
  state: StudioDocxState,
  paragraphId: string,
  newText: string,
  nowIso: string = new Date().toISOString(),
): StudioDocxState {
  const target = findDocxParagraph(state.blocks, paragraphId);
  if (!target || target.protected || target.text === newText) {
    return state;
  }
  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  const { blocks: nextBlocks } = mapDocxParagraph(state.blocks, paragraphId, (p) => ({
    ...p,
    text: newText,
    utf16Length: newText.length,
  }));
  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    nextBlocks,
    state.changeLog,
    { [paragraphId]: 'manual' },
    nowIso,
  );
  return {
    ...state,
    blocks: nextBlocks,
    revision: state.revision + 1,
    changeLog,
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

export function applyDocxStylePatch(
  state: StudioDocxState,
  paragraphId: string,
  patch: DocxStylePatch,
  nowIso: string = new Date().toISOString(),
): StudioDocxState {
  const target = findDocxParagraph(state.blocks, paragraphId);
  if (!target || target.protected) return state;

  const updated: HydratedDocxParagraph = {
    ...target,
    ...(patch.style !== undefined ? { style: patch.style } : {}),
    ...(patch.align !== undefined ? { align: patch.align } : {}),
    ...(patch.bold !== undefined ? { bold: patch.bold } : {}),
    ...(patch.italic !== undefined ? { italic: patch.italic } : {}),
    ...(patch.underline !== undefined ? { underline: patch.underline } : {}),
    ...(patch.fontFamily !== undefined ? { fontFamily: patch.fontFamily } : {}),
    ...(patch.fontSize !== undefined ? { fontSize: patch.fontSize } : {}),
    ...(patch.textColor !== undefined ? { textColor: patch.textColor } : {}),
    ...(patch.highlightColor !== undefined ? { highlightColor: patch.highlightColor } : {}),
  };
  if (paragraphStyleEquals(target, updated)) return state;

  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  const { blocks: nextBlocks } = mapDocxParagraph(state.blocks, paragraphId, () => updated);
  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    nextBlocks,
    state.changeLog,
    { [paragraphId]: 'manual' },
    nowIso,
  );
  return {
    ...state,
    blocks: nextBlocks,
    revision: state.revision + 1,
    changeLog,
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
  };
}

let newParaCounter = 0;

export function insertDocxParagraphAfter(
  state: StudioDocxState,
  afterParagraphId: string,
  headText: string,
  tailText: string,
  nowIso: string = new Date().toISOString(),
): { state: StudioDocxState; newParagraphId: string | null } {
  const idx = state.blocks.findIndex((b) => b.kind === 'paragraph' && b.id === afterParagraphId);
  if (idx < 0) return { state, newParagraphId: null };
  const anchor = state.blocks[idx];
  if (anchor.kind !== 'paragraph' || anchor.protected) {
    return { state, newParagraphId: null };
  }

  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  newParaCounter += 1;
  const newId = `p_new_${Date.now().toString(36)}_${newParaCounter}`;
  const updatedAnchor: HydratedDocxBlock = {
    ...anchor,
    text: headText,
    utf16Length: headText.length,
  };
  const inserted: HydratedDocxBlock = {
    ...anchor,
    id: newId,
    style: anchor.style.startsWith('heading') && tailText === '' ? 'normal' : anchor.style,
    text: tailText,
    textDigest: '',
    utf16Length: tailText.length,
    hasDrawing: false,
    images: [],
    protected: false,
  };
  const nextBlocks = [
    ...state.blocks.slice(0, idx),
    updatedAnchor,
    inserted,
    ...state.blocks.slice(idx + 1),
  ];
  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    nextBlocks,
    state.changeLog,
    { [afterParagraphId]: 'manual', [newId]: 'manual' },
    nowIso,
  );
  return {
    newParagraphId: newId,
    state: {
      ...state,
      blocks: nextBlocks,
      revision: state.revision + 1,
      changeLog,
      undoStack: [...state.undoStack.slice(-49), snapshot],
      redoStack: [],
      pendingProposal: null,
    },
  };
}

export function deleteAndMergeDocxParagraph(
  state: StudioDocxState,
  paragraphId: string,
  nowIso: string = new Date().toISOString(),
): { state: StudioDocxState; focusParagraphId: string | null; cursorOffset: number } {
  const idx = state.blocks.findIndex((b) => b.kind === 'paragraph' && b.id === paragraphId);
  if (idx <= 0) return { state, focusParagraphId: null, cursorOffset: 0 };
  const target = state.blocks[idx];
  const prev = state.blocks[idx - 1];
  if (target.kind !== 'paragraph' || prev.kind !== 'paragraph' || target.protected || prev.protected) {
    return { state, focusParagraphId: null, cursorOffset: 0 };
  }
  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  const cursorOffset = prev.text.length;
  const mergedText = prev.text + target.text;
  const updatedPrev: HydratedDocxBlock = {
    ...prev,
    text: mergedText,
    utf16Length: mergedText.length,
  };
  const nextBlocks = [
    ...state.blocks.slice(0, idx - 1),
    updatedPrev,
    ...state.blocks.slice(idx + 1),
  ];
  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    nextBlocks,
    state.changeLog,
    { [prev.id]: 'manual' },
    nowIso,
  );
  return {
    focusParagraphId: prev.id,
    cursorOffset,
    state: {
      ...state,
      blocks: nextBlocks,
      revision: state.revision + 1,
      changeLog,
      undoStack: [...state.undoStack.slice(-49), snapshot],
      redoStack: [],
      pendingProposal: null,
    },
  };
}

export function revertSingleDocxParagraph(
  state: StudioDocxState,
  paragraphId: string,
  nowIso: string = new Date().toISOString(),
): StudioDocxState {
  const basePara = findDocxParagraph(state.baselineBlocks, paragraphId);
  const curPara = findDocxParagraph(state.blocks, paragraphId);
  if (!basePara && !curPara) return state;

  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };

  let nextBlocks: HydratedDocxBlock[];
  if (!basePara) {
    // Newly inserted paragraph -> remove it
    nextBlocks = state.blocks.filter((b) => !(b.kind === 'paragraph' && b.id === paragraphId));
  } else if (!curPara) {
    // Previously deleted top-level paragraph -> re-insert near original index
    const baseIdx = state.baselineBlocks.findIndex((b) => b.kind === 'paragraph' && b.id === paragraphId);
    const insertAt = Math.min(Math.max(0, baseIdx), state.blocks.length);
    nextBlocks = [
      ...state.blocks.slice(0, insertAt),
      { ...basePara, kind: 'paragraph' },
      ...state.blocks.slice(insertAt),
    ];
  } else {
    nextBlocks = mapDocxParagraph(state.blocks, paragraphId, () => cloneParagraph(basePara)).blocks;
  }

  const changeLog = rebuildDocxChangeLog(state.baselineBlocks, nextBlocks, state.changeLog, {}, nowIso);
  return {
    ...state,
    blocks: nextBlocks,
    revision: state.revision + 1,
    changeLog,
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

export function revertAllDocxChanges(state: StudioDocxState): StudioDocxState {
  if (state.changeLog.length === 0) return state;
  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  return {
    ...state,
    blocks: cloneDocxBlocks(state.baselineBlocks),
    revision: state.revision + 1,
    changeLog: [],
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

export function restoreDocxDraftBlocks(
  state: StudioDocxState,
  draftBlocks: HydratedDocxBlock[],
  draftRevision: number,
  nowIso: string = new Date().toISOString(),
): StudioDocxState {
  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  const restoredBlocks = cloneDocxBlocks(draftBlocks);
  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    restoredBlocks,
    state.changeLog,
    {},
    nowIso,
  );
  return {
    ...state,
    blocks: restoredBlocks,
    revision: Math.max(state.revision + 1, draftRevision),
    changeLog,
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

export function undoDocxEdit(state: StudioDocxState): StudioDocxState {
  if (state.undoStack.length === 0) return state;
  const prev = state.undoStack[state.undoStack.length - 1];
  const current: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  return {
    ...state,
    blocks: cloneDocxBlocks(prev.blocks),
    revision: state.revision + 1,
    changeLog: [...prev.changeLog],
    undoStack: state.undoStack.slice(0, -1),
    redoStack: [...state.redoStack, current],
    pendingProposal: null,
  };
}

export function redoDocxEdit(state: StudioDocxState): StudioDocxState {
  if (state.redoStack.length === 0) return state;
  const next = state.redoStack[state.redoStack.length - 1];
  const current: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };
  return {
    ...state,
    blocks: cloneDocxBlocks(next.blocks),
    revision: state.revision + 1,
    changeLog: [...next.changeLog],
    undoStack: [...state.undoStack, current],
    redoStack: state.redoStack.slice(0, -1),
    pendingProposal: null,
  };
}

/**
 * Overlay a registered AI `docx.replace_text` proposal without mutating real document blocks.
 */
export function buildPendingDocxProposalOverlay(
  state: StudioDocxState,
  proposal: {
    proposalId: string;
    proposalDigest: string;
    expectedRevision: number;
    expiresAt: string;
    summary: string;
    changes: OfficeChange[];
  },
): StudioDocxState {
  const docxChanges = proposal.changes.filter(
    (c): c is OfficeDocxReplaceTextChange => c.action === 'docx.replace_text',
  );
  const paragraphPreviews: Record<string, PendingDocxParagraphPreview> = {};

  for (const ch of docxChanges) {
    const pid = ch.span.paragraphId;
    const existingPreview = paragraphPreviews[pid];
    const baseText = existingPreview
      ? existingPreview.afterText
      : (findDocxParagraph(state.blocks, pid)?.text ?? '');
    const start = Math.max(0, Math.min(baseText.length, ch.span.startUtf16));
    const end = Math.max(start, Math.min(baseText.length, ch.span.endUtf16));
    const afterText = baseText.slice(0, start) + ch.text + baseText.slice(end);
    paragraphPreviews[pid] = {
      paragraphId: pid,
      beforeText: existingPreview ? existingPreview.beforeText : baseText,
      afterText,
      change: ch,
      decision: 'pending',
    };
  }

  return {
    ...state,
    pendingProposal: {
      proposalId: proposal.proposalId,
      proposalDigest: proposal.proposalDigest,
      expectedRevision: proposal.expectedRevision,
      expiresAt: proposal.expiresAt,
      summary: proposal.summary,
      changes: docxChanges,
      paragraphPreviews,
    },
  };
}

/**
 * Mark an individual paragraph in the pending proposal as accepted or rejected right on the page.
 */
export function setDocxProposalParagraphDecision(
  state: StudioDocxState,
  paragraphId: string,
  decision: 'accepted' | 'rejected' | 'pending',
): StudioDocxState {
  if (!state.pendingProposal) return state;
  const prevItem = state.pendingProposal.paragraphPreviews[paragraphId];
  if (!prevItem) return state;
  return {
    ...state,
    pendingProposal: {
      ...state.pendingProposal,
      paragraphPreviews: {
        ...state.pendingProposal.paragraphPreviews,
        [paragraphId]: { ...prevItem, decision },
      },
    },
  };
}

/**
 * Apply granted AI DOCX changes atomically in a single undoable step.
 * Honors per-paragraph reject choices if any paragraph was explicitly rejected by the user.
 */
export function applyGrantedDocxProposal(
  state: StudioDocxState,
  mode: 'all' | 'respect_decisions' = 'respect_decisions',
  nowIso: string = new Date().toISOString(),
): StudioDocxState {
  const proposal = state.pendingProposal;
  if (!proposal) return state;

  const previews = Object.values(proposal.paragraphPreviews).filter((item) =>
    mode === 'all' ? true : item.decision !== 'rejected',
  );
  if (previews.length === 0) {
    return { ...state, pendingProposal: null };
  }

  const snapshot: DocxSnapshotEntry = {
    blocks: cloneDocxBlocks(state.blocks),
    changeLog: [...state.changeLog],
  };

  let nextBlocks = cloneDocxBlocks(state.blocks);
  const sourceHint: Record<string, 'manual' | 'ai'> = {};
  for (const item of previews) {
    const res = mapDocxParagraph(nextBlocks, item.paragraphId, (p) => ({
      ...p,
      text: item.afterText,
      utf16Length: item.afterText.length,
    }));
    if (res.found) {
      nextBlocks = res.blocks;
      sourceHint[item.paragraphId] = 'ai';
    }
  }

  const changeLog = rebuildDocxChangeLog(
    state.baselineBlocks,
    nextBlocks,
    state.changeLog,
    sourceHint,
    nowIso,
  );
  return {
    ...state,
    blocks: nextBlocks,
    revision: state.revision + 1,
    changeLog,
    undoStack: [...state.undoStack.slice(-49), snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

/**
 * Build minimal differential OOXML save payload (`changes`, `styleUpdates`, `blockOps`)
 * from `baselineBlocks` -> `blocks`.
 */
export function buildDifferentialDocxSavePayload(state: StudioDocxState): {
  changes: OfficeDocxReplaceTextChange[];
  styleUpdates: DocxStyleUpdate[];
  blockOps: DocxBlockOp[];
} {
  const baseParas = flattenDocxParagraphs(state.baselineBlocks);
  const curParas = flattenDocxParagraphs(state.blocks);
  const baseById = new Map(baseParas.map((p) => [p.id, p]));
  const curById = new Map(curParas.map((p) => [p.id, p]));

  const changes: OfficeDocxReplaceTextChange[] = [];
  const styleUpdates: DocxStyleUpdate[] = [];
  const blockOps: DocxBlockOp[] = [];

  for (const cur of curParas) {
    const base = baseById.get(cur.id);
    if (!base) continue;
    if (base.text !== cur.text) {
      changes.push({
        action: 'docx.replace_text',
        span: {
          partId: base.partId || 'document',
          paragraphId: base.id,
          startUtf16: 0,
          endUtf16: base.utf16Length,
          textDigest: base.textDigest,
        },
        text: cur.text,
      });
    }
    if (!paragraphStyleEquals(base, cur)) {
      const patch: DocxStyleUpdate = { paragraphId: cur.id };
      if (cur.style !== base.style) patch.style = cur.style;
      if (cur.align !== base.align) patch.align = cur.align;
      if (cur.bold !== base.bold) patch.bold = cur.bold;
      if (cur.italic !== base.italic) patch.italic = cur.italic;
      if (cur.underline !== base.underline) patch.underline = cur.underline;
      if ((cur.fontFamily ?? null) !== (base.fontFamily ?? null)) patch.fontFamily = cur.fontFamily;
      if ((cur.fontSize ?? null) !== (base.fontSize ?? null)) patch.fontSize = cur.fontSize;
      if ((cur.textColor ?? null) !== (base.textColor ?? null)) patch.textColor = cur.textColor;
      if ((cur.highlightColor ?? null) !== (base.highlightColor ?? null)) {
        patch.highlightColor = cur.highlightColor;
      }
      styleUpdates.push(patch);
    }
  }

  // Structural body paragraph inserts (chained in exact document order; '' inserts at top)
  let lastKnownAnchorId = '';
  for (const blk of state.blocks) {
    if (blk.kind !== 'paragraph') continue;
    if (baseById.has(blk.id)) {
      lastKnownAnchorId = blk.id;
    } else {
      blockOps.push({
        op: 'insert_after',
        afterParagraphId: lastKnownAnchorId,
        newParagraphId: blk.id,
        text: blk.text,
        stylePatch: {
          style: blk.style,
          align: blk.align,
          bold: blk.bold,
          italic: blk.italic,
          underline: blk.underline,
          fontSize: blk.fontSize,
          textColor: blk.textColor,
          highlightColor: blk.highlightColor,
        },
      });
      lastKnownAnchorId = blk.id;
    }
  }

  // Structural body paragraph deletions
  for (const blk of state.baselineBlocks) {
    if (blk.kind !== 'paragraph') continue;
    if (!curById.has(blk.id)) {
      blockOps.push({ op: 'delete', paragraphId: blk.id });
    }
  }

  return { changes, styleUpdates, blockOps };
}
