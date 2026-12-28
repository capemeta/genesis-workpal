/**
 * Real Chromium tests for Round 3C:
 * - G2-05: observeCandidatesDom excludes occluded & disabled candidates and supports scoped extract targets
 * - G2-07: browser.verify_candidate performs read-only live check with zero click dispatch
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const {
  automationScript,
  execAutomationStepDom,
  observeCandidatesDom,
  setExecutionMaskDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const MODULES_DIR = process.env.SWARM_TEST_MODULES;
const BROWSER_PATH = process.env.SWARM_TEST_BROWSER || process.env.WORKPAL_TEST_CHROMIUM;
const HAS_BROWSER = Boolean(MODULES_DIR && BROWSER_PATH);

test('3C real Chromium: observeCandidatesDom excludes occluded/disabled & verify_candidate dispatches zero clicks', { skip: !HAS_BROWSER }, async () => {
  const { chromium } = require(path.join(MODULES_DIR, 'playwright-core'));
  const browser = await chromium.launch({ executablePath: BROWSER_PATH, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 900, height: 600 } });
    await page.setContent(`<!doctype html>
      <html><body style="margin:0;padding:24px;font-family:sans-serif;">
        <div id="order-card" data-testid="order-card" style="position:relative;padding:12px;">
          <button id="btn-occluded" data-testid="submit-occluded" style="position:fixed;left:40px;top:110px;width:120px;height:36px;">提交申请</button>
          <div id="biz-cover" style="position:fixed;left:35px;top:105px;width:130px;height:46px;background:rgba(0,0,0,0.6);z-index:20;">遮罩</div>
          <button id="btn-disabled" data-testid="submit-disabled" disabled style="position:fixed;left:200px;top:110px;width:120px;height:36px;">提交申请</button>
          <button id="btn-good" data-testid="submit-v2" style="position:fixed;left:360px;top:110px;width:120px;height:36px;">提交申请</button>
          <span id="status-cell" data-testid="order-status-v2" style="position:fixed;left:40px;top:190px;display:inline-block;">已签收</span>
        </div>
        <script>
          window.__clicks = 0;
          document.getElementById('btn-good').addEventListener('click', () => { window.__clicks += 1; });
        </script>
      </body></html>`);

    // Mount trusted host execution mask so we also prove host mask is transparent during observation & verification
    await page.evaluate(automationScript(setExecutionMaskDom, { mode: 'active', generation: 'gen-3c' }));

    // 1. G2-05: observeCandidatesDom excludes occluded & disabled buttons, returns reachable btn-good
    const obs = await page.evaluate(automationScript(observeCandidatesDom, {
      targetLabel: '提交申请',
      failedStrategies: [{ by: 'test_id', value: 'submit-v1' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(obs.ok, true);
    const ids = obs.candidates.map((c) => c.strategies[0]?.value);
    assert.ok(ids.includes('submit-v2'));
    assert.ok(!ids.includes('submit-occluded'));
    assert.ok(!ids.includes('submit-disabled'));

    // 2. G2-07: verify_candidate succeeds on reachable button with ZERO clicks
    const vOk = await page.evaluate(automationScript(execAutomationStepDom, {
      op: 'browser.verify_candidate',
      dryRun: true,
      strategies: [{ by: 'test_id', value: 'submit-v2' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(vOk.ok, true);
    assert.equal(vOk.status, 'verified');
    assert.equal(vOk.observed.dispatch, 'not_dispatched');
    assert.equal(await page.evaluate(() => window.__clicks), 0);

    // 3. G2-07: verify_candidate rejects occluded & disabled targets with zero clicks
    const vOcc = await page.evaluate(automationScript(execAutomationStepDom, {
      op: 'browser.verify_candidate',
      dryRun: true,
      strategies: [{ by: 'test_id', value: 'submit-occluded' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(vOcc.ok, false);
    assert.equal(vOcc.status, 'occluded');
    assert.equal(vOcc.observed.dispatch, 'not_dispatched');

    const vDis = await page.evaluate(automationScript(execAutomationStepDom, {
      op: 'browser.verify_candidate',
      dryRun: true,
      strategies: [{ by: 'test_id', value: 'submit-disabled' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(vDis.ok, false);
    assert.equal(vDis.status, 'disabled');

    // 4. Scoped extract candidate observation & verification
    const obsExt = await page.evaluate(automationScript(observeCandidatesDom, {
      targetLabel: '已签收',
      targetKind: 'extract',
      failedStrategies: [{ by: 'test_id', value: 'order-status-v1' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(obsExt.ok, true);
    assert.ok(obsExt.candidates.some((c) => c.strategies.some((s) => s.value === 'order-status-v2')));

    const vExt = await page.evaluate(automationScript(execAutomationStepDom, {
      op: 'browser.verify_candidate',
      dryRun: true,
      targetKind: 'extract',
      strategies: [{ by: 'test_id', value: 'order-status-v2' }],
      withinStrategies: [{ by: 'test_id', value: 'order-card' }],
    }));
    assert.equal(vExt.ok, true);
    assert.equal(vExt.observed.dispatch, 'not_dispatched');
    assert.equal(await page.evaluate(() => window.__clicks), 0);
  } finally {
    await browser.close();
  }
});
