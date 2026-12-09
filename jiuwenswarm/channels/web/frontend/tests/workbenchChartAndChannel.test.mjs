import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const stepChannelSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/stepChannel.ts'), 'utf8');
const chartCardSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/WorkbenchPageTrendCard.tsx'), 'utf8');
const storeSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
const zhI18n = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/overrides/genesis.zh.json'), 'utf8'));
const enI18n = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/overrides/genesis.en.json'), 'utf8'));

test('stepChannel registers API, Python, and UI mappings for Phase 1-3 workbench tools', () => {
  assert.match(stepChannelSrc, /'workbench_capture_api_dataset'/);
  assert.match(stepChannelSrc, /'workbench_analyze_dataset'/);
  assert.match(stepChannelSrc, /'workbench_render_chart'/);
  assert.match(stepChannelSrc, /'workbench_import_downloaded_file'/);
  assert.match(stepChannelSrc, /'workbench_inspect_page'/);
  assert.match(stepChannelSrc, /'workbench_visual_inspect'/);
  assert.match(stepChannelSrc, /'workbench_frame_click'/);
});

test('useWorkbenchStore accepts both ui.trend and ui.chart for time-series and categorical charts', () => {
  assert.match(storeSrc, /frame\.event === 'ui\.trend' \|\| frame\.event === 'ui\.chart'/);
  assert.match(storeSrc, /Array\.isArray\(chart\.categories\)/);
});

test('WorkbenchPageTrendCard supports polymorphic donut, horizontal_bar, bar, line, stacked_bar, and coverage badge', () => {
  assert.match(chartCardSrc, /data-testid="workbench-chart-donut"/);
  assert.match(chartCardSrc, /data-testid="workbench-chart-hbar"/);
  assert.match(chartCardSrc, /data-testid="workbench-chart-bar"/);
  assert.match(chartCardSrc, /data-testid="workbench-chart-coverage"/);
  assert.match(chartCardSrc, /export const WorkbenchChartCard = WorkbenchPageTrendCard;/);
});

test('workbenchChart i18n keys exist in both Chinese and English overrides with matching structure', () => {
  assert.ok(zhI18n.workbenchChart && enI18n.workbenchChart);
  assert.deepEqual(Object.keys(zhI18n.workbenchChart).sort(), Object.keys(enI18n.workbenchChart).sort());
  assert.deepEqual(Object.keys(zhI18n.workbenchChart.view).sort(), Object.keys(enI18n.workbenchChart.view).sort());
  assert.deepEqual(Object.keys(zhI18n.workbenchChart.metric).sort(), Object.keys(enI18n.workbenchChart.metric).sort());
  assert.deepEqual(Object.keys(zhI18n.workbenchChart.channel).sort(), Object.keys(enI18n.workbenchChart.channel).sort());
  assert.equal(zhI18n.workbenchPageTrend.quarter, '季');
  assert.equal(enI18n.workbenchPageTrend.quarter, 'quarter');
});
