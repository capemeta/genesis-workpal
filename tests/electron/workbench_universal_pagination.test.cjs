'use strict';

/**
 * Universal JSP / Legacy / SPA Pagination tests covering:
 * - Layer 1: Self-proving sibling pager contract (multi-param JSP `?1=1&conditionvalue=0&...&page=2`,
 *            arbitrary non-standard param names like `x=2` / `p=2` / `pn=2` / `curPage=2`,
 *            0-based, offset, path-based `/list/2`, GBK raw percent-encoding, param order invariance).
 * - Layer 2: Single-link fallback (expanded param whitelist + safe initial scope adoption + form corroboration).
 * - Layer 3: Host-authorized `auto_safe` interactive pagination (`javascript:goPage(2)`, same-path JSP query POST form)
 *            while strictly blocking high-risk scripts, different-path POST forms, and native dialogs.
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

test('Layer 1 & Layer 2 pure matcher: JSP 1=1, multi-filter POST, arbitrary param names, 0-based, offset, path, GBK & safety blocks', () => {
  const origin = 'https://poc.remoteinquest.com:9443';
  const allowed = new Set([origin]);

  // 1. Exact user JSP case 1: unparameterized page 1 -> ?1=1&page=2 -> ?1=1&page=3 (both with & without siblings)
  const jspBase = `${origin}/cloudvideo/admin/cloudvideoappointlist`;
  const state1 = {};
  const m1 = wrapper.matchPageTransition(jspBase, `${jspBase}?1=1&page=2`, 1, state1, {
    pageSize: 10, allowedOrigins: allowed,
  });
  assert.ok(m1, 'single-link ?1=1&page=2 must pass on page 1');
  assert.equal(m1.key, 'page');
  state1.contract = m1.contract;
  state1.scope = m1.scope;
  const m2 = wrapper.matchPageTransition(`${jspBase}?1=1&page=2`, `${jspBase}?1=1&page=3`, 2, state1, {
    pageSize: 10, allowedOrigins: allowed,
  });
  assert.ok(m2, 'locked contract must accept page 3');

  // 2. Exact user JSP case 2: POST search page 1 -> multi-filter pager ?1=1&conditionvalue=0&mattermname=...&districtmid=-1&mattertypeid=-1&page=2
  const multiBase = `${origin}/cloudvideo/admin/cloudvideoappointeviewedlist`;
  const qPrefix = '1=1&conditionvalue=0&mattermname=%E5%8D%95%E4%BD%8D%E5%8F%82%E4%BF%9D%E7%99%BB%E8%AE%B0&districtmid=-1&mattertypeid=-1';
  const multiSiblings = [
    { page: 1, href: `${multiBase}?${qPrefix}&page=1` },
    { page: 2, href: `${multiBase}?${qPrefix}&page=2` },
    { page: 3, href: `${multiBase}?${qPrefix}&page=3` },
  ];
  const state2 = {};
  const mp1 = wrapper.matchPageTransition(multiBase, `${multiBase}?${qPrefix}&page=2`, 1, state2, {
    siblingLinks: multiSiblings,
    queryFormValues: { conditionvalue: ['0'], mattermname: ['单位参保登记'], districtmid: ['-1'], mattertypeid: ['-1'] },
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.ok(mp1);
  assert.equal(mp1.tier, 'sibling_inferred');
  assert.equal(mp1.key, 'page');
  state2.contract = mp1.contract;
  state2.scope = mp1.scope;
  // Param reordering on page 3 still matches locked scope!
  const mp2 = wrapper.matchPageTransition(
    `${multiBase}?${qPrefix}&page=2`,
    `${multiBase}?page=3&mattertypeid=-1&districtmid=-1&mattermname=%E5%8D%95%E4%BD%8D%E5%8F%82%E4%BF%9D%E7%99%BB%E8%AE%B0&conditionvalue=0&1=1`,
    2,
    state2,
    { pageSize: 10, allowedOrigins: allowed },
  );
  assert.ok(mp2, 'param order differences must not falsely break locked scope');
  // Silent filter drift on page 3 MUST be blocked!
  const mpDrift = wrapper.matchPageTransition(
    `${multiBase}?${qPrefix}&page=2`,
    `${multiBase}?1=1&conditionvalue=0&mattermname=%E5%8D%95%E4%BD%8D%E5%8F%82%E4%BF%9D%E7%99%BB%E8%AE%B0&districtmid=360702&mattertypeid=-1&page=3`,
    2,
    state2,
    { pageSize: 10, allowedOrigins: allowed },
  );
  assert.equal(mpDrift, null, 'filter drift on page 3 must be blocked');

  // 3. Form conflict on page 1 -> page 2 MUST be blocked!
  const mpConflict = wrapper.matchPageTransition(multiBase, `${multiBase}?${qPrefix}&page=2`, 1, {}, {
    siblingLinks: multiSiblings,
    queryFormValues: { districtmid: ['360702'] },
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.equal(mpConflict, null, 'conflicting visible form value must block adoption');

  // 4. Completely arbitrary non-standard param name (`x=2` / `c=2`) inferred by Layer 1 siblings!
  const customBase = `${origin}/legacy/orders`;
  const customSiblings = [
    { page: 1, href: `${customBase}?dept=A&x=1` },
    { page: 2, href: `${customBase}?dept=A&x=2` },
    { page: 3, href: `${customBase}?dept=A&x=3` },
  ];
  const mc = wrapper.matchPageTransition(customBase, `${customBase}?dept=A&x=2`, 1, {}, {
    siblingLinks: customSiblings,
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.ok(mc);
  assert.equal(mc.key, 'x');
  assert.equal(mc.contract.kind, 'query_1based');

  // 5. Expanded Layer 2 single-link aliases: `p=2`, `pn=2`, `curPage=2`, `pager.offset=10`
  assert.equal(wrapper.pageTransition(`${customBase}?p=1`, `${customBase}?p=2`, 1, ''), 'p');
  assert.equal(wrapper.pageTransition(`${customBase}`, `${customBase}?pn=2`, 1, ''), 'pn');
  assert.equal(wrapper.pageTransition(`${customBase}`, `${customBase}?curPage=2`, 1, ''), 'curPage');
  const mOff = wrapper.matchPageTransition(`${customBase}?pager.offset=0`, `${customBase}?pager.offset=10`, 1, {}, {
    pageSize: 10, allowedOrigins: allowed,
  });
  assert.ok(mOff);
  assert.equal(mOff.contract.kind, 'query_offset');
  assert.equal(mOff.key, 'pager.offset');

  // 6. 0-based progression inferred by siblings (?p=0 -> ?p=1 -> ?p=2)
  const mZero = wrapper.matchPageTransition(`${customBase}`, `${customBase}?p=1`, 1, {}, {
    siblingLinks: [
      { page: 1, href: `${customBase}?p=0` },
      { page: 2, href: `${customBase}?p=1` },
      { page: 3, href: `${customBase}?p=2` },
    ],
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.ok(mZero);
  assert.equal(mZero.contract.kind, 'query_0based');

  // 7. Path-based pagination (/list -> /list/2 -> /list/3 and /list_2.html -> /list_3.html)
  const pathState = {};
  const mPath1 = wrapper.matchPageTransition(`${origin}/orders`, `${origin}/orders/2`, 1, pathState, {
    siblingLinks: [
      { page: 1, href: `${origin}/orders/1` },
      { page: 2, href: `${origin}/orders/2` },
      { page: 3, href: `${origin}/orders/3` },
    ],
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.ok(mPath1);
  assert.equal(mPath1.contract.kind, 'path_1based');
  assert.equal(
    wrapper.canonicalResourcePath(`${origin}/orders`, mPath1.contract),
    wrapper.canonicalResourcePath(`${origin}/orders/2`, mPath1.contract),
  );
  pathState.contract = mPath1.contract;
  pathState.scope = mPath1.scope;
  assert.ok(wrapper.matchPageTransition(`${origin}/orders/2`, `${origin}/orders/3`, 2, pathState, { allowedOrigins: allowed }));
  assert.equal(wrapper.matchPageTransition(`${origin}/orders/2`, `${origin}/other/3`, 2, pathState, { allowedOrigins: allowed }), null);

  // 8. GBK raw percent-encoded Chinese params preserved byte-for-byte (rejecting mutated GBK bytes!)
  const gbkState = {};
  const gbkSiblings = [
    { page: 2, href: `${customBase}?kw=%B5%A5%CE%BB&page=2` },
    { page: 3, href: `${customBase}?kw=%B5%A5%CE%BB&page=3` },
  ];
  const mGbk1 = wrapper.matchPageTransition(customBase, `${customBase}?kw=%B5%A5%CE%BB&page=2`, 1, gbkState, {
    siblingLinks: gbkSiblings,
    queryFormValues: { kw: ['单位'] },
    pageSize: 10,
    allowedOrigins: allowed,
  });
  assert.ok(mGbk1, 'GBK sibling-proven query params must succeed');
  gbkState.contract = mGbk1.contract;
  gbkState.scope = mGbk1.scope;
  assert.ok(wrapper.matchPageTransition(`${customBase}?kw=%B5%A5%CE%BB&page=2`, `${customBase}?kw=%B5%A5%CE%BB&page=3`, 2, gbkState, { allowedOrigins: allowed }));
  assert.equal(
    wrapper.matchPageTransition(`${customBase}?kw=%B5%A5%CE%BB&page=2`, `${customBase}?kw=%B8%F6%C8%CB&page=3`, 2, gbkState, { allowedOrigins: allowed }),
    null,
    'mutated GBK bytes of equal length must be rejected',
  );

  // 9. High-risk param names MUST ALWAYS be blocked (even with sibling links!)
  for (const dangerous of ['delete', 'approve', 'action', 'op', 'redirect']) {
    const bad = wrapper.matchPageTransition(customBase, `${customBase}?${dangerous}=2`, 1, {}, {
      siblingLinks: [
        { page: 2, href: `${customBase}?${dangerous}=2` },
        { page: 3, href: `${customBase}?${dangerous}=3` },
      ],
      pageSize: 10,
      allowedOrigins: allowed,
    });
    assert.equal(bad, null, `dangerous key "${dangerous}" must never be accepted as pagination`);
  }

  // 10. Single-link (no siblings) uncorroborated arbitrary filter MUST be blocked
  const mUncorr = wrapper.matchPageTransition(customBase, `${customBase}?secretFilter=injected&page=2`, 1, {}, {
    pageSize: 10, allowedOrigins: allowed,
  });
  assert.equal(mUncorr, null, 'uncorroborated arbitrary filter without siblings or form match must be blocked');

  // 11. Trailing-slash path pagination (/slash-orders/ -> /slash-orders/2 -> /slash-orders/3)
  const slashBase = 'https://poc.example.test/slash-orders/';
  const slashSiblings = [
    { page: 2, href: 'https://poc.example.test/slash-orders/2' },
    { page: 3, href: 'https://poc.example.test/slash-orders/3' },
  ];
  const mSlash1 = wrapper.matchPageTransition(slashBase, 'https://poc.example.test/slash-orders/2', 1, {}, {
    siblingLinks: slashSiblings, pageSize: 10, allowedOrigins: allowed,
  });
  assert.ok(mSlash1 && mSlash1.contract.kind === 'path_1based');
  assert.equal(
    wrapper.canonicalResourcePath(slashBase, mSlash1.contract),
    wrapper.canonicalResourcePath('https://poc.example.test/slash-orders/2', mSlash1.contract),
  );
  const slashState = { contract: mSlash1.contract, scope: mSlash1.scope, tier: mSlash1.tier };
  assert.ok(wrapper.matchPageTransition('https://poc.example.test/slash-orders/2', 'https://poc.example.test/slash-orders/3', 2, slashState, { allowedOrigins: allowed }));
  // Single-link trailing-slash fallback (no siblings)
  assert.ok(wrapper.matchPageTransition(slashBase, 'https://poc.example.test/slash-orders/2', 1, {}, { pageSize: 10, allowedOrigins: allowed }));

  // 12. Percent-encoding hex case (%e5 vs %E5) and '+' vs '%20' normalization
  const mNorm = wrapper.matchPageTransition(
    `${customBase}?q=a+b&kw=%e5%8d%95&page=1`,
    `${customBase}?q=a%20b&kw=%E5%8D%95&page=2`,
    1,
    {},
    { pageSize: 10, allowedOrigins: allowed },
  );
  assert.ok(mNorm && mNorm.key === 'page');
});

test('Layer 1 + Layer 2 + Layer 3 end-to-end in real Chromium Playwright', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();
  const counters = { dangerPosts: 0, dangerDeletes: 0, jsQueryPosts: 0, dangerClicks: 0 };

  const renderRows = (prefix, page, perPage = 2) => {
    const start = (page - 1) * perPage + 1;
    return Array.from({ length: perPage }, (_, i) => {
      const idx = start + i;
      return `<tr><td>${idx}</td><td>${prefix}-${idx}</td><td>章贡区</td></tr>`;
    }).join('');
  };

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };

    if (p === '/danger-submit') {
      counters.dangerPosts += 1;
      return sendHtml('<!doctype html><html><body><h1>DANGER</h1></body></html>');
    }
    if (p === '/api/danger-item' && req.method === 'DELETE') {
      counters.dangerDeletes += 1;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end('{"deleted":true}');
    }

    // 1. Exact user JSP scenario: page 1 has NO query string; pager uses ?1=1&conditionvalue=0&mattermname=...&districtmid=-1&mattertypeid=-1&page=N inside a wrapper <form>
    if (p === '/cloudvideo/admin/cloudvideoappointeviewedlist') {
      const pg = Number(u.searchParams.get('page') || '1');
      const qs = '1=1&conditionvalue=0&mattermname=%E5%8D%95%E4%BD%8D%E5%8F%82%E4%BF%9D%E7%99%BB%E8%AE%B0&districtmid=-1&mattertypeid=-1';
      return sendHtml(`<!doctype html><html><body>
        <form id="searchForm" action="/cloudvideo/admin/cloudvideoappointeviewedlist" method="post">
          <input name="conditionvalue" value="0" />
          <input name="mattermname" value="单位参保登记" />
          <select name="districtmid"><option value="-1" selected>全部区县</option></select>
          <select name="mattertypeid"><option value="-1" selected>全部类型</option></select>
          <table>
            <thead><tr><th>序号</th><th>事项编号</th><th>所在区县</th></tr></thead>
            <tbody>${renderRows('CV', pg, 2)}</tbody>
          </table>
          <div class="pagination">
            <span>共 3 页，共 6 条</span>
            ${[1, 2, 3].map(n => n === pg
              ? `<span class="active" aria-current="page">${n}</span>`
              : `<a href="?${qs}&page=${n}">${n}</a>`).join(' ')}
            ${pg < 3 ? `<a href="?${qs}&page=${pg + 1}">下一页</a>` : ''}
          </div>
        </form>
      </body></html>`);
    }

    // 2. Non-standard arbitrary param name (?x=2) + path-based pagination (/path-orders -> /path-orders/2 -> /path-orders/3)
    if (p === '/custom-param') {
      const pg = Number(u.searchParams.get('x') || '1');
      return sendHtml(`<!doctype html><html><body>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('XP', pg, 2)}</tbody>
        </table>
        <div class="pagination">
          <span>共 3 页，共 6 条</span>
          ${[1, 2, 3].map(n => n === pg
            ? `<span class="current" aria-current="page">${n}</span>`
            : `<a href="?1=1&x=${n}">${n}</a>`).join(' ')}
          ${pg < 3 ? `<a href="?1=1&x=${pg + 1}">下页</a>` : ''}
        </div>
      </body></html>`);
    }

    if (p === '/path-orders' || /^\/path-orders\/[123]$/.test(p)) {
      const pg = p === '/path-orders' ? 1 : Number(p.split('/').pop());
      return sendHtml(`<!doctype html><html><body>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('PATH', pg, 2)}</tbody>
        </table>
        <div class="pagination">
          <span>共 3 页，共 6 条</span>
          ${[1, 2, 3].map(n => n === pg
            ? `<span class="active" aria-current="page">${n}</span>`
            : `<a href="/path-orders/${n}">${n}</a>`).join(' ')}
          ${pg < 3 ? `<a href="/path-orders/${pg + 1}">下一页</a>` : ''}
        </div>
      </body></html>`);
    }

    // 3. Layer 3: Classic JSP `javascript:goPage(N)` submitting a same-path read-only POST search form
    if (p === '/jsp-js-list') {
      if (req.method === 'POST') {
        counters.jsQueryPosts += 1;
        let body = '';
        req.on('data', (chunk) => { body += chunk; });
        req.on('end', () => {
          const params = new URLSearchParams(body);
          const pg = Number(params.get('pageNo') || '1');
          sendHtml(renderJsJspPage(pg));
        });
        return;
      }
      return sendHtml(renderJsJspPage(1));
    }

    // 4. Layer 3 negative: high-risk JS script (`deleteAll`) & different-path POST form MUST be blocked under auto_safe!
    if (p === '/jsp-js-danger') {
      return sendHtml(`<!doctype html><html><body>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('DNG', 1, 2)}</tbody>
        </table>
        <div class="pagination">
          <span class="active" aria-current="page">1</span>
          <span>共 2 页，共 4 条</span>
          <a href="javascript:deleteAll(2)" onclick="window.__dangerClicked = true">下一页</a>
        </div>
      </body></html>`);
    }

    if (p === '/jsp-form-danger') {
      return sendHtml(`<!doctype html><html><body>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('FDNG', 1, 2)}</tbody>
        </table>
        <div class="pagination">
          <span class="active" aria-current="page">1</span>
          <span>共 2 页，共 4 条</span>
          <form method="post" action="/danger-submit">
            <button type="submit">下一页</button>
          </form>
        </div>
      </body></html>`);
    }

    // 5. Layer 3 runtime CDP guard: pager link OUTSIDE a dangerous <form action="/danger-submit">
    if (p === '/jsp-outside-form-danger') {
      return sendHtml(`<!doctype html><html><body>
        <form id="outsideDanger" method="post" action="/danger-submit">
          <input type="hidden" name="page" value="2" />
        </form>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('OFD', 1, 2)}</tbody>
        </table>
        <div class="pagination">
          <span class="active" aria-current="page">1</span>
          <span>共 2 页，共 4 条</span>
          <a href="javascript:goPage(2)">下一页</a>
        </div>
        <script>
          function goPage(n) { document.getElementById('outsideDanger').submit(); }
        </script>
      </body></html>`);
    }

    // 6. Layer 3 runtime CDP guard: pager link issuing a hidden DELETE fetch
    if (p === '/jsp-delete-fetch-danger') {
      return sendHtml(`<!doctype html><html><body>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('DFD', 1, 2)}</tbody>
        </table>
        <div class="pagination">
          <span class="active" aria-current="page">1</span>
          <span>共 2 页，共 4 条</span>
          <a href="javascript:goPage(2)">下一页</a>
        </div>
        <script>
          function goPage(n) { fetch('/api/danger-item', { method: 'DELETE' }).catch(() => {}); }
        </script>
      </body></html>`);
    }

    // 7. Form-less search toolbar + custom-class numeric-only JSP pager (no "下一页" label)
    if (p === '/custom-numeric-pager') {
      const pg = Number(u.searchParams.get('p') || '1');
      return sendHtml(`<!doctype html><html><body>
        <div class="search-bar">
          <input name="status" value="open" />
        </div>
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('NUM', pg, 2)}</tbody>
        </table>
        <div class="turnPage">
          <span>第 ${pg} 页 共 3 页，共 6 条</span>
          ${[1, 2, 3].map(n => n === pg
            ? `<span class="cur">${n}</span>`
            : `<a href="?status=open&p=${n}">${n}</a>`).join(' ')}
        </div>
      </body></html>`);
    }

    res.writeHead(404);
    res.end('Not found');
  });

  function renderJsJspPage(pg) {
    return `<!doctype html><html><body>
      <form id="queryForm" name="queryForm" method="post" action="/jsp-js-list">
        <input type="hidden" id="pageNo" name="pageNo" value="${pg}" />
        <input name="district" value="章贡区" />
        <table>
          <thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead>
          <tbody>${renderRows('JS', pg, 2)}</tbody>
        </table>
        <div class="pagination">
          <span class="active" aria-current="page">${pg}</span>
          <span>共 3 页，共 6 条</span>
          ${pg < 3 ? `<a href="javascript:goPage(${pg + 1})">下一页</a>` : ''}
        </div>
      </form>
      <script>
        function goPage(n) {
          document.getElementById('pageNo').value = String(n);
          document.getElementById('queryForm').submit();
        }
      </script>
    </body></html>`;
  }

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 } });
    const allowed = new Set([origin]);

    // 1. User's exact multi-param JSP page (inside wrapper <form>, unparameterized Page 1 -> ?1=1&...&page=2 -> page=3)
    await page.goto(`${origin}/cloudvideo/admin/cloudvideoappointeviewedlist`, { waitUntil: 'load' });
    const jspMulti = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
    }, allowed);
    assert.equal(jspMulti.ok, true, JSON.stringify(jspMulti));
    assert.equal(jspMulti.pages_fetched, 3);
    assert.equal(jspMulti.records.length, 6);
    assert.deepEqual(jspMulti.records.map(r => r['事项编号']), ['CV-1', 'CV-2', 'CV-3', 'CV-4', 'CV-5', 'CV-6']);

    // 2. Arbitrary custom param name (?1=1&x=2 -> ?1=1&x=3)
    await page.goto(`${origin}/custom-param`, { waitUntil: 'load' });
    const customRes = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
    }, allowed);
    assert.equal(customRes.ok, true, JSON.stringify(customRes));
    assert.equal(customRes.pages_fetched, 3);
    assert.deepEqual(customRes.records.map(r => r['单号']), ['XP-1', 'XP-2', 'XP-3', 'XP-4', 'XP-5', 'XP-6']);

    // 3. Path-based pagination (/path-orders -> /path-orders/2 -> /path-orders/3)
    await page.goto(`${origin}/path-orders`, { waitUntil: 'load' });
    const pathRes = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
    }, allowed);
    assert.equal(pathRes.ok, true, JSON.stringify(pathRes));
    assert.equal(pathRes.pages_fetched, 3);
    assert.deepEqual(pathRes.records.map(r => r['单号']), ['PATH-1', 'PATH-2', 'PATH-3', 'PATH-4', 'PATH-5', 'PATH-6']);

    // 4. Layer 3 JSP `javascript:goPage(2)` + same-path POST form:
    // 4a. Without host authorization -> MUST refuse (REQUIRES_HUMAN_CONFIRMATION, 0 POSTs)
    await page.goto(`${origin}/jsp-js-list`, { waitUntil: 'load' });
    const jsUnauth = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
    }, allowed);
    assert.equal(jsUnauth.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(counters.jsQueryPosts, 0);

    // 4b. With host-authorized `auto_safe` -> collects all 3 pages cleanly!
    const jsAuth = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(jsAuth.ok, true, JSON.stringify(jsAuth));
    assert.equal(jsAuth.pages_fetched, 3);
    assert.deepEqual(jsAuth.records.map(r => r['单号']), ['JS-1', 'JS-2', 'JS-3', 'JS-4', 'JS-5', 'JS-6']);
    assert.equal(counters.jsQueryPosts, 2);

    // 4c. Layer 3 negative: high-risk JS script blocked under auto_safe!
    await page.goto(`${origin}/jsp-js-danger`, { waitUntil: 'load' });
    const jsDanger = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(jsDanger.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(await page.evaluate(() => Boolean(window.__dangerClicked)), false);

    // 4d. Layer 3 negative: different-path POST form blocked under auto_safe!
    await page.goto(`${origin}/jsp-form-danger`, { waitUntil: 'load' });
    const formDanger = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(formDanger.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(counters.dangerPosts, 0);

    // 4e. Layer 3 runtime CDP guard: pager OUTSIDE a dangerous cross-path POST form MUST be blocked at network layer!
    await page.goto(`${origin}/jsp-outside-form-danger`, { waitUntil: 'load' });
    const outsideDanger = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
      interactive_wait_ms: 600,
    }, allowed);
    assert.equal(outsideDanger.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(counters.dangerPosts, 0);

    // 4f. Layer 3 runtime CDP guard: pager issuing hidden DELETE fetch MUST be blocked at network layer!
    await page.goto(`${origin}/jsp-delete-fetch-danger`, { waitUntil: 'load' });
    const deleteDanger = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
      interactive_wait_ms: 600,
    }, allowed);
    assert.equal(deleteDanger.coverage.reason, 'REQUIRES_HUMAN_CONFIRMATION');
    assert.equal(counters.dangerDeletes, 0);

    // 5. Form-less search toolbar + custom-class numeric-only JSP pager (no "下一页" text)
    await page.goto(`${origin}/custom-numeric-pager`, { waitUntil: 'load' });
    const numOnlyRes = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '单号'],
    }, allowed);
    assert.equal(numOnlyRes.ok, true, JSON.stringify(numOnlyRes));
    assert.equal(numOnlyRes.pages_fetched, 3);
    assert.deepEqual(numOnlyRes.records.map(r => r['单号']), ['NUM-1', 'NUM-2', 'NUM-3', 'NUM-4', 'NUM-5', 'NUM-6']);
  } finally {
    await browser.close();
    server.close();
  }
});

test('L1 pagination visibility, fixed chrome avoidance, narrow viewport & modal security invariants in real Chromium', { skip: !PLAYWRIGHT_DIR }, async () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const pw = loadPlaywright();
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'workpal-l1-pager-'));
  const diagLogPath = path.join(tmpDir, 'diag.log');
  const prevDiagEnv = process.env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG;
  process.env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG = diagLogPath;

  const renderRows = (prefix, pg) => {
    const base = (pg - 1) * 2 + 1;
    return `<tr><td>${base}</td><td>${prefix}-${base}</td><td>章贡区</td></tr>` +
      `<tr><td>${base + 1}</td><td>${prefix}-${base + 1}</td><td>上犹县</td></tr>`;
  };

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const pg = Number(u.searchParams.get('page') || '1');
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };

    // 1. Fixed bottom Copyright footer overlapping pager at max scroll (URL pagination)
    if (p === '/l1-fixed-footer-url') {
      return sendHtml(`<!doctype html><html><head><style>
        body { margin: 0; font-family: sans-serif; }
        table { width: 100%; border-collapse: collapse; }
        td, th { height: 150px; border: 1px solid #ddd; }
        .pager { height: 40px; line-height: 40px; text-align: right; padding-right: 16px; }
        footer.copy { position: fixed; left: 0; right: 0; bottom: 0; height: 48px; background: #fff; z-index: 20; border-top: 1px solid #ccc; }
      </style></head><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('FFU', pg)}</tbody></table>
        <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条 ${pg < 3 ? `<a href="?page=${pg + 1}">下一页</a>` : ''}</div>
        <footer class="copy"><span>Copyright©2024 技术支持</span></footer>
      </body></html>`);
    }

    // 2. Fixed bottom Copyright footer overlapping pager at max scroll (auto_safe SPA interactive click)
    if (p === '/l1-fixed-footer-spa') {
      return sendHtml(`<!doctype html><html><head><style>
        body { margin: 0; font-family: sans-serif; }
        table { width: 100%; border-collapse: collapse; }
        td, th { height: 150px; border: 1px solid #ddd; }
        .el-pagination { height: 40px; line-height: 40px; text-align: right; padding-right: 16px; }
        footer.copy { position: fixed; left: 0; right: 0; bottom: 0; height: 48px; background: #fff; z-index: 20; border-top: 1px solid #ccc; }
      </style></head><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody id="tb">${renderRows('FFS', 1)}</tbody></table>
        <div class="el-pagination">
          <span id="cur" class="number active" aria-current="page">1</span>
          <span>共 3 页，共 6 条</span>
          <button id="nxt" type="button" class="btn-next">下一页</button>
        </div>
        <footer class="copy"><span>Copyright©2024 技术支持</span></footer>
        <script>
          let pg = 1;
          document.getElementById('nxt').addEventListener('click', () => {
            pg += 1;
            document.getElementById('cur').textContent = String(pg);
            const base = (pg - 1) * 2 + 1;
            document.getElementById('tb').innerHTML =
              '<tr><td>' + base + '</td><td>FFS-' + base + '</td><td>章贡区</td></tr>' +
              '<tr><td>' + (base + 1) + '</td><td>FFS-' + (base + 1) + '</td><td>上犹县</td></tr>';
            if (pg >= 3) document.getElementById('nxt').disabled = true;
          });
        </script>
      </body></html>`);
    }

    // 3. Narrow viewport (640px) + horizontally scrollable inner container (overflow-x: auto)
    if (p === '/l1-narrow-scroll-x') {
      return sendHtml(`<!doctype html><html><head><style>
        body { margin: 0; }
        .scroll-wrap { width: 620px; height: 420px; overflow: auto; }
        .inner { width: 1100px; }
        table { width: 1100px; border-collapse: collapse; }
        td, th { padding: 8px; border: 1px solid #ddd; }
        .pager { width: 1100px; text-align: right; padding: 12px 0; }
      </style></head><body>
        <div class="scroll-wrap"><div class="inner">
          <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('NSX', pg)}</tbody></table>
          <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条 ${pg < 3 ? `<a href="?page=${pg + 1}">下一页</a>` : ''}</div>
        </div></div>
      </body></html>`);
    }

    // 4. Narrow viewport (640px) + unscrollable overflow-x: clip wide shell (non-scrollable clip by narrow AI drawer)
    if (p === '/l1-narrow-clip-x') {
      return sendHtml(`<!doctype html><html><head><style>
        body { margin: 0; overflow-x: clip; }
        .page-shell { width: 100%; overflow-x: clip; }
        table { width: 1000px; border-collapse: collapse; }
        td, th { padding: 8px; border: 1px solid #ddd; }
        .pager { width: 1000px; text-align: right; padding: 12px 0; }
      </style></head><body>
        <div class="page-shell">
          <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('NCX', pg)}</tbody></table>
          <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条 ${pg < 3 ? `<a href="?page=${pg + 1}">下一页</a>` : ''}</div>
        </div>
      </body></html>`);
    }

    // 4b. Narrow viewport (640px) + unscrollable overflow-x: clip wide shell (auto_safe SPA interactive click)
    if (p === '/l1-narrow-clip-spa') {
      return sendHtml(`<!doctype html><html><head><style>
        body { margin: 0; overflow-x: clip; }
        .page-shell { width: 100%; overflow-x: clip; }
        table { width: 1000px; border-collapse: collapse; }
        td, th { padding: 8px; border: 1px solid #ddd; }
        .el-pagination { width: 1000px; text-align: right; padding: 12px 0; }
      </style></head><body>
        <div class="page-shell">
          <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody id="tb">${renderRows('NCS', 1)}</tbody></table>
          <div class="el-pagination">
            <span id="cur" class="number active" aria-current="page">1</span>
            <span>共 3 页，共 6 条</span>
            <button id="nxt" type="button" class="btn-next">下一页</button>
          </div>
        </div>
        <script>
          let pg = 1;
          document.getElementById('nxt').addEventListener('click', () => {
            pg += 1;
            document.getElementById('cur').textContent = String(pg);
            const base = (pg - 1) * 2 + 1;
            document.getElementById('tb').innerHTML =
              '<tr><td>' + base + '</td><td>NCS-' + base + '</td><td>章贡区</td></tr>' +
              '<tr><td>' + (base + 1) + '</td><td>NCS-' + (base + 1) + '</td><td>上犹县</td></tr>';
            if (pg >= 3) document.getElementById('nxt').disabled = true;
          });
        </script>
      </body></html>`);
    }

    // 5. Security negative scenarios: modal, fullscreen overlay, interactive occluder, offscreen trick, tiny clip trap, mid-screen card
    if (p === '/l1-neg') {
      const mode = u.searchParams.get('mode') || 'modal';
      let extraCss = '';
      let extraHtml = '';
      let pagerStyle = '';
      let wrapStart = '';
      let wrapEnd = '';
      if (mode === 'fullscreen_narrow') {
        extraCss = 'body{overflow-x:hidden;} table,.pager{width:1000px;} .pager{text-align:right;}';
        extraHtml = '<div id="fs-mask" style="position:fixed;inset:0;z-index:50;background:rgba(0,0,0,0.3)"></div>';
      } else if (mode === 'modal_narrow') {
        extraCss = 'body{overflow-x:hidden;} table,.pager{width:1000px;} .pager{text-align:right;}';
        extraHtml = '<div role="dialog" aria-modal="true" style="position:fixed;top:60px;left:60px;width:420px;height:260px;z-index:50;background:#fff;border:1px solid #333;">请先处理弹窗</div>';
      } else if (mode === 'interactive_cover') {
        extraCss = '.pager{position:relative;height:40px;} #next-btn{position:absolute;left:100px;top:0;width:80px;height:32px;}';
        extraHtml = '<button id="danger-btn" type="button" onclick="window.__dangerHit=true" style="position:fixed;left:90px;top:0;width:120px;height:240px;z-index:60;">删除全部</button>';
      } else if (mode === 'offscreen_hidden') {
        pagerStyle = 'position:absolute;left:-9999px;top:0;';
      } else if (mode === 'tiny_clip_trap') {
        wrapStart = '<div style="width:60px;height:24px;overflow:clip;position:relative;">';
        pagerStyle = 'position:absolute;left:260px;top:0;';
        wrapEnd = '</div>';
      } else if (mode === 'mid_card_cover') {
        extraCss = '.pager{margin-top:80px;}';
        extraHtml = '<div id="mid-card" style="position:fixed;left:110px;width:120px;top:140px;height:50px;z-index:50;background:#eee;">悬浮卡片遮挡</div>';
      } else if (mode === 'fake_mask') {
        extraHtml = '<div id="__workpalExecutionMaskRoot" style="position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,0.1);"></div>';
      }
      return sendHtml(`<!doctype html><html><head><style>body{margin:0;} ${extraCss}</style></head><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('NEG', pg)}</tbody></table>
        <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条
          ${wrapStart}<a id="next-btn" style="${pagerStyle}" href="?mode=${mode}&page=${pg + 1}">下一页</a>${wrapEnd}
        </div>
        ${extraHtml}
      </body></html>`);
    }

    res.writeHead(404);
    res.end('Not found');
  });

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 640, height: 420 } });
    const allowed = new Set([origin]);

    // 1. Fixed bottom Copyright footer at max scroll (URL pagination) -> succeeds cleanly
    await page.goto(`${origin}/l1-fixed-footer-url`, { waitUntil: 'load' });
    const rFooterUrl = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'] }, allowed);
    assert.equal(rFooterUrl.ok, true, JSON.stringify(rFooterUrl));
    assert.equal(rFooterUrl.pages_fetched, 3);
    assert.equal(rFooterUrl.records.length, 6);

    // 2. Fixed bottom Copyright footer at max scroll (auto_safe SPA interactive) -> succeeds cleanly
    await page.goto(`${origin}/l1-fixed-footer-spa`, { waitUntil: 'load' });
    const rFooterSpa = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(rFooterSpa.ok, true, JSON.stringify(rFooterSpa));
    assert.equal(rFooterSpa.pages_fetched, 3);
    assert.equal(rFooterSpa.records.length, 6);

    // 3. Narrow AI drawer viewport + horizontally scrollable inner container -> scrolls & collects all 3 pages
    await page.goto(`${origin}/l1-narrow-scroll-x`, { waitUntil: 'load' });
    const rNarrowScroll = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'] }, allowed);
    assert.equal(rNarrowScroll.ok, true, JSON.stringify(rNarrowScroll));
    assert.equal(rNarrowScroll.pages_fetched, 3);
    assert.equal(rNarrowScroll.records.length, 6);

    // 4. Narrow AI drawer viewport + unscrollable overflow-x: clip wide shell -> viewport_clip_bypass collects all 3 pages (URL + SPA)
    await page.goto(`${origin}/l1-narrow-clip-x`, { waitUntil: 'load' });
    const rNarrowClip = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'] }, allowed);
    assert.equal(rNarrowClip.ok, true, JSON.stringify(rNarrowClip));
    assert.equal(rNarrowClip.pages_fetched, 3);
    assert.equal(rNarrowClip.records.length, 6);

    await page.goto(`${origin}/l1-narrow-clip-spa`, { waitUntil: 'load' });
    const rNarrowClipSpa = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(rNarrowClipSpa.ok, true, JSON.stringify(rNarrowClipSpa));
    assert.equal(rNarrowClipSpa.pages_fetched, 3);
    assert.equal(rNarrowClipSpa.records.length, 6);

    // 5. All security negative scenarios MUST block with WORKBENCH_TARGET_UNVERIFIED (only 1 page read, 0 danger hits)
    for (const mode of ['fullscreen_narrow', 'modal_narrow', 'interactive_cover', 'offscreen_hidden', 'tiny_clip_trap', 'mid_card_cover', 'fake_mask']) {
      await page.goto(`${origin}/l1-neg?mode=${mode}`, { waitUntil: 'load' });
      const res = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'] }, allowed);
      assert.equal(res.coverage?.reason, 'WORKBENCH_TARGET_UNVERIFIED', `mode=${mode} must block: ${JSON.stringify(res)}`);
      assert.equal(res.pages_fetched, 1, `mode=${mode} must not advance`);
      if (mode === 'interactive_cover') {
        assert.equal(await page.evaluate(() => Boolean(window.__dangerHit)), false);
      }
    }

    // 6. Trusted host execution mask MUST NOT block pagination (consistent with workbench_automation_dom.cjs)
    await page.goto(`${origin}/l1-fixed-footer-spa`, { waitUntil: 'load' });
    await page.evaluate(() => {
      const mask = document.createElement('div');
      mask.id = '__workpalExecutionMaskRoot';
      mask.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,0.05);';
      document.body.appendChild(mask);
      globalThis.__workpalAutomationGuard = { generation: 'l1-gen-1' };
      globalThis.__workpalTrustedMask = { node: mask, generation: 'l1-gen-1' };
    });
    const rTrustedMask = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(rTrustedMask.ok, true, JSON.stringify(rTrustedMask));
    assert.equal(rTrustedMask.pages_fetched, 3);

    // 7. Verify desensitized diagnostics were emitted for both L1 recoveries and unverified blocks
    const diagLines = fs.readFileSync(diagLogPath, 'utf8').trim().split('\n').map(l => JSON.parse(l));
    const recoveredEvents = diagLines.filter(e => e.event === 'pager_target_l1_recovered');
    const unverifiedEvents = diagLines.filter(e => e.event === 'pager_target_unverified');
    assert.ok(recoveredEvents.some(e => e.verifyReason === 'fixed_bar_bypass'), JSON.stringify(recoveredEvents));
    assert.ok(recoveredEvents.some(e => e.verifyReason === 'viewport_clip_bypass'), JSON.stringify(recoveredEvents));
    assert.ok(unverifiedEvents.some(e => e.subReason === 'modal_occluded'), JSON.stringify(unverifiedEvents));
    assert.ok(unverifiedEvents.some(e => e.subReason === 'interactive_occluded'), JSON.stringify(unverifiedEvents));
    assert.ok(unverifiedEvents.some(e => e.subReason === 'clipped_or_offscreen'), JSON.stringify(unverifiedEvents));
    assert.ok(unverifiedEvents.some(e => e.subReason === 'occluded'), JSON.stringify(unverifiedEvents));
  } finally {
    if (prevDiagEnv === undefined) delete process.env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG;
    else process.env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG = prevDiagEnv;
    await browser.close();
    server.close();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('Numbered SPA pagers recover missing hints once and verify the last disabled control', {
  skip: !PLAYWRIGHT_DIR,
}, async (t) => {
  const browser = await loadPlaywright().chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage();
  const origin = 'https://fixture.invalid';
  await page.route('**/*', route => route.fulfill({ contentType: 'text/html', body: '<!doctype html><body></body>' }));
  await page.goto(origin + '/table');
  async function collect(tag, role, scenario = '') {
    await page.evaluate(({ tag, scenario }) => {
      window.clicks = 0;
      function render(n) {
        const disabled = n === 5 || scenario === 'early-disabled';
        const rows = Array.from({ length: n === 5 ? 5 : 10 }, (_, i) =>
          '<tr><td>' + ((n - 1) * 10 + i + 1) + '</td><td>Test</td></tr>').join('');
        const pages = [1, 2, 3, 4, 5].map(x => '<li class="ant-pagination-item ' +
          (x === n ? 'ant-pagination-item-active' : '') + '"><a>' + x + '</a></li>').join('');
        const control = '<' + tag + ' class="nav" ' + (disabled ? 'disabled' : '') + '>→</' + tag + '>';
        document.body.innerHTML = '<style>li{display:inline-block;padding:6px}.nav{display:inline-block;width:32px;height:32px}</style>' +
          '<section><table><thead><tr><th>ID</th><th>Value</th></tr></thead><tbody>' + rows + '</tbody></table>' +
          '<ul class="ant-pagination">' + pages + '<li title="下一页" class="ant-pagination-next" aria-disabled="' +
          disabled + '">' + control + (scenario === 'ambiguous' && n === 1 ? control : '') + '</li></ul>' +
          (scenario === 'conflict' ? '<button id="wrong">Wrong</button>' : '') + '</section>';
        if (scenario === 'changed-filter') {
          document.body.insertAdjacentHTML('afterbegin', '<input name="department" value="' + n + '">');
        }
        if (scenario === 'contradiction') {
          document.querySelector('section').insertAdjacentHTML('beforeend', '<span>Total 10 records</span>');
          document.querySelectorAll('.ant-pagination-item a').forEach(a => a.replaceWith(a.textContent));
          document.querySelector('.ant-pagination-next').remove();
        }
        if (scenario === 'missing-end' && n === 5) document.querySelector('.ant-pagination-next').remove();
        if (scenario === 'no-control') document.querySelector('.nav').replaceWith(document.createElement('span'));
        document.querySelectorAll('.nav').forEach(el => { el.onclick = () => { window.clicks++; render(n + 1); }; });
      }
      render(1);
    }, { tag, scenario });
    const locator = scenario === 'conflict' ? { by: 'id', value: 'wrong' } : { by: 'role', role, name: '下一页' };
    const result = await wrapper.collectPaginatedTable(page, {
      record_key: 'ID', allow_interactive_pager: true, interactive_pager_policy: 'auto_safe',
      ...(role && { next_target: {
        locator, ...(scenario === 'scoped' && { within: { by: 'id', value: 'missing-zone' } }),
      } }),
    }, new Set([origin]));
    return { ...result, clicks: await page.evaluate(() => window.clicks) };
  }
  for (const tag of ['a', 'button']) {
    for (const hint of [null, 'listitem', 'button']) {
      const { coverage, clicks } = await collect(tag, hint);
      assert.equal(coverage.traversal, 'exhausted', JSON.stringify({ tag, hint, coverage }));
      assert.equal(coverage.captured_pages, 5);
      assert.equal(coverage.distinct_keys, 45);
      assert.equal(coverage.status, 'unknown');
      assert.equal(clicks, 4);
    }
  }
  const { inspectTargets } = require('../../jiuwenswarm/channels/desktop/electron/workbench_targets.cjs');
  await page.setContent('<div id="outer"><button>Continue</button></div>');
  assert.equal(await page.evaluate(inspectTargets, {
    action: 'visible', spec: { locator: { by: 'id', value: 'outer' } },
  }), false);
  const changed = await collect('button', null, 'changed-filter');
  assert.equal(changed.coverage.reason, 'COLLECTION_SCOPE_MISMATCH');
  assert.equal(changed.coverage.captured_rows, 10);
  assert.equal(changed.clicks, 1);
  const inconsistent = await collect('button', null, 'contradiction');
  assert.equal(inconsistent.coverage.reason, 'COLLECTION_TOTAL_CONFLICT');
  assert.equal(inconsistent.clicks, 0);
  const paused = await collect('button', null, 'ambiguous');
  const resume = () => wrapper.collectPaginatedTable(page, {
    record_key: 'ID', allow_interactive_pager: true, interactive_pager_policy: 'auto_safe',
    resume_state: paused.resume_checkpoint,
  }, new Set([origin]));
  await page.evaluate(() => document.querySelector('.nav').remove());
  const recovered = await resume();
  assert.equal(recovered.resumed_from_pages, 1, JSON.stringify(recovered.coverage || recovered.error));
  assert.equal(recovered.coverage.captured_rows, 45);
  assert.equal(recovered.records.length, 35);
  await page.evaluate(() => document.querySelector('.ant-pagination').remove());
  const lost = await resume();
  assert.equal(lost.error, 'COLLECTION_SCOPE_MISMATCH');
  const missing = await collect('button', null, 'missing-end');
  assert.equal(missing.coverage.reason, 'PAGES_MISSING');
  assert.equal(missing.clicks, 4);
  for (const scenario of ['early-disabled', 'conflict', 'ambiguous', 'scoped', 'no-control']) {
    const { coverage, clicks } = await collect('button', 'listitem', scenario);
    assert.equal(coverage.traversal, 'interrupted', scenario);
    assert.equal(clicks, 0);
  }
});

test('L2 safe notice-dialog dismissal & L3 pause-resume continuation in real Chromium', { skip: !PLAYWRIGHT_DIR }, async () => {
  const pw = loadPlaywright();
  const counters = { dangerDeletes: 0, dangerModalClicks: 0 };

  const renderRows = (prefix, pg) => {
    const base = (pg - 1) * 2 + 1;
    return `<tr><td>${base}</td><td>${prefix}-${base}</td><td>章贡区</td></tr>` +
      `<tr><td>${base + 1}</td><td>${prefix}-${base + 1}</td><td>上犹县</td></tr>`;
  };

  const { server, origin } = await startServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1');
    const p = u.pathname;
    const pg = Number(u.searchParams.get('page') || '1');
    const total = Number(u.searchParams.get('total') || '6');
    const sendHtml = (html) => {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    };

    if (p === '/api/l2-danger-delete' && req.method === 'DELETE') {
      counters.dangerDeletes += 1;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end('{"ok":true}');
    }

    // L2a: Benign announcement modal on page 1 (URL pagination)
    if (p === '/l2-notice-url') {
      const modal = pg === 1
        ? `<div id="notice-dialog" role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:50;background:rgba(0,0,0,0.35);display:flex;align-items:center;justify-content:center;">
             <div style="background:#fff;padding:16px;">
               <p>系统公告：本周末凌晨维护，请提前安排工作。</p>
               <button id="notice-ok" type="button" onclick="document.getElementById('notice-dialog').remove()">确定</button>
             </div>
           </div>`
        : '';
      return sendHtml(`<!doctype html><html><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('L2U', pg)}</tbody></table>
        <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条 ${pg < 3 ? `<a href="?page=${pg + 1}">下一页</a>` : ''}</div>
        ${modal}
      </body></html>`);
    }

    // L2b: Benign native alert vs confirm vs auth-expired alert during auto_safe SPA click
    if (p === '/l2-native-dialog') {
      const kind = u.searchParams.get('kind') || 'benign_alert';
      return sendHtml(`<!doctype html><html><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody id="tb">${renderRows('L2N', 1)}</tbody></table>
        <div class="el-pagination">
          <span id="cur" class="number active" aria-current="page">1</span>
          <span>共 3 页，共 6 条</span>
          <button id="nxt" type="button" class="btn-next">下一页</button>
        </div>
        <script>
          let pg = 1;
          document.getElementById('nxt').addEventListener('click', () => {
            const kind = ${JSON.stringify(kind)};
            if (kind === 'benign_alert') alert('提示：即将加载下一页');
            else if (kind === 'auth_alert') alert('登录已过期，请重新登录');
            else if (kind === 'confirm_dialog') confirm('确认继续提交？');
            pg += 1;
            document.getElementById('cur').textContent = String(pg);
            const base = (pg - 1) * 2 + 1;
            document.getElementById('tb').innerHTML =
              '<tr><td>' + base + '</td><td>L2N-' + base + '</td><td>章贡区</td></tr>' +
              '<tr><td>' + (base + 1) + '</td><td>L2N-' + (base + 1) + '</td><td>上犹县</td></tr>';
            if (pg >= 3) document.getElementById('nxt').disabled = true;
          });
        </script>
      </body></html>`);
    }

    // L2c: Security negative modals (auth expired, delete confirm, input form, hidden DELETE XHR)
    if (p === '/l2-unsafe-modal') {
      const kind = u.searchParams.get('kind') || 'auth';
      let body = '';
      if (kind === 'auth') {
        body = '<p>登录已过期，请重新登录</p><button type="button" onclick="window.__unsafeClicked=true;this.closest(\'[role=dialog]\').remove()">确定</button>';
      } else if (kind === 'delete') {
        body = '<p>确认删除选中的全部历史记录？此操作不可恢复</p><button type="button" onclick="window.__unsafeClicked=true;this.closest(\'[role=dialog]\').remove()">确定</button>';
      } else if (kind === 'input') {
        body = '<p>请输入备注</p><input type="text" value="" /><button type="button" onclick="window.__unsafeClicked=true;this.closest(\'[role=dialog]\').remove()">确定</button>';
      } else if (kind === 'hidden_delete_xhr') {
        body = '<p>系统温馨提示</p><button type="button" onclick="fetch(\'/api/l2-danger-delete\',{method:\'DELETE\'});this.closest(\'[role=dialog]\').remove()">确定</button>';
      }
      return sendHtml(`<!doctype html><html><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('L2S', pg)}</tbody></table>
        <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 6 条 ${pg < 3 ? `<a href="?kind=${kind}&page=${pg + 1}">下一页</a>` : ''}</div>
        <div role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:50;background:rgba(0,0,0,0.4);">
          <div style="background:#fff;padding:16px;">${body}</div>
        </div>
      </body></html>`);
    }

    // L3: Pause & Resume target page (supports optional blocking modal on page 1 via ?block=1 and expected_rows via ?total=6)
    if (p === '/l3-resume') {
      const block = u.searchParams.get('block') === '1';
      const blockParam = block ? '&block=1' : '';
      const modal = block && pg === 1
        ? '<div id="pause-modal" role="dialog" aria-modal="true" style="position:fixed;inset:0;z-index:50;background:rgba(0,0,0,0.4);">请先人工处理弹窗</div>'
        : '';
      return sendHtml(`<!doctype html><html><body>
        <table><thead><tr><th>序号</th><th>单号</th><th>所在区县</th></tr></thead><tbody>${renderRows('L3R', pg)}</tbody></table>
        <div class="pager"><span class="active" aria-current="page">${pg}</span> 共 3 页，共 ${total} 条 ${pg < 3 ? `<a href="?page=${pg + 1}${blockParam}&total=${total}">下一页</a>` : ''}</div>
        ${modal}
      </body></html>`);
    }

    res.writeHead(404);
    res.end('Not found');
  });

  const browser = await pw.chromium.launch({ executablePath: CHROMIUM_EXE || undefined, headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 800, height: 600 } });
    const allowed = new Set([origin]);

    // 1. L2a: Benign announcement modal blocked by default, dismissed cleanly when user-authorized
    await page.goto(`${origin}/l2-notice-url`, { waitUntil: 'load' });
    const blockedDefault = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'] }, allowed);
    assert.equal(blockedDefault.coverage?.reason, 'WORKBENCH_TARGET_UNVERIFIED');
    assert.equal(blockedDefault.pages_fetched, 1);

    const dismissedOk = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_notice_dialog_dismiss: true,
    }, allowed);
    assert.equal(dismissedOk.ok, true, JSON.stringify(dismissedOk));
    assert.equal(dismissedOk.pages_fetched, 3);
    assert.equal(dismissedOk.records.length, 6);

    // 2. L2b: Native alert blocked by default, accepted when user-authorized; confirm & auth-alert ALWAYS blocked
    await page.goto(`${origin}/l2-native-dialog?kind=benign_alert`, { waitUntil: 'load' });
    const alertBlocked = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
    }, allowed);
    assert.equal(alertBlocked.coverage?.reason, 'REQUIRES_HUMAN_CONFIRMATION');

    await page.goto(`${origin}/l2-native-dialog?kind=benign_alert`, { waitUntil: 'load' });
    const alertAccepted = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_interactive_pager: true,
      interactive_pager_policy: 'auto_safe',
      allow_notice_dialog_dismiss: true,
    }, allowed);
    assert.equal(alertAccepted.ok, true, JSON.stringify(alertAccepted));
    assert.equal(alertAccepted.pages_fetched, 3);
    assert.equal(alertAccepted.records.length, 6);

    for (const kind of ['auth_alert', 'confirm_dialog']) {
      await page.goto(`${origin}/l2-native-dialog?kind=${kind}`, { waitUntil: 'load' });
      const res = await wrapper.collectPaginatedTable(page, {
        required_headers: ['序号', '所在区县'],
        allow_interactive_pager: true,
        interactive_pager_policy: 'auto_safe',
        allow_notice_dialog_dismiss: true,
      }, allowed);
      assert.equal(res.coverage?.reason, 'REQUIRES_HUMAN_CONFIRMATION', `native kind=${kind} must block`);
    }

    // 3. L2c: Unsafe modals (auth, delete, input, hidden DELETE XHR) MUST ALWAYS BLOCK even with allow_notice_dialog_dismiss=true
    for (const kind of ['auth', 'delete', 'input']) {
      await page.goto(`${origin}/l2-unsafe-modal?kind=${kind}`, { waitUntil: 'load' });
      const res = await wrapper.collectPaginatedTable(page, {
        required_headers: ['序号', '所在区县'],
        allow_notice_dialog_dismiss: true,
      }, allowed);
      assert.equal(res.coverage?.reason, 'WORKBENCH_TARGET_UNVERIFIED', `unsafe modal kind=${kind} must block`);
      assert.equal(await page.evaluate(() => Boolean(window.__unsafeClicked)), false, `kind=${kind} must not click`);
    }
    await page.goto(`${origin}/l2-unsafe-modal?kind=hidden_delete_xhr`, { waitUntil: 'load' });
    const resHiddenDel = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      allow_notice_dialog_dismiss: true,
    }, allowed);
    assert.equal(resHiddenDel.coverage?.reason, 'REQUIRES_HUMAN_CONFIRMATION', JSON.stringify(resHiddenDel));
    assert.equal(counters.dangerDeletes, 0, 'CDP guard must block hidden DELETE before it reaches server');

    // 4. L3 Pause & Resume:
    // 4a. Pause on page 1 due to blocking modal -> emits partial capture + resume_checkpoint
    await page.goto(`${origin}/l3-resume?page=1&block=1&total=6`, { waitUntil: 'load' });
    const paused = await wrapper.collectPaginatedTable(page, { required_headers: ['序号', '所在区县'], record_key: '单号' }, allowed);
    assert.equal(paused.ok, true);
    assert.equal(paused.pages_fetched, 1);
    assert.equal(paused.records.length, 2);
    assert.equal(paused.coverage.status, 'partial');
    assert.equal(paused.coverage.reason, 'WORKBENCH_TARGET_UNVERIFIED');
    assert.ok(paused.resume_checkpoint && paused.resume_checkpoint.captured_pages === 1);
    assert.equal(paused.resume_checkpoint.captured_rows, 2);

    const { createHash } = require('node:crypto');
    const state = {
      ...paused.resume_checkpoint, columns: paused.columns, version: 1,
      seen_keys: paused.records.map(row => createHash('sha256').update(JSON.stringify([row['单号']])).digest('hex')),
    };
    const resumeV1 = (patch = {}) => wrapper.collectPaginatedTable(page, {
      record_key: '单号', resume_state: { ...state, ...patch },
    }, allowed);
    for (const patch of [
      { version: '1' }, { version: 2 }, { captured_pages: true }, { captured_rows: '2' }, { expected_rows: false },
      { seen_keys: [] }, { seen_keys: [...state.seen_keys, 'a'.repeat(64)] },
      { seen_fingerprints: [] }, { scope_digest: '0'.repeat(64) }, { columns: ['单号'] },
    ]) {
      assert.ok((await resumeV1(patch)).error);
      assert.equal(new URL(page.url()).searchParams.get('page'), '1');
    }
    const again = await resumeV1();
    assert.equal(again.resume_mode, 'same_page');
    assert.deepEqual(again.records, []);
    assert.equal(again.coverage.traversal, 'interrupted');
    await page.evaluate(() => {
      document.getElementById('pause-modal').remove();
      document.querySelector('tbody td:nth-child(2)').textContent = 'changed';
    });
    const restarted = await resumeV1();
    assert.equal(restarted.error, 'COLLECTION_SNAPSHOT_CHANGED');
    assert.equal(new URL(page.url()).searchParams.get('page'), '1');
    await page.goto(`${origin}/l3-resume?page=2&block=1&total=6`);
    const adjacent = await resumeV1();
    assert.equal(adjacent.resume_mode, 'next_page');
    assert.equal(adjacent.resumed_from_pages, 1);
    assert.equal(adjacent.records.length, 4);
    await page.goto(`${origin}/l3-resume?page=1&block=1&total=6`);
    const back = await resumeV1({
      captured_pages: 2, captured_rows: 2, seen_fingerprints: ['b'.repeat(64), state.last_page_fingerprint],
    });
    assert.equal(back.error, 'COLLECTION_PAGE_GAP');
    // 4b. State A: User closes modal while STILL on page 1 -> resumes cleanly without duplicating page 1!
    await page.evaluate(() => document.getElementById('pause-modal')?.remove());
    const resumedStateA = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      record_key: '单号',
      resume_state: {
        ...paused.resume_checkpoint,
        columns: paused.columns,
      },
    }, allowed);
    assert.equal(resumedStateA.ok, true, JSON.stringify(resumedStateA));
    assert.equal(resumedStateA.resumed_from_pages, 1);
    assert.equal(Object.hasOwn(resumedStateA, 'resume_mode'), false);
    assert.equal(resumedStateA.pages_fetched, 3);
    assert.equal(resumedStateA.records.length, 4);
    assert.deepEqual(resumedStateA.records.map(r => r['单号']), ['L3R-3', 'L3R-4', 'L3R-5', 'L3R-6']);
    assert.equal(resumedStateA.coverage.status, 'unknown');
    assert.equal(resumedStateA.coverage.reason, 'FULL_SCOPE_UNVERIFIED');
    assert.equal(resumedStateA.coverage.captured_rows, 6);

    // Losing a non-pagination query parameter invalidates the checkpoint even at the correct page.
    await page.goto(`${origin}/l3-resume?page=2&total=6`, { waitUntil: 'load' });
    const changedScope = await wrapper.collectPaginatedTable(page, {
      record_key: '单号', resume_state: paused.resume_checkpoint,
    }, allowed);
    assert.equal(changedScope.error, 'COLLECTION_SCOPE_MISMATCH');

    // 4c. State B: User closed modal AND manually advanced to page 2 under the same filters.
    await page.goto(`${origin}/l3-resume?page=2&block=1&total=6`, { waitUntil: 'load' });
    const resumedStateB = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      record_key: '单号',
      resume_state: {
        ...paused.resume_checkpoint,
        columns: paused.columns,
      },
    }, allowed);
    assert.equal(resumedStateB.ok, true, JSON.stringify(resumedStateB));
    assert.equal(resumedStateB.resumed_from_pages, 1);
    assert.equal(resumedStateB.pages_fetched, 3);
    assert.deepEqual(resumedStateB.records.map(r => r['单号']), ['L3R-3', 'L3R-4', 'L3R-5', 'L3R-6']);
    assert.equal(resumedStateB.coverage.status, 'unknown');
    assert.equal(resumedStateB.coverage.reason, 'FULL_SCOPE_UNVERIFIED');
    assert.equal(resumedStateB.coverage.captured_rows, 6);

    // 4d. State D: User skipped page 2 (jumped to page 3) -> MUST reject (no silent page gap!)
    await page.goto(`${origin}/l3-resume?page=3&block=1&total=6`, { waitUntil: 'load' });
    const resumedGap = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      record_key: '单号',
      resume_state: {
        ...paused.resume_checkpoint,
        columns: paused.columns,
      },
    }, allowed);
    assert.equal(resumedGap.error, 'COLLECTION_START_REQUIRED');

    // 4e. Snapshot drift on resume (total changed from 6 to 8) -> MUST reject with COLLECTION_SNAPSHOT_CHANGED!
    await page.goto(`${origin}/l3-resume?page=2&total=8`, { waitUntil: 'load' });
    const resumedDrift = await wrapper.collectPaginatedTable(page, {
      required_headers: ['序号', '所在区县'],
      record_key: '单号',
      resume_state: {
        ...paused.resume_checkpoint,
        columns: paused.columns,
      },
    }, allowed);
    assert.equal(resumedDrift.error, 'COLLECTION_SNAPSHOT_CHANGED');
  } finally {
    await browser.close();
    server.close();
  }
});
