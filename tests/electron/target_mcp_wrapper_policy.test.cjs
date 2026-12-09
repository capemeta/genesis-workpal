'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  blockedToolResponse,
  filterServerMessage,
  isHighRiskActionArgs,
  resolveWorkbenchActionPolicy,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

test('resolveWorkbenchActionPolicy defaults to unrestricted and recognizes read_only / guided_auto', () => {
  assert.equal(resolveWorkbenchActionPolicy({}), 'unrestricted');
  assert.equal(resolveWorkbenchActionPolicy({ WORKBENCH_ACTION_POLICY: 'read_only' }), 'read_only');
  assert.equal(resolveWorkbenchActionPolicy({ WORKBENCH_ACTION_POLICY: 'GUIDED_AUTO' }), 'guided_auto');
  assert.equal(resolveWorkbenchActionPolicy({ WORKBENCH_ACTION_POLICY: 'invalid' }), 'unrestricted');
});

test('filterServerMessage hides write tools in read_only and eval tools in guided_auto without breaking unrestricted', () => {
  const serverMsg = {
    jsonrpc: '2.0',
    id: 1,
    result: {
      tools: [
        { name: 'browser_snapshot' },
        { name: 'browser_click' },
        { name: 'browser_type' },
        { name: 'browser_fill_form' },
        { name: 'browser_evaluate' },
        { name: 'browser_run_code_unsafe' },
        { name: 'browser_close' },
      ],
    },
  };

  const unrestrictedNames = filterServerMessage(serverMsg, 'unrestricted').result.tools.map(t => t.name);
  assert.ok(unrestrictedNames.includes('browser_click'));
  assert.ok(unrestrictedNames.includes('browser_evaluate'));
  assert.ok(!unrestrictedNames.includes('browser_close'));

  const readOnlyNames = filterServerMessage(serverMsg, 'read_only').result.tools.map(t => t.name);
  assert.deepEqual(readOnlyNames, ['browser_snapshot']);
  const workbenchReadOnlyNames = filterServerMessage(serverMsg, 'read_only', { includeWorkbenchTools: true })
    .result.tools.map(t => t.name);
  assert.deepEqual(workbenchReadOnlyNames, [
    'browser_snapshot',
    'workbench_page_profile',
    'workbench_frame_snapshot',
    'workbench_capture_api',
    'workbench_capture_screenshot_data',
    'workbench_list_visible_links',
    'workbench_read_visible_table',
    'workbench_list_apis',
  ]);
  assert.ok(!workbenchReadOnlyNames.includes('workbench_frame_click'));
  assert.ok(!workbenchReadOnlyNames.includes('workbench_collect_paginated_table'));

  const guidedNames = filterServerMessage(serverMsg, 'guided_auto').result.tools.map(t => t.name);
  const guidedWorkbenchNames = filterServerMessage(serverMsg, 'guided_auto', { includeWorkbenchTools: true })
    .result.tools.map(t => t.name);
  assert.ok(guidedWorkbenchNames.includes('workbench_read_visible_table'));
  assert.ok(guidedWorkbenchNames.includes('workbench_follow_visible_link'));
  assert.ok(guidedWorkbenchNames.includes('workbench_page_profile'));
  assert.ok(guidedWorkbenchNames.includes('workbench_frame_click'));
  assert.ok(guidedWorkbenchNames.includes('workbench_capture_api'));
  assert.ok(guidedWorkbenchNames.includes('workbench_collect_paginated_table'));
  assert.ok(!unrestrictedNames.includes('workbench_read_visible_table'));
  assert.ok(!unrestrictedNames.includes('workbench_list_visible_links'));
  assert.ok(!unrestrictedNames.includes('workbench_follow_visible_link'));
  assert.ok(!unrestrictedNames.includes('workbench_page_profile'));
  assert.ok(!unrestrictedNames.includes('workbench_frame_click'));
  assert.ok(!unrestrictedNames.includes('workbench_capture_api'));
  assert.ok(!unrestrictedNames.includes('workbench_collect_paginated_table'));
  assert.ok(guidedNames.includes('browser_snapshot'));
  assert.ok(guidedNames.includes('browser_click'));
  assert.ok(guidedNames.includes('browser_fill_form'));
  assert.ok(!guidedNames.includes('browser_evaluate'));
  assert.ok(!guidedNames.includes('browser_run_code_unsafe'));
  assert.ok(!guidedNames.includes('browser_run_code'));
});

test('blockedToolResponse enforces read_only hard block and guided_auto high-risk submit interception', () => {
  const clickNormal = {
    jsonrpc: '2.0',
    id: 2,
    method: 'tools/call',
    params: { name: 'browser_click', arguments: { element: '展开更多详情' } },
  };
  const clickSubmit = {
    jsonrpc: '2.0',
    id: 3,
    method: 'tools/call',
    params: { name: 'browser_click', arguments: { element: '提交审批通过按钮' } },
  };
  const clickPay = {
    jsonrpc: '2.0',
    id: 4,
    method: 'tools/call',
    params: { name: 'browser_click', arguments: { target: 'button#confirm-payment', text: 'Confirm Payment' } },
  };
  const evalCall = {
    jsonrpc: '2.0',
    id: 5,
    method: 'tools/call',
    params: { name: 'browser_evaluate', arguments: { expression: 'document.cookie' } },
  };

  // Unrestricted allows normal & submit clicks (preserves existing browser sideview behavior).
  assert.equal(blockedToolResponse(clickNormal, 'unrestricted'), null);
  assert.equal(blockedToolResponse(clickSubmit, 'unrestricted'), null);
  const upload = { ...clickNormal, params: { name: 'browser_file_upload', arguments: { paths: [] } } };
  assert.equal(blockedToolResponse(upload, 'unrestricted'), null);
  assert.match(blockedToolResponse(upload, 'guided_auto').result.content[0].text, /GUIDED_AUTO_POLICY_BLOCKED/);

  // read_only blocks all write tools.
  const roBlocked = blockedToolResponse(clickNormal, 'read_only');
  assert.equal(roBlocked?.result?.isError, true);
  assert.match(roBlocked.result.content[0].text, /READ_ONLY_POLICY_BLOCKED/);

  // guided_auto allows normal clicks, blocks eval, and intercepts high-risk submit/pay clicks.
  assert.equal(blockedToolResponse(clickNormal, 'guided_auto'), null);

  const evalBlocked = blockedToolResponse(evalCall, 'guided_auto');
  assert.equal(evalBlocked?.result?.isError, true);
  assert.match(evalBlocked.result.content[0].text, /GUIDED_AUTO_POLICY_BLOCKED/);

  const submitBlocked = blockedToolResponse(clickSubmit, 'guided_auto');
  assert.equal(submitBlocked?.result?.isError, true);
  assert.match(submitBlocked.result.content[0].text, /REQUIRES_HUMAN_CONFIRMATION/);

  const payBlocked = blockedToolResponse(clickPay, 'guided_auto');
  assert.equal(payBlocked?.result?.isError, true);
  assert.match(payBlocked.result.content[0].text, /REQUIRES_HUMAN_CONFIRMATION/);

  assert.equal(isHighRiskActionArgs('browser_press_key', { key: 'Enter', element: '确认删除' }), true);
  assert.equal(isHighRiskActionArgs('browser_press_key', { key: 'Tab', element: '确认删除' }), false);
  assert.equal(isHighRiskActionArgs('browser_type', { submit: true }), true);
  assert.equal(isHighRiskActionArgs('browser_handle_dialog', { accept: true }), true);
  assert.equal(isHighRiskActionArgs('browser_handle_dialog', { accept: false }), false);

  // guided_auto blocks typing or filling password/credential fields.
  const typePwd = {
    jsonrpc: '2.0',
    id: 6,
    method: 'tools/call',
    params: { name: 'browser_type', arguments: { element: '登录密码输入框', text: 's3cr3t' } },
  };
  const fillPwd = {
    jsonrpc: '2.0',
    id: 7,
    method: 'tools/call',
    params: { name: 'browser_fill_form', arguments: { fields: [{ name: 'user_password', value: '123456' }] } },
  };
  assert.match(blockedToolResponse(typePwd, 'guided_auto').result.content[0].text, /SECRET_FIELD_BLOCKED/);
  assert.match(blockedToolResponse(fillPwd, 'guided_auto').result.content[0].text, /SECRET_FIELD_BLOCKED/);
  assert.equal(blockedToolResponse(typePwd, 'unrestricted'), null);
});


test('guardedContext enforces scoped multi-target allowlist and hides non-allowlisted pages', () => {
  const {
    guardedContext,
    isHighRiskElementMetadata,
    resolveAllowedTargetIds,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  assert.deepEqual(
    resolveAllowedTargetIds({ PLAYWRIGHT_MCP_ALLOWED_TARGETS: ' t-a , t-b ,, ' }),
    ['t-a', 't-b'],
  );

  const hostUiPage = { id: 'host-ui', url: () => 'http://127.0.0.1:5173/workpal' };
  const pageA = { id: 'app-a', url: () => 'https://studio.corp.test' };
  const pageB = { id: 'app-b', url: () => 'https://oa.corp.test' };
  const realContext = {
    pages: () => [hostUiPage, pageA, pageB],
    browser: () => null,
  };

  const proxyCtx = guardedContext(realContext, pageA, [pageB]);
  const visible = proxyCtx.pages();
  assert.equal(visible.length, 2);
  assert.deepEqual(
    visible.map(p => p.url()),
    ['https://studio.corp.test', 'https://oa.corp.test'],
  );

  assert.equal(isHighRiskElementMetadata({ type: 'submit', innerText: '确定' }), true);
  assert.equal(isHighRiskElementMetadata({ tag: 'button', type: '', inForm: true, innerText: '确定保存' }), true);
  assert.equal(isHighRiskElementMetadata({ tag: 'button', type: 'submit', inForm: false, inNav: true, title: '标签管理' }), false);
  assert.equal(isHighRiskElementMetadata({ tag: 'button', type: 'submit', inForm: true, innerText: '搜索' }), false);
  assert.equal(isHighRiskElementMetadata({ innerText: '确认报送' }), true);
  assert.equal(isHighRiskElementMetadata({ ariaLabel: 'Approve Request' }), true);
  assert.equal(isHighRiskElementMetadata({ innerText: '智能体' }), false);
});


test('verifyLiveDomHighRisk and createNetworkRingCollector enforce live DOM gate and redact secrets', async () => {
  const {
    verifyLiveDomHighRisk,
    createNetworkRingCollector,
    JsonLineStdioTransport,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  // Live DOM check detects hidden submit semantics on ambiguous icon button.
  const fakePage = {
    url: () => 'https://orders.example.test/form',
    locator: selector => ({ evaluate: async () => ({
      origin: selector === '#other-frame' ? 'https://outside.example.test' : 'https://orders.example.test',
      type: selector === '#opaque-input' ? 'password' : 'submit',
      innerText: '', ariaLabel: '确认报送', hasSubmitGuard: false,
    }) }),
  };
  const highRiskHit = await verifyLiveDomHighRisk(fakePage, 'browser_click', { target: 'e42' });
  assert.ok(highRiskHit);
  assert.equal(highRiskHit.type, 'submit');
  assert.equal((await verifyLiveDomHighRisk(fakePage, 'browser_type', { target: '#opaque-input' })).code, 'SECRET_FIELD_BLOCKED');
  assert.equal((await verifyLiveDomHighRisk(fakePage, 'browser_click', { target: '#other-frame' })).code, 'WORKBENCH_TARGET_UNVERIFIED');

  // Transport intercepts guided_auto browser_click when live DOM probe flags high risk.
  const prevPolicy = process.env.WORKBENCH_ACTION_POLICY;
  process.env.WORKBENCH_ACTION_POLICY = 'guided_auto';
  try {
    const sent = [];
    const forwarded = [];
    const transport = new JsonLineStdioTransport({ getActivePage: () => fakePage });
    transport.send = async msg => sent.push(msg);
    transport.onmessage = msg => forwarded.push(msg);
    await transport._handleMessage({
      jsonrpc: '2.0',
      id: 99,
      method: 'tools/call',
      params: { name: 'browser_click', arguments: { target: '#btn-ok' } },
    });
    assert.equal(forwarded.length, 0);
    assert.equal(sent.length, 1);
    assert.equal(sent[0].result.isError, true);
    assert.match(sent[0].result.content[0].text, /REQUIRES_HUMAN_CONFIRMATION/);
  } finally {
    if (prevPolicy === undefined) delete process.env.WORKBENCH_ACTION_POLICY;
    else process.env.WORKBENCH_ACTION_POLICY = prevPolicy;
  }

  // Network ring collector captures 200 JSON responses and redacts sensitive fields.
  const listeners = [];
  const netPage = { on: (ev, fn) => { if (ev === 'response') listeners.push(fn); } };
  const ring = createNetworkRingCollector();
  ring.attachPage(netPage, 'target-1');
  await listeners[0]({
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ total: 2, items: [{ id: 1, access_token: 'secret-tok', name: 'Agent A' }] }),
    url: () => 'http://127.0.0.1:8100/api/agents?page=1',
    request: () => ({ method: () => 'GET', postData: () => null }),
  });
  const apis = ring.listApis('target-1');
  assert.equal(apis.length, 1);
  assert.equal(apis[0].totalCount, 2);
  const rec = ring.getApiRecord('target-1', apis[0].reqId);
  assert.equal(rec.data.items[0].access_token, '[REDACTED]');
});


test('isWorkbenchSession isolates workbench MCP tools & network collector away from normal task-space sessions', () => {
  const {
    isWorkbenchSession,
    JsonLineStdioTransport,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  // Normal task-space main agent session: must stay completely clean (no workbench tools).
  assert.equal(isWorkbenchSession({ PLAYWRIGHT_MCP_SESSION_ID: 'sess-task-001' }), false);
  assert.equal(isWorkbenchSession({}), false);

  // Workbench sessions (by prefix, explicit policy, or multi-target allowlist): opt in.
  assert.equal(isWorkbenchSession({ PLAYWRIGHT_MCP_SESSION_ID: 'workbench:studio' }), true);
  assert.equal(isWorkbenchSession({ WORKBENCH_ACTION_POLICY: 'read_only' }), true);
  assert.equal(isWorkbenchSession({ WORKBENCH_ACTION_POLICY: 'guided_auto' }), true);
  assert.equal(isWorkbenchSession({ PLAYWRIGHT_MCP_ALLOWED_TARGETS: 'target-a,target-b' }), true);

  // Verify JsonLineStdioTransport only appends workbench_* tools when includeWorkbenchTools is true.
  const toolsMsg = {
    jsonrpc: '2.0',
    id: 10,
    result: { tools: [{ name: 'browser_snapshot' }, { name: 'browser_click' }] },
  };
  const captured = [];
  const origWrite = process.stdout.write;
  process.stdout.write = (chunk, cb) => {
    captured.push(JSON.parse(String(chunk)));
    if (typeof cb === 'function') cb();
    return true;
  };
  try {
    const mainAgentTransport = new JsonLineStdioTransport(null);
    void mainAgentTransport.send(toolsMsg);
    const workbenchTransport = new JsonLineStdioTransport({ includeWorkbenchTools: true });
    void workbenchTransport.send(toolsMsg);
  } finally {
    process.stdout.write = origWrite;
  }

  const mainTools = captured[0].result.tools.map(t => t.name);
  assert.deepEqual(mainTools, ['browser_snapshot', 'browser_click']);
  const wbTools = captured[1].result.tools.map(t => t.name);
  assert.ok(wbTools.includes('workbench_list_apis'));
  assert.ok(wbTools.includes('workbench_export_api_data'));
  assert.ok(wbTools.includes('workbench_switch_target'));
});

test('Workbench checks live origins at dispatch and discards results after redirects', async () => {
  const { JsonLineStdioTransport, createNetworkRingCollector, isWorkbenchUrlAllowed } =
    require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const origins = new Set(['https://orders.example.test']);
  const isAllowed = url => isWorkbenchUrlAllowed(url, origins);
  let pageUrl = 'https://orders.example.test/orders';
  const transport = new JsonLineStdioTransport({ canReadPage: () => isAllowed(pageUrl), canNavigateTo: isAllowed });
  const forwarded = [];
  const replies = [];
  transport.onmessage = msg => forwarded.push(msg.id);
  const originalWrite = process.stdout.write;
  process.stdout.write = (chunk, cb) => {
    replies.push(JSON.parse(String(chunk)));
    cb?.();
    return true;
  };
  try {
    await transport._handleMessage({ id: 1, method: 'tools/call', params: {
      name: 'browser_navigate', arguments: { url: 'https://outside.example.test/' },
    } });
    await transport._handleMessage({ id: 2, method: 'tools/call', params: { name: 'browser_snapshot' } });
    pageUrl = 'https://outside.example.test/';
    await transport.send({ id: 2, result: { content: [{ type: 'text', text: 'unscoped content' }] } });
    await transport._handleMessage({ id: 3, method: 'tools/call', params: { name: 'browser_snapshot' } });
  } finally {
    process.stdout.write = originalWrite;
  }
  assert.deepEqual(forwarded, [2]);
  assert.deepEqual(replies.map(reply => reply.result.content[0].text), Array(3).fill('WORKBENCH_PAGE_OUTSIDE_SCOPE'));
  assert.equal(isAllowed('https://user@orders.example.test/orders'), false);

  const ring = createNetworkRingCollector(origins);
  let onResponse;
  ring.attachPage({ on: (_event, callback) => { onResponse = callback; } }, 'orders');
  let unscopedDataRead = false;
  await onResponse({ url: () => pageUrl, status: () => 200, headers: () => ({ 'content-type': 'application/json' }),
    text: async () => { unscopedDataRead = true; return '[]'; } });
  assert.equal(unscopedDataRead, false);
  assert.deepEqual(ring.listApis('orders'), []);
});

test('Workbench accessibility snapshots keep root controls and omit embedded frame contents', async () => {
  const { guardedContext } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const snapshot = '- heading "Orders"\n- iframe [ref=e7]:\n  - textbox "Embedded frame"\n- button "Next" [ref=e8]';
  const page = { ariaSnapshot: async () => snapshot };
  assert.equal(await guardedContext({}, page).pages()[0].ariaSnapshot(), snapshot);
  const scopedPage = guardedContext({}, page, [], { rootSnapshotsOnly: true }).pages()[0];
  const scoped = await scopedPage.ariaSnapshot();
  assert.match(scoped, /heading "Orders"/);
  assert.match(scoped, /Next.*e8/);
  assert.doesNotMatch(scoped, /Embedded frame/);
});

test('workbench_capture_api policy, safe POST list detection, pagination params, and post-action delta signals', async () => {
  const {
    blockedToolResponse,
    detectApiPaginationParams,
    isSafeReadOnlyListPost,
    JsonLineStdioTransport,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  // read_only allows cached single-page workbench_capture_api, blocks fetch_all_pages=true.
  const singleApi = {
    jsonrpc: '2.0', id: 11, method: 'tools/call',
    params: { name: 'workbench_capture_api', arguments: { req_id: 'cdp-api-1', fetch_all_pages: false } },
  };
  const pagedApi = {
    jsonrpc: '2.0', id: 12, method: 'tools/call',
    params: { name: 'workbench_capture_api', arguments: { req_id: 'cdp-api-1', fetch_all_pages: true } },
  };
  assert.equal(blockedToolResponse(singleApi, 'read_only'), null);
  assert.match(blockedToolResponse(pagedApi, 'read_only').result.content[0].text, /READ_ONLY_POLICY_BLOCKED/);
  assert.equal(blockedToolResponse(pagedApi, 'guided_auto'), null);

  // Safe read-only list POST detection blocks write endpoints and allows read-only list queries.
  assert.equal(isSafeReadOnlyListPost({ method: 'POST', itemsPath: 'rows', urlPath: '/api/cert/apply/list' }), true);
  assert.equal(isSafeReadOnlyListPost({ method: 'POST', itemsPath: 'rows', urlPath: '/api/cert/apply/delete' }), false);
  assert.equal(isSafeReadOnlyListPost({ method: 'POST', itemsPath: 'rows', urlPath: '/api/order/submit' }), false);
  assert.equal(isSafeReadOnlyListPost({ method: 'POST', itemsPath: '', urlPath: '/api/cert/apply/list' }), false);

  // Pagination param detection from query, JSON body, and RuoYi/JSP form-urlencoded body.
  assert.deepEqual(
    detectApiPaginationParams('https://oa.test/api/list?pageNum=1&pageSize=20', null),
    { pageParam: 'pageNum', pageSizeParam: 'pageSize' },
  );
  assert.deepEqual(
    detectApiPaginationParams('https://oa.test/api/query', { current: 1, limit: 50 }),
    { pageParam: 'current', pageSizeParam: 'limit' },
  );
  assert.deepEqual(
    detectApiPaginationParams('https://oa.test/cert/list', null, { pageNum: '1', pageSize: '10', status: '0' }),
    { pageParam: 'pageNum', pageSizeParam: 'pageSize' },
  );

  // Replay headers keep auth/custom headers for same-origin replay and strip forbidden/hop-by-hop headers.
  const { extractReplayHeaders, createNetworkRingCollector } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const safeReplay = extractReplayHeaders({
    Authorization: 'Bearer jwt-demo',
    'X-Token': 'abc',
    Cookie: 'sid=123',
    Host: 'oa.test',
    'sec-fetch-mode': 'cors',
  });
  assert.deepEqual(safeReplay, { Authorization: 'Bearer jwt-demo', 'X-Token': 'abc' });

  // Verify listApis never leaks replayHeaders or raw auth tokens to the model.
  const formListeners = [];
  const formRing = createNetworkRingCollector(new Set(['https://oa.test']));
  formRing.attachPage({ on: (ev, fn) => { if (ev === 'response') formListeners.push(fn); } }, 't-form');
  await formListeners[0]({
    status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ total: 25, rows: [{ id: 1, status: '待审' }] }),
    url: () => 'https://oa.test/cert/apply/list',
    request: () => ({
      method: () => 'POST',
      headers: () => ({ 'content-type': 'application/x-www-form-urlencoded', Authorization: 'Bearer secret-jwt' }),
      postData: () => 'pageNum=1&pageSize=10&status=0',
    }),
  });
  const formApis = formRing.listApis('t-form');
  assert.equal(formApis.length, 1);
  assert.equal(formApis[0].detectedPageParam, 'pageNum');
  assert.equal(formApis[0].paginatable, true);
  assert.equal('replayHeaders' in formApis[0], false);
  assert.doesNotMatch(JSON.stringify(formApis), /secret-jwt/);

  // Post-action delta signals appended after successful click.
  const prevPolicy = process.env.WORKBENCH_ACTION_POLICY;
  process.env.WORKBENCH_ACTION_POLICY = 'guided_auto';
  const replies = [];
  const origWrite = process.stdout.write;
  process.stdout.write = (chunk, cb) => {
    replies.push(JSON.parse(String(chunk)));
    cb?.();
    return true;
  };
  try {
    const transport = new JsonLineStdioTransport({
      getActivePage: () => ({
        url: () => 'https://cert.test/index',
        locator: () => ({ evaluate: async () => ({ origin: 'https://cert.test', tag: 'li', type: '', inForm: false, innerText: '证明申请' }) }),
      }),
      captureActionBefore: () => ({ url: 'https://cert.test/index', apiSeq: 1, targetId: 't1' }),
      buildActionDelta: async () => ({
        url_changed: true,
        current_url: 'https://cert.test/cert/apply',
        new_list_apis: [{ reqId: 'cdp-api-2', method: 'POST', urlPath: '/api/cert/apply/list', totalCount: 328 }],
      }),
    });
    transport.onmessage = async msg => {
      await transport.send({ jsonrpc: '2.0', id: msg.id, result: { content: [{ type: 'text', text: 'Clicked' }] } });
    };
    await transport._handleMessage({
      jsonrpc: '2.0', id: 21, method: 'tools/call',
      params: { name: 'browser_click', arguments: { target: 'e12', element: '证明申请' } },
    });
  } finally {
    process.stdout.write = origWrite;
    if (prevPolicy === undefined) delete process.env.WORKBENCH_ACTION_POLICY;
    else process.env.WORKBENCH_ACTION_POLICY = prevPolicy;
  }
  assert.equal(replies.length, 1);
  assert.equal(replies[0].result.content.length, 2);
  assert.match(replies[0].result.content[1].text, /Workbench Post-Action Signals/);
  assert.match(replies[0].result.content[1].text, /cdp-api-2/);
});

test('extractVisibleTable expands rectangular JSP rowspan cells, skips ElementUI fixed clones, and parses SPA totals', () => {
  const vm = require('node:vm');
  const { extractVisibleTable } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  const cell = (text, opts = {}) => ({
    tagName: opts.tagName || 'TD',
    innerText: text,
    colSpan: opts.colSpan || 1,
    rowSpan: opts.rowSpan || 1,
    scope: opts.scope || '',
    getClientRects: () => [{ width: 20, height: 12 }],
    querySelector: () => null,
  });
  const row = (cells) => ({
    cells,
    getClientRects: () => [{ width: 100, height: 20 }],
    matches: () => false,
  });

  // Main ElementUI table + fixed-right clone table + JSP rowspan rows
  const mainTable = {
    tHead: { rows: [row([cell('部门', { tagName: 'TH' }), cell('状态', { tagName: 'TH' })])] },
    tBodies: [{
      rows: [
        row([cell('市场监管', { rowSpan: 2 }), cell('已通过')]),
        row([cell('待审核')]),
      ],
    }],
    rows: [],
    getClientRects: () => [{ width: 400, height: 100 }],
    closest: () => null,
    querySelector: () => null,
  };
  const fixedClone = {
    tHead: { rows: [row([cell('操作', { tagName: 'TH' })])] },
    tBodies: [{ rows: [row([cell('查看')])] }],
    rows: [],
    getClientRects: () => [{ width: 80, height: 100 }],
    closest: sel => (sel.includes('.el-table__fixed-right') ? {} : null),
    querySelector: () => null,
  };
  const activePageEl = {
    textContent: '2',
    getClientRects: () => [{ width: 20, height: 20 }],
  };

  const sandbox = {
    window: { location: { href: 'https://cert.test/cert/apply' } },
    getComputedStyle: () => ({ visibility: 'visible' }),
    document: {
      body: { innerText: '证明申请列表 共 156 条' },
      querySelectorAll: sel => {
        if (sel === 'table') return [mainTable, fixedClone];
        if (sel.includes('.el-pagination .number.active')) return [activePageEl];
        return [];
      },
    },
  };
  const rawOut = vm.runInNewContext(`(${extractVisibleTable.toString()})({ index: 1, expectedUrl: 'https://cert.test/cert/apply', expectedHeaders: [], requireUniqueTable: true, recognizeClassicHeaders: true })`, sandbox);
  const out = JSON.parse(JSON.stringify(rawOut));
  assert.deepEqual(out.columns, ['部门', '状态']);
  assert.deepEqual(out.records, [
    { 部门: '市场监管', 状态: '已通过' },
    { 部门: '市场监管', 状态: '待审核' },
  ]);
  assert.equal(out.pagination.page, 2);
  assert.equal(out.pagination.totalRowsOnly, 156);
});
