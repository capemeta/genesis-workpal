const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
  execAutomationStepDom,
  setExecutionMaskDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_PATH = process.env.SWARM_TEST_BROWSER || process.env.WORKPAL_TEST_CHROMIUM;

test('G1-16 / G1-17 / G2-18 / G2-19: real Chromium hit-test, trusted mask vs fake mask, double-layer occlusion, wrapped link & transient loading', async (t) => {
  if (!PLAYWRIGHT_DIR || !CHROMIUM_PATH) {
    assert.fail('SWARM_TEST_MODULES and SWARM_TEST_BROWSER must be set for real Chromium verification');
  }
  const { chromium } = require(path.join(PLAYWRIGHT_DIR, 'playwright-core'));
  const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, headless: true });
  t.after(() => browser.close());

  const page = await browser.newPage({ viewport: { width: 900, height: 600 } });
  await page.setContent(`
    <!doctype html>
    <html>
      <body style="margin:0;padding:80px 40px;">
        <button id="target-btn" style="padding:10px 20px;">
          <svg width="14" height="14" style="display:inline-block;vertical-align:middle;"><circle cx="7" cy="7" r="6"/></svg>
          <span>提交订单</span>
        </button>

        <div style="width:110px;margin-top:20px;line-height:24px;">
          <a id="wrapped-link" href="#wrapped">超长折行链接文案点击验证目标</a>
        </div>

        <div style="width:80px;height:30px;overflow:clip;position:relative;margin-top:20px;">
          <button id="clipped-btn" style="position:absolute;left:300px;top:0;width:60px;height:24px;">被裁按钮</button>
        </div>

        <div id="biz-overlay" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,0.4);z-index:5000;">业务弹窗遮挡</div>
        <div id="loading-overlay" class="el-loading-mask" style="display:none;position:fixed;inset:0;background:rgba(255,255,255,0.6);z-index:5001;">加载中...</div>

        <script>
          window.__clicks = 0;
          window.__overlayClicks = 0;
          window.__wrappedClicks = 0;
          document.getElementById('target-btn').addEventListener('click', () => { window.__clicks += 1; });
          document.getElementById('biz-overlay').addEventListener('click', () => { window.__overlayClicks += 1; });
          document.getElementById('wrapped-link').addEventListener('click', (e) => { e.preventDefault(); window.__wrappedClicks += 1; });
        </script>
      </body>
    </html>
  `);

  const runExec = (req) => page.evaluate(({ fnSrc, request }) => {
    const fn = eval(`(${fnSrc})`);
    return fn(request);
  }, { fnSrc: execAutomationStepDom.toString(), request: req });

  const runMask = (req) => page.evaluate(({ fnSrc, request }) => {
    const fn = eval(`(${fnSrc})`);
    return fn(request);
  }, { fnSrc: setExecutionMaskDom.toString(), request: req });

  // Install guard generation
  await page.evaluate(() => {
    globalThis.__workpalAutomationGuard = { generation: 'gen-3b-1', valid: () => true };
  });

  // 1. G1-16 Case 1: No occlusion -> clicks button once (icon child inside button reachable, G1-17)
  const r1 = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'target-btn' }] });
  assert.equal(r1.ok, true);
  assert.equal(r1.observed.dispatch, 'dispatched');
  assert.equal(await page.evaluate(() => window.__clicks), 1);

  // 2. G1-16 Case 2: ONLY trusted host execution mask active -> skips trusted mask backdrop, clicks button!
  const mOn = await runMask({ mode: 'active', generation: 'gen-3b-1', resetControl: true });
  assert.equal(mOn.ok, true);
  const r2 = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'target-btn' }] });
  assert.equal(r2.ok, true);
  assert.equal(await page.evaluate(() => window.__clicks), 2);

  // 3. G1-16 Case 3: Double-layer (trusted host mask + business overlay underneath) -> MUST block, 0 clicks!
  await page.evaluate(() => { document.getElementById('biz-overlay').style.display = 'block'; });
  const r3 = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'target-btn' }] });
  assert.equal(r3.ok, false);
  assert.equal(r3.status, 'occluded');
  assert.equal(r3.observed.dispatch, 'not_dispatched');
  assert.equal(await page.evaluate(() => window.__clicks), 2);
  assert.equal(await page.evaluate(() => window.__overlayClicks), 0);

  // Turn off trusted mask and hide biz overlay
  await runMask({ mode: 'off', generation: 'gen-3b-1' });
  await page.evaluate(() => { document.getElementById('biz-overlay').style.display = 'none'; });

  // 4. G1-16 Case 4: Page-created FAKE mask with exact same ID `#__workpalExecutionMaskRoot` -> NOT trusted, MUST block!
  await page.evaluate(() => {
    const fake = document.createElement('div');
    fake.id = '__workpalExecutionMaskRoot';
    fake.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.2);z-index:9999;pointer-events:all;';
    document.body.appendChild(fake);
  });
  const rFake = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'target-btn' }] });
  assert.equal(rFake.ok, false);
  assert.equal(rFake.status, 'occluded');
  assert.equal(rFake.observed.dispatch, 'not_dispatched');
  assert.equal(await page.evaluate(() => window.__clicks), 2);
  await page.evaluate(() => { document.getElementById('__workpalExecutionMaskRoot')?.remove(); });

  // 5. G1-17: Wrapped multi-line link succeeds; fully clipped button fails with clipped_or_offscreen (0 clicks)
  const rWrap = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'wrapped-link' }] });
  assert.equal(rWrap.ok, true);
  assert.equal(await page.evaluate(() => window.__wrappedClicks), 1);

  const rClip = await runExec({ op: 'browser.click', strategies: [{ by: 'id', value: 'clipped-btn' }] });
  assert.equal(rClip.ok, false);
  assert.equal(rClip.status, 'clipped_or_offscreen');
  assert.equal(rClip.observed.dispatch, 'not_dispatched');

  // 6. G2-18: Transient loading overlay (.el-loading-mask) disappears within actionWaitMs -> clicks button once!
  await page.evaluate(() => {
    const el = document.getElementById('loading-overlay');
    el.style.display = 'block';
    setTimeout(() => { el.style.display = 'none'; }, 240);
  });
  const rLoad = await runExec({
    op: 'browser.click',
    strategies: [{ by: 'id', value: 'target-btn' }],
    actionWaitMs: 1200,
  });
  assert.equal(rLoad.ok, true);
  assert.equal(await page.evaluate(() => window.__clicks), 3);

  // 7. G2-19: Cancellation during transient loading wait aborts with 0 clicks
  await page.evaluate(() => {
    document.getElementById('loading-overlay').style.display = 'block';
    globalThis.__workpalMaskControl = 'none';
    setTimeout(() => { globalThis.__workpalMaskControl = 'abort_requested'; }, 120);
  });
  const rAbort = await runExec({
    op: 'browser.click',
    strategies: [{ by: 'id', value: 'target-btn' }],
    actionWaitMs: 1200,
  });
  assert.equal(rAbort.ok, false);
  assert.equal(rAbort.status, 'mask_interrupted');
  assert.equal(rAbort.maskControl, 'abort_requested');
  assert.equal(await page.evaluate(() => window.__clicks), 3);
});
