'use strict';

// Real-browser tests for the workbench_nav primitives. Skipped when no Playwright is
// available (see fixtures.cjs for the environment variables).

const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const fx = require('./fixtures.cjs');

const root = path.join(__dirname, '..', '..', '..');
const nav = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs'));
const { createNetworkRingCollector } = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs'));

const playwright = fx.loadPlaywright();
const skip = playwright ? false : 'Playwright is not available (set SWARM_TEST_MODULES)';

let browser;
test.before(async () => { if (playwright) browser = await fx.launchBrowser(playwright); });
test.after(async () => { if (browser) await browser.close(); });

async function open(routes, start = '/index', { ring = false } = {}) {
  const system = await fx.startSystem(routes);
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  const networkRing = ring ? createNetworkRingCollector(new Set([system.origin])) : null;
  if (networkRing) networkRing.attachPage(page, 't');
  await page.goto(system.origin + start);
  const ctx = { allowedOrigins: new Set([system.origin]), networkRing, targetKey: 't' };
  return { system, context, page, ctx, close: async () => { await context.close(); await system.close(); } };
}

const labelsOf = res => res.candidates.map(c => c.label);
const byLabel = (res, label) => res.candidates.filter(c => c.label === label);

async function stepOn(env, label, opts = {}) {
  const res = await nav.scan(env.page, { query: label }, env.ctx);
  assert.ok(!res.error, `scan error ${res.error}`);
  const found = byLabel(res, label);
  assert.equal(found.length, 1, `expected one candidate for ${label}, got ${found.length}`);
  return {
    scan: res,
    candidate: found[0],
    result: await nav.act(env.page, {
      generation: res.generation, candidate_id: found[0].id, via: opts.via,
      kind_hint: found[0].kind, expect_list_api: opts.expectList,
    }, env.ctx),
  };
}

for (const [name, sidebar] of [['div.sidebar-wrapper (production failure)', fx.sidebarWrapper], ['<aside> control', fx.sidebarAside]]) {
  test(`NAV-V-01/02 JSP menu in ${name}: expand then open leaf (MPA reload)`, { skip }, async () => {
    const env = await open(fx.jspRoutes(sidebar));
    try {
      const first = await nav.scan(env.page, { query: '云视频预约待审核' }, env.ctx);
      const toggle = byLabel(first, '云视频预约')[0];
      const leaf = byLabel(first, '云视频预约待审核')[0];
      assert.ok(toggle, 'parent toggle is perceived without any container class');
      assert.equal(toggle.kind, 'toggle');
      assert.equal(toggle.visible, true);
      assert.ok(leaf, 'collapsed leaf is perceived');
      assert.equal(leaf.visible, false);
      assert.equal(leaf.kind, 'link');
      assert.equal(leaf.href_path, '/cloudvideoappointlist');
      assert.equal(leaf.parent_id, toggle.id);
      assert.equal(leaf.collapsed_by, toggle.id);
      assert.deepEqual(leaf.path, ['云视频预约']);
      assert.ok(!labelsOf(first).includes('视频任务x'));
      assert.ok(first.stats.clusters >= 1);

      const opened = await stepOn(env, '云视频预约');
      assert.equal(opened.result.ok, true, JSON.stringify(opened.result));
      assert.equal(opened.result.effect.children_visible, true);

      const leafStep = await stepOn(env, '云视频预约待审核');
      assert.equal(leafStep.candidate.visible, true);
      assert.equal(leafStep.result.ok, true, JSON.stringify(leafStep.result));
      assert.equal(leafStep.result.effect.doc_replaced || leafStep.result.effect.url_changed, true);
      assert.ok(new URL(leafStep.result.url).pathname.endsWith('/cloudvideoappointlist'));

      const verified = await nav.verify(env.page, {
        expected: { href_path: '/cloudvideoappointlist', labels: ['云视频预约', '云视频预约待审核'], known_href_paths: ['/cloudvideoappointeviewedlist'] },
      }, env.ctx);
      assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'));
      assert.deepEqual(verified.contradictions, []);
    } finally { await env.close(); }
  });
}

test('NAV-V-03 verify reports a contradiction when landing on another known menu', { skip }, async () => {
  const env = await open(fx.jspRoutes(), '/cloudvideoappointeviewedlist');
  try {
    const verified = await nav.verify(env.page, {
      expected: { href_path: '/cloudvideoappointlist', labels: ['云视频预约待审核'], known_href_paths: ['/cloudvideoappointeviewedlist'] },
    }, env.ctx);
    assert.ok(!verified.signals.some(s => s.name === 'url_match'));
    assert.deepEqual(verified.contradictions.map(c => c.name), ['landed_on_other_menu']);
  } finally { await env.close(); }
});

test('NAV-V-03 collapsed leaf can be opened through the goto fallback', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    const res = await nav.scan(env.page, { query: '云视频预约已审核' }, env.ctx);
    const leaf = byLabel(res, '云视频预约已审核')[0];
    assert.equal(leaf.visible, false);
    const out = await nav.act(env.page, { generation: res.generation, candidate_id: leaf.id, via: 'goto' }, env.ctx);
    assert.equal(out.ok, true, JSON.stringify(out));
    assert.equal(out.via, 'goto');
    assert.ok(new URL(out.url).pathname.endsWith('/cloudvideoappointeviewedlist'));
  } finally { await env.close(); }
});

test('NAV-V-05 frameset: menu in the left frame, content in the right frame', { skip }, async () => {
  const env = await open(fx.frameRoutes(), '/frameset');
  try {
    const res = await nav.scan(env.page, { query: '用户列表' }, env.ctx);
    const user = byLabel(res, '用户列表')[0];
    assert.ok(user && user.frame.startsWith('frame_'), 'candidate belongs to a sub frame');
    assert.equal(res.stats.frames, 3);
    await stepOn(env, '系统管理');
    const out = await stepOn(env, '用户列表');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    const main = env.page.frames().find(f => f.name() === 'main');
    assert.ok(main.url().endsWith('/user-list'), 'content frame navigated, frameset shell intact');
    assert.ok(env.page.url().endsWith('/frameset'));
    const verified = await nav.verify(env.page, { expected: { href_path: '/user-list', labels: ['用户列表'] } }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'url_match'));
  } finally { await env.close(); }
});

test('NAV-V-06 hover-only sub menu', { skip }, async () => {
  const env = await open(fx.hoverRoutes());
  try {
    const res = await nav.scan(env.page, { query: '产品列表' }, env.ctx);
    const toggle = byLabel(res, '产品中心')[0];
    const leaf = byLabel(res, '产品列表')[0];
    assert.equal(leaf.visible, false);
    assert.equal(leaf.parent_id, toggle.id);
    const hover = await nav.act(env.page, { generation: res.generation, candidate_id: toggle.id, via: 'hover', kind_hint: 'toggle' }, env.ctx);
    assert.equal(hover.ok, true, JSON.stringify(hover));
    const out = await stepOn(env, '产品列表');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.ok(new URL(out.result.url).pathname === '/p1');
  } finally { await env.close(); }
});

test('NAV-V-06 target=_blank opens in the current page; window.open is reported', { skip }, async () => {
  const env = await open(fx.blankRoutes());
  try {
    const blank = await stepOn(env, '独立窗口页');
    assert.equal(blank.result.ok, true, JSON.stringify(blank.result));
    assert.equal(blank.result.via, 'goto');
    assert.equal(new URL(blank.result.url).pathname, '/blank-target');
    assert.equal(env.context.pages().length, 1);
    await env.page.goto(env.system.origin + '/index');
    const popup = await stepOn(env, '脚本新窗口');
    assert.equal(popup.result.ok, false);
    assert.equal(popup.result.error, 'NEW_PAGE_OPENED');
  } finally { await env.close(); }
});

test('NAV-V-06 AJAX lazy subtree is perceived after expanding', { skip }, async () => {
  const env = await open(fx.lazyRoutes());
  try {
    const expand = await stepOn(env, '基础数据');
    assert.equal(expand.result.ok, true, JSON.stringify(expand.result));
    assert.equal(expand.result.effect.dom_changed, true);
    const out = await stepOn(env, '字典管理');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.equal(new URL(out.result.url).pathname, '/dict');
  } finally { await env.close(); }
});

test('NAV-V-06 confirm() dialogs are dismissed, never accepted', { skip }, async () => {
  const env = await open(fx.dialogRoutes());
  try {
    const out = await stepOn(env, '带确认的页');
    assert.equal(out.result.ok, false);
    assert.equal(out.result.error, 'UNSAFE_DIALOG');
    assert.ok(env.page.url().endsWith('/index'));
  } finally { await env.close(); }
});

test('NAV-V-07 writes are blocked before leaving the browser; POST queries pass', { skip }, async () => {
  for (const [label, error] of [['写入页', 'UNSAFE_WRITE_BLOCKED'], ['保存页', 'UNSAFE_WRITE_BLOCKED']]) {
    const env = await open(fx.writeRoutes(), '/index', { ring: true });
    try {
      const out = await stepOn(env, label);
      assert.equal(out.result.ok, false, JSON.stringify(out.result));
      assert.equal(out.result.error, error);
      assert.equal(out.result.unsafe_effect, false, 'nothing reached the server');
      assert.ok(!env.system.hits.some(h => h.startsWith('PUT /api/x') || h === 'POST /api/saveUser'), env.system.hits.join(','));
    } finally { await env.close(); }
  }
  const env = await open(fx.writeRoutes(), '/index', { ring: true });
  try {
    const out = await stepOn(env, '查询页');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.ok(env.system.hits.includes('POST /api/listUsers'), 'POST query reached the server');
    // The ring is cleared by the following document navigation (existing behaviour);
    // list-API observation across SPA routes is covered by the ElementUI test.
  } finally { await env.close(); }
});

test('NAV-V-07 approval-style labels are perceived and safe; operations are flagged', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    const res = await nav.scan(env.page, { query: '待审批' }, env.ctx);
    const get = label => byLabel(res, label)[0];
    assert.equal(get('待审批').unsafe, false);
    assert.equal(get('已通过').unsafe, false);
    assert.equal(get('删除记录').unsafe, true);
    const refused = await nav.act(env.page, { generation: res.generation, candidate_id: get('删除记录').id, via: 'goto' }, env.ctx);
    assert.equal(refused.error, 'UNSAFE_ACTION_TARGET');
    await stepOn(env, '审批中心');
    const out = await stepOn(env, '待审批');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.equal(new URL(out.result.url).pathname, '/pendingapproval');
  } finally { await env.close(); }
});

test('NAV-V-08 ElementUI-style SPA without anchors (cursor driven, pushState routing)', { skip }, async () => {
  const env = await open(fx.spaRoutes(), '/app', { ring: true });
  try {
    const res = await nav.scan(env.page, { query: '订单列表' }, env.ctx);
    const toggle = byLabel(res, '订单管理')[0];
    const leaf = byLabel(res, '订单列表')[0];
    assert.ok(toggle && leaf, labelsOf(res).join(','));
    assert.equal(toggle.kind, 'toggle');
    assert.equal(leaf.parent_id, toggle.id);
    assert.equal(leaf.visible, false);
    const opened = await stepOn(env, '订单管理');
    assert.equal(opened.result.ok, true, JSON.stringify(opened.result));
    const out = await stepOn(env, '订单列表', { expectList: true });
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.equal(out.result.effect.url_changed, true);
    assert.ok(out.result.effect.new_list_api_count >= 1);
    const verified = await nav.verify(env.page, { expected: { labels: ['订单管理', '订单列表'] } }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'active_menu'));
  } finally { await env.close(); }
});

test('NAV-V-09 same-name candidates are all reported (caller disambiguates)', { skip }, async () => {
  const env = await open(fx.ambiguousRoutes());
  try {
    const res = await nav.scan(env.page, { query: '报表' }, env.ctx);
    assert.equal(byLabel(res, '报表').length, 2);
  } finally { await env.close(); }
});

test('NAV-V-09 a page without any recognisable menu structure has no clusters', { skip }, async () => {
  const env = await open(fx.noMenuRoutes());
  try {
    const res = await nav.scan(env.page, { query: '用户管理' }, env.ctx);
    assert.equal(res.candidates.length, 0);
    assert.equal(res.stats.clusters, 0);
  } finally { await env.close(); }
});

test('frame ids stay aligned with the wrapper listSameOriginFrames (workbench_frame_snapshot)', { skip }, async () => {
  const wrapper = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs'));
  const env = await open(fx.frameRoutes(), '/frameset');
  try {
    const mine = nav.listFrames(env.page, env.ctx.allowedOrigins).map(f => f.frameId);
    const theirs = wrapper.listSameOriginFrames(env.page, env.ctx.allowedOrigins).sameOrigin.map(f => f.frame_id);
    assert.deepEqual(mine, theirs);
    assert.deepEqual(mine, ['main', 'frame_1', 'frame_2']);
  } finally { await env.close(); }
});

test('stale generations are rejected instead of clicking a re-rendered element', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    const first = await nav.scan(env.page, { query: '首页' }, env.ctx);
    const home = byLabel(first, '首页')[0];
    await nav.scan(env.page, { query: '首页' }, env.ctx);
    const out = await nav.act(env.page, { generation: first.generation, candidate_id: home.id }, env.ctx);
    assert.equal(out.error, 'STALE_SCAN');
  } finally { await env.close(); }
});

test('scan stays read-only: the DOM is not mutated and no requests are issued', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    await env.page.waitForTimeout(80);
    const before = await env.page.evaluate(() => document.documentElement.outerHTML);
    const hitsBefore = env.system.hits.length;
    await nav.scan(env.page, { query: '首页' }, env.ctx);
    const after = await env.page.evaluate(() => document.documentElement.outerHTML);
    assert.equal(after, before);
    assert.equal(env.system.hits.length, hitsBefore);
  } finally { await env.close(); }
});

test('pages outside the Workbench scope are refused', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    const out = await nav.scan(env.page, {}, { ...env.ctx, allowedOrigins: new Set(['https://elsewhere.example']) });
    assert.equal(out.error, 'WORKBENCH_PAGE_OUTSIDE_SCOPE');
  } finally { await env.close(); }
});

test('NAV-V-21 workbench_nav_shot captures the viewport and refuses out-of-scope pages', { skip }, async () => {
  const env = await open(fx.jspRoutes());
  try {
    const ok = await nav.shot(env.page, { clip: { x: 0, y: 0, width: 240, height: 160 } }, env.ctx);
    assert.equal(ok.ok, true, JSON.stringify(ok));
    assert.ok(ok.data_url.startsWith('data:image/jpeg;base64,'));
    const invalid = await nav.shot(env.page, { clip: { x: -1, y: 0, width: 10, height: 10 } }, env.ctx);
    assert.equal(invalid.error, 'INVALID_CLIP');
    const refused = await nav.shot(env.page, {}, { ...env.ctx, allowedOrigins: new Set(['https://elsewhere.example']) });
    assert.equal(refused.error, 'WORKBENCH_PAGE_OUTSIDE_SCOPE');
  } finally { await env.close(); }
});

test('NAV-V-22 metismenu wrapper class mm-show does not mark a collapsed submenu expanded', { skip }, async () => {
  const env = await open(fx.metismenuRoutes());
  try {
    const first = await nav.scan(env.page, { query: '云视频预约待审核' }, env.ctx);
    const toggle = byLabel(first, '云视频预约')[0];
    const leaf = byLabel(first, '云视频预约待审核')[0];
    assert.ok(toggle && leaf);
    assert.equal(toggle.expanded, false, 'mm-show on the outer container is not the submenu state');
    assert.equal(leaf.visible, false);
    assert.equal(leaf.parent_id, toggle.id);

    const opened = await stepOn(env, '云视频预约');
    assert.equal(opened.result.ok, true, JSON.stringify(opened.result));
    assert.equal(opened.result.effect.children_visible, true);

    const out = await stepOn(env, '云视频预约待审核');
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.ok(new URL(out.result.url).pathname.endsWith('/cloudvideoappointlist'));
  } finally { await env.close(); }
});

test('NAV-V-23 collapsed ElementUI sidebar: wrapper dedup, hover popup, then leaf navigation', { skip }, async () => {
  const env = await open(fx.elementCollapseRoutes());
  try {
    const first = await nav.scan(env.page, { query: '证明申请' }, env.ctx);
    const toggles = byLabel(first, '云证明工作台');
    assert.equal(toggles.length, 1, `expected one deduped toggle, got ${toggles.length}: ${JSON.stringify(toggles)}`);
    const toggle = toggles[0];
    assert.equal(toggle.kind, 'toggle');
    assert.equal(toggle.expanded, false);
    assert.equal(toggle.href_path, null, 'submenu wrapper must not borrow a deep leaf href');
    const leaf = byLabel(first, '证明申请')[0];
    assert.equal(leaf.visible, false);
    assert.equal(leaf.parent_id, toggle.id);

    const opened = await stepOn(env, '云证明工作台', { via: 'hover' });
    assert.equal(opened.result.ok, true, JSON.stringify(opened.result));
    assert.ok(
      opened.result.effect.children_visible || opened.result.effect.visible_items_increased,
      JSON.stringify(opened.result.effect),
    );

    const out = await stepOn(env, '证明申请');
    assert.equal(out.candidate.visible, true);
    assert.equal(out.result.ok, true, JSON.stringify(out.result));
    assert.ok(new URL(out.result.url).pathname.endsWith('/staging/proofApply'));
    const verified = await nav.verify(env.page, {
      expected: { href_path: '/staging/proofApply', labels: ['云证明工作台', '证明申请'] },
    }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'));
  } finally { await env.close(); }
});

test('NAV-V-24 high-level click timeout falls back to a verified coordinate click', { skip }, async () => {
  const env = await open(fx.unstableRoutes());
  try {
    const res = await nav.scan(env.page, { query: '抖动菜单' }, env.ctx);
    const wobble = byLabel(res, '抖动菜单')[0];
    assert.ok(wobble, labelsOf(res).join(','));
    const out = await nav.act(env.page, {
      generation: res.generation, candidate_id: wobble.id, via: 'click', kind_hint: wobble.kind,
    }, env.ctx);
    assert.equal(out.ok, true, JSON.stringify(out));
    assert.equal(out.fallback, true);
    assert.equal(out.effect.url_changed, true);
    assert.ok(new URL(out.url).pathname.endsWith('/clicked'));
  } finally { await env.close(); }
});

test('NAV-V-25 SPA cold boot via goto ignores /getRouters and waits for the real business list API', { skip }, async () => {
  const env = await open(fx.spaColdBootRoutes(), '/index', { ring: true });
  try {
    const res = await nav.scan(env.page, { query: '证明申请' }, env.ctx);
    const leaf = byLabel(res, '证明申请')[0];
    assert.ok(leaf);
    const out = await nav.act(env.page, {
      generation: res.generation, candidate_id: leaf.id, via: 'goto', expect_list_api: true,
    }, env.ctx);
    assert.equal(out.ok, true, JSON.stringify(out));
    assert.equal(out.via, 'goto');
    assert.ok(out.effect.new_list_api_count >= 1, `expected business list API, got ${JSON.stringify(out.effect)}`);
    assert.ok(
      out.new_apis.some(a => a.urlPath.includes('/cert/application/list')),
      `expected business list API in new_apis, got ${JSON.stringify(out.new_apis)}`,
    );
  } finally { await env.close(); }
});

test('NAV-V-26 vision shot returns viewport/clip and scan(point) resolves unlabeled toggle safely', { skip }, async () => {
  const html = `<!doctype html><html><head><meta charset="utf-8"><style>
    body{margin:0;font-family:sans-serif}
    #burger{position:fixed;left:12px;top:12px;width:40px;height:40px;cursor:pointer}
    #drawer{display:none;position:fixed;left:0;top:60px;width:220px}
    #drawer.open{display:block}
    #danger{position:fixed;left:260px;top:12px;width:80px;height:36px}
  </style></head><body>
    <button id="burger" onclick="document.getElementById('drawer').classList.add('open')"><span></span></button>
    <button id="danger">删除记录</button>
    <div id="drawer"><ul>
      <li><a href="/cloudvideoappointlist">云视频预约待审核</a></li>
      <li><a href="/home">首页</a></li>
      <li><a href="/admin">后台管理</a></li>
    </ul></div>
  </body></html>`;
  const routes = {
    '/index': html,
    '/cloudvideoappointlist': '<!doctype html><html><body><h1>云视频预约待审核</h1></body></html>',
  };
  const env = await open(routes, '/index');
  try {
    const shotRes = await nav.shot(env.page, { clip: { x: 0, y: 0, width: 300, height: 400 } }, env.ctx);
    assert.equal(shotRes.ok, true, JSON.stringify(shotRes));
    assert.ok(shotRes.data_url.startsWith('data:image/jpeg;base64,'));
    assert.deepEqual(shotRes.clip, { x: 0, y: 0, width: 300, height: 400 });
    assert.ok(shotRes.viewport.width >= 300 && shotRes.viewport.height >= 400);

    // Point on unsafe operation button must NOT emit a point_candidate_id.
    const unsafeScan = await nav.scan(env.page, { query: '云视频预约待审核', point: { x: 290, y: 28 } }, env.ctx);
    assert.equal(unsafeScan.stats.point_candidate_id, undefined, JSON.stringify(unsafeScan.stats));

    // Point on unlabeled hamburger icon resolves via elementFromPoint to a safe toggle candidate.
    const ptScan = await nav.scan(env.page, { query: '云视频预约待审核', point: { x: 30, y: 30 } }, env.ctx);
    assert.ok(ptScan.stats.point_candidate_id, JSON.stringify(ptScan.stats));
    const ptCand = ptScan.candidates.find(c => c.id === ptScan.stats.point_candidate_id);
    assert.ok(ptCand && ptCand.kind === 'toggle' && !ptCand.unsafe, JSON.stringify(ptCand));

    const opened = await nav.act(env.page, {
      generation: ptScan.generation, candidate_id: ptCand.id, via: 'click', kind_hint: 'toggle',
    }, env.ctx);
    assert.equal(opened.ok, true, JSON.stringify(opened));

    const after = await nav.scan(env.page, { query: '云视频预约待审核' }, env.ctx);
    const leaf = byLabel(after, '云视频预约待审核')[0];
    assert.ok(leaf && leaf.visible && leaf.rect && leaf.rect.w >= 8, JSON.stringify(leaf));
  } finally { await env.close(); }
});

// ---- pure safety rules (no browser needed) ----

test('safety: framework meta API classifier matches boot/router/dict endpoints without touching business lists', () => {
  const { isFrameworkMetaApi } = nav.safety;
  assert.equal(isFrameworkMetaApi('/cloudcertify/getRouters'), true);
  assert.equal(isFrameworkMetaApi('/api/getInfo?t=1'), true);
  assert.equal(isFrameworkMetaApi('/api/system/dict/data/type/proof_apply_status'), true);
  assert.equal(isFrameworkMetaApi('/api/meta/enums'), true);
  assert.equal(isFrameworkMetaApi('/cloudcertify/cert/application/list?pageNum=1'), false);
  assert.equal(isFrameworkMetaApi('/system/dict/type/list?pageNum=1'), false);
  assert.equal(isFrameworkMetaApi('/system/menu/list'), false);
  assert.equal(isFrameworkMetaApi('/api/orders'), false);
});

test('safety: write classification keeps POST queries and splits camelCase paths', () => {
  const { isWriteRequest, isOperationLabel, isSensitiveLabel } = nav.safety;
  assert.equal(isWriteRequest('PUT', 'http://a/x'), true);
  assert.equal(isWriteRequest('DELETE', 'http://a/x'), true);
  assert.equal(isWriteRequest('PATCH', 'http://a/x'), true);
  assert.equal(isWriteRequest('GET', 'http://a/saveUser'), false);
  assert.equal(isWriteRequest('POST', 'http://a/api/listUsers'), false);
  assert.equal(isWriteRequest('POST', 'http://a/api/getByPage'), false);
  assert.equal(isWriteRequest('POST', 'http://a/api/addressList'), false);
  assert.equal(isWriteRequest('POST', 'http://a/user/saveUser'), true);
  assert.equal(isWriteRequest('POST', 'http://a/doDelete.do'), true);
  assert.equal(isWriteRequest('POST', 'http://a/order/submit_order'), true);
  assert.equal(isOperationLabel('删除记录'), true);
  assert.equal(isOperationLabel('确认'), true);
  assert.equal(isOperationLabel('保存'), true);
  assert.equal(isOperationLabel('待审批'), false);
  assert.equal(isOperationLabel('已通过'), false);
  assert.equal(isOperationLabel('确认单'), false);
  assert.equal(isSensitiveLabel('修改密码'), true);
  assert.equal(isSensitiveLabel('13800138000'), true);
  assert.equal(isSensitiveLabel('admin@gov.cn'), true);
  assert.equal(isSensitiveLabel('云视频预约'), false);
  // P1 safety calibration: read-only POST tails & Chinese business menu nouns allowed;
  // legacy query-param writes, hash secret params, and icon-font delete labels blocked.
  assert.equal(isWriteRequest('POST', 'http://a/workflow/approve/list'), false);
  assert.equal(isWriteRequest('POST', 'http://a/api/audit/logs'), false);
  assert.equal(isWriteRequest('POST', 'http://a/api/pay/records'), false);
  assert.equal(isWriteRequest('POST', 'http://a/workflow/approve'), true);
  assert.equal(isWriteRequest('POST', 'http://a/user.do?action=delete'), true);
  assert.equal(isWriteRequest('POST', 'http://a/auth/logout'), true);
  assert.equal(isOperationLabel('付款管理'), false);
  assert.equal(isOperationLabel('支付流水'), false);
  assert.equal(isOperationLabel('转账记录'), false);
  assert.equal(isOperationLabel('发布管理'), false);
  assert.equal(isOperationLabel('我的提交'), false);
  assert.equal(isOperationLabel('立即支付'), true);
  assert.equal(isOperationLabel('确认付款'), true);
  assert.equal(isOperationLabel('\ue601删除'), true);
  assert.equal(nav.safety.hasSecretQueryKey('http://a/#/auth?token=abc'), true);
  assert.equal(nav.safety.hasSecretQueryKey('http://a/#/system/user?page=1'), false);
});

test('NAV-V-27 flat sibling javascript:void(0) menus do not chain into fake parent-child trees', { skip }, async () => {
  const html = `<!doctype html><html><body style="margin:0">
    <aside style="width:200px">
      <ul>
        <li><a href="javascript:void(0)" onclick="go('/home')">首页</a></li>
        <li><a href="javascript:void(0)" onclick="go('/orders')">订单管理</a></li>
        <li><a href="javascript:void(0)" onclick="go('/reports')">报表中心</a></li>
      </ul>
    </aside>
  </body></html>`;
  const env = await open({ '/index': html }, '/index');
  try {
    const res = await nav.scan(env.page, { query: '订单管理' }, env.ctx);
    const home = byLabel(res, '首页')[0];
    const orders = byLabel(res, '订单管理')[0];
    const reports = byLabel(res, '报表中心')[0];
    assert.ok(home && orders && reports);
    assert.deepEqual(home.path, []);
    assert.deepEqual(orders.path, []);
    assert.deepEqual(reports.path, []);
    assert.equal(orders.parent_id, null);
    assert.equal(reports.parent_id, null);
  } finally { await env.close(); }
});

test('NAV-V-28 hash-routed SPA preserves #/route in href_path and verify detects wrong vs right hash route', { skip }, async () => {
  const html = `<!doctype html><html><body style="margin:0">
    <nav style="width:220px">
      <a href="#/system/user">用户管理</a>
      <a href="#/system/role">角色管理</a>
    </nav>
    <main><h2 id="pg">首页</h2></main>
    <script>
      window.addEventListener('hashchange', () => {
        document.getElementById('pg').textContent = location.hash === '#/system/user' ? '用户管理' : '角色管理';
      });
    </script>
  </body></html>`;
  const env = await open({ '/spa': html }, '/spa#/system/role');
  try {
    const scanned = await nav.scan(env.page, { query: '用户管理' }, env.ctx);
    const userLink = byLabel(scanned, '用户管理')[0];
    const roleLink = byLabel(scanned, '角色管理')[0];
    assert.equal(userLink.href_path, '/spa#/system/user');
    assert.equal(roleLink.href_path, '/spa#/system/role');

    // Before clicking, verify MUST report contradiction (on #/system/role, not #/system/user).
    const beforeVerify = await nav.verify(env.page, {
      expected: { href_path: userLink.href_path, labels: ['用户管理'], known_href_paths: [roleLink.href_path] },
    }, env.ctx);
    assert.ok(beforeVerify.contradictions.some(c => c.name === 'landed_on_other_menu'), JSON.stringify(beforeVerify));
    assert.ok(!beforeVerify.signals.some(s => s.name === 'url_match'), JSON.stringify(beforeVerify));

    const acted = await nav.act(env.page, { generation: scanned.generation, candidate_id: userLink.id }, env.ctx);
    assert.equal(acted.ok, true, JSON.stringify(acted));
    const afterVerify = await nav.verify(env.page, {
      expected: { href_path: userLink.href_path, labels: ['用户管理'], known_href_paths: [roleLink.href_path] },
    }, env.ctx);
    assert.ok(afterVerify.signals.some(s => s.name === 'url_match' && s.strength === 'strong'), JSON.stringify(afterVerify));
    assert.deepEqual(afterVerify.contradictions, []);
  } finally { await env.close(); }
});

test('NAV-V-29 nested JSP layout table and large data table do not erase sidebar or body-teleported popup', { skip }, async () => {
  const bigRows = Array.from({ length: 400 }, (_, i) => `<tr><td>${i}</td><td><span>行${i}</span></td><td><b>v</b></td><td><i>c</i></td><td><u>d</u></td><td><em>e</em></td><td><small>f</small></td><td><a>详情${i}</a></td></tr>`).join('');
  const html = `<!doctype html><html><body style="margin:0">
    <table class="layout-shell"><tr>
      <td style="width:200px;vertical-align:top">
        <a href="/pay-mgmt">付款管理</a>
        <button type="button" title="删除"><i class="iconfont">\ue601</i></button>
      </td>
      <td>
        <table class="data-grid"><thead><tr><th>ID</th><th>名称</th></tr></thead><tbody>${bigRows}</tbody></table>
      </td>
    </tr></table>
    <div class="el-menu--popup" style="position:fixed;left:210px;top:40px">
      <a href="/teleported">弹窗子菜单</a>
    </div>
  </body></html>`;
  const env = await open({ '/index': html }, '/index');
  try {
    const res = await nav.scan(env.page, { query: '弹窗子菜单' }, env.ctx);
    const pay = byLabel(res, '付款管理')[0];
    const pop = byLabel(res, '弹窗子菜单')[0];
    const delBtn = byLabel(res, '删除')[0];
    assert.ok(pay && !pay.unsafe, JSON.stringify(pay));
    assert.ok(pop && pop.visible, JSON.stringify(pop));
    assert.ok(delBtn && delBtn.unsafe, JSON.stringify(delBtn));
  } finally { await env.close(); }
});

test('NAV-V-30 static logo h1, hover-on class, and max-height:0 accordion visibility are handled accurately', { skip }, async () => {
  const html = `<!doctype html><html><body style="margin:0">
    <header><h1>某政务协同平台</h1></header>
    <aside style="width:220px">
      <a href="javascript:;" class="hover-on">分组菜单</a>
      <div style="max-height:0;overflow:hidden"><a href="/hidden-leaf">折叠子项</a></div>
    </aside>
    <main>
      <div class="el-breadcrumb">首页 / 云视频预约 / 云视频预约待审核</div>
    </main>
  </body></html>`;
  const env = await open({ '/index': html }, '/index');
  try {
    const res = await nav.scan(env.page, { query: '折叠子项' }, env.ctx);
    const hiddenLeaf = byLabel(res, '折叠子项')[0];
    const groupItem = byLabel(res, '分组菜单')[0];
    assert.ok(hiddenLeaf && hiddenLeaf.visible === false, JSON.stringify(hiddenLeaf));
    assert.ok(groupItem && groupItem.active === false, JSON.stringify(groupItem));

    const v = await nav.verify(env.page, { expected: { labels: ['云视频预约待审核'] } }, env.ctx);
    assert.ok(v.signals.some(s => s.name === 'heading_match' && s.strength === 'weak'), JSON.stringify(v));
    const vHover = await nav.verify(env.page, { expected: { labels: ['分组菜单'] } }, env.ctx);
    assert.ok(!vHover.signals.some(s => s.name === 'active_menu'), JSON.stringify(vHover));
  } finally { await env.close(); }
});

test('NAV-V-31 iframe coordinateFallback adds enclosing iframe bounding-box offset', { skip }, async () => {
  const childHtml = `<!doctype html><html><body style="margin:0">
    <a id="moving" href="/child-target" style="display:inline-block;padding:8px 14px;position:relative">子框架菜单</a>
    <script>
      // Jitter layout slightly every frame so Playwright stability check times out and triggers coordinateFallback.
      let t = 0;
      setInterval(() => {
        t = (t + 1) % 2;
        document.getElementById('moving').style.left = (t * 2) + 'px';
      }, 30);
    </script>
  </body></html>`;
  const parentHtml = `<!doctype html><html><body style="margin:0">
    <div style="height:180px">顶部占位</div>
    <iframe src="/child" style="margin-left:260px;width:240px;height:120px;border:0"></iframe>
  </body></html>`;
  const routes = {
    '/parent': parentHtml,
    '/child': childHtml,
    '/child-target': '<!doctype html><html><body><h2>子框架菜单</h2></body></html>',
  };
  const env = await open(routes, '/parent');
  try {
    const scanned = await nav.scan(env.page, { query: '子框架菜单' }, env.ctx);
    const cand = byLabel(scanned, '子框架菜单')[0];
    assert.ok(cand && cand.frame !== 'main', JSON.stringify(cand));
    const acted = await nav.act(env.page, { generation: scanned.generation, candidate_id: cand.id }, env.ctx);
    assert.equal(acted.ok, true, JSON.stringify(acted));
    const verified = await nav.verify(env.page, { expected: { href_path: '/child-target', labels: ['子框架菜单'] } }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'), JSON.stringify(verified));
  } finally { await env.close(); }
});

test('NAV-V-32 act leaf expecting list API does not treat sidebar active CSS toggle alone as navigation', async () => {
  const { act } = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/workbench_nav/act.cjs'));
  let stateCalls = 0;
  const fakeElement = {
    click: async () => {},
  };
  const fakeFrame = {
    url: () => 'https://oa.example.test/index',
    evaluate: async (fn) => {
      if (fn.name === 'lookupCandidate') {
        return { status: 'ok', label: '证明申请', href: 'https://oa.example.test/staging/proofApply', target: '' };
      }
      if (fn.name === 'stateOf') {
        stateCalls += 1;
        // Simulate ElementUI toggling `.is-active` immediately after click while URL and heading stay unchanged.
        return {
          alive: true,
          sig: stateCalls === 1 ? '|el-menu-item' : '|el-menu-item is-active',
          childrenVisible: 0,
          visibleItems: 10,
          visibleIds: [],
          heading: '首页',
          domSize: 100,
        };
      }
      return null;
    },
    evaluateHandle: async () => ({
      asElement: () => fakeElement,
      dispose: async () => {},
    }),
  };
  const fakeContext = {
    route: async () => {},
    unroute: async () => {},
    on: () => {},
    off: () => {},
  };
  const fakePage = {
    url: () => 'https://oa.example.test/index',
    mainFrame: () => fakeFrame,
    frames: () => [fakeFrame],
    context: () => fakeContext,
    on: () => {},
    off: () => {},
  };
  const controller = new AbortController();
  // Abort shortly after two poll intervals so the unit test stays fast while proving no premature ok:true on sig toggle.
  setTimeout(() => controller.abort(), 700);
  const res = await act(
    fakePage,
    { generation: 1, candidate_id: 'main:2', via: 'click', kind_hint: 'link', expect_list_api: true },
    {
      allowedOrigins: new Set(['https://oa.example.test']),
      listFrames: () => [{ frameId: 'main', frame: fakeFrame, url: 'https://oa.example.test/index' }],
      networkRing: {
        getSeq: () => 0,
        getWriteSeq: () => 0,
        listNewListApisSince: () => [],
        listWriteRequestsSince: () => [],
      },
      targetKey: 't',
      signal: controller.signal,
    },
  );
  assert.equal(res.ok, false, JSON.stringify(res));
  assert.equal(res.error, 'NAVIGATION_CANCELLED', JSON.stringify(res));
  assert.ok(stateCalls >= 2, `expected polling to continue instead of returning ok on CSS toggle (calls=${stateCalls})`);
});
