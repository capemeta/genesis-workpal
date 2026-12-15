/**
 * Pure state machine & differential save model for WorkPal Online PowerPoint (.pptx) Studio (§8.3).
 *
 * Covers Phase 3A (text/style editing + AI proposal review) and Phase 3B (textbox move/resize/add/delete,
 * slide duplicate/delete with full undo/redo & differential OOXML serialization).
 */

import type { OfficeChange } from './contract';

export type OfficePptxSetTextChange = Extract<OfficeChange, { action: 'pptx.set_text' }>;
import type {
  HydratedPptxPresentation,
  HydratedPptxShape,
  HydratedPptxSlide,
  PptxLayoutOp,
  PptxSlideOp,
  PptxStylePatch,
  PptxStyleUpdate,
} from './officeApi';

export type PptxChangeKind =
  | 'text'
  | 'style'
  | 'layout'
  | 'added_shape'
  | 'deleted_shape'
  | 'duplicate_slide'
  | 'delete_slide';

export interface PptxChangeRecord {
  id: string;
  slideId: string;
  slideIndex: number;
  shapeId: string;
  shapeName: string;
  beforeText: string;
  afterText: string;
  source: 'manual' | 'ai';
  styleOnly: boolean;
  changeKind?: PptxChangeKind;
  timestamp: string;
}

export interface PptxShapeProposalPreview {
  key: string; // `${slideId}::${shapeId}`
  slideId: string;
  slideIndex: number;
  shapeId: string;
  shapeName: string;
  beforeText: string;
  afterText: string;
  decision: 'pending' | 'accepted' | 'rejected';
}

export interface PendingPptxProposalOverlay {
  proposalId: string;
  proposalDigest: string;
  expectedRevision: number;
  summary: string;
  expiresAt: string;
  changes: OfficePptxSetTextChange[];
  shapePreviews: Record<string, PptxShapeProposalPreview>;
}

export interface PptxUndoEntry {
  slides: HydratedPptxSlide[];
  changeLog: PptxChangeRecord[];
  slideOps: PptxSlideOp[];
  slideOriginMap: Record<string, string>;
  source: 'manual' | 'ai';
}

export interface StudioPptxState {
  widthPx: number;
  heightPx: number;
  slides: HydratedPptxSlide[];
  baselineSlides: HydratedPptxSlide[];
  revision: number;
  savedRevision: number;
  changeLog: PptxChangeRecord[];
  slideOps: PptxSlideOp[];
  slideOriginMap: Record<string, string>;
  undoStack: PptxUndoEntry[];
  redoStack: PptxUndoEntry[];
  pendingProposal: PendingPptxProposalOverlay | null;
}

const MAX_UNDO_DEPTH = 60;
const GEOMETRY_EPSILON = 0.001;
let _localOpSeq = 1;

function nextLocalSeq(): number {
  _localOpSeq += 1;
  return _localOpSeq;
}

export function makeShapeKey(slideId: string, shapeId: string): string {
  return `${slideId}::${shapeId}`;
}

export function isNewlyAddedShapeId(shapeId: string): boolean {
  return shapeId.startsWith('sp_new_');
}

export function clonePptxSlides(slides: HydratedPptxSlide[]): HydratedPptxSlide[] {
  return slides.map((slide) => ({
    ...slide,
    shapes: slide.shapes.map((sh) => ({
      ...sh,
      chartMeta: sh.chartMeta ? { ...sh.chartMeta } : undefined,
      table: sh.table
        ? { rows: sh.table.rows.map((row) => row.map((cell) => ({ ...cell }))) }
        : undefined,
    })),
  }));
}

function reindexSlides(slides: HydratedPptxSlide[]): HydratedPptxSlide[] {
  return slides.map((slide, idx) => ({
    ...slide,
    index: idx + 1,
  }));
}

export function findPptxShape(
  slides: HydratedPptxSlide[],
  slideId: string,
  shapeId: string,
): { slide: HydratedPptxSlide; shape: HydratedPptxShape } | null {
  const slide = slides.find((s) => s.slideId === slideId);
  if (!slide) return null;
  const shape = slide.shapes.find((sh) => sh.shapeId === shapeId);
  if (!shape) return null;
  return { slide, shape };
}

function shapeStylesDiffer(a: HydratedPptxShape, b: HydratedPptxShape): boolean {
  return (
    a.bold !== b.bold ||
    a.italic !== b.italic ||
    a.underline !== b.underline ||
    a.fontSize !== b.fontSize ||
    (a.fontFamily ?? null) !== (b.fontFamily ?? null) ||
    (a.textColor ?? null) !== (b.textColor ?? null) ||
    a.align !== b.align
  );
}

function shapeGeometryDiffers(a: HydratedPptxShape, b: HydratedPptxShape): boolean {
  return (
    Math.abs(a.x - b.x) > GEOMETRY_EPSILON ||
    Math.abs(a.y - b.y) > GEOMETRY_EPSILON ||
    Math.abs(a.width - b.width) > GEOMETRY_EPSILON ||
    Math.abs(a.height - b.height) > GEOMETRY_EPSILON
  );
}

function makeUndoSnapshot(state: StudioPptxState, source: 'manual' | 'ai'): PptxUndoEntry {
  return {
    slides: clonePptxSlides(state.slides),
    changeLog: [...state.changeLog],
    slideOps: [...state.slideOps],
    slideOriginMap: { ...state.slideOriginMap },
    source,
  };
}

function rebuildChangeLog(
  baselineSlides: HydratedPptxSlide[],
  currentSlides: HydratedPptxSlide[],
  existingLog: PptxChangeRecord[],
  slideOps: PptxSlideOp[],
  slideOriginMap: Record<string, string>,
  hintKey?: string,
  hintSource?: 'manual' | 'ai',
): PptxChangeRecord[] {
  const prevByKey = new Map<string, PptxChangeRecord>();
  for (const item of existingLog) {
    prevByKey.set(makeShapeKey(item.slideId, item.shapeId), item);
  }
  const baseSlideById = new Map<string, HydratedPptxSlide>();
  for (const slide of baselineSlides) {
    baseSlideById.set(slide.slideId, slide);
  }

  const now = new Date().toLocaleTimeString();
  const next: PptxChangeRecord[] = [];

  // Record slide structural ops (duplicate / delete)
  slideOps.forEach((sop, idx) => {
    const key = `slideop::${idx}::${sop.slideId}`;
    const prev = prevByKey.get(key);
    const targetSlide =
      sop.op === 'duplicate_slide'
        ? currentSlides.find((s) => s.slideId === (sop.newSlideId || sop.slideId))
        : baseSlideById.get(sop.slideId);
    next.push({
      id: prev?.id ?? `chg_slideop_${idx}_${sop.op}_${sop.slideId}`,
      slideId: sop.op === 'duplicate_slide' && sop.newSlideId ? sop.newSlideId : sop.slideId,
      slideIndex: targetSlide?.index ?? 1,
      shapeId: sop.op,
      shapeName: targetSlide?.title ?? sop.slideId,
      beforeText: '',
      afterText: '',
      source: 'manual',
      styleOnly: true,
      changeKind: sop.op === 'duplicate_slide' ? 'duplicate_slide' : 'delete_slide',
      timestamp: prev?.timestamp ?? now,
    });
  });

  for (const slide of currentSlides) {
    const originId = slideOriginMap[slide.slideId] ?? slide.slideId;
    const baseSlide = baseSlideById.get(originId);
    const baseShapesById = new Map<string, HydratedPptxShape>();
    if (baseSlide) {
      for (const bsh of baseSlide.shapes) {
        baseShapesById.set(bsh.shapeId, bsh);
      }
    }
    const curShapeIds = new Set<string>();

    for (const sh of slide.shapes) {
      curShapeIds.add(sh.shapeId);
      if (!sh.editable) continue;
      const key = makeShapeKey(slide.slideId, sh.shapeId);
      const prev = prevByKey.get(key);

      if (isNewlyAddedShapeId(sh.shapeId)) {
        next.push({
          id: prev?.id ?? `chg_add_${slide.slideId}_${sh.shapeId}`,
          slideId: slide.slideId,
          slideIndex: slide.index,
          shapeId: sh.shapeId,
          shapeName: sh.name,
          beforeText: '',
          afterText: sh.text,
          source: 'manual',
          styleOnly: false,
          changeKind: 'added_shape',
          timestamp: key === hintKey ? now : (prev?.timestamp ?? now),
        });
        continue;
      }

      const base = baseShapesById.get(sh.shapeId);
      if (!base) continue;
      const textChanged = sh.text !== base.text;
      const styleChanged = shapeStylesDiffer(base, sh);
      const layoutChanged = shapeGeometryDiffers(base, sh);
      if (!textChanged && !styleChanged && !layoutChanged) continue;

      const source = key === hintKey && hintSource ? hintSource : (prev?.source ?? hintSource ?? 'manual');
      const changeKind: PptxChangeKind = textChanged ? 'text' : layoutChanged ? 'layout' : 'style';
      next.push({
        id: prev?.id ?? `chg_${slide.slideId}_${sh.shapeId}`,
        slideId: slide.slideId,
        slideIndex: slide.index,
        shapeId: sh.shapeId,
        shapeName: sh.name,
        beforeText: base.text,
        afterText: sh.text,
        source,
        styleOnly: !textChanged,
        changeKind,
        timestamp: key === hintKey ? now : (prev?.timestamp ?? now),
      });
    }

    // Track deleted baseline editable shapes
    if (baseSlide) {
      for (const bsh of baseSlide.shapes) {
        if (!bsh.editable || bsh.protected) continue;
        if (curShapeIds.has(bsh.shapeId)) continue;
        const key = makeShapeKey(slide.slideId, bsh.shapeId);
        const prev = prevByKey.get(key);
        next.push({
          id: prev?.id ?? `chg_del_${slide.slideId}_${bsh.shapeId}`,
          slideId: slide.slideId,
          slideIndex: slide.index,
          shapeId: bsh.shapeId,
          shapeName: bsh.name,
          beforeText: bsh.text,
          afterText: '',
          source: 'manual',
          styleOnly: false,
          changeKind: 'deleted_shape',
          timestamp: prev?.timestamp ?? now,
        });
      }
    }
  }
  return next;
}

export function createInitialPptxStudioState(
  presentation: HydratedPptxPresentation,
  revision = 0,
  savedRevision = 0,
): StudioPptxState {
  const cloned = clonePptxSlides(presentation.slides);
  return {
    widthPx: presentation.widthPx,
    heightPx: presentation.heightPx,
    slides: cloned,
    baselineSlides: clonePptxSlides(presentation.slides),
    revision,
    savedRevision,
    changeLog: [],
    slideOps: [],
    slideOriginMap: {},
    undoStack: [],
    redoStack: [],
    pendingProposal: null,
  };
}

function pushUndo(stack: PptxUndoEntry[], entry: PptxUndoEntry): PptxUndoEntry[] {
  const next = [...stack, entry];
  return next.length > MAX_UNDO_DEPTH ? next.slice(next.length - MAX_UNDO_DEPTH) : next;
}

export function applyManualShapeEdit(
  state: StudioPptxState,
  slideId: string,
  shapeId: string,
  newText: string,
): StudioPptxState {
  const found = findPptxShape(state.slides, slideId, shapeId);
  if (!found || !found.shape.editable || found.shape.protected) return state;
  if (found.shape.text === newText) return state;

  const undoSnapshot = makeUndoSnapshot(state, 'manual');

  const nextSlides = state.slides.map((slide) => {
    if (slide.slideId !== slideId) return slide;
    const nextShapes = slide.shapes.map((sh) =>
      sh.shapeId === shapeId
        ? { ...sh, text: newText, utf16Length: newText.length }
        : sh,
    );
    const nextTitle =
      found.shape.placeholderType === 'title' || found.shape.placeholderType === 'ctrTitle'
        ? (newText.trim().split('\n')[0]?.slice(0, 80) || slide.title)
        : slide.title;
    return { ...slide, title: nextTitle, shapes: nextShapes };
  });

  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
    makeShapeKey(slideId, shapeId),
    'manual',
  );

  return {
    ...state,
    slides: nextSlides,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

export function applyPptxStylePatch(
  state: StudioPptxState,
  slideId: string,
  shapeId: string,
  patch: PptxStylePatch,
): StudioPptxState {
  const found = findPptxShape(state.slides, slideId, shapeId);
  if (!found || !found.shape.editable || found.shape.protected) return state;

  const updated: HydratedPptxShape = {
    ...found.shape,
    bold: patch.bold !== undefined ? patch.bold : found.shape.bold,
    italic: patch.italic !== undefined ? patch.italic : found.shape.italic,
    underline: patch.underline !== undefined ? patch.underline : found.shape.underline,
    fontSize: patch.fontSize !== undefined ? patch.fontSize : found.shape.fontSize,
    fontFamily: patch.fontFamily !== undefined ? patch.fontFamily : found.shape.fontFamily,
    textColor: patch.textColor !== undefined ? patch.textColor : found.shape.textColor,
    align: patch.align !== undefined ? patch.align : found.shape.align,
  };
  if (!shapeStylesDiffer(found.shape, updated)) return state;

  const undoSnapshot = makeUndoSnapshot(state, 'manual');

  const nextSlides = state.slides.map((slide) =>
    slide.slideId !== slideId
      ? slide
      : {
          ...slide,
          shapes: slide.shapes.map((sh) => (sh.shapeId === shapeId ? updated : sh)),
        },
  );

  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
    makeShapeKey(slideId, shapeId),
    'manual',
  );

  return {
    ...state,
    slides: nextSlides,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

/** Phase 3B: Single-commit move/resize of an editable shape (coordinates normalized 0..1). */
export function moveResizePptxShape(
  state: StudioPptxState,
  slideId: string,
  shapeId: string,
  rect: { x: number; y: number; width: number; height: number },
): StudioPptxState {
  const found = findPptxShape(state.slides, slideId, shapeId);
  if (!found || !found.shape.editable || found.shape.protected) return state;

  const width = Math.min(1, Math.max(0.06, Number(rect.width.toFixed(4))));
  const height = Math.min(1, Math.max(0.04, Number(rect.height.toFixed(4))));
  const x = Math.min(Math.max(0, Number(rect.x.toFixed(4))), Math.max(0, Number((1 - width).toFixed(4))));
  const y = Math.min(Math.max(0, Number(rect.y.toFixed(4))), Math.max(0, Number((1 - height).toFixed(4))));

  const updated: HydratedPptxShape = { ...found.shape, x, y, width, height };
  if (!shapeGeometryDiffers(found.shape, updated)) return state;

  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  const nextSlides = state.slides.map((slide) =>
    slide.slideId !== slideId
      ? slide
      : {
          ...slide,
          shapes: slide.shapes.map((sh) => (sh.shapeId === shapeId ? updated : sh)),
        },
  );
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
    makeShapeKey(slideId, shapeId),
    'manual',
  );
  return {
    ...state,
    slides: nextSlides,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

/** Phase 3B: Insert a new editable textbox onto a slide. */
export function addPptxTextBox(
  state: StudioPptxState,
  slideId: string,
  options?: { text?: string; x?: number; y?: number; width?: number; height?: number },
): { state: StudioPptxState; shapeId: string | null } {
  const slide = state.slides.find((s) => s.slideId === slideId);
  if (!slide) return { state, shapeId: null };

  const seq = nextLocalSeq();
  const shapeId = `sp_new_${seq}`;
  const existingNewCount = slide.shapes.filter((sh) => isNewlyAddedShapeId(sh.shapeId)).length;
  const offset = (existingNewCount % 5) * 0.03;
  const text = options?.text ?? '新建文本框';
  const newShape: HydratedPptxShape = {
    shapeId,
    xmlId: '',
    name: `TextBox ${seq}`,
    kind: 'text',
    placeholderType: 'other',
    x: options?.x ?? Math.min(0.45, 0.12 + offset),
    y: options?.y ?? Math.min(0.75, 0.68 + offset),
    width: options?.width ?? 0.46,
    height: options?.height ?? 0.14,
    rotation: 0,
    fillColor: null,
    strokeColor: null,
    text,
    textDigest: '',
    utf16Length: text.length,
    editable: true,
    protected: false,
    align: 'left',
    verticalAlign: 'top',
    bold: false,
    italic: false,
    underline: false,
    fontSize: 16,
    fontFamily: 'Microsoft YaHei',
    textColor: '#0F172A',
  };

  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  const nextSlides = state.slides.map((sl) =>
    sl.slideId !== slideId ? sl : { ...sl, shapes: [...sl.shapes, newShape] },
  );
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
    makeShapeKey(slideId, shapeId),
    'manual',
  );
  return {
    state: {
      ...state,
      slides: nextSlides,
      revision: state.revision + 1,
      changeLog: nextLog,
      undoStack: pushUndo(state.undoStack, undoSnapshot),
      redoStack: [],
    },
    shapeId,
  };
}

/** Phase 3B: Delete an editable, non-protected shape from a slide. */
export function deletePptxShape(
  state: StudioPptxState,
  slideId: string,
  shapeId: string,
): StudioPptxState {
  const found = findPptxShape(state.slides, slideId, shapeId);
  if (!found || !found.shape.editable || found.shape.protected) return state;

  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  const nextSlides = state.slides.map((sl) =>
    sl.slideId !== slideId
      ? sl
      : { ...sl, shapes: sl.shapes.filter((sh) => sh.shapeId !== shapeId) },
  );
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
  );
  return {
    ...state,
    slides: nextSlides,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

/** Phase 3B: Duplicate a slide right after itself, recording slideOp + origin mapping. */
export function duplicatePptxSlide(
  state: StudioPptxState,
  slideId: string,
): { state: StudioPptxState; newSlideId: string | null; newSlideIndex: number } {
  const srcIdx = state.slides.findIndex((s) => s.slideId === slideId);
  if (srcIdx < 0) return { state, newSlideId: null, newSlideIndex: 0 };

  const srcSlide = state.slides[srcIdx];
  const newSlideId = `slide_dup_${nextLocalSeq()}`;
  const clonedSlide: HydratedPptxSlide = {
    ...clonePptxSlides([srcSlide])[0],
    slideId: newSlideId,
    title: srcSlide.title,
  };

  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  const nextRaw = [
    ...state.slides.slice(0, srcIdx + 1),
    clonedSlide,
    ...state.slides.slice(srcIdx + 1),
  ];
  const nextSlides = reindexSlides(nextRaw);
  const nextSlideOps: PptxSlideOp[] = [
    ...state.slideOps,
    { op: 'duplicate_slide', slideId, newSlideId },
  ];
  const nextOriginMap: Record<string, string> = {
    ...state.slideOriginMap,
    [newSlideId]: state.slideOriginMap[slideId] ?? slideId,
  };
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    nextSlideOps,
    nextOriginMap,
  );
  return {
    state: {
      ...state,
      slides: nextSlides,
      slideOps: nextSlideOps,
      slideOriginMap: nextOriginMap,
      revision: state.revision + 1,
      changeLog: nextLog,
      undoStack: pushUndo(state.undoStack, undoSnapshot),
      redoStack: [],
    },
    newSlideId,
    newSlideIndex: srcIdx + 1,
  };
}

/** Phase 3B: Delete a slide (guards against deleting the last remaining slide). */
export function deletePptxSlide(
  state: StudioPptxState,
  slideId: string,
): StudioPptxState {
  if (state.slides.length <= 1) return state;
  if (!state.slides.some((s) => s.slideId === slideId)) return state;

  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  const nextSlides = reindexSlides(state.slides.filter((s) => s.slideId !== slideId));
  const nextSlideOps: PptxSlideOp[] = [...state.slideOps, { op: 'delete_slide', slideId }];
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    nextSlideOps,
    state.slideOriginMap,
  );
  return {
    ...state,
    slides: nextSlides,
    slideOps: nextSlideOps,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

export function undoPptxEdit(state: StudioPptxState): StudioPptxState {
  if (state.undoStack.length === 0) return state;
  const top = state.undoStack[state.undoStack.length - 1];
  const redoEntry = makeUndoSnapshot(state, top.source);
  return {
    ...state,
    slides: clonePptxSlides(top.slides),
    changeLog: [...top.changeLog],
    slideOps: [...top.slideOps],
    slideOriginMap: { ...top.slideOriginMap },
    revision: state.revision + 1,
    undoStack: state.undoStack.slice(0, -1),
    redoStack: [...state.redoStack, redoEntry],
  };
}

export function redoPptxEdit(state: StudioPptxState): StudioPptxState {
  if (state.redoStack.length === 0) return state;
  const top = state.redoStack[state.redoStack.length - 1];
  const undoEntry = makeUndoSnapshot(state, top.source);
  return {
    ...state,
    slides: clonePptxSlides(top.slides),
    changeLog: [...top.changeLog],
    slideOps: [...top.slideOps],
    slideOriginMap: { ...top.slideOriginMap },
    revision: state.revision + 1,
    undoStack: pushUndo(state.undoStack, undoEntry),
    redoStack: state.redoStack.slice(0, -1),
  };
}

export function revertSinglePptxShape(
  state: StudioPptxState,
  slideId: string,
  shapeId: string,
): StudioPptxState {
  const originSlideId = state.slideOriginMap[slideId] ?? slideId;
  const base = findPptxShape(state.baselineSlides, originSlideId, shapeId);
  const cur = findPptxShape(state.slides, slideId, shapeId);

  if (isNewlyAddedShapeId(shapeId) && cur) {
    return deletePptxShape(state, slideId, shapeId);
  }
  if (!base) return state;
  if (
    cur &&
    base.shape.text === cur.shape.text &&
    !shapeStylesDiffer(base.shape, cur.shape) &&
    !shapeGeometryDiffers(base.shape, cur.shape)
  ) {
    return state;
  }

  const undoSnapshot = makeUndoSnapshot(state, 'manual');

  const nextSlides = state.slides.map((slide) => {
    if (slide.slideId !== slideId) return slide;
    if (!cur) {
      // Restore deleted baseline shape
      return { ...slide, shapes: [...slide.shapes, { ...base.shape }] };
    }
    return {
      ...slide,
      shapes: slide.shapes.map((sh) => (sh.shapeId === shapeId ? { ...base.shape } : sh)),
    };
  });
  const nextLog = rebuildChangeLog(
    state.baselineSlides,
    nextSlides,
    state.changeLog,
    state.slideOps,
    state.slideOriginMap,
  );
  return {
    ...state,
    slides: nextSlides,
    changeLog: nextLog,
    revision: state.revision + 1,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

export function revertAllPptxChanges(state: StudioPptxState): StudioPptxState {
  if (state.changeLog.length === 0 && state.slideOps.length === 0) return state;
  const undoSnapshot = makeUndoSnapshot(state, 'manual');
  return {
    ...state,
    slides: clonePptxSlides(state.baselineSlides),
    changeLog: [],
    slideOps: [],
    slideOriginMap: {},
    revision: state.revision + 1,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
  };
}

export function restorePptxDraftSlides(
  state: StudioPptxState,
  draftSlides: HydratedPptxSlide[],
  draftRevision: number,
  draftSlideOps: PptxSlideOp[] = [],
  draftOriginMap: Record<string, string> = {},
): StudioPptxState {
  const cloned = clonePptxSlides(draftSlides);
  const rebuiltLog = rebuildChangeLog(
    state.baselineSlides,
    cloned,
    [],
    draftSlideOps,
    draftOriginMap,
  );
  return {
    ...state,
    slides: cloned,
    slideOps: [...draftSlideOps],
    slideOriginMap: { ...draftOriginMap },
    changeLog: rebuiltLog,
    revision: Math.max(state.revision + 1, draftRevision),
    undoStack: [],
    redoStack: [],
  };
}

export function buildDifferentialPptxSavePayload(state: StudioPptxState): {
  changes: OfficePptxSetTextChange[];
  styleUpdates: PptxStyleUpdate[];
  layoutOps: PptxLayoutOp[];
  slideOps: PptxSlideOp[];
} {
  const baseSlideById = new Map<string, HydratedPptxSlide>();
  for (const slide of state.baselineSlides) {
    baseSlideById.set(slide.slideId, slide);
  }

  const changes: OfficePptxSetTextChange[] = [];
  const styleUpdates: PptxStyleUpdate[] = [];
  const layoutOps: PptxLayoutOp[] = [];

  for (const slide of state.slides) {
    const originId = state.slideOriginMap[slide.slideId] ?? slide.slideId;
    const baseSlide = baseSlideById.get(originId);
    const baseShapesById = new Map<string, HydratedPptxShape>();
    if (baseSlide) {
      for (const bsh of baseSlide.shapes) {
        baseShapesById.set(bsh.shapeId, bsh);
      }
    }
    const curShapeIds = new Set<string>();

    for (const sh of slide.shapes) {
      curShapeIds.add(sh.shapeId);
      if (!sh.editable || sh.protected) continue;

      if (isNewlyAddedShapeId(sh.shapeId)) {
        layoutOps.push({
          op: 'add_textbox',
          slideId: slide.slideId,
          x: sh.x,
          y: sh.y,
          width: sh.width,
          height: sh.height,
          text: sh.text,
          style: {
            bold: sh.bold,
            italic: sh.italic,
            underline: sh.underline,
            fontSize: sh.fontSize,
            fontFamily: sh.fontFamily,
            textColor: sh.textColor,
            align: sh.align,
          },
        });
        continue;
      }

      const base = baseShapesById.get(sh.shapeId);
      if (!base) continue;

      if (sh.text !== base.text) {
        changes.push({
          action: 'pptx.set_text',
          shape: {
            slideId: slide.slideId,
            shapeId: sh.shapeId,
            textDigest: base.textDigest,
          },
          text: sh.text,
        });
      }
      if (shapeStylesDiffer(base, sh)) {
        const patch: PptxStylePatch = {};
        if (sh.bold !== base.bold) patch.bold = sh.bold;
        if (sh.italic !== base.italic) patch.italic = sh.italic;
        if (sh.underline !== base.underline) patch.underline = sh.underline;
        if (sh.fontSize !== base.fontSize) patch.fontSize = sh.fontSize;
        if ((sh.fontFamily ?? null) !== (base.fontFamily ?? null)) patch.fontFamily = sh.fontFamily;
        if ((sh.textColor ?? null) !== (base.textColor ?? null)) patch.textColor = sh.textColor;
        if (sh.align !== base.align) patch.align = sh.align;
        styleUpdates.push({
          slideId: slide.slideId,
          shapeId: sh.shapeId,
          style: patch,
        });
      }
      if (shapeGeometryDiffers(base, sh)) {
        layoutOps.push({
          op: 'move_resize',
          slideId: slide.slideId,
          shapeId: sh.shapeId,
          x: sh.x,
          y: sh.y,
          width: sh.width,
          height: sh.height,
        });
      }
    }

    if (baseSlide) {
      for (const bsh of baseSlide.shapes) {
        if (!bsh.editable || bsh.protected) continue;
        if (!curShapeIds.has(bsh.shapeId)) {
          layoutOps.push({
            op: 'delete_shape',
            slideId: slide.slideId,
            shapeId: bsh.shapeId,
          });
        }
      }
    }
  }

  return {
    changes,
    styleUpdates,
    layoutOps,
    slideOps: [...state.slideOps],
  };
}

export function hasPendingPptxDiff(state: StudioPptxState): boolean {
  if (state.changeLog.length > 0 || state.slideOps.length > 0) return true;
  const payload = buildDifferentialPptxSavePayload(state);
  return (
    payload.changes.length > 0 ||
    payload.styleUpdates.length > 0 ||
    payload.layoutOps.length > 0 ||
    payload.slideOps.length > 0
  );
}

export function buildPendingPptxProposalOverlay(
  state: StudioPptxState,
  proposal: {
    proposalId: string;
    proposalDigest: string;
    expectedRevision: number;
    summary: string;
    expiresAt: string;
    changes: OfficeChange[];
  },
): PendingPptxProposalOverlay | null {
  const pptxChanges = proposal.changes.filter(
    (ch): ch is OfficePptxSetTextChange => ch.action === 'pptx.set_text',
  );
  if (pptxChanges.length === 0) return null;

  const shapePreviews: Record<string, PptxShapeProposalPreview> = {};
  for (const ch of pptxChanges) {
    const { slideId, shapeId } = ch.shape;
    const found = findPptxShape(state.slides, slideId, shapeId);
    if (!found) continue;
    const key = makeShapeKey(slideId, shapeId);
    shapePreviews[key] = {
      key,
      slideId,
      slideIndex: found.slide.index,
      shapeId,
      shapeName: found.shape.name,
      beforeText: found.shape.text,
      afterText: ch.text,
      decision: 'pending',
    };
  }

  if (Object.keys(shapePreviews).length === 0) return null;
  return {
    proposalId: proposal.proposalId,
    proposalDigest: proposal.proposalDigest,
    expectedRevision: proposal.expectedRevision,
    summary: proposal.summary,
    expiresAt: proposal.expiresAt,
    changes: pptxChanges,
    shapePreviews,
  };
}

export function setPptxProposalShapeDecision(
  state: StudioPptxState,
  shapeKey: string,
  decision: 'accepted' | 'rejected',
): StudioPptxState {
  if (!state.pendingProposal || !state.pendingProposal.shapePreviews[shapeKey]) return state;
  return {
    ...state,
    pendingProposal: {
      ...state.pendingProposal,
      shapePreviews: {
        ...state.pendingProposal.shapePreviews,
        [shapeKey]: {
          ...state.pendingProposal.shapePreviews[shapeKey],
          decision,
        },
      },
    },
  };
}

export function applyGrantedPptxProposal(
  state: StudioPptxState,
  mode: 'all' | 'respect_decisions' = 'respect_decisions',
): StudioPptxState {
  const prop = state.pendingProposal;
  if (!prop) return state;

  const acceptedEntries = Object.values(prop.shapePreviews).filter((p) =>
    mode === 'all' ? true : p.decision !== 'rejected',
  );
  if (acceptedEntries.length === 0) {
    return { ...state, pendingProposal: null };
  }

  const undoSnapshot = makeUndoSnapshot(state, 'ai');

  const applyMap = new Map<string, string>();
  for (const entry of acceptedEntries) {
    applyMap.set(entry.key, entry.afterText);
  }

  const nextSlides = state.slides.map((slide) => ({
    ...slide,
    shapes: slide.shapes.map((sh) => {
      const key = makeShapeKey(slide.slideId, sh.shapeId);
      if (!applyMap.has(key)) return sh;
      const newText = applyMap.get(key)!;
      return { ...sh, text: newText, utf16Length: newText.length };
    }),
  }));

  let nextLog = state.changeLog;
  for (const entry of acceptedEntries) {
    nextLog = rebuildChangeLog(
      state.baselineSlides,
      nextSlides,
      nextLog,
      state.slideOps,
      state.slideOriginMap,
      entry.key,
      'ai',
    );
  }

  return {
    ...state,
    slides: nextSlides,
    changeLog: nextLog,
    revision: state.revision + 1,
    undoStack: pushUndo(state.undoStack, undoSnapshot),
    redoStack: [],
    pendingProposal: null,
  };
}

export function computePptxDeckStats(slides: HydratedPptxSlide[]): {
  slideCount: number;
  editableShapeCount: number;
} {
  let editableShapeCount = 0;
  for (const sl of slides) {
    for (const sh of sl.shapes) {
      if (sh.editable && !sh.protected) editableShapeCount += 1;
    }
  }
  return { slideCount: slides.length, editableShapeCount };
}
