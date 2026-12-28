'use strict';

/**
 * B-3 legacy system compatibility fixtures (B10, B11, B12).
 *
 * - B10: Two-level same-origin iframe, frameset, open Shadow Root rebuild, cross-origin frame boundary (0 actions).
 * - B11: Nested layout table wrapping data table, pure-<td> header with explicit expectedHeaders vs unconfirmed first-row real data (never drop row 1), multi-level duplicate leaf headers ("本期 / 金额", "累计 / 金额") vs unresolvable duplicate headers.
 * - B12: UTF-8, valid GBK/GB18030 raw bytes with matching Content-Type, wrong charset declaration, corrupted bytes, pre-decoded string without raw bytes.
 */

const assert = require('node:assert/strict');
const http = require('node:http');
const path = require('node:path');
const test = require('node:test');

const wrapper = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
const {
  observeElementEvidenceDom,
} = require('../../jiuwenswarm/channels/desktop/electron/workbench_element_evidence.cjs');

const PLAYWRIGHT_DIR = process.env.SWARM_TEST_MODULES;
const CHROMIUM_EXE = process.env.WORKPAL_TEST_CHROMIUM || process.env.SWARM_TEST_BROWSER;

function loadPlaywright() {
  if (!PLAYWRIGHT_DIR) return null;
  return require(path.resolve(PLAYWRIGHT_DIR, 'playwright'));
}

async function startMultiOriginServers(routesA, routesB) {
  const make = (routes) =>
    http.createServer((req, res) => {
      const urlPath = (req.url || '/').split('?')[0];
      const entry = routes[urlPath];
      if (entry === undefined) {
        res.writeHead(404);
        res.end('Not found');
        return;
      }
      if (typeof entry === 'function') {
        entry(req, res);
        return;
      }
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(entry);
    });
  const sA = make(routesA);
  const sB = make(routesB);
  await new Promise((r) => sA.listen(0, '127.0.0.1', r));
  await new Promise((r) => sB.listen(0, '127.0.0.1', r));
  return {
    serverA: sA,
    serverB: sB,
    originA: `http://127.0.0.1:${sA.address().port}`,
    originB: `http://127.0.0.1:${sB.address().port}`,
  };
}

test('B12 charset decoding: UTF-8, valid GBK/GB18030, wrong declaration, corrupt bytes, and decoded string guard', () => {
  assert.equal(typeof wrapper.parseSnapshotJson, 'function', 'parseSnapshotJson must be exported for B12 verification');

  // 1. Standard UTF-8 bytes
  const utf8Json = Buffer.from(JSON.stringify({ items: [{ 订单号: 'ORD-001', 部门: '财务部' }] }), 'utf8');
  const parsedUtf8 = wrapper.parseSnapshotJson(utf8Json, { contentType: 'application/json; charset=utf-8' });
  assert.equal(parsedUtf8.items[0]['订单号'], 'ORD-001');
  assert.equal(parsedUtf8.items[0]['部门'], '财务部');

  // 2. Valid GBK / GB18030 raw bytes for {"items":[{"订单":"ORD-002"}]}
  // GBK/GB18030 bytes for "订单" = 0xB6 0xA9 0xB5 0xA5
  const gbkBytes = Buffer.concat([
    Buffer.from('{"items":[{"', 'ascii'),
    Buffer.from([0xb6, 0xa9, 0xb5, 0xa5]),
    Buffer.from('":"ORD-002"}]}', 'ascii'),
  ]);
  const parsedGbk = wrapper.parseSnapshotJson(gbkBytes, { contentType: 'application/json; charset=gbk' });
  assert.deepEqual(parsedGbk, { items: [{ 订单: 'ORD-002' }] });
  const parsedGb18030 = wrapper.parseSnapshotJson(gbkBytes, { contentType: 'application/json; charset=gb18030' });
  assert.deepEqual(parsedGb18030, { items: [{ 订单: 'ORD-002' }] });

  // 3. Wrong declaration: GBK bytes declared as UTF-8 (or undeclared) MUST fail (never guess/auto-probe!)
  assert.throws(() => wrapper.parseSnapshotJson(gbkBytes, { contentType: 'application/json; charset=utf-8' }));
  assert.throws(() => wrapper.parseSnapshotJson(gbkBytes, { contentType: 'application/json' }));

  // 4. Conflicting charset declarations MUST fail
  assert.throws(() => wrapper.parseSnapshotJson(gbkBytes, { contentType: 'application/json; charset=utf-8; charset=gbk' }));

  // 5. Unsupported charset declaration MUST fail
  assert.throws(() => wrapper.parseSnapshotJson(utf8Json, { contentType: 'application/json; charset=iso-8859-1' }));

  // 6. Corrupted GBK bytes (dangling lead byte 0xB6 before quote) MUST fail
  const corruptGbk = Buffer.concat([
    Buffer.from('{"items":[{"', 'ascii'),
    Buffer.from([0xb6]),
    Buffer.from('":"ORD-003"}]}', 'ascii'),
  ]);
  assert.throws(() => wrapper.parseSnapshotJson(corruptGbk, { contentType: 'application/json; charset=gbk' }));

  // 7. Already-decoded string with non-UTF-8 declaration or replacement char U+FFFD MUST fail (cannot recover)
  assert.throws(() => wrapper.parseSnapshotJson('{"订单":"ORD-004"}', { contentType: 'application/json; charset=gbk' }));
  assert.throws(() => wrapper.parseSnapshotJson('{"\uFFFD\uFFFD":"ORD-004"}', { contentType: 'application/json; charset=utf-8' }));
});

test('B10 & B11 in real Chromium Playwright: nested frames, frameset, open/closed shadow, nested & multi-header tables', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();
  let originBRef = '';
  const routesA = {
    '/b10-nested.html': () => {}, // filled after serverB starts
    '/b10-mid.html': `<!doctype html><html><body style="margin:0"><iframe id="inner-f" name="inner_f" src="/b10-leaf.html" width="320" height="120" style="border:0"></iframe></body></html>`,
    '/b10-leaf.html': `<!doctype html><html><body style="margin:0"><a id="deep-link" href="/b10-target.html" style="display:inline-block;padding:8px">进入明细</a></body></html>`,
    '/b10-target.html': `<!doctype html><html><body><h1>明细页已打开</h1></body></html>`,
    '/b10-frameset.html': `<!doctype html><html><frameset cols="40%,60%"><frame name="nav_f" src="/b10-leaf.html"><frame name="body_f" src="/b10-target.html"></frameset></html>`,
    '/b10-shadow.html': `<!doctype html><html><body>
      <div id="open-host"></div>
      <div id="closed-host"></div>
      <script>
        const oh = document.getElementById('open-host');
        const osr = oh.attachShadow({ mode: 'open' });
        osr.innerHTML = '<button id="open-btn" aria-label="下一页">下一页</button>';
        const ch = document.getElementById('closed-host');
        const csr = ch.attachShadow({ mode: 'closed' });
        csr.innerHTML = '<button id="closed-btn" aria-label="下一页">下一页</button>';
      </script>
    </body></html>`,
    '/b11-tables.html': `<!doctype html><html><body>
      <!-- 1. Nested layout table wrapping a real data table -->
      <section id="case-nested">
        <table id="outer-layout">
          <tbody>
            <tr><td>外层布局导航</td><td>
              <table id="inner-data">
                <thead><tr><th>订单号</th><th>状态</th></tr></thead>
                <tbody>
                  <tr><td>ORD-101</td><td>已审核</td></tr>
                  <tr><td>ORD-102</td><td>待提交</td></tr>
                </tbody>
              </table>
            </td></tr>
          </tbody>
        </table>
      </section>
    </body></html>`,
    '/b11-td-header.html': `<!doctype html><html><body>
      <table id="td-only">
        <tbody>
          <tr><td><b>申请编号</b></td><td><b>金额</b></td></tr>
          <tr><td>APP-001</td><td>120.00</td></tr>
          <tr><td>APP-002</td><td>240.00</td></tr>
        </tbody>
      </table>
    </body></html>`,
    '/b11-first-row-data.html': `<!doctype html><html><body>
      <table id="no-header-data">
        <tbody>
          <tr><td>APP-001</td><td>120.00</td></tr>
          <tr><td>APP-002</td><td>240.00</td></tr>
        </tbody>
      </table>
    </body></html>`,
    '/b11-multi-header.html': `<!doctype html><html><body>
      <table id="multi-hdr">
        <thead>
          <tr><th rowspan="2">部门</th><th colspan="2">本期</th><th colspan="2">累计</th></tr>
          <tr><th>金额</th><th>笔数</th><th>金额</th><th>笔数</th></tr>
        </thead>
        <tbody>
          <tr><td>财务部</td><td>100</td><td>2</td><td>500</td><td>9</td></tr>
        </tbody>
      </table>
    </body></html>`,
    '/b11-ambig-header.html': `<!doctype html><html><body>
      <table id="ambig-hdr">
        <thead>
          <tr><th>部门</th><th>金额</th><th>金额</th></tr>
        </thead>
        <tbody>
          <tr><td>财务部</td><td>100</td><td>200</td></tr>
        </tbody>
      </table>
    </body></html>`,
    '/b12-gbk-page.html': `<!doctype html><html><body><script>fetch('/b12-gbk-api.json');</script></body></html>`,
    '/b12-gbk-api.json': (_req, res) => {
      const payload = Buffer.concat([
        Buffer.from('{"items":[{"', 'ascii'),
        Buffer.from([0xb6, 0xa9, 0xb5, 0xa5]),
        Buffer.from('":"ORD-GBK-1"}]}', 'ascii'),
      ]);
      res.writeHead(200, { 'Content-Type': 'application/json; charset=gbk' });
      res.end(payload);
    },
  };
  const routesB = {
    '/cross-leaf.html': `<!doctype html><html><body><a id="cross-link" href="/cross-next.html">跨域链接</a></body></html>`,
    '/cross-next.html': `<!doctype html><html><body><h1>Cross</h1></body></html>`,
  };
  const { serverA, serverB, originA, originB } = await startMultiOriginServers(routesA, routesB);
  originBRef = originB;
  routesA['/b10-nested.html'] = (_req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(`<!doctype html><html><body style="margin:0">
      <iframe id="mid-f" name="mid_f" src="/b10-mid.html" width="360" height="140" style="border:0"></iframe>
      <iframe id="cross-f" name="cross_f" src="${originBRef}/cross-leaf.html" width="200" height="80" style="border:0"></iframe>
    </body></html>`);
  };

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 } });
    const allowedA = new Set([originA]);

    // B10-1: Two-level same-origin iframe click succeeds; cross-origin frame is strictly refused (0 actions)!
    await page.goto(`${originA}/b10-nested.html`, { waitUntil: 'networkidle' });
    const { sameOrigin, crossOriginCount } = wrapper.listSameOriginFrames(page, allowedA);
    assert.equal(crossOriginCount, 1);
    const deepFrame = sameOrigin.find((f) => f.name === 'inner_f');
    assert.ok(deepFrame, 'must discover 2-level same-origin frame inner_f');

    const crossClick = await wrapper.clickInSameOriginFrame(page, 'cross_f', '#cross-link', allowedA);
    assert.equal(crossClick.error, 'WORKBENCH_FRAME_OUTSIDE_SCOPE');

    const deepClick = await wrapper.clickInSameOriginFrame(page, deepFrame.frame_id, '#deep-link', allowedA);
    assert.equal(deepClick.ok, true, JSON.stringify(deepClick));
    assert.ok(deepClick.url.endsWith('/b10-target.html'));

    // B10-2: Frameset click works on authorized frame
    await page.goto(`${originA}/b10-frameset.html`, { waitUntil: 'networkidle' });
    const fsFrames = wrapper.listSameOriginFrames(page, allowedA).sameOrigin;
    const navFrame = fsFrames.find((f) => f.name === 'nav_f');
    assert.ok(navFrame);
    const fsClick = await wrapper.clickInSameOriginFrame(page, navFrame.frame_id, '#deep-link', allowedA);
    assert.equal(fsClick.ok, true, JSON.stringify(fsClick));

    // B10-3: Open Shadow Root discovered, closed Shadow Root never penetrated, host rebuild invalidates!
    await page.goto(`${originA}/b10-shadow.html`, { waitUntil: 'load' });
    const sh1 = await page.evaluate(observeElementEvidenceDom, {
      purpose: 'pagination.next',
      expectedOrigin: originA,
      generation: 1,
      includeOpenShadow: true,
    });
    assert.deepEqual(sh1.candidates.map((c) => c.domId), ['open-btn']); // closed-btn NEVER penetrated!
    // Rebuild open host -> stale generation rejected
    await page.evaluate(() => {
      const old = document.getElementById('open-host');
      const rep = document.createElement('div');
      rep.id = 'open-host';
      old.replaceWith(rep);
    });
    const shStale = await page.evaluate(observeElementEvidenceDom, {
      purpose: 'pagination.next',
      expectedOrigin: originA,
      generation: 2,
      expectedGeneration: 1,
      includeOpenShadow: true,
    });
    assert.equal(shStale.ok, false);
    assert.equal(shStale.status, 'stale_generation');

    // B11-1: Nested layout table wrapping a real data table -> extracts ONLY inner data rows cleanly!
    await page.goto(`${originA}/b11-tables.html`, { waitUntil: 'load' });
    const nestedRes = await page.evaluate(wrapper.extractVisibleTable, {
      index: 1,
      expectedHeaders: ['订单号', '状态'],
      requireUniqueTable: true,
    });
    assert.ok(!nestedRes.error, JSON.stringify(nestedRes));
    assert.deepEqual(nestedRes.columns, ['订单号', '状态']);
    assert.deepEqual(nestedRes.records, [
      { 订单号: 'ORD-101', 状态: '已审核' },
      { 订单号: 'ORD-102', 状态: '待提交' },
    ]);

    // B11-2: Pure-<td> header with explicit expectedHeaders succeeds; WITHOUT expectedHeaders refuses so row 1 is never silently dropped!
    await page.goto(`${originA}/b11-td-header.html`, { waitUntil: 'load' });
    const tdBound = await page.evaluate(wrapper.extractVisibleTable, {
      index: 1,
      expectedHeaders: ['申请编号', '金额'],
      requireUniqueTable: true,
    });
    assert.ok(!tdBound.error, JSON.stringify(tdBound));
    assert.deepEqual(tdBound.columns, ['申请编号', '金额']);
    assert.equal(tdBound.records.length, 2);
    assert.equal(tdBound.records[0]['申请编号'], 'APP-001');

    await page.goto(`${originA}/b11-first-row-data.html`, { waitUntil: 'load' });
    const unconfirmedFirstRow = await page.evaluate(wrapper.extractVisibleTable, {
      index: 1,
      expectedHeaders: [],
      requireUniqueTable: true,
    });
    assert.ok(unconfirmedFirstRow.error, 'first row real data without thead/th/expectedHeaders must NOT silently drop row 1');

    // B11-3: Multi-level merged header with duplicate leaf names ("金额") preserves parent path ("本期 / 金额", "累计 / 金额")
    await page.goto(`${originA}/b11-multi-header.html`, { waitUntil: 'load' });
    const multiHdr = await page.evaluate(wrapper.extractVisibleTable, {
      index: 1,
      expectedHeaders: [],
      requireUniqueTable: true,
    });
    assert.ok(!multiHdr.error, JSON.stringify(multiHdr));
    assert.deepEqual(multiHdr.columns, ['部门', '本期 / 金额', '本期 / 笔数', '累计 / 金额', '累计 / 笔数']);
    assert.deepEqual(multiHdr.records, [
      { 部门: '财务部', '本期 / 金额': '100', '本期 / 笔数': '2', '累计 / 金额': '500', '累计 / 笔数': '9' },
    ]);

    // B11-4: Unresolvable duplicate leaf headers in single row MUST be rejected (ambiguous never computed!)
    await page.goto(`${originA}/b11-ambig-header.html`, { waitUntil: 'load' });
    const ambigHdr = await page.evaluate(wrapper.extractVisibleTable, {
      index: 1,
      expectedHeaders: [],
      requireUniqueTable: true,
    });
    assert.equal(ambigHdr.error, 'TABLE_HEADERS_UNSUPPORTED');

    // B12 live network ring collector: raw GBK response observed via Chromium preserves Chinese keys cleanly!
    const ring = wrapper.createNetworkRingCollector(allowedA);
    ring.attachPage(page, 'tab_b12');
    await page.goto(`${originA}/b12-gbk-page.html`, { waitUntil: 'networkidle' });
    await page.waitForTimeout(150);
    const apis = ring.listApis('tab_b12');
    const gbkApi = apis.find((a) => String(a.urlPath || '').includes('/b12-gbk-api.json'));
    assert.ok(gbkApi, 'network ring collector must capture raw GBK JSON response');
    const gbkEntry = ring.getApiRecord('tab_b12', gbkApi.reqId);
    assert.deepEqual(gbkEntry.data, { items: [{ 订单: 'ORD-GBK-1' }] });
    assert.ok(gbkEntry.sizeBytes > 0);
    // Direct page.request.get() path returns raw wire bytes -> decoded strictly to identical Chinese keys!
    const directResp = await page.request.get(`${originA}/b12-gbk-api.json`);
    const directParsed = wrapper.parseSnapshotJson(await directResp.body(), {
      contentType: directResp.headers()['content-type'],
    });
    assert.deepEqual(directParsed, gbkEntry.data);
  } finally {
    await browser.close();
    serverA.close();
    serverB.close();
  }
});
