import assert from 'node:assert/strict';
import test from 'node:test';

import {
  evaluateFormula,
  extractFormulaDependencies,
  formatCellDisplay,
} from '../node_modules/.cache/office-editor-model/formulaEval.mjs';
import {
  applyBatchCellInputs,
  applyCellStylePatch,
  applyGrantedAiChanges,
  applyManualCellEdit,
  buildDifferentialSaveChanges,
  buildDifferentialStyleUpdates,
  buildPendingProposalOverlay,
  createInitialStudioState,
  extractRangeClipboardData,
  parseClipboardTsv,
  redoStudioEdit,
  revertAllStudioChanges,
  revertSingleCellChange,
  undoStudioEdit,
} from '../node_modules/.cache/office-editor-model/officeEditorModel.mjs';

function makeHeroWorkbook() {
  return {
    report: {
      editable: true,
      readOnlyReasons: [],
      date1904: false,
      hasSharedStrings: false,
      hasStyles: true,
      hasCalcChain: false,
      chartCount: 1,
      drawingCount: 1,
      commentCount: 0,
      totalUncompressedBytes: 12000,
    },
    sheets: [
      {
        sheetId: '1',
        name: '华东区',
        rowCount: 10,
        colCount: 6,
        truncated: false,
        colWidths: {},
        mergedRanges: [{ rowStart: 0, rowEnd: 1, colStart: 0, colEnd: 5 }],
        hiddenRows: [8],
        hiddenCols: [],
        freezePane: null,
        cells: {
          A1: { row: 0, col: 0, ref: 'A1', value: '标题', formula: null, display: '标题', numberFormat: 'General', bold: true, align: 'left' },
          C4: { row: 3, col: 2, ref: 'C4', value: 400, formula: null, display: '¥400', numberFormat: '¥#,##0', bold: false, align: 'right' },
          D4: { row: 3, col: 3, ref: 'D4', value: 480, formula: null, display: '¥480', numberFormat: '¥#,##0', bold: false, align: 'right' },
          E4: { row: 3, col: 4, ref: 'E4', value: null, formula: null, display: '', numberFormat: '0.0%', bold: false, align: 'right' },
          C5: { row: 4, col: 2, ref: 'C5', value: 0, formula: null, display: '¥0', numberFormat: '¥#,##0', bold: false, align: 'right' },
          D5: { row: 4, col: 3, ref: 'D5', value: 150, formula: null, display: '¥150', numberFormat: '¥#,##0', bold: false, align: 'right' },
          E5: { row: 4, col: 4, ref: 'E5', value: null, formula: null, display: '', numberFormat: '0.0%', bold: false, align: 'right' },
          D6: { row: 5, col: 3, ref: 'D6', value: 630, formula: '=SUM(D4:D5)', display: '¥630', numberFormat: '¥#,##0', bold: true, align: 'right' },
        },
      },
    ],
  };
}

test('formulaEval evaluates IF zero-guard, SUM, formatting, and extracts exact dependencies', () => {
  const cells = { C4: 400, D4: 440, C5: 0, D5: 150 };
  const resolve = (ref) => cells[ref] ?? null;
  const g1 = evaluateFormula('=IF(C4=0,"",(D4-C4)/C4)', resolve);
  assert.equal(g1, 0.1);
  assert.equal(formatCellDisplay(g1, '0.0%'), '10.0%');

  const g2 = evaluateFormula('=IF(C5=0,"",(D5-C5)/C5)', resolve);
  assert.equal(g2, '');

  assert.equal(evaluateFormula('=SUM(D4:D5)', resolve), 590);
  assert.deepEqual(extractFormulaDependencies('=IF(C4=0,"",(D4-C4)/C4)'), ['C4', 'D4']);
  assert.deepEqual(extractFormulaDependencies('=SUM(D4:D5)'), ['D4', 'D5']);
});

test('officeEditorModel handles manual edit, AI proposal overlay, single-step AI undo, protected cells, and differential save', () => {
  let state = createInitialStudioState(makeHeroWorkbook(), 0);
  assert.equal(state.sheets[0].cells.D6.display, '¥630');

  // Protected merged cell (A1) & hidden row (row 8) cannot be overwritten
  const blockedMerged = applyManualCellEdit(state, '1', 0, 2, 'hack');
  assert.equal(blockedMerged.revision, 0);
  const blockedHidden = applyManualCellEdit(state, '1', 8, 1, 'hack');
  assert.equal(blockedHidden.revision, 0);

  // Manual edit on D4 -> 460 recalculates D6 immediately
  state = applyManualCellEdit(state, '1', 3, 3, '460');
  assert.equal(state.revision, 1);
  assert.equal(state.sheets[0].cells.D4.value, 460);
  assert.equal(state.sheets[0].cells.D6.value, 610);
  assert.equal(state.changeLog.length, 1);
  assert.equal(state.changeLog[0].source, 'manual');

  // Pending AI proposal overlay computes preview without mutating real cells
  const aiChanges = [
    { action: 'xlsx.set_values', range: { sheetId: '1', rowStart: 3, rowEnd: 4, colStart: 3, colEnd: 4 }, values: [[440]] },
    { action: 'xlsx.set_formula', range: { sheetId: '1', rowStart: 3, rowEnd: 4, colStart: 4, colEnd: 5 }, formula: '=IF(C4=0,"",(D4-C4)/C4)' },
    { action: 'xlsx.set_formula', range: { sheetId: '1', rowStart: 4, rowEnd: 5, colStart: 4, colEnd: 5 }, formula: '=IF(C5=0,"",(D5-C5)/C5)' },
  ];
  const overlay = buildPendingProposalOverlay(state, {
    proposalId: 'pr_1',
    proposalDigest: 'dig_1',
    expectedRevision: 1,
    expiresAt: '2026-12-13T04:00:00Z',
    summary: '调整上海营收并填充增长率公式',
    changes: aiChanges,
  });
  assert.equal(overlay.cellPreviews['1:E4'].afterDisplay, '10.0%');
  assert.deepEqual(overlay.cellPreviews['1:E4'].dependencies, ['C4', 'D4']);
  assert.equal(state.sheets[0].cells.D4.value, 460);

  // Apply granted AI batch -> recalculates E4, E5, D6; single undo reverts entire AI batch
  state = applyGrantedAiChanges(state, aiChanges);
  assert.equal(state.revision, 2);
  assert.equal(state.sheets[0].cells.D4.value, 440);
  assert.equal(state.sheets[0].cells.E4.display, '10.0%');
  assert.equal(state.sheets[0].cells.E5.display, '');
  assert.equal(state.sheets[0].cells.D6.value, 590);

  // Differential save emits only 3 touched cells (D4, E4, E5)
  const diffChanges = buildDifferentialSaveChanges(state);
  assert.equal(diffChanges.length, 3);

  // Single undo rolls back the whole AI batch back to D4=460, E4=''
  state = undoStudioEdit(state);
  assert.equal(state.sheets[0].cells.D4.value, 460);
  assert.equal(state.sheets[0].cells.E4.formula, null);
  assert.equal(state.sheets[0].cells.D6.value, 610);

  // Redo restores the AI batch
  state = redoStudioEdit(state);
  assert.equal(state.sheets[0].cells.D4.value, 440);
  assert.equal(state.sheets[0].cells.E4.display, '10.0%');

  // Round-2 regression: changeLog keeps original baseline (¥480 -> ¥440), and reverting to baseline removes entry
  const d4Log = state.changeLog.find((item) => item.ref === 'D4');
  assert.equal(d4Log?.beforeDisplay, '¥480');
  assert.equal(d4Log?.afterDisplay, '¥440');

  const reverted = applyManualCellEdit(state, '1', 3, 3, '480');
  assert.equal(reverted.changeLog.find((item) => item.ref === 'D4'), undefined);
});

test('applyGrantedAiChanges and undoStudioEdit preserve multi-sheet batch edits atomically', () => {
  const wb = makeHeroWorkbook();
  wb.sheets.push({
    sheetId: '2',
    name: '汇总表',
    rowCount: 5,
    colCount: 4,
    truncated: false,
    colWidths: {},
    mergedRanges: [],
    hiddenRows: [],
    hiddenCols: [],
    freezePane: null,
    cells: {
      B2: { row: 1, col: 1, ref: 'B2', value: 100, formula: null, display: '100', numberFormat: 'General', bold: false, align: 'right' },
    },
  });

  let state = createInitialStudioState(wb, 0);
  state = applyGrantedAiChanges(state, [
    { action: 'xlsx.set_values', range: { sheetId: '1', rowStart: 3, rowEnd: 4, colStart: 3, colEnd: 4 }, values: [[440]] },
    { action: 'xlsx.set_values', range: { sheetId: '2', rowStart: 1, rowEnd: 2, colStart: 1, colEnd: 2 }, values: [[250]] },
  ]);
  assert.equal(state.sheets[0].cells.D4.value, 440);
  assert.equal(state.sheets[1].cells.B2.value, 250);
  assert.equal(state.changeLog.length, 2);

  // Single undo atomically reverts BOTH sheets
  state = undoStudioEdit(state);
  assert.equal(state.sheets[0].cells.D4.value, 480);
  assert.equal(state.sheets[1].cells.B2.value, 100);
  assert.equal(state.changeLog.length, 0);
});

test('revertSingleCellChange, revertAllStudioChanges, and multi-range applyCellStylePatch work atomically', () => {
  let state = createInitialStudioState(makeHeroWorkbook(), 0);
  state = applyManualCellEdit(state, '1', 3, 3, '440');
  state = applyManualCellEdit(state, '1', 4, 3, '180');
  assert.equal(state.changeLog.length, 2);

  // Revert single cell D4 keeps D5 modified
  state = revertSingleCellChange(state, '1', 'D4');
  assert.equal(state.sheets[0].cells.D4.value, 480);
  assert.equal(state.sheets[0].cells.D5.value, 180);
  assert.equal(state.changeLog.length, 1);

  // Apply bold + textColor + fillColor across multi-range (D4 and D5)
  state = applyCellStylePatch(
    state,
    '1',
    [
      { rowStart: 3, rowEnd: 4, colStart: 3, colEnd: 4 },
      { rowStart: 4, rowEnd: 5, colStart: 3, colEnd: 4 },
    ],
    { bold: true, textColor: '#DC2626', bgColor: '#FEF2F2' },
  );
  const styleUpdates = buildDifferentialStyleUpdates(state);
  assert.equal(styleUpdates.length, 2);
  assert.equal(state.sheets[0].cells.D4.bold, true);
  assert.equal(state.sheets[0].cells.D4.textColor, '#DC2626');

  // Revert all restores every value AND style back to baseline, while remaining undoable
  state = revertAllStudioChanges(state);
  assert.equal(state.changeLog.length, 0);
  assert.equal(buildDifferentialSaveChanges(state).length, 0);
  assert.equal(buildDifferentialStyleUpdates(state).length, 0);
  assert.equal(state.sheets[0].cells.D5.value, 150);
  assert.equal(state.sheets[0].cells.D4.bold, false);

  state = undoStudioEdit(state);
  assert.equal(state.sheets[0].cells.D5.value, 180);
  assert.equal(state.sheets[0].cells.D4.bold, true);
});

test('clipboard TSV extraction, parsing, and atomic batch paste/clear/undo work cleanly', () => {
  let state = createInitialStudioState(makeHeroWorkbook(), 0);

  // Extract C4:D5 (2x2 range) as TSV + rich matrix
  const extracted = extractRangeClipboardData(state.sheets[0], {
    rowStart: 3,
    rowEnd: 5,
    colStart: 2,
    colEnd: 4,
  });
  assert.equal(extracted.tsv, '400\t480\n0\t150');
  assert.equal(extracted.matrix.length, 2);
  assert.equal(extracted.matrix[0][1].input, '480');

  // Parse external Excel TSV including CRLF, quoted multiline cell, and trailing newline
  const parsed = parseClipboardTsv('500\t"hello\nworld"\r\n600\t700\r\n');
  assert.deepEqual(parsed, [
    ['500', 'hello\nworld'],
    ['600', '700'],
  ]);

  // Batch paste 2 cells into D4 and D5 in ONE atomic undoable step and verify formula D6 recalculates
  state = applyBatchCellInputs(state, '1', [
    { row: 3, col: 3, rawInput: '500', style: { bold: true } },
    { row: 4, col: 3, rawInput: '200', style: { italic: true } },
  ]);
  assert.equal(state.sheets[0].cells.D4.value, 500);
  assert.equal(state.sheets[0].cells.D4.bold, true);
  assert.equal(state.sheets[0].cells.D5.value, 200);
  assert.equal(state.sheets[0].cells.D5.italic, true);
  assert.equal(state.sheets[0].cells.D6.value, 700);
  assert.equal(state.changeLog.length, 2);

  // Single Ctrl+Z reverts the entire pasted block atomically
  state = undoStudioEdit(state);
  assert.equal(state.sheets[0].cells.D4.value, 480);
  assert.equal(state.sheets[0].cells.D5.value, 150);
  assert.equal(state.sheets[0].cells.D6.value, 630);
  assert.equal(state.changeLog.length, 0);
});
