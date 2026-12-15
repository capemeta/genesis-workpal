import test from 'node:test';
import assert from 'node:assert/strict';
import { buildSync } from 'esbuild';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..');
const outFile = path.join(root, 'node_modules', '.cache', 'pptx-editor-model', 'pptxEditorModel.mjs');

buildSync({
  entryPoints: [path.join(root, 'src', 'genesis', 'office', 'core', 'pptxEditorModel.ts')],
  bundle: true,
  format: 'esm',
  platform: 'node',
  outfile: outFile,
});

const mod = await import(pathToFileURL(outFile).href);

const SAMPLE_PRES = {
  widthPx: 960,
  heightPx: 540,
  slideCount: 2,
  slides: [
    {
      slideId: 'slide_1',
      index: 1,
      title: '2026 年度复盘',
      partPath: 'ppt/slides/slide1.xml',
      backgroundColor: '#FFFFFF',
      notes: '',
      shapes: [
        {
          shapeId: 'sp_2',
          xmlId: '2',
          name: 'Title 1',
          kind: 'text',
          placeholderType: 'title',
          x: 0.08,
          y: 0.1,
          width: 0.84,
          height: 0.16,
          rotation: 0,
          fillColor: null,
          strokeColor: null,
          text: '2026 年度复盘',
          textDigest: 'dig_title',
          utf16Length: 9,
          editable: true,
          protected: false,
          align: 'left',
          verticalAlign: 'top',
          bold: true,
          italic: false,
          underline: false,
          fontSize: 28,
          fontFamily: 'Microsoft YaHei',
          textColor: '#0F172A',
        },
        {
          shapeId: 'chart_9',
          xmlId: '9',
          name: 'Chart 1',
          kind: 'chart',
          placeholderType: 'other',
          x: 0.1,
          y: 0.35,
          width: 0.8,
          height: 0.5,
          rotation: 0,
          fillColor: '#F8FAFC',
          strokeColor: '#CBD5E1',
          text: '营收柱状图',
          textDigest: 'dig_chart',
          utf16Length: 5,
          editable: false,
          protected: true,
          align: 'center',
          verticalAlign: 'middle',
          bold: false,
          italic: false,
          underline: false,
          fontSize: 13,
          fontFamily: null,
          textColor: '#475569',
        },
      ],
    },
    {
      slideId: 'slide_2',
      index: 2,
      title: '核心指标',
      partPath: 'ppt/slides/slide2.xml',
      backgroundColor: '#F8FAFC',
      notes: '',
      shapes: [
        {
          shapeId: 'sp_3',
          xmlId: '3',
          name: 'Body 1',
          kind: 'text',
          placeholderType: 'body',
          x: 0.08,
          y: 0.2,
          width: 0.84,
          height: 0.5,
          rotation: 0,
          fillColor: null,
          strokeColor: null,
          text: '同比增速 28%',
          textDigest: 'dig_body',
          utf16Length: 8,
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
        },
      ],
    },
  ],
};

test('manual shape edit, style patch, protected guard, differential save, undo/redo, and revert', () => {
  let st = mod.createInitialPptxStudioState(SAMPLE_PRES, 0, 0);
  assert.equal(st.changeLog.length, 0);

  // Protected chart shape ignores manual edits
  const unchanged = mod.applyManualShapeEdit(st, 'slide_1', 'chart_9', 'hacked');
  assert.equal(unchanged, st);

  // Edit slide_1 title + style slide_2 body
  st = mod.applyManualShapeEdit(st, 'slide_1', 'sp_2', '2026 年度战略复盘');
  st = mod.applyPptxStylePatch(st, 'slide_2', 'sp_3', { bold: true, textColor: '#2563EB' });
  assert.equal(st.changeLog.length, 2);
  assert.equal(st.changeLog[1].styleOnly, true);

  const payload = mod.buildDifferentialPptxSavePayload(st);
  assert.equal(payload.changes.length, 1);
  assert.equal(payload.changes[0].action, 'pptx.set_text');
  assert.equal(payload.changes[0].shape.textDigest, 'dig_title');
  assert.equal(payload.styleUpdates.length, 1);
  assert.equal(payload.styleUpdates[0].style.textColor, '#2563EB');

  // Undo style -> redo -> revert single -> revert all
  st = mod.undoPptxEdit(st);
  assert.equal(st.changeLog.length, 1);
  st = mod.redoPptxEdit(st);
  assert.equal(st.changeLog.length, 2);
  st = mod.revertSinglePptxShape(st, 'slide_1', 'sp_2');
  assert.equal(st.changeLog.length, 1);
  st = mod.revertAllPptxChanges(st);
  assert.equal(st.changeLog.length, 0);
});

test('AI proposal supports per-shape accept/reject, atomic single-step undo, and draft restore', () => {
  let st = mod.createInitialPptxStudioState(SAMPLE_PRES, 1, 1);
  const overlay = mod.buildPendingPptxProposalOverlay(st, {
    proposalId: 'prop_pptx_1',
    proposalDigest: 'dig_prop_1',
    expectedRevision: 1,
    summary: '润色两页文案',
    expiresAt: '2026-12-31T00:00:00Z',
    changes: [
      {
        action: 'pptx.set_text',
        shape: { slideId: 'slide_1', shapeId: 'sp_2', textDigest: 'dig_title' },
        text: '2026 年度高增长复盘',
      },
      {
        action: 'pptx.set_text',
        shape: { slideId: 'slide_2', shapeId: 'sp_3', textDigest: 'dig_body' },
        text: '同比增速达 35%',
      },
    ],
  });
  assert.ok(overlay);
  st = { ...st, pendingProposal: overlay };
  st = mod.setPptxProposalShapeDecision(st, mod.makeShapeKey('slide_2', 'sp_3'), 'rejected');
  st = mod.applyGrantedPptxProposal(st, 'respect_decisions');

  assert.equal(st.pendingProposal, null);
  assert.equal(st.slides[0].shapes[0].text, '2026 年度高增长复盘');
  assert.equal(st.slides[1].shapes[0].text, '同比增速 28%'); // rejected preserved
  assert.equal(st.changeLog.length, 1);
  assert.equal(st.changeLog[0].source, 'ai');

  // Single-step Ctrl+Z undo rolls back entire AI batch cleanly
  const undone = mod.undoPptxEdit(st);
  assert.equal(undone.slides[0].shapes[0].text, '2026 年度复盘');
  assert.equal(undone.changeLog.length, 0);

  // Draft restore rebuilds changeLog so Save is immediately enabled
  const fresh = mod.createInitialPptxStudioState(SAMPLE_PRES, 0, 0);
  const restored = mod.restorePptxDraftSlides(fresh, st.slides, 4);
  assert.equal(restored.changeLog.length, 1);
  assert.equal(restored.revision, 4);
});

test('Phase 3B move/resize, add/delete textbox, duplicate/delete slide, differential payload, and undo', () => {
  let st = mod.createInitialPptxStudioState(SAMPLE_PRES, 0, 0);

  // Move/resize editable title shape -> emits move_resize in layoutOps
  st = mod.moveResizePptxShape(st, 'slide_1', 'sp_2', { x: 0.2, y: 0.15, width: 0.6, height: 0.2 });
  // Protected chart ignores move/resize and delete
  assert.equal(mod.moveResizePptxShape(st, 'slide_1', 'chart_9', { x: 0.3, y: 0.3, width: 0.5, height: 0.3 }), st);
  assert.equal(mod.deletePptxShape(st, 'slide_1', 'chart_9'), st);

  // Add a new textbox and edit its text -> emits add_textbox ONLY (never pptx.set_text)
  const added = mod.addPptxTextBox(st, 'slide_1', { text: '初始文本' });
  assert.ok(added.shapeId);
  st = mod.applyManualShapeEdit(added.state, 'slide_1', added.shapeId, '最终新增文本');

  // Duplicate slide_1 and edit duplicated slide independently
  const dup = mod.duplicatePptxSlide(st, 'slide_1');
  assert.ok(dup.newSlideId);
  assert.equal(dup.newSlideIndex, 1);
  st = mod.applyManualShapeEdit(dup.state, dup.newSlideId, 'sp_2', '复制页新标题');

  const payload = mod.buildDifferentialPptxSavePayload(st);
  assert.equal(mod.hasPendingPptxDiff(st), true);
  assert.ok(payload.layoutOps.some((op) => op.op === 'move_resize' && op.slideId === 'slide_1' && op.shapeId === 'sp_2'));
  assert.ok(
    payload.layoutOps.some(
      (op) => op.op === 'add_textbox' && op.slideId === 'slide_1' && op.text === '最终新增文本',
    ),
  );
  // Newly added shape must NEVER appear in pptx.set_text changes
  assert.equal(
    payload.changes.some((ch) => ch.shape.shapeId === added.shapeId),
    false,
  );
  // Duplicated slide emits slideOp with newSlideId + its own independent pptx.set_text
  assert.ok(payload.slideOps.some((op) => op.op === 'duplicate_slide' && op.slideId === 'slide_1' && op.newSlideId === dup.newSlideId));
  assert.ok(payload.changes.some((ch) => ch.shape.slideId === dup.newSlideId && ch.text === '复制页新标题'));

  // Delete slide works until 1 slide remains; last slide cannot be deleted
  st = mod.deletePptxSlide(st, 'slide_2');
  st = mod.deletePptxSlide(st, dup.newSlideId);
  assert.equal(st.slides.length, 1);
  assert.equal(mod.deletePptxSlide(st, 'slide_1'), st);

  // Undo restores deleted slide cleanly
  st = mod.undoPptxEdit(st);
  assert.equal(st.slides.length, 2);
});
