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

test('verificationSummary distinguishes explicit 0, false, null, missing rows and coverage_reason (A-6)', async () => {
  const verificationSummary = await loadVerificationSummary();
  const dsZero = 'ds_' + '0'.repeat(32);
  const dsUnknown = 'ds_' + '1'.repeat(32);
  const dsSql = 'ds_' + '9'.repeat(32);
  const sha = '3'.repeat(64);

  const verdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      facts: [],
      sources: [
        {
          dataset_id: dsZero,
          app: 'app_zero',
          app_name: '空结果系统',
          url: 'https://zero.example.com/api/orders',
          binding: { app_id: 'app_zero', url: 'https://zero.example.com/api/orders' },
          digest: sha,
          rows: 0,
          filters: [],
        },
      ],
      sql_summaries: [
        {
          dataset_id: dsSql,
          name: '显式零与未知对照',
          total_records: 1,
          columns: ['amount', 'approved', 'remark'],
          preview_rows: [
            { amount: 0, approved: false, remark: null },
          ],
          source_notes: [
            {
              dataset_id: dsZero,
              app_name: '空结果系统',
              captured_at: '2026-12-28T05:00:00Z',
              rows: 0,
              coverage_status: 'complete',
            },
            {
              dataset_id: dsUnknown,
              app_name: '中断分页系统',
              captured_at: '2026-12-28T05:00:05Z',
              rows: null,
              coverage_status: 'partial',
              coverage_reason: 'PAGER_NOT_FOUND',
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
  assert.match(verdict.text, /空结果系统.*0 条/);
  assert.match(verdict.text, /中断分页系统.*未知 条/);
  assert.match(verdict.text, /中断分页系统 \(PAGER_NOT_FOUND\)/);
  assert.match(verdict.text, /\| 0 \| false \|  \|/);
});

test('verificationSummary renders exact 2dp/4dp shares after descending sort and accepts integer percent_decimals in TaskContract', async () => {
  const verificationSummary = await loadVerificationSummary();
  const { contractDigest } = cachedMod;
  const dsSrc = 'ds_' + 'a'.repeat(32);
  const dsAgg = 'ds_' + 'b'.repeat(32);
  const sha = '4'.repeat(64);
  const binding = {
    app_id: 'cloudcertify',
    tab_id: 'tab_' + '1'.repeat(32),
    url: 'https://cloudcertify.example.test/api/list',
    scope_digest: '5'.repeat(64),
    scope_values: {},
    grain: 'record',
    key_path: 'id',
  };
  const contract = {
    version: 2,
    sources: [binding],
    metrics: [{ metric: 'count', group_column: 'status', percent_decimals: 4 }],
    comparisons: [],
    formats: [],
    charts: false,
  };
  const digest = await contractDigest(contract);

  // Deliberately pass unsorted breakdown items so we verify shares stay aligned after descending value sort!
  const verdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'verified',
      missing: [],
      contract,
      contract_digest: digest,
      charts: [],
      deliveries: [],
      sources: [
        {
          dataset_id: dsSrc,
          app: 'cloudcertify',
          app_name: '政务数据协同平台',
          url: binding.url,
          binding,
          digest: sha,
          rows: 399,
          filters: [],
        },
      ],
      facts: [
        {
          dataset_id: dsAgg,
          digest: '6'.repeat(64),
          inputs: [dsSrc],
          input_digests: [sha],
          definition: { metric: 'count', group_column: 'status', percent_decimals: 4 },
          metric: 'count',
          group: 'status',
          group_label: '状态',
          comparisons: [],
          total: '399',
          percent_decimals: 4,
          shares: ['0.2506%', '41.3534%', '38.5965%', '15.2882%', '3.7594%', '0.7519%'],
          breakdown: {
            count: 6,
            items: [
              { period: '', label: '申请待审核(7)', value: '1' },
              { period: '', label: '已回执(2)', value: '165' },
              { period: '', label: '已重新申请(5)', value: '154' },
              { period: '', label: '已驳回(3)', value: '61' },
              { period: '', label: '已超时(4)', value: '15' },
              { period: '', label: '待提交(0)', value: '3' },
            ],
          },
        },
      ],
    },
    '',
    contract,
    { turnId: 'wbt_0123456789ab', digest, hasActivity: true, artifactCount: 0, charts: [], files: new Map() },
  );

  assert.equal(verdict.outcome, 'completed');
  assert.match(verdict.text, /\| 已回执\(2\) \| 165 \| 41\.3534% \|/);
  assert.match(verdict.text, /\| 已重新申请\(5\) \| 154 \| 38\.5965% \|/);
  assert.match(verdict.text, /\| 申请待审核\(7\) \| 1 \| 0\.2506% \|/);
});

test('verificationSummary BigInt fallback sums complete sets to 100.00% without forcing truncated >100 previews to 100%', async () => {
  const verificationSummary = await loadVerificationSummary();
  const dsSrc = 'ds_' + 'c'.repeat(32);
  const dsComplete = 'ds_' + 'd'.repeat(32);
  const dsTruncated = 'ds_' + 'e'.repeat(32);
  const sha = '7'.repeat(64);
  const binding = { app_id: 'cloudcertify', url: 'https://cloudcertify.example.test/api/list' };

  // 1. Legacy receipt without `shares` on complete 399-row partition -> defaults to 2 decimals summing to 100.00%
  const completeVerdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      sources: [{ dataset_id: dsSrc, app: 'cloudcertify', url: binding.url, binding, digest: sha, rows: 399, filters: [] }],
      facts: [
        {
          dataset_id: dsComplete,
          metric: 'count',
          group: 'status',
          group_label: '状态',
          comparisons: [],
          total: '399',
          breakdown: {
            count: 6,
            items: [
              { period: '', label: '已回执(2)', value: '165' },
              { period: '', label: '已重新申请(5)', value: '154' },
              { period: '', label: '已驳回(3)', value: '61' },
              { period: '', label: '已超时(4)', value: '15' },
              { period: '', label: '待提交(0)', value: '3' },
              { period: '', label: '申请待审核(7)', value: '1' },
            ],
          },
        },
      ],
    },
    '',
    undefined,
    { turnId: 'wbt_0123456789ab', hasActivity: true, artifactCount: 0, charts: [], files: new Map() },
  );
  assert.equal(completeVerdict.outcome, 'observed');
  assert.match(completeVerdict.text, /\| 已回执\(2\) \| 165 \| 41\.35% \|/);
  assert.match(completeVerdict.text, /\| 已重新申请\(5\) \| 154 \| 38\.60% \|/);
  assert.match(completeVerdict.text, /\| 已驳回\(3\) \| 61 \| 15\.29% \|/);
  assert.match(completeVerdict.text, /\| 已超时\(4\) \| 15 \| 3\.76% \|/);
  assert.match(completeVerdict.text, /\| 待提交\(0\) \| 3 \| 0\.75% \|/);
  assert.match(completeVerdict.text, /\| 申请待审核\(7\) \| 1 \| 0\.25% \|/);

  // 2. Truncated >100 preview (100 of 120 groups, each count=1, total=120) MUST show 0.83% each (NOT 1.00%!)
  const truncatedItems = Array.from({ length: 100 }, (_, i) => ({
    period: '',
    label: `G${i + 1}`,
    value: '1',
  }));
  const truncVerdict = verificationSummary(
    {
      version: 2,
      turn_id: 'wbt_0123456789ab',
      status: 'observed',
      missing: [],
      sources: [{ dataset_id: dsSrc, app: 'cloudcertify', url: binding.url, binding, digest: sha, rows: 120, filters: [] }],
      facts: [
        {
          dataset_id: dsTruncated,
          metric: 'count',
          group: 'dept',
          comparisons: [],
          total: '120',
          breakdown: { count: 120, items: truncatedItems },
        },
      ],
    },
    '',
    undefined,
    { turnId: 'wbt_0123456789ab', hasActivity: true, artifactCount: 0, charts: [], files: new Map() },
  );
  assert.equal(truncVerdict.outcome, 'observed');
  assert.match(truncVerdict.text, /\| G1 \| 1 \| 0\.83% \|/);
  assert.doesNotMatch(truncVerdict.text, /\| G1 \| 1 \| 1\.00% \|/);
});

test('percentMath BigInt allocation preserves exact 100% sum, <1 ulp quota, monotonicity, zero invariance, and huge >2^53 sorting', async () => {
  const outDir = resolve(process.cwd(), 'node_modules/.cache/workbench-ms-verify');
  mkdirSync(outDir, { recursive: true });
  const mathOut = resolve(outDir, 'percentMath.mjs');
  await build({
    entryPoints: [resolve(process.cwd(), 'src/genesis/workbench/percentMath.ts')],
    outfile: mathOut,
    bundle: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
  });
  const { allocateExactPercents, computeRowShares, parseExactDecimal, compareExactDecimal } = await import(
    `${pathToFileURL(mathOut).href}?t=${Date.now()}`
  );

  // 1. Exact cross-language parity with Python backend on tricky distributions
  assert.deepEqual(
    allocateExactPercents([392, 5, 1, 1], 2, ['行政审批局', '上犹县', '民政局', '自然资源局']),
    ['98.25%', '1.25%', '0.25%', '0.25%'],
  );
  assert.deepEqual(
    allocateExactPercents([392, 5, 1, 1], 4, ['行政审批局', '上犹县', '民政局', '自然资源局']),
    ['98.2456%', '1.2532%', '0.2506%', '0.2506%'],
  );
  assert.deepEqual(
    allocateExactPercents([165, 154, 61, 15, 3, 1], 2),
    ['41.35%', '38.60%', '15.29%', '3.76%', '0.75%', '0.25%'],
  );
  assert.deepEqual(
    allocateExactPercents([0.1, 0.2], 2),
    ['33.33%', '66.67%'],
  );
  assert.deepEqual(
    allocateExactPercents([0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1], 6),
    Array(10).fill('10.000000%'),
  );

  // 2. Exact sum = 100%, zero invariance, monotonicity across 100 deterministic pseudo-random vectors & all precisions
  let seed = 20261228;
  const nextRand = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed;
  };
  for (let t = 0; t < 100; t++) {
    const n = (nextRand() % 18) + 2;
    const vals = Array.from({ length: n }, () => (nextRand() % 7 === 0 ? 0 : (nextRand() % 5000) + 1));
    if (vals.every((v) => v === 0)) vals[0] = 1;
    const keys = vals.map((_, i) => `K${String(i).padStart(2, '0')}`);
    for (const prec of [0, 1, 2, 4, 6]) {
      const shares = allocateExactPercents(vals, prec, keys);
      assert.ok(shares && shares.length === n);
      const scale = 10n ** BigInt(prec);
      let unitSum = 0n;
      const units = shares.map((s) => {
        assert.match(s, prec === 0 ? /^\d+%$/ : new RegExp(`^\\d+\\.\\d{${prec}}%$`));
        const body = s.slice(0, -1);
        const [w, f = ''] = body.split('.');
        const u = BigInt(w) * scale + BigInt(f || '0');
        unitSum += u;
        return u;
      });
      assert.equal(unitSum, 100n * scale);
      for (let i = 0; i < n; i++) {
        if (vals[i] === 0) assert.equal(units[i], 0n);
        for (let j = 0; j < n; j++) {
          if (vals[i] > vals[j]) assert.ok(units[i] >= units[j]);
        }
      }
    }
  }

  // 3. Exact > 2^53 sorting & DoS-resistant parsing
  const a = parseExactDecimal('9007199254740993');
  const b = parseExactDecimal('9007199254740992');
  assert.ok(a && b && compareExactDecimal(a, b) === 1);
  assert.equal(parseExactDecimal('1e50000'), null);
  assert.equal(parseExactDecimal('1' + '0'.repeat(100)), null);
  assert.equal(allocateExactPercents([10, -2], 2), null);
  assert.equal(allocateExactPercents([0, 0], 2), null);

  // 4. Truncated subset (sum < total) never forced to 100%
  const partial = computeRowShares(['1', '1', '1'], '10', 2, true);
  assert.deepEqual(partial, ['10.00%', '10.00%', '10.00%']);
});
