'use strict';

// Real-browser tests for the workbench_nav primitives. Skipped when no Playwright is
// available (see fixtures.cjs for the environment variables).

const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const fx = require('./fixtures.cjs');

const root = path.join(__dirname, '..', '..', '..');
const nav = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/workbench_nav/index.cjs'));
const { readLandingState } = require(path.join(root, 'jiuwenswarm/channels/desktop/electron/workbench_nav/verify.cjs'));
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
  const expected = { href_path: found[0].href_path || '', labels: [label], known_href_paths: [] };
  return {
    expected,
    scan: res,
    candidate: found[0],
    result: await nav.act(env.page, {
      generation: res.generation, candidate_id: found[0].id, via: opts.via, expected,
      kind_hint: found[0].kind, expect_list_api: opts.expectList,
    }, env.ctx),
  };
}

async function boundAction(env, label) {
  const scan = await nav.scan(env.page, { query: label }, env.ctx);
  const candidate = byLabel(scan, label)[0];
  const expected = { labels: [label], href_path: candidate.href_path || '', known_href_paths: ['/other'] };
  const result = await nav.act(env.page, { generation: scan.generation, candidate_id: candidate.id, expected }, env.ctx);
  assert.ok(result.action_id, JSON.stringify(result));
  return { expected, action_id: result.action_id };
}

test('B3 binds the approved target to one page and consumes the verification once', { skip }, async () => {
  const env = await open({
    '/index': '<a href="/orders" target="_blank">订单</a>',
    '/orders': '<h1>订单</h1>',
  });
  env.ctx.requireBinding = true;
  try {
    const scan = await nav.scan(env.page, { query: '订单' }, env.ctx);
    assert.equal(scan.stats.nav_binding_version, 1);
    const base = { generation: scan.generation, candidate_id: byLabel(scan, '订单')[0].id };
    const invalid = await nav.act(env.page, { ...base, expected: {
      labels: ['订单'], href_path: '/other', known_href_paths: [],
    } }, env.ctx);
    assert.equal(invalid.dispatched, false);
    assert.equal(invalid.error, 'NAVIGATION_EXPECTED_MISMATCH');
    const proof = await boundAction(env, '订单');
    const other = await env.context.newPage();
    await other.goto(env.system.origin + '/orders');
    assert.equal((await nav.verify(other, proof, env.ctx)).error, 'NAVIGATION_RECEIPT_INVALID');
    const replies = await Promise.all([nav.verify(env.page, proof, env.ctx), nav.verify(env.page, proof, env.ctx)]);
    assert.equal(replies.filter(r => r.signals?.some(s => s.strength === 'strong')).length, 1);
    assert.equal(replies.filter(r => r.error === 'NAVIGATION_RECEIPT_INVALID').length, 1);
    assert.equal((await nav.verify(env.page, proof, env.ctx)).error, 'NAVIGATION_RECEIPT_INVALID');
    await env.page.goto(env.system.origin + '/index');
    const second = await boundAction(env, '订单');
    const changed = { ...second, expected: { ...second.expected, labels: ['其他'] } };
    assert.equal((await nav.verify(env.page, changed, env.ctx)).error, 'NAVIGATION_EXPECTED_MISMATCH');
    assert.equal((await nav.verify(env.page, second, env.ctx)).error, 'NAVIGATION_RECEIPT_INVALID');
    await env.page.goto(env.system.origin + '/index');
    const third = await boundAction(env, '订单');
    await env.page.reload();
    assert.equal((await nav.verify(env.page, third, env.ctx)).error, 'NAVIGATION_RECEIPT_INVALID');
  } finally { await env.close(); }
});

test('B3 invalidates late, cancelled and foreign-connection verification', { skip }, async () => {
  const { issueReceipt, consumeReceipt } = require(path.join(root,
    'jiuwenswarm/channels/desktop/electron/workbench_nav/scan.cjs'));
  const env = await open({ '/index': '<h1>订单</h1>' });
  try {
    const ctx = { ...env.ctx, connection: {} };
    const check = async () => ({ ok: true });
    const id = issueReceipt(env.page, ctx, {});
    assert.equal((await consumeReceipt(env.page, { ...ctx, connection: {} }, id, check)).error, 'NAVIGATION_RECEIPT_INVALID');
    const controller = new AbortController();
    const cancelled = issueReceipt(env.page, { ...ctx, signal: controller.signal }, {});
    controller.abort();
    assert.equal((await consumeReceipt(env.page, ctx, cancelled, check)).error, 'NAVIGATION_RECEIPT_INVALID');
    const pending = issueReceipt(env.page, ctx, {});
    const late = await consumeReceipt(env.page, ctx, pending, async () => {
      await env.page.reload();
      return { ok: true };
    });
    assert.equal(late.error, 'NAVIGATION_RECEIPT_INVALID');
    const superseded = issueReceipt(env.page, ctx, {});
    await nav.scan(env.page, { query: '订单' }, ctx);
    assert.equal((await consumeReceipt(env.page, ctx, superseded, check)).error, 'NAVIGATION_RECEIPT_INVALID');
  } finally { await env.close(); }
});

test('B4 rejects a hidden cache match, a wrong named frame and a login redirect', { skip }, async () => {
  const env = await open({
    '/index': `<a href="/orders" target="content" onclick="event.preventDefault();
       document.querySelector('[name=content]').src='/other'">订单</a>
       <section style="opacity:0"><iframe src="/orders"></iframe></section>
       <iframe name="content" src="/home"></iframe>`,
    '/home': '<h1>首页</h1>',
    '/orders': '<h1>订单</h1>',
    '/other': '<h1>订单</h1>',
    '/login': '<h1>订单</h1><input type="password">',
    '/menu': '<a href="/orders" onclick="event.preventDefault();location.href=\'/login\'">订单</a>',
  });
  env.ctx.requireBinding = true;
  try {
    const wrong = await boundAction(env, '订单');
    const result = await nav.verify(env.page, wrong, env.ctx);
    assert.deepEqual(result.contradictions, [{ name: 'landed_on_other_menu' }]);
    assert.equal(result.signals.length, 0);
    await env.page.goto(env.system.origin + '/menu');
    const login = await boundAction(env, '订单');
    const blocked = await nav.verify(env.page, login, env.ctx);
    assert.deepEqual(blocked.contradictions, [{ name: 'landing_error_page' }]);
  } finally { await env.close(); }
});

test('B4 refuses two changed content frames and accepts only the named destination', { skip }, async () => {
  const env = await open({
    '/index': `<button onclick="for (const f of document.querySelectorAll('iframe')) f.src='/orders'">订单</button>
      <iframe name="a" src="/home"></iframe><iframe name="b" src="/home"></iframe>`,
    '/named': `<a href="/orders" target="b">订单</a>
      <iframe name="a" src="/home"></iframe><iframe name="b" src="/home"></iframe>`,
    '/home': '<h1>首页</h1>', '/orders': '<h1>订单</h1>',
  });
  env.ctx.requireBinding = true;
  try {
    const ambiguous = await boundAction(env, '订单');
    const refused = await nav.verify(env.page, ambiguous, env.ctx);
    assert.deepEqual(refused.contradictions, [{ name: 'ambiguous_landing' }]);
    await env.page.goto(env.system.origin + '/named');
    const named = await boundAction(env, '订单');
    const verified = await nav.verify(env.page, named, env.ctx);
    assert.equal(verified.signals[0].strength, 'strong');
    assert.equal(verified.region.frame, 'frame_2');
  } finally { await env.close(); }
});

test('B4 requires selected menu and content transition for SPA, and rejects inactive headings', { skip }, async () => {
  const env = await open({
    '/index': `<nav><button onclick="this.setAttribute('aria-current','page');document.querySelector('main').innerHTML='<h1>订单</h1>'">订单</button></nav>
    <main><h1>首页</h1></main>`,
    '/static': `<nav><button onclick="history.pushState({}, '', '/next')">订单</button></nav><main><h1>订单</h1></main>`,
  });
  env.ctx.requireBinding = true;
  try {
    const click = await boundAction(env, '订单');
    const result = await nav.verify(env.page, click, env.ctx);
    assert.equal(result.signals[0].strength, 'medium');
    assert.equal(result.already_on_target, false);
    await env.page.goto(env.system.origin + '/static');
    const heading = await boundAction(env, '订单');
    const onlyHeading = await nav.verify(env.page, heading, env.ctx);
    assert.ok(onlyHeading.signals.every(s => s.strength === 'weak'));
  } finally { await env.close(); }
});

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
        expected: leafStep.expected, action_id: leafStep.result.action_id,
      }, env.ctx);
      assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'));
      assert.deepEqual(verified.contradictions, []);
    } finally { await env.close(); }
  });
}

test('NAV-V-03 verification without a receipt cannot authorize an existing page', { skip }, async () => {
  const env = await open(fx.jspRoutes(), '/cloudvideoappointeviewedlist');
  try {
    const verified = await nav.verify(env.page, {
      expected: { href_path: '/cloudvideoappointlist', labels: ['云视频预约待审核'], known_href_paths: ['/cloudvideoappointeviewedlist'] },
    }, env.ctx);
    assert.equal(verified.error, 'NAVIGATION_RECEIPT_INVALID');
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
    const verified = await nav.verify(env.page, { expected: out.expected, action_id: out.result.action_id }, env.ctx);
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
    const verified = await nav.verify(env.page, { expected: out.expected, action_id: out.result.action_id }, env.ctx);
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

test('B5 keeps independent actions and never promotes a same-label wrapper over its button', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><nav style="cursor:pointer">
      <div role="menuitem" aria-label="报表"><button onclick="record('button')"><span>报表</span></button></div>
      <div role="button" aria-label="订单" aria-expanded="false" onclick="record('parent')">
        <button aria-label="订单" onclick="event.stopPropagation();record('child')"><svg width="20" height="20"></svg></button>
      </div>
      <li role="menuitem"><a href="/orders">订单列表</a></li>
      <div role="menuitem" aria-label="操作"><button aria-label="删除订单">操作</button></div>
      </nav><script>window.actions=[];function record(name){actions.push(name);history.pushState({}, '', '/'+name)}</script>`,
    '/orders': '<h1>订单列表</h1>',
  });
  try {
    const scan = () => nav.scan(env.page, { query: '订单' }, env.ctx);
    const first = await scan();
    assert.deepEqual(byLabel(first, '报表').map(c => c.tag), ['button']);
    assert.deepEqual(byLabel(first, '订单列表').map(c => c.tag), ['a']);
    const [parent, child] = byLabel(first, '订单');
    assert.equal(parent.tag, 'div');
    assert.equal(child.tag, 'button');
    assert.equal(child.parent_id, parent.id);
    assert.equal(byLabel(first, '删除订单')[0].unsafe, true);
    const openChild = await nav.act(env.page, { generation: first.generation, candidate_id: child.id }, env.ctx);
    assert.equal(openChild.ok, true, JSON.stringify(openChild));
    assert.deepEqual(await env.page.evaluate(() => window.actions), ['child']);
    const next = await scan();
    const button = byLabel(next, '报表')[0];
    await env.page.evaluate(() => {
      const mask = document.createElement('div');
      mask.style.cssText = 'position:fixed;inset:0;z-index:1000';
      document.body.append(mask);
    });
    const blocked = await nav.act(env.page, { generation: next.generation, candidate_id: button.id }, env.ctx);
    assert.equal(blocked.dispatched, false);
    assert.deepEqual(await env.page.evaluate(() => window.actions), ['child']);
  } finally { await env.close(); }
});

test('B5 preserves controlled popup ownership and blocks a same-name editor or a risky icon', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><nav>
      <button aria-controls="popup" aria-expanded="true">报表</button>
      <div role="menuitem" aria-label="编辑"><input aria-label="编辑"></div>
      <span id="danger">删除订单</span>
      <button aria-labelledby="danger" aria-label="订单"><svg width="24" height="24"></svg></button>
      <div id="popup" role="menu"><button role="menuitemradio" aria-checked="false" aria-label="报表">
      <svg width="24" height="24"></svg></button></div></nav>`,
  });
  try {
    const first = await nav.scan(env.page, { query: '报表' }, env.ctx);
    const [parent, choice] = byLabel(first, '报表');
    assert.equal(choice.parent_id, parent.id);
    assert.deepEqual(choice.path, ['报表']);
    assert.equal(byLabel(first, '编辑').length, 0);
    assert.equal(byLabel(first, '删除订单')[0].unsafe, true);
    await env.page.evaluate(() => document.querySelector('[role="menuitemradio"]').setAttribute('aria-checked', 'true'));
    const result = await nav.act(env.page, { generation: first.generation, candidate_id: choice.id }, env.ctx);
    assert.equal(result.error, 'STALE_SCAN');
    assert.equal(result.dispatched, false);
    await env.page.evaluate(() => {
      const other = document.createElement('button');
      other.setAttribute('aria-controls', 'popup');
      other.textContent = '另一分组';
      document.querySelector('nav').append(other);
    });
    const ambiguous = await nav.scan(env.page, { query: '报表' }, env.ctx);
    assert.equal(byLabel(ambiguous, '报表').find(c => c.tag === 'button' && c.unsafe)?.unsafe, true);
  } finally { await env.close(); }
});

test('B1 keeps incomplete routes selectable without treating a clipped prefix as identity', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><nav>
      <a href="/${'x'.repeat(301)}">长链接</a>
      <a href="/list?token=private">受限链接</a>
      <a href="/list?page=1">正常链接</a></nav>`,
  });
  try {
    const scan = await nav.scan(env.page, { query: '链接' }, env.ctx);
    assert.equal(byLabel(scan, '长链接')[0].attempt_eligible, false);
    assert.equal(byLabel(scan, '受限链接')[0].attempt_eligible, false);
    assert.equal(byLabel(scan, '正常链接')[0].attempt_eligible, true);
    assert.ok(!JSON.stringify(scan).includes('private'));
  } finally { await env.close(); }
});

test('B1 frame scope follows the live frame, never its ordinal or a replacement at the same URL', { skip }, async () => {
  const env = await open({
    '/index': '<iframe name="a" src="/frame"></iframe><iframe name="b" src="/frame"></iframe>',
    '/frame': '<a href="/orders">订单列表</a>',
  });
  try {
    const read = async () => byLabel(await nav.scan(env.page, { query: '订单列表' }, env.ctx), '订单列表');
    const first = await read();
    assert.equal(first.length, 2);
    assert.notEqual(first[0].frame_scope, first[1].frame_scope);
    await env.page.evaluate(() => document.querySelector('iframe').remove());
    const [moved] = await read();
    assert.equal(moved.frame_scope, first[1].frame_scope);
    assert.notEqual(moved.frame, first[1].frame);
    await env.page.evaluate(() => {
      const old = document.querySelector('iframe');
      old.replaceWith(old.cloneNode());
    });
    await env.page.frameLocator('iframe').getByText('订单列表').waitFor();
    const [replacement] = await read();
    assert.notEqual(replacement.frame_scope, moved.frame_scope);
  } finally { await env.close(); }
});

test('B2 rejects recycled menu slots before dispatch, including direct links', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><nav><div data-order-id="A"><a href="/orders?a=1" aria-controls="detail"
      onclick="window.sent++;event.preventDefault();history.pushState({}, '', '/sent')">订单详情</a></div>
      <div id="detail"></div><div id="other"></div></nav><script>window.sent=0</script>`,
    '/orders': '<h1>订单详情</h1>',
    '/other': '<h1>别的页面</h1>',
  });
  try {
    for (const [attr, value, via] of [
      ['href', '/other', 'goto'], ['target', '_blank', 'click'], ['role', 'button', 'click'],
      ['aria-label', '删除订单', 'click'], ['aria-controls', 'other', 'click'], ['data-order-id', 'B', 'click'],
      ['data-invoice-key', 'B', 'click'], ['class', 'btn-danger', 'click'],
    ]) {
      await env.page.goto(env.system.origin + '/index');
      const scan = await nav.scan(env.page, { query: '订单详情' }, env.ctx);
      const leaf = byLabel(scan, '订单详情')[0];
      await env.page.evaluate(([key, val]) => {
        const a = document.querySelector('a');
        (key === 'data-order-id' ? a.parentElement : a).setAttribute(key, val);
      }, [attr, value]);
      const result = await nav.act(env.page, { generation: scan.generation, candidate_id: leaf.id, via }, env.ctx);
      assert.equal(result.error, 'STALE_SCAN', attr);
      assert.equal(result.dispatched, false);
      assert.equal(await env.page.evaluate(() => window.sent), 0);
      assert.equal(env.page.url(), env.system.origin + '/index');
    }
    assert.ok(!env.system.hits.some(hit => hit.endsWith('/other') || hit.endsWith('/orders')));
    const old = await nav.scan(env.page, { query: '订单详情' }, env.ctx);
    const oldLeaf = byLabel(old, '订单详情')[0];
    await env.page.evaluate(() => {
      document.querySelector('a').parentElement.dataset.orderId = 'B';
    });
    const next = await nav.scan(env.page, { query: '订单详情' }, env.ctx);
    const nextLeaf = byLabel(next, '订单详情')[0];
    assert.equal(nextLeaf.id, oldLeaf.id);
    assert.equal(nextLeaf.href_path, oldLeaf.href_path);
    const stale = await nav.act(env.page, { generation: old.generation, candidate_id: oldLeaf.id }, env.ctx);
    assert.deepEqual(stale, { ok: false, error: 'STALE_SCAN', dispatched: false });
    assert.equal(await env.page.evaluate(() => window.sent), 0);
    await env.page.evaluate(() => {
      const overlay = document.createElement('div');
      overlay.style.cssText = 'position:fixed;inset:0;z-index:999';
      document.body.append(overlay);
    });
    const covered = await nav.act(env.page, { generation: next.generation, candidate_id: nextLeaf.id, via: 'goto' }, env.ctx);
    assert.equal(covered.error, 'STALE_SCAN');
    assert.equal(covered.dispatched, false);
    assert.equal(env.page.url(), env.system.origin + '/index');
  } finally { await env.close(); }
});

test('B2 guards scroll, cancellation and duplicate dispatch in the same browser turn', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><div style="height:1900px"></div>
      <a href="/orders" onclick="event.preventDefault();window.count++;history.pushState({}, '', '/opened')">订单</a>
      <script>window.count=0</script>`,
  });
  try {
    const next = async () => {
      await env.page.goto(env.system.origin + '/index');
      const scan = await nav.scan(env.page, { query: '订单' }, env.ctx);
      return { generation: scan.generation, candidate_id: byLabel(scan, '订单')[0].id };
    };
    let args = await next();
    await env.page.evaluate(() => {
      window.addEventListener('scroll', () => document.querySelector('a').setAttribute('data-key', 'new'), { once: true });
    });
    const drift = await nav.act(env.page, args, env.ctx);
    assert.equal(drift.error, 'STALE_SCAN');
    assert.equal(drift.dispatched, false);
    assert.equal(await env.page.evaluate(() => window.count), 0);

    args = await next();
    const controller = new AbortController();
    controller.abort();
    const stopped = await nav.act(env.page, args, { ...env.ctx, signal: controller.signal });
    assert.equal(stopped.error, 'NAVIGATION_CANCELLED');
    assert.equal(stopped.dispatched, false);
    assert.equal(await env.page.evaluate(() => window.count), 0);

    args = await next();
    const [first, concurrent] = await Promise.all([nav.act(env.page, args, env.ctx), nav.act(env.page, args, env.ctx)]);
    assert.equal(first.ok, true, JSON.stringify(first));
    assert.equal(concurrent.error, 'NAVIGATION_BUSY');
    assert.equal((await nav.act(env.page, args, env.ctx)).error, 'STALE_SCAN');
    assert.equal(await env.page.evaluate(() => window.count), 1);
  } finally { await env.close(); }
});

test('B2 rejects foreign tab generations and replacement frames at the same URL', { skip }, async () => {
  const env = await open({
    '/index': '<iframe name="nav" src="/frame"></iframe>',
    '/frame': '<a href="/next">订单</a>',
    '/next': '<h1>订单</h1>',
  });
  try {
    const other = await env.context.newPage();
    await other.goto(env.system.origin + '/index');
    const scan = await nav.scan(env.page, { query: '订单' }, env.ctx);
    const args = { generation: scan.generation, candidate_id: byLabel(scan, '订单')[0].id };
    await nav.scan(other, { query: '订单' }, env.ctx);
    assert.equal((await nav.act(other, args, env.ctx)).error, 'STALE_SCAN');
    await env.page.evaluate(() => {
      const frame = document.querySelector('iframe');
      frame.replaceWith(frame.cloneNode());
    });
    await env.page.waitForSelector('iframe');
    await env.page.frameLocator('iframe').getByText('订单').waitFor();
    const changed = await nav.act(env.page, args, env.ctx);
    assert.equal(changed.error, 'STALE_SCAN');
    assert.equal(changed.dispatched, false);
    assert.ok(!env.system.hits.includes('GET /next'));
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
    const verified = await nav.verify(env.page, { expected: out.expected, action_id: out.result.action_id }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'));
  } finally { await env.close(); }
});

test('NAV-V-24 unstable target times out before input without coordinate fallback', { skip }, async () => {
  const env = await open(fx.unstableRoutes());
  try {
    const res = await nav.scan(env.page, { query: '抖动菜单' }, env.ctx);
    const wobble = byLabel(res, '抖动菜单')[0];
    assert.ok(wobble, labelsOf(res).join(','));
    const out = await nav.act(env.page, {
      generation: res.generation, candidate_id: wobble.id, via: 'click', kind_hint: wobble.kind,
    }, env.ctx);
    assert.equal(out.error, 'NOT_CLICKABLE');
    assert.equal(out.dispatched, false);
    assert.equal(out.reason, 'unstable');
    assert.equal(env.page.url(), env.system.origin + '/index');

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

    assert.equal(new URL(env.page.url()).hash, '#/system/role');
    const expected = { href_path: userLink.href_path, labels: ['用户管理'], known_href_paths: [roleLink.href_path] };
    const acted = await nav.act(env.page, { generation: scanned.generation, candidate_id: userLink.id, expected }, env.ctx);
    assert.equal(acted.ok, true, JSON.stringify(acted));
    const afterVerify = await nav.verify(env.page, { expected, action_id: acted.action_id }, env.ctx);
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

    const state = await env.page.evaluate(readLandingState, { leaf: '分组菜单' });
    assert.ok(state.heading.includes('云视频预约待审核'));
    assert.equal(state.activeLeaf, false);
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
    const expected = { href_path: '/child-target', labels: ['子框架菜单'], known_href_paths: [] };
    const acted = await nav.act(env.page, { generation: scanned.generation, candidate_id: cand.id, expected }, env.ctx);
    assert.equal(acted.ok, true, JSON.stringify(acted));
    const verified = await nav.verify(env.page, { expected, action_id: acted.action_id }, env.ctx);
    assert.ok(verified.signals.some(s => s.name === 'url_match' && s.strength === 'strong'), JSON.stringify(verified));
  } finally { await env.close(); }
});

test('NAV-V-32 act leaf expecting list API does not treat sidebar active CSS toggle alone as navigation', { skip }, async () => {
  const env = await open({
    '/index': `<!doctype html><a href="/proof" onclick="event.preventDefault();this.classList.add('active');
      window.sent=(window.sent||0)+1">证明申请</a>`,
  });
  try {
    const scan = await nav.scan(env.page, { query: '证明申请' }, env.ctx);
    const controller = new AbortController();
    const action = nav.act(env.page, {
      generation: scan.generation, candidate_id: byLabel(scan, '证明申请')[0].id, expect_list_api: true,
    }, { ...env.ctx, signal: controller.signal });
    await env.page.waitForFunction(() => window.sent === 1);
    await env.page.waitForTimeout(550);
    controller.abort();
    const result = await action;
    assert.equal(result.error, 'NAVIGATION_CANCELLED');
    assert.equal(result.dispatched, true);
    assert.equal(await env.page.evaluate(() => window.sent), 1);
    assert.equal(env.page.url(), env.system.origin + '/index');
  } finally { await env.close(); }
});
