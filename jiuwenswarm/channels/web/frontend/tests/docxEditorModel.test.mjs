import test from 'node:test';
import assert from 'node:assert/strict';
import { buildSync } from 'esbuild';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..');
const outFile = path.join(root, 'node_modules', '.cache', 'docx-editor-model', 'docxEditorModel.mjs');

buildSync({
  entryPoints: [path.join(root, 'src', 'genesis', 'office', 'core', 'docxEditorModel.ts')],
  bundle: true,
  format: 'esm',
  platform: 'node',
  outfile: outFile,
});

const mod = await import(pathToFileURL(outFile).href);

const SAMPLE_DOC = {
  partId: 'document',
  blocks: [
    {
      kind: 'paragraph',
      id: 'p_0',
      partId: 'document',
      text: '项目实施方案',
      textDigest: 'dig_0',
      utf16Length: 6,
      protected: false,
      hasDrawing: false,
      style: 'heading1',
      align: 'left',
      listType: null,
      listLevel: 0,
      bold: true,
      italic: false,
      underline: false,
      fontFamily: null,
      fontSize: 22,
      textColor: null,
      highlightColor: null,
    },
    {
      kind: 'paragraph',
      id: 'p_1',
      partId: 'document',
      text: '计划在第三季度完成核心系统上线。',
      textDigest: 'dig_1',
      utf16Length: 16,
      protected: false,
      hasDrawing: false,
      style: 'normal',
      align: 'left',
      listType: null,
      listLevel: 0,
      bold: false,
      italic: false,
      underline: false,
      fontFamily: null,
      fontSize: 14,
      textColor: null,
      highlightColor: null,
    },
  ],
  outline: [{ id: 'p_0', level: 1, text: '项目实施方案' }],
  paragraphCount: 2,
  tableCount: 0,
  wordCount: 22,
  charCount: 22,
  truncated: false,
};

test('computeInlineGitDiff produces fine-grained Chinese char diff and intact Latin words', () => {
  const segs = mod.computeInlineGitDiff(
    '计划在第三季度完成 WorkPal v1 上线',
    '计划在第四季度完成 WorkPal v2 上线',
  );
  assert.ok(segs.some((s) => s.kind === 'removed' && s.text === '三'));
  assert.ok(segs.some((s) => s.kind === 'added' && s.text === '四'));
  assert.ok(segs.some((s) => s.kind === 'removed' && s.text === 'v1'));
  assert.ok(segs.some((s) => s.kind === 'added' && s.text === 'v2'));
});

test('manual edit, Enter split, Backspace merge, undo/redo, and differential save payload', () => {
  let state = mod.createInitialDocxStudioState(SAMPLE_DOC, 0, 0);
  state = mod.applyManualParagraphEdit(state, 'p_1', '计划在第四季度完成核心系统上线。');
  assert.equal(state.revision, 1);
  assert.equal(state.changeLog.length, 1);

  const split = mod.insertDocxParagraphAfter(state, 'p_1', '计划在第四季度完成', '核心系统上线。');
  assert.ok(split.newParagraphId);
  assert.equal(split.state.blocks.length, 3);

  const payload = mod.buildDifferentialDocxSavePayload(split.state);
  assert.equal(payload.changes.length, 1);
  assert.equal(payload.blockOps.length, 1);
  assert.equal(payload.blockOps[0].op, 'insert_after');

  const merged = mod.deleteAndMergeDocxParagraph(split.state, split.newParagraphId);
  assert.equal(merged.focusParagraphId, 'p_1');
  assert.equal(merged.state.blocks.length, 2);

  const undone = mod.undoDocxEdit(merged.state);
  assert.equal(undone.blocks.length, 3);
  const redone = mod.redoDocxEdit(undone);
  assert.equal(redone.blocks.length, 2);

  const reverted = mod.revertAllDocxChanges(redone);
  assert.equal(reverted.changeLog.length, 0);
});

test('AI proposal supports per-paragraph accept/reject and atomic single-step undo', () => {
  let state = mod.createInitialDocxStudioState(SAMPLE_DOC, 0, 0);
  state = mod.buildPendingDocxProposalOverlay(state, {
    proposalId: 'pr_doc_1',
    proposalDigest: 'digest_1',
    expectedRevision: 0,
    expiresAt: '2026-12-13T18:00:00Z',
    summary: '更新标题与季度',
    changes: [
      {
        action: 'docx.replace_text',
        span: { partId: 'document', paragraphId: 'p_0', startUtf16: 0, endUtf16: 6, textDigest: 'dig_0' },
        text: '项目实施方案（终稿）',
      },
      {
        action: 'docx.replace_text',
        span: { partId: 'document', paragraphId: 'p_1', startUtf16: 4, endUtf16: 5, textDigest: 'dig_1' },
        text: '四',
      },
    ],
  });

  // User rejects p_0 but accepts p_1
  state = mod.setDocxProposalParagraphDecision(state, 'p_0', 'rejected');
  state = mod.setDocxProposalParagraphDecision(state, 'p_1', 'accepted');
  const applied = mod.applyGrantedDocxProposal(state, 'respect_decisions');

  assert.equal(applied.blocks[0].text, '项目实施方案');
  assert.equal(applied.blocks[1].text, '计划在第四季度完成核心系统上线。');
  assert.equal(applied.pendingProposal, null);

  // Single Ctrl+Z reverts the AI batch
  const undone = mod.undoDocxEdit(applied);
  assert.equal(undone.blocks[1].text, '计划在第三季度完成核心系统上线。');
});

test('restoreDocxDraftBlocks rebuilds changeLog so Save is immediately enabled', () => {
  const initial = mod.createInitialDocxStudioState(SAMPLE_DOC, 0, 0);
  const edited = mod.applyManualParagraphEdit(initial, 'p_1', '恢复草稿后的新内容');
  const restored = mod.restoreDocxDraftBlocks(initial, edited.blocks, 3);
  assert.equal(restored.changeLog.length, 1);
  assert.equal(restored.changeLog[0].paragraphId, 'p_1');
  assert.equal(restored.revision, 3);
  assert.equal(mod.undoDocxEdit(restored).changeLog.length, 0);
});
