const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const { execAutomationStepDom } = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_PATH = process.env.SWARM_TEST_BROWSER || process.env.WORKPAL_TEST_CHROMIUM;

test('G1-05 / G1-19 / G1-06 / G1-13: real Chromium network_idle rejection and per-field scoped data.extract_fields', async (t) => {
  if (!PLAYWRIGHT_DIR || !CHROMIUM_PATH) {
    assert.fail('SWARM_TEST_MODULES and SWARM_TEST_BROWSER must be set for real Chromium verification');
  }
  const { chromium } = require(path.join(PLAYWRIGHT_DIR, 'playwright-core'));
  const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, headless: true });
  t.after(() => browser.close());

  const page = await browser.newPage();
  await page.setContent(`
    <!doctype html>
    <html>
      <body>
        <div id="outside-banner"><span class="row-status">全局误导状态</span></div>
        <div id="detail-panel">
          <span data-testid="qty-zero">0</span>
          <span data-testid="flag-false">false</span>
          <span data-testid="empty-note"></span>
          <span class="dup-badge">A</span>
          <span class="dup-badge">B</span>
        </div>
        <table id="orders-table">
          <thead><tr><th>单号</th><th>状态</th></tr></thead>
          <tbody>
            <tr data-row-id="r1"><td class="col-no">ORD-001</td><td class="col-st"><span class="row-status">已审核</span></td></tr>
            <tr data-row-id="r2"><td class="col-no">ORD-002</td><td class="col-st"></td></tr>
          </tbody>
        </table>
      </body>
    </html>
  `);

  const runDom = (req) => page.evaluate(({ fnSrc, request }) => {
    const fn = eval(`(${fnSrc})`);
    return fn(request);
  }, { fnSrc: execAutomationStepDom.toString(), request: req });

  // 1. G1-05: network_idle MUST fail closed immediately without sleeping 400ms and pretending verified
  const t0 = Date.now();
  const netIdle = await runDom({
    op: 'browser.wait_for',
    until: 'network_idle',
    strategies: [{ by: 'id', value: 'orders-table' }],
    timeoutMs: 1000,
  });
  const elapsed = Date.now() - t0;
  assert.equal(netIdle.ok, false);
  assert.equal(netIdle.status, 'network_idle_unverifiable');
  assert.equal(netIdle.observed.dispatch, 'not_dispatched');
  assert.equal(netIdle.observed.effect, 'read');
  assert.ok(elapsed < 350, `expected immediate fail-closed without 400ms sleep, got ${elapsed}ms`);

  // 2. G1-19: Target row (r2) lacks .row-status while r1 and page root both have .row-status -> MUST report missing!
  const row2Extract = await runDom({
    op: 'data.extract_fields',
    actionCorrelationId: 'corr-row2-01',
    fields: [
      {
        alias: 'order_no',
        extract: 'text',
        strategies: [{ by: 'css_safe', selector: '.col-no' }],
        scope: { withinStrategies: [{ by: 'attr', name: 'data-row-id', value: 'r2' }] },
      },
      {
        alias: 'row_status',
        extract: 'text',
        strategies: [{ by: 'css_safe', selector: '.row-status' }],
        scope: { withinStrategies: [{ by: 'attr', name: 'data-row-id', value: 'r2' }] },
      },
    ],
  });
  assert.equal(row2Extract.ok, true);
  assert.equal(row2Extract.observed.actionCorrelationId, 'corr-row2-01');
  assert.equal(row2Extract.observed.dispatch, 'not_dispatched');
  assert.equal(row2Extract.observed.effect, 'read');
  assert.deepEqual(row2Extract.observed.extracted, { order_no: 'ORD-002' });
  assert.deepEqual(row2Extract.observed.missing, ['row_status']);
  assert.deepEqual(row2Extract.observed.missingReasons, { row_status: 'missing' });

  // 3. G1-19: Missing container scope MUST report scope_missing, NEVER falling back to document root!
  const missingScopeRes = await runDom({
    op: 'data.extract_fields',
    actionCorrelationId: 'corr-scope-02',
    fields: [
      {
        alias: 'modal_status',
        extract: 'text',
        strategies: [{ by: 'css_safe', selector: '.row-status' }],
        scope: { withinStrategies: [{ by: 'id', value: 'nonexistent-modal' }] },
      },
    ],
  });
  assert.equal(missingScopeRes.ok, true);
  assert.deepEqual(missingScopeRes.observed.extracted, {});
  assert.deepEqual(missingScopeRes.observed.missing, ['modal_status']);
  assert.deepEqual(missingScopeRes.observed.missingReasons, { modal_status: 'scope_missing' });

  // 4. G1-06 / G1-13 / G1-18: Genuine "0", "false", "" vs ambiguous multi-match
  const valuesRes = await runDom({
    op: 'data.extract_fields',
    actionCorrelationId: 'corr-vals-03',
    fields: [
      { alias: 'qty', extract: 'text', strategies: [{ by: 'test_id', value: 'qty-zero' }], scope: { withinStrategies: [{ by: 'id', value: 'detail-panel' }] } },
      { alias: 'flag', extract: 'text', strategies: [{ by: 'test_id', value: 'flag-false' }], scope: { withinStrategies: [{ by: 'id', value: 'detail-panel' }] } },
      { alias: 'note', extract: 'text', strategies: [{ by: 'test_id', value: 'empty-note' }], scope: { withinStrategies: [{ by: 'id', value: 'detail-panel' }] } },
      { alias: 'dup', extract: 'text', strategies: [{ by: 'css_safe', selector: '.dup-badge' }], scope: { withinStrategies: [{ by: 'id', value: 'detail-panel' }] } },
    ],
  });
  assert.equal(valuesRes.ok, true);
  assert.deepEqual(valuesRes.observed.extracted, { qty: '0', flag: 'false', note: '' });
  assert.deepEqual(valuesRes.observed.missing, ['dup']);
  assert.deepEqual(valuesRes.observed.missingReasons, { dup: 'ambiguous' });
});
