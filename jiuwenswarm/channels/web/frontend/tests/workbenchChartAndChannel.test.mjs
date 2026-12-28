import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
test('collection recovery separates repeated observations, permission loss and historical results', async () => {
  await build({
    entryPoints: [resolve(rootDir, 'src/genesis/workbench/WorkbenchCollectionCard.tsx')],
    bundle: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
    outfile: resolve(rootDir, 'node_modules/.cache/workbench-chart/collection.mjs'),
  });
  const { WorkbenchCollectionCard, isCollectionItemCleanObserved } = await import('../node_modules/.cache/workbench-chart/collection.mjs');
  const render = (coverage, history = false) => renderToStaticMarkup(createElement(WorkbenchCollectionCard, {
    item: { coverage }, history, t: (key) => key, onDraft: () => {},
  }));
  // Clean exhausted live API capture (no removed/masked fields, even with sparse optional missing_fields)
  // renders calm live-observed state without scary role="alert" or notComplete warning.
  const cleanLiveApi = {
    channel: 'api_capture',
    status: 'unknown',
    traversal: 'exhausted',
    captured_rows: 399,
    expected_rows: 399,
    captured_pages: 40,
    issues: ['COLLECTION_KEY_REQUIRED', 'COLLECTION_SCOPE_REQUIRED'],
    reason: 'COLLECTION_KEY_REQUIRED',
    fields: { status: 'partial', total_fields: 112, removed_fields: 0, masked_fields: 0, missing_fields: 16 },
  };
  assert.equal(isCollectionItemCleanObserved({ coverage: cleanLiveApi }), true);
  const cleanHtml = render(cleanLiveApi);
  assert.match(cleanHtml, /workbenchCollection\.liveObserved/);
  assert.doesNotMatch(cleanHtml, /role="alert"/);
  assert.doesNotMatch(cleanHtml, /workbenchCollection\.notComplete/);
  // Hard field loss (removed_fields > 0) MUST NOT be treated as clean observed and MUST keep alert.
  const lossyLiveApi = {
    ...cleanLiveApi,
    fields: { status: 'partial', total_fields: 112, removed_fields: 1, masked_fields: 0, missing_fields: 16 },
  };
  assert.equal(isCollectionItemCleanObserved({ coverage: lossyLiveApi }), false);
  const lossyHtml = render(lossyLiveApi);
  assert.match(lossyHtml, /role="alert"/);
  assert.match(lossyHtml, /workbenchCollection\.fieldDetail/);
  assert.doesNotMatch(lossyHtml, /workbenchCollection\.liveObserved/);
  const issue = { status: 'unknown', reason: 'TABLE_ROWS_UNSUPPORTED', issue: { page: 2, position: 4 }, recovery: 'export' };
  assert.match(render(issue), /role="alert"/);
  assert.match(render(issue), /workbenchCollection.recordPosition/);
  assert.doesNotMatch(render(issue, true), /workbenchCollection.recordPosition/);
  assert.doesNotMatch(render({ ...issue, issue: { page: -1, position: 4 } }), /workbenchCollection.recordPosition/);
  const drift = render({ status: 'partial', reason: 'COLLECTION_TOTAL_CONFLICT', conflicting_page: 2,
    expected_rows: 20, conflicting_rows: 2, recovery: 'retry' });
  assert.match(drift, /role="alert"/);
  assert.match(drift, /workbenchCollection.drift/);
  assert.match(drift, /workbench-recovery-retry/);
  assert.doesNotMatch(render({ status: 'unknown', reason: 'DATASET_DISK_LOW', recovery: 'space' }), /<button/);
  assert.match(render({ status: 'unknown', reason: 'CHECKPOINT_INVALID', recovery: 'file' }), /workbench-recovery-file/);
  assert.match(render({ status: 'unknown', reason: 'FILE_SCOPE_ONLY', recovery: 'compare' }), /workbench-recovery-compare/);
  const repeated = { status: 'unknown', consistency: 'matched', passes: 2, captured_rows: 12, distinct_keys: 12,
    scope_digest: 'b'.repeat(64), reason: 'FULL_SCOPE_UNVERIFIED', traversal: 'exhausted', issues: [] };
  assert.doesNotMatch(render({ status: 'complete' }), /Collection.complete/);
  assert.match(render({ status: 'complete', channel: 'api_capture', distinct_keys: 1, captured_rows: 1,
    missing_keys: 0, duplicate_keys: 0, captured_pages: 1, snapshot_verified: true }), /Collection.complete/);
  assert.doesNotMatch(render({ ...repeated, expected_rows: 14 }), /Collection.repeated/);
  assert.match(render(repeated), /workbenchCollection.repeated/);
  assert.doesNotMatch(render({ ...repeated, fields: { status: 'partial', removed_fields: 1 } }), /Collection.repeated/);
  assert.doesNotMatch(render(repeated), /workbenchCollection.complete/);
  const denied = render({ ...repeated, status: 'partial', reason: 'COLLECTION_AUTH_EXPIRED',
    issues: ['COLLECTION_AUTH_EXPIRED', 'COLLECTION_DUPLICATE_KEY'] });
  assert.match(denied, /COLLECTION_DUPLICATE_KEY/);
  assert.match(denied, /COLLECTION_AUTH_EXPIRED/);
  assert.doesNotMatch(denied, /repeated|<button/);
  assert.doesNotMatch(render({ ...repeated, status: 'complete' }, true), /repeated|<button|Collection.complete/);
  assert.match(render({ status: 'partial', reason: 'COLLECTION_INTERRUPTED' }), /<button/);
});

const stepChannelSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/stepChannel.ts'), 'utf8');
const chartCardSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/WorkbenchPageTrendCard.tsx'), 'utf8');
const storeSrc = readFileSync(resolve(rootDir, 'src/genesis/workbench/useWorkbenchStore.ts'), 'utf8');
const zhI18n = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/overrides/genesis.zh.json'), 'utf8'));
const enI18n = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/overrides/genesis.en.json'), 'utf8'));

test('rendered chart keeps exact decimals, zero, negative values and gaps', async () => {
  await build({
    entryPoints: [resolve(rootDir, 'src/genesis/workbench/WorkbenchPageTrendCard.tsx')],
    bundle: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
    outfile: resolve(rootDir, 'node_modules/.cache/workbench-chart/card.mjs'),
  });
  const { WorkbenchChartCard } = await import('../node_modules/.cache/workbench-chart/card.mjs');
  const render = (chart) => renderToStaticMarkup(createElement(WorkbenchChartCard, { chart }));
  const categories = [-1, 0, 1, 0.0001].map((value) => ({ label: String(value), value, count: 1 }));
  const html = render({ chartType: 'bar', categories });
  assert.match(html, />0\.0001<\/text>/);
  const bars = [...html.matchAll(/<rect [^>]*?y="([\d.]+)"[^>]*?height="([\d.]+)"/g)];
  assert.equal(bars.length, 4);
  assert.equal(Number(bars[1][2]), 0);
  assert.equal(Number(bars[0][1]), Number(bars[2][1]) + Number(bars[2][2]));
  const line = render({
    chartType: 'line', unit: 'day',
    points: ['01', '02', '03'].map((day) => ({ period: '2026-01-' + day, count: 1 })),
    grouping: { column: 'region', series: [{ label: 'east', counts: [-2, null, 0] }] },
  });
  assert.equal((line.match(/<circle /g) || []).length, 2);
  assert.match(line, /gwb-page-trend__line" d="M[^"]*M/);
});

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

test('workbenchRecipe zh and en locales stay in exact key parity and SaveObservedRecipeBar renders cleanly', async () => {
  const zhLocale = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/locales/zh.json'), 'utf8'));
  const enLocale = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/locales/en.json'), 'utf8'));
  assert.ok(zhLocale.workbenchRecipe && enLocale.workbenchRecipe);
  assert.deepEqual(Object.keys(zhLocale.workbenchRecipe).sort(), Object.keys(enLocale.workbenchRecipe).sort());
  assert.deepEqual(
    Object.keys(zhLocale.workbenchRecipe.deliverable).sort(),
    Object.keys(enLocale.workbenchRecipe.deliverable).sort(),
  );

  await build({
    entryPoints: [resolve(rootDir, 'src/genesis/workbench/ObservedRecipePanel.tsx')],
    bundle: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
    loader: { '.css': 'empty' },
    outfile: resolve(rootDir, 'node_modules/.cache/workbench-chart/recipe.mjs'),
  });
  const { SaveObservedRecipeBar } = await import('../node_modules/.cache/workbench-chart/recipe.mjs');
  const html = renderToStaticMarkup(createElement(SaveObservedRecipeBar, {
    candidate: {
      suggested_name: '证明申请统计报告',
      app_id: 'cloudcertify',
      app_name: '政务数据协同平台',
      original_prompt: '统计证明申请',
      menu_path: ['云证明工作台', '证明申请'],
      target_url_path: '/staging/proofApply',
      api_url_path: '/api/cert/list',
      items_path: 'rows',
      full_scope: true,
      metrics: [{ metric: 'count' }],
      deliverables: ['chart', 'docx'],
      field_labels: {},
      exclusions: [],
      metric_labels: ['全部记录数'],
    },
    disabled: false,
  }));
  assert.match(html, /workbench-recipe-open/);
});

test('ConfirmDialog renders danger summary, reassurance note, error state, and flow studio delete locale parity', async () => {
  const zhLocale = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/locales/zh.json'), 'utf8'));
  const enLocale = JSON.parse(readFileSync(resolve(rootDir, 'src/i18n/locales/en.json'), 'utf8'));
  for (const key of [
    'deleteTeachingTitle',
    'deleteTeachingDesc',
    'deleteTeachingSuccess',
    'deleteDraftTitle',
    'deleteDraftDesc',
    'deleteDraftSuccess',
    'deleteSafeNote',
    'confirmDeleteBtn',
    'deletingBtn',
  ]) {
    assert.ok(zhLocale.workbenchFlow.studio[key], `missing zh workbenchFlow.studio.${key}`);
    assert.ok(enLocale.workbenchFlow.studio[key], `missing en workbenchFlow.studio.${key}`);
  }

  await build({
    entryPoints: [resolve(rootDir, 'src/genesis/components/ConfirmDialog/ConfirmDialog.tsx')],
    bundle: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
    loader: { '.css': 'empty' },
    outfile: resolve(rootDir, 'node_modules/.cache/workbench-chart/confirmDialog.mjs'),
  });
  const { ConfirmDialog } = await import('../node_modules/.cache/workbench-chart/confirmDialog.mjs');
  const html = renderToStaticMarkup(createElement(ConfirmDialog, {
    open: true,
    onClose: () => {},
    onConfirm: () => {},
    title: '删除示教说明',
    targetName: '新建用证申请',
    targetBadge: '待整理',
    targetMeta: '已记录 12 步脱敏操作',
    description: '删除后将永久移除该条示教轨迹及已采集的控件定位线索，无法恢复。',
    note: '仅移除本机记录，不影响业务系统中的任何数据。',
    error: '网络繁忙，请重试',
    confirmLabel: '确认删除',
    cancelLabel: '取消',
    testId: 'workbench-teaching-delete-dialog',
  }));
  assert.match(html, /genesis-confirm--danger/);
  assert.match(html, /workbench-teaching-delete-dialog-target/);
  assert.match(html, /新建用证申请/);
  assert.match(html, /已记录 12 步脱敏操作/);
  assert.match(html, /workbench-teaching-delete-dialog-error/);
  assert.match(html, /genesis-confirm__cta--danger/);
});

test('WorkbenchPageTrendCard formats percentages with fixed percentDecimals and Largest Remainder fallback', async () => {
  await build({
    entryPoints: [resolve(rootDir, 'src/genesis/workbench/WorkbenchPageTrendCard.tsx')],
    bundle: true, packages: 'external', platform: 'node', format: 'esm', jsx: 'automatic',
    outfile: resolve(rootDir, 'node_modules/.cache/workbench-chart/card-pct.mjs'),
  });
  const { WorkbenchChartCard } = await import('../node_modules/.cache/workbench-chart/card-pct.mjs');
  const render = (chart) => renderToStaticMarkup(createElement(WorkbenchChartCard, { chart }));

  // 1. Default 2 decimals preserves trailing zero (38.6 -> 38.60%)
  const html2 = render({
    chartType: 'donut',
    rowCount: 399,
    excludedCount: 0,
    total: 399,
    categories: [
      { label: '已回执(2)', value: 165, count: 165, percent: 41.35 },
      { label: '已重新申请(5)', value: 154, count: 154, percent: 38.6 },
      { label: '其他', value: 80, count: 80, percent: 20.05 },
    ],
  });
  assert.match(html2, /41\.35%/);
  assert.match(html2, /38\.60%/);
  assert.match(html2, /20\.05%/);

  // 2. Explicit 4 decimals honors percentDecimals=4
  const html4 = render({
    chartType: 'horizontal_bar',
    rowCount: 399,
    excludedCount: 0,
    total: 399,
    percentDecimals: 4,
    categories: [
      { label: '已回执(2)', value: 165, count: 165, percent: 41.3534 },
      { label: '已重新申请(5)', value: 154, count: 154, percent: 38.5965 },
    ],
  });
  assert.match(html4, /41\.3534%/);
  assert.match(html4, /38\.5965%/);

  // 3. Fallback when percent is omitted uses Largest Remainder summing to 100.00%
  const htmlFallback = render({
    chartType: 'donut',
    rowCount: 3,
    excludedCount: 0,
    total: 3,
    categories: [
      { label: 'A', value: 1, count: 1 },
      { label: 'B', value: 1, count: 1 },
      { label: 'C', value: 1, count: 1 },
    ],
  });
  assert.match(htmlFallback, /33\.34%/);
  assert.match(htmlFallback, /33\.33%/);
});
