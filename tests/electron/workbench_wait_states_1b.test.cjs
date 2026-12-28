'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadPlaywright } = require('./workbench_nav/fixtures.cjs');
const { automationScript, execAutomationStepDom } = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const pw = loadPlaywright();

test('G1-04 / G1-15 / G1-20: browser.wait_for distinguishes hidden-connected vs detached, rejects lost parent scope, tracks instance across rename', { skip: !pw }, async () => {
  const browser = await pw.chromium.launch({
    headless: true,
    executablePath: process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER,
  });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.setContent(`
      <!doctype html><html><body>
        <div id="parent-box">
          <div id="confirm-modal" role="dialog" style="width:200px;height:100px;display:block">
            <span class="title">确认提交</span>
            <button id="ok-btn">确定</button>
          </div>
        </div>
      </body></html>
    `);

    const runStep = (req) => page.evaluate(automationScript(execAutomationStepDom, req));

    // 1. Visible element satisfies `visible`, does NOT satisfy `hidden` or `detached`
    const visOk = await runStep({
      op: 'browser.wait_for',
      until: 'visible',
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 250,
    });
    assert.equal(visOk.ok, true);
    assert.equal(visOk.observed?.state, 'visible');

    // 2. Hide the modal (`display:none`) while keeping it connected in DOM
    await page.evaluate(() => {
      document.getElementById('confirm-modal').style.display = 'none';
    });

    // `hidden` MUST succeed while node is still connected!
    const hiddenOk = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 300,
    });
    assert.equal(hiddenOk.ok, true, JSON.stringify(hiddenOk));
    assert.equal(hiddenOk.observed?.state, 'hidden');

    // `detached` MUST timeout while node is hidden but still connected!
    const detachedStillConnected = await runStep({
      op: 'browser.wait_for',
      until: 'detached',
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 250,
    });
    assert.equal(detachedStillConnected.ok, false);
    assert.equal(detachedStillConnected.status, 'timeout');

    // 3. Remove node completely -> BOTH `detached` and `hidden` succeed
    await page.evaluate(() => {
      document.getElementById('confirm-modal').remove();
    });
    const detachedOk = await runStep({
      op: 'browser.wait_for',
      until: 'detached',
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 250,
    });
    assert.equal(detachedOk.ok, true);
    assert.equal(detachedOk.observed?.state, 'detached');

    const hiddenAfterRemove = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 250,
    });
    assert.equal(hiddenAfterRemove.ok, true);

    // 4. Parent scope missing MUST NOT satisfy `hidden` or `detached` (G1-04 / G1-15)
    const lostScopeHidden = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      withinStrategies: [{ by: 'id', value: 'non-existent-parent' }],
      strategies: [{ by: 'id', value: 'confirm-modal' }],
      timeoutMs: 250,
    });
    assert.equal(lostScopeHidden.ok, false);
    assert.equal(lostScopeHidden.status, 'scope_missing');

    // 5. Tracked modal instance: renaming modal text does NOT falsely count as closed while still visible (G1-15 / G1-20)
    await page.setContent(`
      <!doctype html><html><body>
        <div id="dlg" role="dialog" style="width:200px;height:100px;display:block">
          <button id="dlg-ok">确定</button>
        </div>
      </body></html>
    `);
    const clickRes = await runStep({
      op: 'browser.click',
      strategies: [{ by: 'id', value: 'dlg-ok' }],
      trackContainerStrategies: [{ by: 'id', value: 'dlg' }],
      actionCorrelationId: 'corr_dlg_1',
    });
    assert.equal(clickRes.ok, true);
    // Change dialog id/role/text so original locator misses, while the node itself stays visible
    await page.evaluate(() => {
      const dlg = document.getElementById('dlg');
      dlg.id = 'dlg-renamed';
      dlg.setAttribute('role', 'region');
      dlg.textContent = '正在处理中...';
    });
    const waitWhileStillVisible = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      strategies: [{ by: 'id', value: 'dlg' }],
      actionCorrelationId: 'corr_dlg_1',
      timeoutMs: 250,
    });
    assert.equal(waitWhileStillVisible.ok, false, 'renamed but still-visible tracked dialog must NOT pass hidden wait');
    assert.equal(waitWhileStillVisible.status, 'timeout');

    // Re-track, hide, and verify correlated wait succeeds
    await page.setContent(`
      <!doctype html><html><body>
        <div id="dlg2" role="dialog" style="width:200px;height:100px;display:block">
          <button id="dlg-ok2">确定</button>
        </div>
      </body></html>
    `);
    // Cross-document reload invalidates prior correlation ID (G1-20)
    const crossDocWait = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      strategies: [{ by: 'id', value: 'dlg' }],
      actionCorrelationId: 'corr_dlg_1',
      timeoutMs: 250,
    });
    assert.equal(crossDocWait.ok, false);
    assert.equal(crossDocWait.status, 'instance_unknown');

    const clickRes2 = await runStep({
      op: 'browser.click',
      strategies: [{ by: 'id', value: 'dlg-ok2' }],
      trackContainerStrategies: [{ by: 'id', value: 'dlg2' }],
      actionCorrelationId: 'corr_dlg_2',
    });
    assert.equal(clickRes2.ok, true);
    await page.evaluate(() => {
      document.getElementById('dlg2').style.display = 'none';
    });
    const waitAfterHide = await runStep({
      op: 'browser.wait_for',
      until: 'hidden',
      strategies: [{ by: 'id', value: 'dlg2' }],
      actionCorrelationId: 'corr_dlg_2',
      timeoutMs: 250,
    });
    assert.equal(waitAfterHide.ok, true, JSON.stringify(waitAfterHide));
    assert.equal(waitAfterHide.observed?.state, 'hidden');
  } finally {
    await browser.close();
  }
});
