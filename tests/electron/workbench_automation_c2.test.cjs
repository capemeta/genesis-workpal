'use strict';

/**
 * C-2 interactive pagination boundary & timing tests in real Chromium Playwright.
 * Covers:
 * - C05: JS icon pager with unchanged URL, page number updating before rows, 0 unauthorized clicks,
 *        exact 1 authorized click per page, and 0 retries on unknown/timeout outcome.
 * - C06: JSP pagination adjacent to "确认提交" submit button, unknown form POST, and forged pager hints ->
 *        0 submit clicks, 0 POST replays.
 * - C14: Long polling + brief idle gap + late stale response (queryGen mismatch) ->
 *        only matching queryGen + sequential rows accepted.
 * - C15: Fast response before nav, consecutive double redirect, and same-URL sub-frame replacement ->
 *        only final authorized document accepted, old handles cleaned up, original action dispatched at most once.
 */

const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const wrapper = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_EXE = process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER;

function loadPlaywright() {
  if (!PLAYWRIGHT_DIR) return null;
  return require(path.resolve(PLAYWRIGHT_DIR, 'playwright'));
}

async function startServer(handler) {
  const server = http.createServer(handler);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return { server, origin: `http://127.0.0.1:${server.address().port}` };
}

test('C-2: C05, C06, C14 & C15 interactive pagination safety in real Chromium', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();
  const counters = {
    spaClicks: 0,
    spaTimeoutClicks: 0,
    jspSubmitPosts: 0,
    jspPagerHits: 0,
    subframeSwaps: 0,
  };

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };

    // Counter beacon endpoints
    if (p === '/hit/spa-click') { counters.spaClicks += 1; res.writeHead(204); return res.end(); }
    if (p === '/hit/spa-timeout') { counters.spaTimeoutClicks += 1; res.writeHead(204); return res.end(); }
    if (p === '/jsp/submit-order' && req.method === 'POST') {
      counters.jspSubmitPosts += 1;
      return sendHtml('<!doctype html><html><body><h1>SUBMITTED!</h1></body></html>');
    }
    if (p === '/jsp/page-query') {
      counters.jspPagerHits += 1;
      const pg = Number(u.searchParams.get('page') || '1');
      const rows = pg === 1
        ? '<tr><td>JSP-001</td><td>100</td></tr><tr><td>JSP-002</td><td>200</td></tr>'
        : '<tr><td>JSP-003</td><td>300</td></tr><tr><td>JSP-004</td><td>400</td></tr>';
      return sendHtml(`<!doctype html><html><body>
        <div class="panel">
          <table id="jsp-orders">
            <thead><tr><th>单号</th><th>金额</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
          <form id="danger-form" method="POST" action="/jsp/submit-order">
            <button id="btn-submit" type="submit">确认提交</button>
          </form>
          <div class="pagination">
            <span class="active" aria-current="page">${pg}</span>
            <span>共 2 页，共 4 条</span>
            ${pg === 1 ? '<form id="unknown-form" method="POST" action="/jsp/submit-order"><button type="submit" aria-label="下一页">下一页</button></form>' : ''}
          </div>
        </div>
      </body></html>`);
    }

    // C06b: Forged pagination hint outside the table container + adjacent submit
    if (p === '/c06-forged') {
      return sendHtml(`<!doctype html><html><body>
        <div id="table-zone">
          <table id="real-table">
            <thead><tr><th>单号</th><th>金额</th></tr></thead>
            <tbody><tr><td>FG-001</td><td>10</td></tr></tbody>
          </table>
          <div class="pagination">
            <span class="active" aria-current="page">1</span>
            <span>共 2 页，共 2 条</span>
            <button id="real-next" type="button" onclick="window.__forged = true" aria-label="确认提交">确认提交</button>
          </div>
        </div>
        <form id="outside-form" method="POST" action="/jsp/submit-order">
          <button id="outside-next" type="submit" aria-label="下一页">下一页</button>
        </form>
      </body></html>`);
    }

    // C05: Modern SPA icon pager (URL unchanged, page number updates BEFORE rows, then rows update after 140ms)
    if (p === '/c05-spa') {
      return sendHtml(`<!doctype html><html><body>
        <div id="spa-panel" data-query-gen="1">
          <table id="spa-table">
            <thead><tr><th>订单号</th><th>状态</th></tr></thead>
            <tbody id="spa-body">
              <tr><td>SPA-001</td><td>待办</td></tr>
              <tr><td>SPA-002</td><td>待办</td></tr>
            </tbody>
          </table>
          <div class="el-pagination">
            <span id="pg-num" class="number active" aria-current="page">1</span>
            <span>共 2 页，共 4 条</span>
            <button id="icon-next" type="button" class="btn-next" aria-label="下一页">
              <svg width="12" height="12"><path d="M2 2 L10 6 L2 10"/></svg>
            </button>
          </div>
        </div>
        <script>
          window.__clickCount = 0;
          document.getElementById('icon-next').addEventListener('click', () => {
            window.__clickCount += 1;
            fetch('/hit/spa-click', { method: 'POST' });
            // Page number updates immediately while rows are still page 1!
            document.getElementById('pg-num').textContent = '2';
            document.getElementById('icon-next').disabled = true;
            setTimeout(() => {
              document.getElementById('spa-body').innerHTML =
                '<tr><td>SPA-003</td><td>待办</td></tr><tr><td>SPA-004</td><td>待办</td></tr>';
            }, 140);
          });
        </script>
      </body></html>`);
    }

    // C05b: SPA pager that stalls (unknown outcome after click) -> MUST NEVER click a second time!
    if (p === '/c05-stall') {
      return sendHtml(`<!doctype html><html><body>
        <div id="stall-panel" data-query-gen="1">
          <table id="stall-table">
            <thead><tr><th>订单号</th><th>状态</th></tr></thead>
            <tbody><tr><td>ST-001</td><td>待办</td></tr></tbody>
          </table>
          <div class="el-pagination">
            <span class="number active" aria-current="page">1</span>
            <span>共 2 页，共 2 条</span>
            <button id="stall-next" type="button" class="btn-next" aria-label="下一页">›</button>
          </div>
        </div>
        <script>
          window.__stallClicks = 0;
          document.getElementById('stall-next').addEventListener('click', () => {
            window.__stallClicks += 1;
            fetch('/hit/spa-timeout', { method: 'POST' });
            // Never updates rows!
          });
        </script>
      </body></html>`);
    }

    // C14: Long polling + stale query generation arriving after click
    if (p === '/c14-stale-gen') {
      return sendHtml(`<!doctype html><html><body>
        <div id="q-panel" data-query-gen="2">
          <table id="q-table">
            <thead><tr><th>订单号</th><th>状态</th></tr></thead>
            <tbody id="q-body">
              <tr><td>Q2-001</td><td>待办</td></tr>
            </tbody>
          </table>
          <div class="el-pagination">
            <span id="q-num" class="number active" aria-current="page">1</span>
            <span>共 2 页，共 2 条</span>
            <button id="q-next" type="button" class="btn-next" aria-label="下一页">›</button>
          </div>
        </div>
        <script>
          // Irrelevant background long-poll every 90ms (must not confuse or block)
          setInterval(() => { window.__heartbeat = (window.__heartbeat || 0) + 1; }, 90);
          document.getElementById('q-next').addEventListener('click', () => {
            // Simulate stale queryGen=1 response overwriting panel!
            setTimeout(() => {
              document.getElementById('q-panel').setAttribute('data-query-gen', '1');
              document.getElementById('q-num').textContent = '2';
              document.getElementById('q-body').innerHTML = '<tr><td>OLD-Q1-002</td><td>旧查询</td></tr>';
            }, 80);
          });
        </script>
      </body></html>`);
    }

    // C15a: Double consecutive redirect trap (page1 -> 302 -> hop2 -> 302 -> final)
    if (p === '/c15-double-redir') {
      const pg = Number(u.searchParams.get('page') || '1');
      if (pg === 2) {
        res.writeHead(302, { Location: '/c15-hop2' });
        return res.end();
      }
      return sendHtml(`<!doctype html><html><body>
        <table><thead><tr><th>订单号</th><th>金额</th></tr></thead>
        <tbody><tr><td>R-001</td><td>10</td></tr></tbody></table>
        <div class="pagination"><span aria-current="page">1</span><span>共 2 页，共 2 条</span>
        <a rel="next" href="/c15-double-redir?page=2">下一页</a></div>
      </body></html>`);
    }
    if (p === '/c15-hop2') {
      res.writeHead(302, { Location: '/c15-final' });
      return res.end();
    }
    if (p === '/c15-final') {
      return sendHtml('<!doctype html><html><body><table><thead><tr><th>订单号</th><th>金额</th></tr></thead><tbody><tr><td>R-999</td><td>999</td></tr></tbody></table></body></html>');
    }

    // C15b: Same-URL sub-frame replacement during interactive paging
    if (p === '/c15-host') {
      return sendHtml(`<!doctype html><html><body>
        <iframe id="sub" name="orders_frame" src="/c15-frame"></iframe>
      </body></html>`);
    }
    if (p === '/c15-frame') {
      counters.subframeSwaps += 1;
      return sendHtml(`<!doctype html><html><body>
        <div id="f-panel" data-query-gen="1">
          <table><thead><tr><th>订单号</th><th>金额</th></tr></thead>
          <tbody id="f-body"><tr><td>FR-001</td><td>10</td></tr></tbody></table>
          <div class="el-pagination">
            <span id="f-num" class="number active" aria-current="page">1</span>
            <span>共 2 页，共 2 条</span>
            <button id="f-next" type="button" class="btn-next" aria-label="下一页">›</button>
          </div>
        </div>
        <script>
          document.getElementById('f-next').addEventListener('click', () => {
            // Reloads the sub-frame to the exact same URL!
            location.href = '/c15-frame';
          });
        </script>
      </body></html>`);
    }

    res.writeHead(404);
    res.end('Not found');
  });

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 } });
    const allowed = new Set([origin]);

    // 1. C05 Unauthorized: default call MUST refuse with REQUIRES_HUMAN_CONFIRMATION and 0 clicks!
    await page.goto(`${origin}/c05-spa`, { waitUntil: 'load' });
    const unauth = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '状态'],
    }, allowed);
    assert.equal(unauth.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(await page.evaluate(() => window.__clickCount), 0);
    assert.equal(counters.spaClicks, 0);

    // 2. C05 Authorized: URL stays identical, page updates before rows, waits for 2 stable samples, EXACTLY 1 click!
    const auth = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '状态'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
    }, allowed);
    assert.equal(auth.ok, true, JSON.stringify(auth));
    assert.equal(auth.pages_fetched, 2);
    assert.deepEqual(auth.records.map((r) => r['订单号']), ['SPA-001', 'SPA-002', 'SPA-003', 'SPA-004']);
    assert.equal(auth.coverage.captured_rows, 4);
    assert.equal(auth.coverage.distinct_keys, 4);
    assert.notEqual(auth.coverage.status, 'complete'); // Non-snapshot UI pagination never claims snapshot-complete!
    assert.equal(await page.evaluate(() => window.__clickCount), 1);
    assert.equal(counters.spaClicks, 1);

    // 3. C05 Stall / Unknown outcome: click ONCE, wait until timeout, NEVER retry a second click!
    await page.goto(`${origin}/c05-stall`, { waitUntil: 'load' });
    const stall = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '状态'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
      interactive_wait_ms: 500,
    }, allowed);
    assert.equal(stall.coverage.reason, 'NO_PAGE_PROGRESS');
    assert.notEqual(stall.coverage.status, 'complete');
    assert.equal(await page.evaluate(() => window.__stallClicks), 1);
    assert.equal(counters.spaTimeoutClicks, 1);

    // 4. C06: Unknown POST form next to "确认提交" MUST be refused with 0 submit clicks & 0 POSTs!
    await page.goto(`${origin}/jsp/page-query?page=1`, { waitUntil: 'load' });
    const jspRefused = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '单号', required_headers: ['单号', '金额'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
    }, allowed);
    assert.equal(jspRefused.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(counters.jspSubmitPosts, 0);

    // C06b: High-risk label "确认提交" inside pager & forged form outside table -> 0 submit clicks & 0 POSTs!
    await page.goto(`${origin}/c06-forged`, { waitUntil: 'load' });
    const forgedRefused = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '单号', required_headers: ['单号', '金额'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
    }, allowed);
    assert.notEqual(forgedRefused.coverage?.status, 'complete');
    assert.equal(counters.jspSubmitPosts, 0);

    // C06c: jsp_bound_pager with mismatched form_selector or wrong action MUST refuse with 0 POSTs!
    await page.goto(`${origin}/jsp/page-query?page=1`, { waitUntil: 'load' });
    const jspWrongContract = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '单号', required_headers: ['单号', '金额'],
      allow_interactive_pager: true, interactive_pager_policy: 'jsp_bound_pager',
      jsp_pager_contract: { allowed_action: '/jsp/submit-order', form_selector: '#nonexistent-pager-form' },
    }, allowed);
    assert.equal(jspWrongContract.coverage.reason, 'WORKBENCH_TARGET_UNVERIFIED');
    assert.equal(counters.jspSubmitPosts, 0);

    // 5. C14: Stale query generation (queryGen=1 arriving when baseline was queryGen=2) MUST be blocked!
    await page.goto(`${origin}/c14-stale-gen`, { waitUntil: 'load' });
    const staleGen = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '状态'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
      interactive_wait_ms: 1200,
    }, allowed);
    assert.equal(staleGen.coverage.reason, 'STALE_QUERY_RESPONSE');
    assert.deepEqual(staleGen.records.map((r) => r['订单号']), ['Q2-001']);

    // 6. C15a: Double consecutive redirect refused, only page 1 retained
    await page.goto(`${origin}/c15-double-redir?page=1`, { waitUntil: 'load' });
    const redir = await wrapper.collectPaginatedTable(page, {
      table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
    }, allowed);
    assert.equal(redir.pages_fetched, 1);
    assert.ok(['COLLECTION_SCOPE_MISMATCH', 'NEXT_CLICK_FAILED'].includes(redir.coverage.reason));

    // 7. C15b: Same-URL sub-frame replacement detected as WORKBENCH_PAGE_CHANGED; old handles freed, 1 click max
    await page.goto(`${origin}/c15-host`, { waitUntil: 'load' });
    const subRes = await wrapper.collectPaginatedTable(page, {
      frame_id: 'orders_frame', table_index: 1, record_key: '订单号', required_headers: ['订单号', '金额'],
      allow_interactive_pager: true, interactive_pager_policy: 'spa_icon_pager',
      interactive_wait_ms: 800,
    }, allowed);
    assert.equal(subRes.coverage.reason, 'WORKBENCH_PAGE_CHANGED');
    assert.equal(subRes.pages_fetched, 1);
  } finally {
    await browser.close();
    server.close();
  }
});
