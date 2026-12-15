/**
 * Pure, testable state model for WorkPal Online XLSX Studio.
 *
 * Manages:
 * - Baseline vs current sheet cells (View Original)
 * - Atomic undo/redo stacks (single-step rollback for AI batches)
 * - Complete change audit log with formula dependency extraction (All Changes)
 * - Pending AI proposal preview overlay (ghost diff before confirmation)
 * - Minimal OfficeChange[] diff generation for differential OOXML persistence
 */

import type { OfficeCellValue, OfficeChange } from './contract';
import {
  evaluateFormula,
  extractFormulaDependencies,
  formatCellDisplay,
  parseA1Cell,
  toA1Ref,
  type EvalScalar,
} from './formulaEval';
import type {
  CellStylePatch,
  CellStyleUpdate,
  HydratedCell,
  HydratedSheet,
  HydratedWorkbook,
} from './officeApi';

export interface CellChangeRecord {
  id: string;
  sheetId: string;
  sheetName: string;
  ref: string;
  row: number;
  col: number;
  source: 'manual' | 'ai';
  beforeInput: string;
  afterInput: string;
  beforeDisplay: string;
  afterDisplay: string;
  formula: string | null;
  dependencies: string[];
  styleOnly?: boolean;
  timestamp: string;
}

export interface CellRangeRect {
  rowStart: number;
  rowEnd: number;
  colStart: number;
  colEnd: number;
}

export interface PendingProposalState {
  proposalId: string;
  proposalDigest: string;
  expectedRevision: number;
  expiresAt: string;
  summary: string;
  changes: OfficeChange[];
  /** Quick lookup: `${sheetId}:${ref}` -> preview text & dependencies */
  cellPreviews: Record<
    string,
    {
      sheetId: string;
      ref: string;
      afterInput: string;
      afterDisplay: string;
      formula: string | null;
      dependencies: string[];
    }
  >;
}

interface SheetSnapshotEntry {
  cellsBySheet: Record<string, Record<string, HydratedCell>>;
  changeLog: CellChangeRecord[];
}

export interface StudioWorkbookState {
  sheets: HydratedSheet[];
  baselineBySheet: Record<string, Record<string, HydratedCell>>;
  activeSheetId: string;
  revision: number;
  savedRevision: number;
  changeLog: CellChangeRecord[];
  undoStack: SheetSnapshotEntry[];
  redoStack: SheetSnapshotEntry[];
  pendingProposal: PendingProposalState | null;
}

function cloneCells(cells: Record<string, HydratedCell>): Record<string, HydratedCell> {
  const out: Record<string, HydratedCell> = {};
  for (const [ref, cell] of Object.entries(cells)) {
    out[ref] = { ...cell };
  }
  return out;
}

export function cellInputString(cell: HydratedCell | undefined): string {
  if (!cell) return '';
  if (cell.formula) return cell.formula;
  if (cell.value === null || cell.value === undefined) return '';
  return String(cell.value);
}

export function parseUserCellInput(rawInput: string): {
  formula: string | null;
  value: OfficeCellValue;
} {
  const trimmed = rawInput.trim();
  if (trimmed === '') {
    return { formula: null, value: null };
  }
  if (trimmed.startsWith('=')) {
    return { formula: trimmed, value: null };
  }
  if (trimmed.toUpperCase() === 'TRUE') {
    return { formula: null, value: true };
  }
  if (trimmed.toUpperCase() === 'FALSE') {
    return { formula: null, value: false };
  }
  // Preserve leading-zero numeric strings (e.g. '001234') as text.
  if (!/^0[0-9]+/.test(trimmed) && /^-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$/.test(trimmed)) {
    const num = Number(trimmed);
    if (Number.isFinite(num)) {
      return { formula: null, value: num };
    }
  }
  return { formula: null, value: rawInput };
}

/**
 * Re-evaluate every formula cell in a sheet with cycle protection.
 */
export function recalculateSheetCells(cells: Record<string, HydratedCell>): Record<string, HydratedCell> {
  const next = cloneCells(cells);
  const memo = new Map<string, EvalScalar>();
  const visiting = new Set<string>();

  const resolve = (ref: string): EvalScalar => {
    const upper = ref.toUpperCase();
    if (memo.has(upper)) return memo.get(upper) ?? null;
    if (visiting.has(upper)) return '#CYCLE!';
    const cell = next[upper];
    if (!cell) return null;
    if (!cell.formula) {
      memo.set(upper, cell.value);
      return cell.value;
    }
    visiting.add(upper);
    const val = evaluateFormula(cell.formula, resolve);
    visiting.delete(upper);
    memo.set(upper, val);
    return val;
  };

  for (const [ref, cell] of Object.entries(next)) {
    if (cell.formula) {
      const evaluated = resolve(ref);
      cell.value = evaluated;
      cell.display = formatCellDisplay(evaluated, cell.numberFormat);
    } else {
      cell.display = formatCellDisplay(cell.value, cell.numberFormat);
    }
  }
  return next;
}

export function createInitialStudioState(workbook: HydratedWorkbook, savedRevision = 0): StudioWorkbookState {
  const baselineBySheet: Record<string, Record<string, HydratedCell>> = {};
  const sheets = workbook.sheets.map((sheet) => {
    const evaluated = recalculateSheetCells(sheet.cells);
    baselineBySheet[sheet.sheetId] = cloneCells(evaluated);
    return { ...sheet, cells: evaluated };
  });

  return {
    sheets,
    baselineBySheet,
    activeSheetId: sheets[0]?.sheetId ?? '',
    revision: savedRevision,
    savedRevision,
    changeLog: [],
    undoStack: [],
    redoStack: [],
    pendingProposal: null,
  };
}

export function isCellInMergedRange(sheet: HydratedSheet, row: number, col: number): boolean {
  return sheet.mergedRanges.some(
    (m) => row >= m.rowStart && row < m.rowEnd && col >= m.colStart && col < m.colEnd,
  );
}

export function isCellProtected(sheet: HydratedSheet, row: number, col: number): boolean {
  return (
    isCellInMergedRange(sheet, row, col) ||
    sheet.hiddenRows.includes(row) ||
    sheet.hiddenCols.includes(col)
  );
}

function applySingleCellEditToMap(
  cells: Record<string, HydratedCell>,
  row: number,
  col: number,
  formula: string | null,
  value: OfficeCellValue,
): void {
  const ref = toA1Ref(row, col);
  const existing = cells[ref];
  const numberFormat = existing?.numberFormat ?? 'General';
  cells[ref] = {
    row,
    col,
    ref,
    value: formula ? null : value,
    formula,
    display: formula ? '' : formatCellDisplay(value, numberFormat),
    numberFormat,
    bold: existing?.bold ?? false,
    italic: existing?.italic ?? false,
    fontFamily: existing?.fontFamily ?? null,
    fontSize: existing?.fontSize ?? null,
    textColor: existing?.textColor ?? null,
    bgColor: existing?.bgColor ?? null,
    wrapText: existing?.wrapText ?? false,
    align: existing?.align ?? (typeof value === 'number' ? 'right' : 'left'),
  };
}

function cellStyleEquals(
  a: HydratedCell | undefined,
  b: HydratedCell | undefined,
): boolean {
  return (
    Boolean(a?.bold) === Boolean(b?.bold) &&
    Boolean(a?.italic) === Boolean(b?.italic) &&
    (a?.fontFamily ?? null) === (b?.fontFamily ?? null) &&
    (a?.fontSize ?? null) === (b?.fontSize ?? null) &&
    (a?.textColor ?? null) === (b?.textColor ?? null) &&
    (a?.bgColor ?? null) === (b?.bgColor ?? null) &&
    Boolean(a?.wrapText) === Boolean(b?.wrapText) &&
    (a?.align ?? 'left') === (b?.align ?? 'left') &&
    (a?.numberFormat ?? 'General') === (b?.numberFormat ?? 'General')
  );
}

function cellValueEquals(
  a: HydratedCell | undefined,
  b: HydratedCell | undefined,
): boolean {
  const baseFormula = a?.formula ?? null;
  const curFormula = b?.formula ?? null;
  const baseVal = a?.value ?? null;
  const curVal = b?.value ?? null;
  return baseFormula === curFormula && (curFormula !== null || baseVal === curVal);
}

function cellMatchesBaseline(
  baselineCell: HydratedCell | undefined,
  currentCell: HydratedCell | undefined,
): boolean {
  return cellValueEquals(baselineCell, currentCell) && cellStyleEquals(baselineCell, currentCell);
}

export function applyManualCellEdit(
  state: StudioWorkbookState,
  sheetId: string,
  row: number,
  col: number,
  rawInput: string,
  nowIso: string = new Date().toISOString(),
): StudioWorkbookState {
  const sheetIdx = state.sheets.findIndex((s) => s.sheetId === sheetId);
  if (sheetIdx < 0) return state;
  const sheet = state.sheets[sheetIdx];
  if (isCellProtected(sheet, row, col)) return state;

  const ref = toA1Ref(row, col);
  const prevCell = sheet.cells[ref];
  const beforeInput = cellInputString(prevCell);
  const parsed = parseUserCellInput(rawInput);
  const nextInput = parsed.formula ?? (parsed.value === null ? '' : String(parsed.value));
  if (beforeInput === nextInput) return state;

  const snapshot: SheetSnapshotEntry = {
    cellsBySheet: { [sheetId]: cloneCells(sheet.cells) },
    changeLog: [...state.changeLog],
  };

  const mutated = cloneCells(sheet.cells);
  applySingleCellEditToMap(mutated, row, col, parsed.formula, parsed.value);
  const recalculated = recalculateSheetCells(mutated);
  const afterCell = recalculated[ref];
  const baselineCell = state.baselineBySheet[sheetId]?.[ref];

  let nextLog = state.changeLog.filter((item) => !(item.sheetId === sheetId && item.ref === ref));
  if (!cellMatchesBaseline(baselineCell, afterCell)) {
    nextLog.push({
      id: `chg_${state.revision + 1}_${sheetId}_${ref}`,
      sheetId,
      sheetName: sheet.name,
      ref,
      row,
      col,
      source: 'manual',
      beforeInput: cellInputString(baselineCell),
      afterInput: nextInput,
      beforeDisplay: baselineCell?.display ?? '',
      afterDisplay: afterCell?.display ?? '',
      formula: parsed.formula,
      dependencies: parsed.formula ? extractFormulaDependencies(parsed.formula) : [],
      timestamp: nowIso,
    });
  }

  const nextSheets = state.sheets.map((s, idx) => (idx === sheetIdx ? { ...s, cells: recalculated } : s));
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: [...state.undoStack, snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

export function buildPendingProposalOverlay(
  state: StudioWorkbookState,
  meta: {
    proposalId: string;
    proposalDigest: string;
    expectedRevision: number;
    expiresAt: string;
    summary: string;
    changes: OfficeChange[];
  },
): PendingProposalState {
  const simulatedBySheet: Record<string, Record<string, HydratedCell>> = {};
  for (const sheet of state.sheets) {
    simulatedBySheet[sheet.sheetId] = cloneCells(sheet.cells);
  }

  const touched: Array<{ sheetId: string; ref: string; formula: string | null; afterInput: string }> = [];

  for (const change of meta.changes) {
    if (change.action === 'xlsx.set_values') {
      const map = simulatedBySheet[change.range.sheetId];
      if (!map) continue;
      for (let dr = 0; dr < change.values.length; dr += 1) {
        for (let dc = 0; dc < change.values[dr].length; dc += 1) {
          const r = change.range.rowStart + dr;
          const c = change.range.colStart + dc;
          const val = change.values[dr][dc];
          applySingleCellEditToMap(map, r, c, null, val);
          touched.push({
            sheetId: change.range.sheetId,
            ref: toA1Ref(r, c),
            formula: null,
            afterInput: val === null ? '' : String(val),
          });
        }
      }
    } else if (change.action === 'xlsx.set_formula') {
      const map = simulatedBySheet[change.range.sheetId];
      if (!map) continue;
      const r = change.range.rowStart;
      const c = change.range.colStart;
      applySingleCellEditToMap(map, r, c, change.formula, null);
      touched.push({
        sheetId: change.range.sheetId,
        ref: toA1Ref(r, c),
        formula: change.formula,
        afterInput: change.formula,
      });
    }
  }

  for (const sheetId of Object.keys(simulatedBySheet)) {
    simulatedBySheet[sheetId] = recalculateSheetCells(simulatedBySheet[sheetId]);
  }

  const cellPreviews: PendingProposalState['cellPreviews'] = {};
  for (const item of touched) {
    const simCell = simulatedBySheet[item.sheetId]?.[item.ref];
    cellPreviews[`${item.sheetId}:${item.ref}`] = {
      sheetId: item.sheetId,
      ref: item.ref,
      afterInput: item.afterInput,
      afterDisplay: simCell?.display ?? item.afterInput,
      formula: item.formula,
      dependencies: item.formula ? extractFormulaDependencies(item.formula) : [],
    };
  }

  return {
    ...meta,
    cellPreviews,
  };
}

export function applyGrantedAiChanges(
  state: StudioWorkbookState,
  changes: OfficeChange[],
  nowIso: string = new Date().toISOString(),
): StudioWorkbookState {
  if (changes.length === 0) return state;

  // Group edits across all affected sheets so multi-sheet AI proposals and drafts never lose changes.
  const sheetMapById = new Map<string, HydratedSheet>(state.sheets.map((s) => [s.sheetId, s]));
  const mutatedBySheet: Record<string, Record<string, HydratedCell>> = {};
  const snapshotCellsBySheet: Record<string, Record<string, HydratedCell>> = {};
  const touchedRefs: Array<{
    sheetId: string;
    sheetName: string;
    row: number;
    col: number;
    ref: string;
    formula: string | null;
    afterInput: string;
  }> = [];

  for (const change of changes) {
    if (change.action !== 'xlsx.set_values' && change.action !== 'xlsx.set_formula') continue;
    const sheetId = change.range.sheetId;
    const sheet = sheetMapById.get(sheetId);
    if (!sheet) continue;

    if (!mutatedBySheet[sheetId]) {
      snapshotCellsBySheet[sheetId] = cloneCells(sheet.cells);
      mutatedBySheet[sheetId] = cloneCells(sheet.cells);
    }
    const mutated = mutatedBySheet[sheetId];

    if (change.action === 'xlsx.set_values') {
      for (let dr = 0; dr < change.values.length; dr += 1) {
        for (let dc = 0; dc < change.values[dr].length; dc += 1) {
          const r = change.range.rowStart + dr;
          const c = change.range.colStart + dc;
          const val = change.values[dr][dc];
          applySingleCellEditToMap(mutated, r, c, null, val);
          touchedRefs.push({
            sheetId,
            sheetName: sheet.name,
            row: r,
            col: c,
            ref: toA1Ref(r, c),
            formula: null,
            afterInput: val === null ? '' : String(val),
          });
        }
      }
    } else if (change.action === 'xlsx.set_formula') {
      const r = change.range.rowStart;
      const c = change.range.colStart;
      applySingleCellEditToMap(mutated, r, c, change.formula, null);
      touchedRefs.push({
        sheetId,
        sheetName: sheet.name,
        row: r,
        col: c,
        ref: toA1Ref(r, c),
        formula: change.formula,
        afterInput: change.formula,
      });
    }
  }

  const affectedSheetIds = Object.keys(mutatedBySheet);
  if (affectedSheetIds.length === 0) return state;

  const recalculatedBySheet: Record<string, Record<string, HydratedCell>> = {};
  for (const sheetId of affectedSheetIds) {
    recalculatedBySheet[sheetId] = recalculateSheetCells(mutatedBySheet[sheetId]);
  }

  let nextLog = [...state.changeLog];
  for (const item of touchedRefs) {
    const baselineCell = state.baselineBySheet[item.sheetId]?.[item.ref];
    const afterCell = recalculatedBySheet[item.sheetId][item.ref];
    nextLog = nextLog.filter((entry) => !(entry.sheetId === item.sheetId && entry.ref === item.ref));
    if (!cellMatchesBaseline(baselineCell, afterCell)) {
      nextLog.push({
        id: `ai_${state.revision + 1}_${item.sheetId}_${item.ref}`,
        sheetId: item.sheetId,
        sheetName: item.sheetName,
        ref: item.ref,
        row: item.row,
        col: item.col,
        source: 'ai',
        beforeInput: cellInputString(baselineCell),
        afterInput: item.afterInput,
        beforeDisplay: baselineCell?.display ?? '',
        afterDisplay: afterCell?.display ?? '',
        formula: item.formula,
        dependencies: item.formula ? extractFormulaDependencies(item.formula) : [],
        timestamp: nowIso,
      });
    }
  }

  const nextSheets = state.sheets.map((s) =>
    recalculatedBySheet[s.sheetId] ? { ...s, cells: recalculatedBySheet[s.sheetId] } : s,
  );
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: [
      ...state.undoStack,
      { cellsBySheet: snapshotCellsBySheet, changeLog: [...state.changeLog] },
    ],
    redoStack: [],
    pendingProposal: null,
  };
}

export function undoStudioEdit(state: StudioWorkbookState): StudioWorkbookState {
  if (state.undoStack.length === 0) return state;
  const previous = state.undoStack[state.undoStack.length - 1];

  const currentCellsBySheet: Record<string, Record<string, HydratedCell>> = {};
  for (const sheet of state.sheets) {
    if (previous.cellsBySheet[sheet.sheetId]) {
      currentCellsBySheet[sheet.sheetId] = cloneCells(sheet.cells);
    }
  }

  const nextSheets = state.sheets.map((s) =>
    previous.cellsBySheet[s.sheetId] ? { ...s, cells: cloneCells(previous.cellsBySheet[s.sheetId]) } : s,
  );
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: [...previous.changeLog],
    undoStack: state.undoStack.slice(0, -1),
    redoStack: [...state.redoStack, { cellsBySheet: currentCellsBySheet, changeLog: [...state.changeLog] }],
    pendingProposal: null,
  };
}

export function redoStudioEdit(state: StudioWorkbookState): StudioWorkbookState {
  if (state.redoStack.length === 0) return state;
  const restored = state.redoStack[state.redoStack.length - 1];

  const currentCellsBySheet: Record<string, Record<string, HydratedCell>> = {};
  for (const sheet of state.sheets) {
    if (restored.cellsBySheet[sheet.sheetId]) {
      currentCellsBySheet[sheet.sheetId] = cloneCells(sheet.cells);
    }
  }

  const nextSheets = state.sheets.map((s) =>
    restored.cellsBySheet[s.sheetId] ? { ...s, cells: cloneCells(restored.cellsBySheet[s.sheetId]) } : s,
  );
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: [...restored.changeLog],
    undoStack: [...state.undoStack, { cellsBySheet: currentCellsBySheet, changeLog: [...state.changeLog] }],
    redoStack: state.redoStack.slice(0, -1),
    pendingProposal: null,
  };
}

/**
 * Apply a formatting patch (font, color, alignment, number format) across one or more ranges.
 */
export function applyCellStylePatch(
  state: StudioWorkbookState,
  sheetId: string,
  ranges: CellRangeRect[],
  stylePatch: CellStylePatch,
  nowIso: string = new Date().toISOString(),
): StudioWorkbookState {
  const sheetIdx = state.sheets.findIndex((s) => s.sheetId === sheetId);
  if (sheetIdx < 0 || ranges.length === 0) return state;
  const sheet = state.sheets[sheetIdx];

  const snapshot: SheetSnapshotEntry = {
    cellsBySheet: { [sheetId]: cloneCells(sheet.cells) },
    changeLog: [...state.changeLog],
  };

  const mutated = cloneCells(sheet.cells);
  const touched: Array<{ row: number; col: number; ref: string }> = [];
  const seen = new Set<string>();

  for (const rng of ranges) {
    for (let r = rng.rowStart; r < rng.rowEnd; r += 1) {
      for (let c = rng.colStart; c < rng.colEnd; c += 1) {
        if (isCellProtected(sheet, r, c)) continue;
        const ref = toA1Ref(r, c);
        if (seen.has(ref)) continue;
        seen.add(ref);
        const existing = mutated[ref];
        const nextCell: HydratedCell = existing
          ? { ...existing }
          : {
              row: r,
              col: c,
              ref,
              value: null,
              formula: null,
              display: '',
              numberFormat: 'General',
              bold: false,
              italic: false,
              fontFamily: null,
              fontSize: null,
              textColor: null,
              bgColor: null,
              wrapText: false,
              align: 'left',
            };
        if (stylePatch.bold !== undefined) nextCell.bold = stylePatch.bold;
        if (stylePatch.italic !== undefined) nextCell.italic = stylePatch.italic;
        if (stylePatch.fontFamily !== undefined) nextCell.fontFamily = stylePatch.fontFamily;
        if (stylePatch.fontSize !== undefined) nextCell.fontSize = stylePatch.fontSize;
        if (stylePatch.textColor !== undefined) nextCell.textColor = stylePatch.textColor;
        if (stylePatch.bgColor !== undefined) nextCell.bgColor = stylePatch.bgColor;
        if (stylePatch.wrapText !== undefined) nextCell.wrapText = stylePatch.wrapText;
        if (stylePatch.align !== undefined) nextCell.align = stylePatch.align;
        if (stylePatch.numberFormat !== undefined) {
          nextCell.numberFormat = stylePatch.numberFormat;
          nextCell.display = formatCellDisplay(nextCell.value, nextCell.numberFormat);
        }
        mutated[ref] = nextCell;
        touched.push({ row: r, col: c, ref });
      }
    }
  }

  if (touched.length === 0) return state;

  let nextLog = [...state.changeLog];
  for (const item of touched) {
    const baselineCell = state.baselineBySheet[sheetId]?.[item.ref];
    const afterCell = mutated[item.ref];
    nextLog = nextLog.filter((entry) => !(entry.sheetId === sheetId && entry.ref === item.ref));
    if (!cellMatchesBaseline(baselineCell, afterCell)) {
      const valueSame = cellValueEquals(baselineCell, afterCell);
      nextLog.push({
        id: `sty_${state.revision + 1}_${sheetId}_${item.ref}`,
        sheetId,
        sheetName: sheet.name,
        ref: item.ref,
        row: item.row,
        col: item.col,
        source: 'manual',
        beforeInput: cellInputString(baselineCell),
        afterInput: cellInputString(afterCell),
        beforeDisplay: baselineCell?.display ?? '',
        afterDisplay: afterCell?.display ?? '',
        formula: afterCell.formula,
        dependencies: afterCell.formula ? extractFormulaDependencies(afterCell.formula) : [],
        styleOnly: valueSame,
        timestamp: nowIso,
      });
    }
  }

  const nextSheets = state.sheets.map((s, idx) => (idx === sheetIdx ? { ...s, cells: mutated } : s));
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: [...state.undoStack, snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

/**
 * Revert a single modified cell back to its original baseline value, formula, and style.
 */
export function revertSingleCellChange(
  state: StudioWorkbookState,
  sheetId: string,
  ref: string,
): StudioWorkbookState {
  const sheetIdx = state.sheets.findIndex((s) => s.sheetId === sheetId);
  if (sheetIdx < 0) return state;
  const sheet = state.sheets[sheetIdx];
  const upperRef = ref.toUpperCase();
  const baselineCell = state.baselineBySheet[sheetId]?.[upperRef];
  const currentCell = sheet.cells[upperRef];
  if (cellMatchesBaseline(baselineCell, currentCell)) return state;

  const snapshot: SheetSnapshotEntry = {
    cellsBySheet: { [sheetId]: cloneCells(sheet.cells) },
    changeLog: [...state.changeLog],
  };

  const mutated = cloneCells(sheet.cells);
  if (baselineCell) {
    mutated[upperRef] = { ...baselineCell };
  } else {
    delete mutated[upperRef];
  }
  const recalculated = recalculateSheetCells(mutated);
  const nextSheets = state.sheets.map((s, idx) => (idx === sheetIdx ? { ...s, cells: recalculated } : s));

  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: state.changeLog.filter((item) => !(item.sheetId === sheetId && item.ref === upperRef)),
    undoStack: [...state.undoStack, snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}

/**
 * Revert ALL uncommitted changes across every sheet back to baseline in one atomic undoable step.
 */
export function revertAllStudioChanges(state: StudioWorkbookState): StudioWorkbookState {
  if (state.changeLog.length === 0) return state;

  const currentCellsBySheet: Record<string, Record<string, HydratedCell>> = {};
  const restoredSheets = state.sheets.map((sheet) => {
    currentCellsBySheet[sheet.sheetId] = cloneCells(sheet.cells);
    const baseline = state.baselineBySheet[sheet.sheetId] ?? {};
    return { ...sheet, cells: cloneCells(baseline) };
  });

  return {
    ...state,
    sheets: restoredSheets,
    revision: state.revision + 1,
    changeLog: [],
    undoStack: [...state.undoStack, { cellsBySheet: currentCellsBySheet, changeLog: [...state.changeLog] }],
    redoStack: [],
    pendingProposal: null,
  };
}

/**
 * Compute minimal OfficeChange[] diff from baseline to current cells for differential OOXML save.
 */
export function buildDifferentialSaveChanges(state: StudioWorkbookState): OfficeChange[] {
  const changes: OfficeChange[] = [];
  for (const sheet of state.sheets) {
    const baseMap = state.baselineBySheet[sheet.sheetId] ?? {};
    const allRefs = new Set<string>([...Object.keys(baseMap), ...Object.keys(sheet.cells)]);
    for (const ref of allRefs) {
      const baseCell = baseMap[ref];
      const curCell = sheet.cells[ref];
      if (cellValueEquals(baseCell, curCell)) {
        continue;
      }

      const coords = parseA1Cell(ref);
      if (!coords) continue;
      const range = {
        sheetId: sheet.sheetId,
        rowStart: coords.row,
        rowEnd: coords.row + 1,
        colStart: coords.col,
        colEnd: coords.col + 1,
      };
      const curFormula = curCell?.formula ?? null;
      const curVal = curCell?.value ?? null;
      if (curFormula) {
        changes.push({ action: 'xlsx.set_formula', range, formula: curFormula });
      } else {
        changes.push({ action: 'xlsx.set_values', range, values: [[curVal]] });
      }
    }
  }
  return changes;
}

/**
 * Compute minimal CellStyleUpdate[] diff from baseline to current cells for xl/styles.xml persistence.
 */
export function buildDifferentialStyleUpdates(state: StudioWorkbookState): CellStyleUpdate[] {
  const updates: CellStyleUpdate[] = [];
  for (const sheet of state.sheets) {
    const baseMap = state.baselineBySheet[sheet.sheetId] ?? {};
    const allRefs = new Set<string>([...Object.keys(baseMap), ...Object.keys(sheet.cells)]);
    for (const ref of allRefs) {
      const baseCell = baseMap[ref];
      const curCell = sheet.cells[ref];
      if (cellStyleEquals(baseCell, curCell)) continue;
      const coords = parseA1Cell(ref);
      if (!coords) continue;

      const patch: CellStylePatch = {};
      if (Boolean(curCell?.bold) !== Boolean(baseCell?.bold)) patch.bold = Boolean(curCell?.bold);
      if (Boolean(curCell?.italic) !== Boolean(baseCell?.italic)) patch.italic = Boolean(curCell?.italic);
      if ((curCell?.fontFamily ?? null) !== (baseCell?.fontFamily ?? null)) patch.fontFamily = curCell?.fontFamily ?? 'Calibri';
      if ((curCell?.fontSize ?? null) !== (baseCell?.fontSize ?? null)) patch.fontSize = curCell?.fontSize ?? 11;
      if ((curCell?.textColor ?? null) !== (baseCell?.textColor ?? null)) patch.textColor = curCell?.textColor ?? null;
      if ((curCell?.bgColor ?? null) !== (baseCell?.bgColor ?? null)) patch.bgColor = curCell?.bgColor ?? null;
      if (Boolean(curCell?.wrapText) !== Boolean(baseCell?.wrapText)) patch.wrapText = Boolean(curCell?.wrapText);
      if ((curCell?.align ?? 'left') !== (baseCell?.align ?? 'left')) {
        const align = curCell?.align;
        if (align === 'left' || align === 'center' || align === 'right') patch.align = align;
      }
      if ((curCell?.numberFormat ?? 'General') !== (baseCell?.numberFormat ?? 'General')) {
        patch.numberFormat = curCell?.numberFormat ?? 'General';
      }
      if (Object.keys(patch).length > 0) {
        updates.push({
          sheetId: sheet.sheetId,
          rowStart: coords.row,
          rowEnd: coords.row + 1,
          colStart: coords.col,
          colEnd: coords.col + 1,
          style: patch,
        });
      }
    }
  }
  return updates;
}

export interface ClipboardCellPayload {
  input: string;
  display: string;
  style?: CellStylePatch;
}

function escapeTsvCell(value: string): string {
  if (/[\t\r\n"]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`;
  }
  return value;
}

/**
 * Extract a rectangular range from a sheet as both rich cell payloads (formulas + styles)
 * and Excel/WPS-compatible TSV text for the system clipboard.
 */
export function extractRangeClipboardData(
  sheet: HydratedSheet,
  range: CellRangeRect,
): { matrix: ClipboardCellPayload[][]; tsv: string } {
  const matrix: ClipboardCellPayload[][] = [];
  const tsvRows: string[] = [];

  for (let r = range.rowStart; r < range.rowEnd; r += 1) {
    const rowPayloads: ClipboardCellPayload[] = [];
    const rowTexts: string[] = [];
    for (let c = range.colStart; c < range.colEnd; c += 1) {
      const ref = toA1Ref(r, c);
      const cell = sheet.cells[ref];
      const input = cellInputString(cell);
      const display = cell?.display ?? '';
      const style: CellStylePatch | undefined = cell
        ? {
            bold: cell.bold,
            italic: cell.italic,
            fontFamily: cell.fontFamily ?? undefined,
            fontSize: cell.fontSize ?? undefined,
            textColor: cell.textColor ?? null,
            bgColor: cell.bgColor ?? null,
            wrapText: cell.wrapText,
            align: cell.align === 'left' || cell.align === 'center' || cell.align === 'right' ? cell.align : undefined,
            numberFormat: cell.numberFormat ?? undefined,
          }
        : undefined;
      rowPayloads.push({ input, display, style });
      // Export display text (or formula text when empty) to TSV so pasting into Excel/Notepad looks natural.
      rowTexts.push(escapeTsvCell(cell?.formula ? cell.formula : input));
    }
    matrix.push(rowPayloads);
    tsvRows.push(rowTexts.join('\t'));
  }

  return { matrix, tsv: tsvRows.join('\n') };
}

/**
 * Parse TSV text from Excel, WPS, browsers, or this editor into a 2D cell string matrix.
 * Supports RFC-4180 quoted multiline cells and strips a single trailing newline.
 */
export function parseClipboardTsv(rawText: string): string[][] {
  if (!rawText) return [];
  const normalized = rawText.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const trimmed = normalized.endsWith('\n') ? normalized.slice(0, -1) : normalized;
  if (!trimmed && !normalized) return [];

  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let inQuotes = false;

  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (inQuotes) {
      if (ch === '"') {
        if (trimmed[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }

    if (ch === '"' && cell.length === 0) {
      inQuotes = true;
    } else if (ch === '\t') {
      row.push(cell);
      cell = '';
    } else if (ch === '\n') {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += ch;
    }
  }
  row.push(cell);
  rows.push(row);
  return rows;
}

/**
 * Apply a batch of cell edits (used by Ctrl+V paste, Ctrl+X cut, Delete/Backspace clear)
 * in ONE atomic undoable step with full formula recalculation and baseline changeLog sync.
 */
export function applyBatchCellInputs(
  state: StudioWorkbookState,
  sheetId: string,
  edits: Array<{ row: number; col: number; rawInput: string; style?: CellStylePatch }>,
  nowIso: string = new Date().toISOString(),
): StudioWorkbookState {
  if (edits.length === 0) return state;
  const sheetIdx = state.sheets.findIndex((s) => s.sheetId === sheetId);
  if (sheetIdx < 0) return state;
  const sheet = state.sheets[sheetIdx];

  const mutated = cloneCells(sheet.cells);
  const touched: Array<{ row: number; col: number; ref: string; formula: string | null }> = [];
  let anyChanged = false;

  for (const edit of edits) {
    if (edit.row < 0 || edit.row >= sheet.rowCount || edit.col < 0 || edit.col >= sheet.colCount) {
      continue;
    }
    if (isCellProtected(sheet, edit.row, edit.col)) {
      continue;
    }
    const ref = toA1Ref(edit.row, edit.col);
    const prevCell = mutated[ref];
    const parsed = parseUserCellInput(edit.rawInput);
    const prevInput = cellInputString(prevCell);
    const nextInput = parsed.formula ?? (parsed.value === null ? '' : String(parsed.value));
    const valueDiffers = prevInput !== nextInput;

    applySingleCellEditToMap(mutated, edit.row, edit.col, parsed.formula, parsed.value);

    let styleDiffers = false;
    if (edit.style) {
      const target = mutated[ref];
      if (target) {
        const beforeSnap = { ...target };
        if (edit.style.bold !== undefined) target.bold = edit.style.bold;
        if (edit.style.italic !== undefined) target.italic = edit.style.italic;
        if (edit.style.fontFamily !== undefined) target.fontFamily = edit.style.fontFamily;
        if (edit.style.fontSize !== undefined) target.fontSize = edit.style.fontSize;
        if (edit.style.textColor !== undefined) target.textColor = edit.style.textColor;
        if (edit.style.bgColor !== undefined) target.bgColor = edit.style.bgColor;
        if (edit.style.wrapText !== undefined) target.wrapText = edit.style.wrapText;
        if (edit.style.align !== undefined) target.align = edit.style.align;
        if (edit.style.numberFormat !== undefined) target.numberFormat = edit.style.numberFormat;
        styleDiffers = !cellStyleEquals(beforeSnap, target);
      }
    }

    if (valueDiffers || styleDiffers) {
      anyChanged = true;
      touched.push({ row: edit.row, col: edit.col, ref, formula: parsed.formula });
    }
  }

  if (!anyChanged) return state;

  const snapshot: SheetSnapshotEntry = {
    cellsBySheet: { [sheetId]: cloneCells(sheet.cells) },
    changeLog: [...state.changeLog],
  };

  const recalculated = recalculateSheetCells(mutated);
  const touchedRefSet = new Set(touched.map((t) => t.ref));
  const nextLog = state.changeLog.filter((item) => !(item.sheetId === sheetId && touchedRefSet.has(item.ref)));

  const seen = new Set<string>();
  for (const item of touched) {
    if (seen.has(item.ref)) continue;
    seen.add(item.ref);
    const afterCell = recalculated[item.ref];
    const baselineCell = state.baselineBySheet[sheetId]?.[item.ref];
    if (!cellMatchesBaseline(baselineCell, afterCell)) {
      nextLog.push({
        id: `chg_${state.revision + 1}_${sheetId}_${item.ref}`,
        sheetId,
        sheetName: sheet.name,
        ref: item.ref,
        row: item.row,
        col: item.col,
        source: 'manual',
        beforeInput: cellInputString(baselineCell),
        afterInput: cellInputString(afterCell),
        beforeDisplay: baselineCell?.display ?? '',
        afterDisplay: afterCell?.display ?? '',
        formula: afterCell?.formula ?? null,
        dependencies: afterCell?.formula ? extractFormulaDependencies(afterCell.formula) : [],
        timestamp: nowIso,
      });
    }
  }

  const nextSheets = state.sheets.map((s, idx) => (idx === sheetIdx ? { ...s, cells: recalculated } : s));
  return {
    ...state,
    sheets: nextSheets,
    revision: state.revision + 1,
    changeLog: nextLog,
    undoStack: [...state.undoStack, snapshot],
    redoStack: [],
    pendingProposal: null,
  };
}
