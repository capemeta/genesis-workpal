import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

let cachedMod = null;

async function loadVerificationSummary() {
  if (!cachedMod) {
    const outDir = resolve(process.cwd(), 'node_modules/.cache/workbench-ms-verify');
    mkdirSync(outDir, { recursive: true });
    const outFile = resolve(outDir, 'verification.mjs');
    await build({
      entryPoints: [resolve(process.cwd(), 'src/genesis/workbench/verification.ts')],
      outfile: outFile,
      bundle: true,
      format: 'esm',
      platform: 'node',
      packages: 'external',
    });
    const mod = await import(`${pathToFileURL(outFile).href}?t=${Date.now()}`);
    const i18nMod = await import('i18next');
    const i18n = i18nMod.default;
    const zh = JSON.parse(readFileSync(resolve(process.cwd(), 'src/i18n/locales/zh.json'), 'utf8'));
    if (!i18n.isInitialized) {
      await i18n.init({ lng: 'zh', resources: { zh: { translation: zh } } });
    } else {
      await i18n.changeLanguage('zh');
    }
    cachedMod = mod;
  }
  return cachedMod.verificationSummary;
}

test('verificationSummary renders multi-source sql_summaries with partial JSP source warning and markdown preview table', async () => {
  const verificationSummary = await loadVerificationSummary();
  const dsA = 'ds_' + 'a'.repeat(32);
  const dsB = 'ds_' + 'b'.repeat(32);
  const dsC = 'ds_' + 'c'.repeat(32);
  const dsSql = 'ds_' + 'f'.repeat(32);
  const sha = '1'.repeat(64);

  const verdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      facts: [],
      sources: [
        {
          dataset_id: dsA,
          app: 'app_a',
          app_name: '订单系统',
          url: 'https://a.example.com/api/orders',
          binding: { app_id: 'app_a', url: 'https://a.example.com/api/orders' },
          digest: sha,
          rows: 2,
          filters: [],
        },
        {
          dataset_id: dsB,
          app: 'app_b',
          app_name: '发货系统',
          url: 'https://b.example.com/api/shipping',
          binding: { app_id: 'app_b', url: 'https://b.example.com/api/shipping' },
          digest: sha,
          rows: 2,
          filters: [],
        },
        {
          dataset_id: dsC,
          app: 'app_c',
          app_name: '结算系统',
          url: 'https://c.example.com/jsp/settlement.jsp',
          binding: { app_id: 'app_c', url: 'https://c.example.com/jsp/settlement.jsp' },
          digest: sha,
          rows: 2,
          filters: [],
        },
      ],
      sql_summaries: [
        {
          dataset_id: dsSql,
          name: '跨系统订单结算汇总',
          total_records: 2,
          columns: ['dept', 'carrier', 'total_amount'],
          preview_rows: [
            { dept: '华南', carrier: '京东', total_amount: 250 },
            { dept: '华东', carrier: '顺丰', total_amount: 100 },
          ],
          source_notes: [
            {
              dataset_id: dsA,
              app_name: '订单系统',
              menu_path: ['订单管理', '订单列表'],
              captured_at: '2026-12-26T04:00:00Z',
              rows: 2,
              coverage_status: 'complete',
            },
            {
              dataset_id: dsC,
              app_name: '结算系统',
              captured_at: '2026-12-26T04:00:05Z',
              rows: 2,
              coverage_status: 'partial',
            },
          ],
        },
      ],
      deliveries: [],
      charts: [],
      contract: null,
      contract_digest: null,
      candidate: null,
    },
    '',
    undefined,
    { turnId: 'wbt_0123456789ab', hasActivity: true, artifactCount: 0, charts: [] },
  );

  assert.equal(verdict.outcome, 'observed');
  assert.equal(verdict.candidate, undefined);
  assert.match(verdict.text, /跨系统订单结算汇总/);
  assert.match(verdict.text, /订单系统（订单管理 › 订单列表）/);
  assert.match(verdict.text, /注意：结算系统/);
  assert.match(verdict.text, /\| dept \| carrier \| total_amount \|/);
  assert.match(verdict.text, /\| 华南 \| 京东 \| 250 \|/);
});

test('verificationSummary rejects forged dataset_id inside sql_summaries', async () => {
  const verificationSummary = await loadVerificationSummary();
  const verdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      facts: [],
      sources: [],
      sql_summaries: [
        {
          dataset_id: 'forged_id',
          name: 'bad',
          total_records: 1,
          columns: ['a'],
          preview_rows: [{ a: 1 }],
          source_notes: [],
        },
      ],
    },
    '',
    undefined,
    { turnId: 'wbt_0123456789ab', hasActivity: true, artifactCount: 0, charts: [] },
  );

  assert.equal(verdict.outcome, 'incomplete');
});

test('verificationSummary renders singlePageCapWarning and zeroRowSqlWarning when sql_summaries hits 0 rows or page-1 cap', async () => {
  const verificationSummary = await loadVerificationSummary();
  const dsA = 'ds_' + 'a'.repeat(32);
  const dsSql = 'ds_' + 'e'.repeat(32);
  const sha = '2'.repeat(64);

  const verdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      facts: [],
      sources: [
        {
          dataset_id: dsA,
          app: 'app_a',
          app_name: '旧订单系统',
          url: 'https://a.example.com/api/orders',
          binding: { app_id: 'app_a', url: 'https://a.example.com/api/orders' },
          digest: sha,
          rows: 20,
          filters: [],
        },
      ],
      sql_summaries: [
        {
          dataset_id: dsSql,
          name: '跨系统对账',
          total_records: 0,
          columns: ['code'],
          preview_rows: [],
          source_notes: [
            {
              dataset_id: dsA,
              app_name: '旧订单系统',
              captured_at: '2026-12-26T06:00:00Z',
              rows: 20,
              coverage_status: 'unknown',
              suspected_single_page_cap: true,
            },
          ],
        },
      ],
    },
    '',
    undefined,
    { turnId: 'wbt_0123456789ab', hasActivity: true, artifactCount: 0, charts: [] },
  );

  assert.equal(verdict.outcome, 'observed');
  assert.match(verdict.text, /分页口径提醒：旧订单系统（20 条）/);
  assert.match(verdict.text, /关联查询返回 0 条结果/);
});
