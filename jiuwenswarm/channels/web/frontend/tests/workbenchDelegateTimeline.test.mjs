import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

let cachedMod = null;

async function loadTimelineHelpers() {
  if (!cachedMod) {
    const outDir = resolve(process.cwd(), 'node_modules/.cache/workbench-delegate-timeline');
    mkdirSync(outDir, { recursive: true });
    const outFile = resolve(outDir, 'WorkbenchSpanTimeline.mjs');
    await build({
      entryPoints: [resolve(process.cwd(), 'src/genesis/workbench/WorkbenchSpanTimeline.tsx')],
      outfile: outFile,
      bundle: true,
      format: 'esm',
      platform: 'node',
      packages: 'external',
      jsx: 'automatic',
    });
    cachedMod = await import(`${pathToFileURL(outFile).href}?t=${Date.now()}`);
  }
  return cachedMod;
}

test('groupTimelineSpans nests child tool spans under matching delegate span and preserves legacy flat spans', async () => {
  const { groupTimelineSpans, computeTimelineTotalDurationMs } = await loadTimelineHelpers();
  const spans = [
    { id: 'st1', kind: 'stage', status: 'done', stageId: 'collecting', label: '采集数据', durationMs: 3000 },
    {
      id: 'wbdlg_aabbccddeeff',
      kind: 'delegate',
      status: 'done',
      label: '财务系统 · 财务专员',
      durationMs: 2200,
      delegateMeta: {
        delegateId: 'wbdlg_aabbccddeeff',
        targetAppId: 'erp-finance',
        targetAppName: '财务系统',
        targetTabId: 'tab_b',
        tier: 'L2',
        assistantName: '财务专员',
        assistantSource: 'official',
        selection: 'forced',
        modelEgressZone: 'intranet',
        datasetCount: 1,
        rowCount: 148,
      },
    },
    {
      id: 'wbdlg_aabbccddeeff_s1',
      kind: 'tool',
      status: 'done',
      parentSpanId: 'wbdlg_aabbccddeeff',
      toolName: 'browser_snapshot',
      durationMs: 400,
    },
    {
      id: 'wbdlg_aabbccddeeff_s2',
      kind: 'tool',
      status: 'done',
      parentSpanId: 'wbdlg_aabbccddeeff',
      toolName: 'workbench_capture_api_dataset',
      durationMs: 900,
    },
    {
      id: 'orphan_tool',
      kind: 'tool',
      status: 'done',
      parentSpanId: 'missing_delegate',
      toolName: 'workbench_query_datasets',
      durationMs: 300,
    },
  ];

  const grouped = groupTimelineSpans(spans);
  assert.equal(grouped.length, 3);
  assert.equal(grouped[0].span.id, 'st1');
  assert.equal(grouped[0].children.length, 0);
  assert.equal(grouped[1].span.id, 'wbdlg_aabbccddeeff');
  assert.deepEqual(
    grouped[1].children.map((c) => c.id),
    ['wbdlg_aabbccddeeff_s1', 'wbdlg_aabbccddeeff_s2'],
  );
  // Orphan parentSpanId safely degrades to top-level instead of disappearing
  assert.equal(grouped[2].span.id, 'orphan_tool');

  // Duration calculation does not double-count nested child spans inside delegate span
  assert.equal(computeTimelineTotalDurationMs(spans), 3000);
  assert.equal(
    computeTimelineTotalDurationMs([
      spans[1],
      spans[2],
      spans[3],
    ]),
    2200,
  );
});
