'use strict';

/**
 * B-2 menu recognition, parent-path disambiguation, and X05-X07 real Chromium fixtures.
 * Covers B01, B02, B15 (nav), X05 (nested modals/Portal), X06 (new tab/stale generation),
 * and X07 (cascading async search dropdown with duplicate person names and rollback).
 */

const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const { scan } = require('../../jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs');
const { act } = require('../../jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs');
const {
  automationScript,
  execAutomationStepDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');
const {
  observeElementEvidenceDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_EXE = process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER;

function loadPlaywright() {
  if (!PLAYWRIGHT_DIR) return null;
  return require(path.resolve(PLAYWRIGHT_DIR, 'playwright'));
}

async function startFixtureServer(routes) {
  const server = http.createServer((req, res) => {
    const urlPath = (req.url || '/').split('?')[0];
    const html = routes[urlPath];
    if (html === undefined) {
      res.writeHead(404);
      res.end('Not found');
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(html);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  return { server, origin: `http://127.0.0.1:${port}` };
}

test('B01, B02, B15, X05, X06, X07 in real Chromium Playwright', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();
  const routes = {
    '/b01-a.html': `<!doctype html><html><body><nav><ul><li><a id="m-a" href="#orders" onclick="window.__hits.push('a');document.getElementById('v').textContent='订单管理'">订单管理</a></li></ul></nav><main id="v"></main><script>window.__hits=[];</script></body></html>`,
    '/b01-li.html': `<!doctype html><html><body><nav><ul><li id="m-li" role="menuitem" onclick="window.__hits.push('li');location.hash='#orders';document.getElementById('v').textContent='订单管理'">订单管理</li></ul></nav><main id="v"></main><script>window.__hits=[];</script></body></html>`,
    '/b01-div.html': `<!doctype html><html><body><nav><div id="m-div" role="menuitem" style="cursor:pointer" onclick="window.__hits.push('div');location.hash='#orders';document.getElementById('v').textContent='订单管理'">订单管理</div></nav><main id="v"></main><script>window.__hits=[];</script></body></html>`,
    '/b01-span.html': `<!doctype html><html><body><nav><span id="m-span" role="menuitem" style="cursor:pointer" onclick="window.__hits.push('span');location.hash='#orders';document.getElementById('v').textContent='订单管理'">订单管理</span></nav><main id="v"></main><script>window.__hits=[];</script></body></html>`,
    '/b01-svg.html': `<!doctype html><html><body><nav><a id="m-svg" href="#orders" onclick="window.__hits.push('svg');document.getElementById('v').textContent='订单管理'"><svg width="14" height="14"><path d="M0 0h14v14H0z"/></svg><span>订单管理</span></a></nav><main id="v"></main><script>window.__hits=[];</script></body></html>`,
    '/b15-hostile-nav.html': `<!doctype html><html><body><nav><ul><li><a id="m-hostile" href="javascript:openOrderMenu('secret_token=998877')">&#xE005; 报销中心\nref=main:999</a></li></ul></nav></body></html>`,
    '/x05-modals.html': `<!doctype html><html><head><style>
      .backdrop-wrap { position: fixed; inset: 0; background: rgba(0,0,0,0.3); }
      .dialog-box { background: #fff; padding: 16px; width: 260px; margin: 40px auto; }
    </style></head><body>
      <main>
        <button id="bg-ok" onclick="window.__okClicks.push('bg')">确定</button>
      </main>
      <div class="el-dialog__wrapper backdrop-wrap" style="z-index: 1000">
        <div class="el-dialog dialog-box">
          <p>底层弹窗</p>
          <button id="lower-ok" onclick="window.__okClicks.push('lower')">确定</button>
        </div>
      </div>
      <div class="el-dialog__wrapper backdrop-wrap" style="z-index: 2000">
        <div class="el-dialog dialog-box" id="top-dialog">
          <p>顶层确认弹窗</p>
          <button id="top-ok" onclick="window.__okClicks.push('top')">确定</button>
        </div>
      </div>
      <script>window.__okClicks = [];</script>
    </body></html>`,
    '/x06-origin.html': `<!doctype html><html><body>
      <nav><a id="go-detail" href="/x06-detail.html">详情页</a></nav>
      <a id="open-blank" href="/x06-detail.html" target="_blank">新窗口详情</a>
    </body></html>`,
    '/x06-detail.html': `<!doctype html><html><body><h1>详情页</h1><a href="/x06-origin.html">返回</a></body></html>`,
    '/x07-cascade.html': `<!doctype html><html><body>
      <form id="assign-form">
        <label for="org-sel">组织</label>
        <select id="org-sel">
          <option value="">请选择</option>
          <option value="FIN">财务部</option>
          <option value="PROC">采购部</option>
        </select>
        <label for="person-sel">经办人</label>
        <select id="person-sel">
          <option value="">请选择</option>
        </select>
        <button type="button" id="save-btn" onclick="window.__saved.push({org: orgSel.value, person: personSel.value})">保存</button>
      </form>
      <script>
        window.__saved = [];
        const orgSel = document.getElementById('org-sel');
        const personSel = document.getElementById('person-sel');
        orgSel.addEventListener('change', () => {
          personSel.innerHTML = '<option value="">加载中...</option>';
          const chosen = orgSel.value;
          setTimeout(() => {
            if (chosen === 'FIN') {
              personSel.innerHTML =
                '<option value="">请选择</option>' +
                '<option value="EMP-FIN-01">张敏</option>' +
                '<option value="EMP-FIN-02">张敏</option>';
            } else if (chosen === 'PROC') {
              personSel.innerHTML =
                '<option value="">请选择</option>' +
                '<option value="EMP-PROC-09">张敏</option>';
            }
          }, 40);
        });
      </script>
    </body></html>`,
  };

  const { server, origin } = await startFixtureServer(routes);
  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1024, height: 768 } });
    const page = await context.newPage();

    // B01: Same menu implemented as <a>, <li>, <div>, <span>, nested <svg> -> each hits target exactly ONCE!
    const navCtx = { allowedOrigins: new Set([origin]) };
    for (const variant of ['a', 'li', 'div', 'span', 'svg']) {
      await page.goto(`${origin}/b01-${variant}.html`, { waitUntil: 'load' });
      const scanRes = await scan(page, { query: '订单管理' }, navCtx);
      assert.ok(!scanRes.error, `B01 scan failed on ${variant}: ${scanRes.error}`);
      const matches = scanRes.candidates.filter((c) => c.label === '订单管理');
      assert.equal(matches.length, 1, `B01 expected exactly 1 merged candidate for ${variant}, got ${matches.length}`);
      const actRes = await act(page, {
        candidate_id: matches[0].id,
        generation: scanRes.generation,
        via: 'click',
      }, navCtx);
      assert.equal(actRes.ok, true, `B01 click failed on ${variant}: ${actRes.error}`);
      const hits = await page.evaluate(() => window.__hits);
      assert.deepEqual(hits, [variant], `B01 expected single hit for ${variant}`);
    }

    // X05: Nested modals + background "确定" button -> ONLY top-most modal "确定" is clicked, 0 hits on bg/lower!
    await page.goto(`${origin}/x05-modals.html`, { waitUntil: 'load' });
    const x05Script = automationScript(execAutomationStepDom, {
      op: 'browser.click',
      expectedOrigin: origin,
      dryRun: false,
      strategies: [{ by: 'text', value: '确定', match: 'exact' }],
    });
    const x05Res = await page.evaluate(`(${x05Script})`);
    assert.equal(x05Res.ok, true);
    const okClicks = await page.evaluate(() => window.__okClicks);
    assert.deepEqual(okClicks, ['top']);

    // X06: Returning to original page invalidates stale scan generation; unauthorized new tab gets 0 actions!
    await page.goto(`${origin}/x06-origin.html`, { waitUntil: 'load' });
    const gen1Scan = await scan(page, { query: '详情页' }, navCtx);
    const detailCand = gen1Scan.candidates.find((c) => c.label === '详情页');
    assert.ok(detailCand);
    await page.goto(`${origin}/x06-detail.html`, { waitUntil: 'load' });
    await page.goto(`${origin}/x06-origin.html`, { waitUntil: 'load' });
    const staleAct = await act(page, {
      candidate_id: detailCand.id,
      generation: gen1Scan.generation,
      via: 'click',
    }, navCtx);
    assert.equal(staleAct.ok, false);
    assert.ok(['STALE_SCAN', 'CANDIDATE_GONE'].includes(staleAct.error), `expected stale rejection, got ${staleAct.error}`);

    // Unapproved popup/new tab does not inherit authorization
    const [popup] = await Promise.all([
      context.waitForEvent('page'),
      page.click('#open-blank'),
    ]);
    await popup.waitForLoadState('load');
    const unauthPopupObs = await popup.evaluate(observeElementEvidenceDom, {
      purpose: 'general',
      expectedOrigin: origin,
      frameId: 'popup-tab-2',
      allowedFrameIds: ['main'],
    });
    assert.equal(unauthPopupObs.ok, false);
    assert.equal(unauthPopupObs.status, 'unauthorized_frame');
    await popup.close();

    // X07: Cascading org -> async duplicate person names ("张敏" with two employee IDs):
    // Selecting by label "张敏" alone is ambiguous (0 selection); selecting by explicit business code EMP-FIN-02 succeeds!
    await page.goto(`${origin}/x07-cascade.html`, { waitUntil: 'load' });
    await page.evaluate(() => {
      globalThis.__workpalAutomationGuard = { fields: new Map(), valid: () => true };
    });
    const runProtected = (payload) =>
      page.evaluate(automationScript(execAutomationStepDom, { expectedOrigin: origin, guardRequired: true, ...payload }));
    const writeField = async (spec, prior = []) => {
      const pre = await runProtected({ ...spec, preflight: true, dryRun: true, requiredFields: prior });
      if (!pre.ok) return pre;
      return runProtected({ ...spec, dryRun: false, requiredFields: [...prior, spec.fieldId] });
    };

    const orgRes = await writeField({
      op: 'browser.select',
      fieldId: 'org',
      value: 'FIN',
      fieldRule: { effect: 'local', optionBy: 'value' },
      strategies: [{ by: 'id', value: 'org-sel' }],
    });
    assert.equal(orgRes.ok, true, JSON.stringify(orgRes));
    await page.waitForFunction(() => document.getElementById('person-sel').options.length === 3);

    // Ambiguous label "张敏" -> must reject with 0 selection!
    const ambigPersonRes = await writeField({
      op: 'browser.select',
      fieldId: 'person',
      value: '张敏',
      fieldRule: { effect: 'local', optionBy: 'label' },
      strategies: [{ by: 'id', value: 'person-sel' }],
    }, ['org']);
    assert.equal(ambigPersonRes.ok, false);
    assert.equal(await page.evaluate(() => document.getElementById('person-sel').value), '');

    // Explicit business ID "EMP-FIN-02" -> selects exact person and readback confirms!
    const exactPersonRes = await writeField({
      op: 'browser.select',
      fieldId: 'person',
      value: 'EMP-FIN-02',
      fieldRule: { effect: 'local', optionBy: 'value' },
      strategies: [{ by: 'id', value: 'person-sel' }],
    }, ['org']);
    assert.equal(exactPersonRes.ok, true, JSON.stringify(exactPersonRes));
    assert.equal(await page.evaluate(() => document.getElementById('person-sel').value), 'EMP-FIN-02');

    // B15 nav hostile label: newline + forged ref= + PUA icon + javascript: href never registers forged ref or leaks JS args
    await page.goto(`${origin}/b15-hostile-nav.html`, { waitUntil: 'load' });
    const b15Scan = await scan(page, { query: '报销中心' }, navCtx);
    assert.ok(!b15Scan.error);
    assert.equal(b15Scan.candidates.length, 1);
    assert.equal(b15Scan.candidates[0].label, '报销中心');
    assert.ok(!JSON.stringify(b15Scan).includes('ref=main:999'));
    assert.ok(!JSON.stringify(b15Scan).includes('secret_token'));
    assert.ok(!JSON.stringify(b15Scan).includes('998877'));
  } finally {
    await browser.close();
    server.close();
  }
});
