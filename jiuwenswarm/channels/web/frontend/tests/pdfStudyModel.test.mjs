import test from 'node:test';
import assert from 'node:assert/strict';
import { buildSync } from 'esbuild';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..');
const outFile = path.join(root, 'node_modules', '.cache', 'pdf-study-model', 'pdfStudyModel.mjs');

buildSync({
  entryPoints: [path.join(root, 'src', 'genesis', 'office', 'core', 'pdfStudyModel.ts')],
  bundle: true,
  format: 'esm',
  platform: 'node',
  outfile: outFile,
});

const mod = await import(pathToFileURL(outFile).href);

test('normalizeRegionBox sorts, clamps to [0,1], and rejects accidental micro-clicks', () => {
  assert.equal(mod.normalizeRegionBox(0.2, 0.2, 0.205, 0.205), null);
  const box = mod.normalizeRegionBox(0.85, 0.6, 0.15, 0.2);
  assert.deepEqual(box, [0.15, 0.2, 0.85, 0.6]);

  const clamped = mod.normalizeRegionBox(-0.2, -0.1, 1.4, 1.2);
  assert.deepEqual(clamped, [0, 0, 1, 1]);
});

test('buildPdfCitationPrompt formats anchored excerpts with strict length caps and never dumps full pages', () => {
  const hugeExcerpt = 'A'.repeat(3000);
  const prompt = mod.buildPdfCitationPrompt(
    '2026年财务报告.pdf',
    [
      {
        id: 'c1',
        page: 3,
        kind: 'text',
        text: hugeExcerpt,
        createdAt: '18:00:00',
      },
      {
        id: 'c2',
        page: 7,
        kind: 'region',
        text: '',
        box: [0.1, 0.2, 0.8, 0.5],
        cropBase64: 'iVBORw0KGgo=',
        isLikelyImageOnly: true,
        createdAt: '18:01:00',
      },
    ],
    '请对比这两处的增长趋势',
    { attachRegionImage: true },
  );

  assert.match(prompt, /第 3 页 · 文本划选/);
  assert.match(prompt, /第 7 页 · 区域框选 · 坐标 \(10%,20%\)-\(80%,50%\)/);
  assert.match(prompt, /局部选区截图/);
  assert.match(prompt, /请对比这两处的增长趋势/);
  // Strictly capped below raw 3000 chars
  assert.ok(prompt.length < 2400);
});

test('buildPdfCitationImagePicks extracts PNG LocalFilePick attachments only for region crops', () => {
  const picks = mod.buildPdfCitationImagePicks('季度分析.pdf', [
    { id: 't1', page: 1, kind: 'text', text: '纯文本', createdAt: '18:00:00' },
    {
      id: 'r1',
      page: 4,
      kind: 'region',
      text: '',
      box: [0.1, 0.1, 0.5, 0.4],
      cropBase64: 'AAAA',
      cropByteSize: 128,
      createdAt: '18:01:00',
    },
  ]);

  assert.equal(picks.length, 1);
  assert.equal(picks[0].kind, 'image');
  assert.equal(picks[0].mime_type, 'image/png');
  assert.equal(picks[0].filename, '季度分析_p4_region_2.png');
  assert.equal(picks[0].base64, 'AAAA');
});

test('computeZoomStep steps smoothly within [0.75, 2.0]', () => {
  assert.equal(mod.computeZoomStep(1.0, 'in'), 1.15);
  assert.equal(mod.computeZoomStep(1.0, 'out'), 0.9);
  assert.equal(mod.computeZoomStep(2.0, 'in'), 2.0);
  assert.equal(mod.computeZoomStep(0.75, 'out'), 0.75);
});
