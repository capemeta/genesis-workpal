'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  captureApiDataset,
  collectPaginatedTable,
  followVisibleLink,
  readVisibleTable,
  blockedToolResponse,
  filterServerMessage,
  isHighRiskActionArgs,
  resolveWorkbenchActionPolicy,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

test('API coverage distinguishes count agreement, truncation, conflict and invalid schema', async () => {
  const origin = 'https://inventory.example';
  const rec = { url: origin + '/items', method: 'GET', itemsPath: 'items', totalCount: 2 };
  const ring = { getApiRecord: () => rec };
  const capture = () => captureApiDataset({}, ring, 'inventory-tab', { req_id: 'page-1' }, new Set([origin]), 'read_only');
  rec.data = { items: [{ id: 'A' }, { id: 'B' }] };
  assert.equal((await capture()).coverage.status, 'unknown');
  rec.totalCount = 1;
  assert.equal((await capture()).coverage.reason, 'ROW_COUNT_CONFLICT');
  rec.totalCount = 2001;
  rec.data.items = Array.from({ length: 2001 }, (_, i) => ({ id: String(i) }));
  const limited = await capture();
  assert.equal(limited.records.length, 2000);
  assert.equal(limited.coverage.status, 'partial');
  assert.equal(limited.coverage.reason, 'API_CAPTURE_LIMIT');
  rec.data = { error: 'Please sign in' };
  assert.equal((await capture()).error, 'API_RECORD_SCHEMA_MISMATCH');
  rec.totalCount = 0;
  rec.data = { items: [] };
  assert.deepEqual((await capture()).records, []);
  assert.equal((await capture()).coverage.status, 'unknown');
});

test('transport cancels a local pagination loop by request id, including on close', async () => {
  const { JsonLineStdioTransport } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  let active;
  const transport = new JsonLineStdioTransport({
    async handleCustomTool(message, signal) {
      active = signal;
      await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
      return { id: message.id, result: {} };
    },
  });
  const replies = [];
  transport.send = async message => replies.push(message);
  const call = id => transport._handleMessage({ method: 'tools/call', id, params: { name: 'workbench_collect_paginated_table' } });
  const cancel = id => transport._handleMessage({ method: 'notifications/cancelled', params: { requestId: id } });
  const first = call(1);
  await cancel(2);
  assert.equal(active.aborted, false);
  await call(2);
  assert.match(replies[0].result.content[0].text, /DATASET_BUSY/);
  await cancel(1);
  assert.equal(active.aborted, true);
  await first;
  const second = call(3);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(active.aborted, false);
  await transport.close();
  assert.equal(active.aborted, true);
  await second;
});

test('pagination limit remains visible when the last batch crosses the cap', async () => {
  const origin = 'https://queue.example';
  const page = {
    url: () => origin + '/queue',
    evaluate: async () => ({ columns: ['Key'], records: [{ Key: 'A' }, { Key: 'B' }] }),
  };
  const result = await collectPaginatedTable(page, { max_records: 1 }, new Set([origin]));
  assert.deepEqual(result.records, [{ Key: 'A' }]);
  assert.equal(result.coverage.status, 'partial');
  assert.equal(result.coverage.reason, 'ROW_LIMIT_REACHED');
});

test('a cached response from before a same-address reload cannot verify the new document', async () => {
  const { createNetworkRingCollector } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const origin = 'https://orders.example';
  const documentUrl = origin + '/orders';
  const hooks = new Map();
  const frame = {};
  const page = { url: () => documentUrl, mainFrame: () => frame, on: (event, handler) => hooks.set(event, handler),
    evaluate: async () => null };
  const ring = createNetworkRingCollector(new Set([origin]));
  ring.attachPage(page, 'tab');
  const request = { method: () => 'GET', url: () => origin + '/api/orders', frame: () => frame };
  hooks.get('request')(request);
  const response = {
    request: () => request, url: () => origin + '/api/orders', status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }),
    text: async () => JSON.stringify({ items: [{ id: '001' }], total: 1 }),
  };
  await hooks.get('response')(response);
  const [record] = ring.listApis('tab', '/api/orders');
  const args = { req_id: record.reqId, expected_url: documentUrl };
  assert.equal((await captureApiDataset(page, ring, 'tab', args, new Set([origin]), 'read_only')).records.length, 1);
  hooks.get('framenavigated')(frame);
  await hooks.get('response')(response);
  assert.equal((await captureApiDataset(page, ring, 'tab', args, new Set([origin]), 'read_only')).error, 'API_RECORD_NOT_FOUND');
  assert.deepEqual(ring.listApis('tab', '/api/orders'), []);
});

test('single page observation refuses a different URL and detects navigation during the read', async () => {
  const origin = 'https://orders.example';
  const allowed = new Set([origin]);
  let url = origin + '/orders?team=A';
  let calls = 0;
  let changeDuringRead = false;
  const page = {
    url: () => url,
    evaluate: async (_fn, args) => {
      calls++;
      assert.deepEqual(args.expectedHeaders, ['Key']);
      if (changeDuringRead) url = origin + '/orders?team=B';
      return { columns: ['Key'], records: [{ Key: '001' }] };
    },
  };
  assert.equal((await readVisibleTable(page, 1, allowed, ['Key'], '', origin + '/orders?team=B')).error,
    'WORKBENCH_PAGE_MISMATCH');
  assert.equal(calls, 0);
  const observed = await readVisibleTable(page, 1, allowed, ['Key'], '', url);
  assert.deepEqual(observed.records, [{ Key: '001' }]);
  assert.equal((await readVisibleTable(page, 1, allowed, ['Key'], '', url, { column: 'Key', value: '1' })).error,
    'WORKBENCH_ROW_UNVERIFIED');
  assert.deepEqual((await readVisibleTable(page, 1, allowed, ['Key'], '', url, { column: 'Key', value: '001' })).records,
    [{ Key: '001' }]);
  changeDuringRead = true;
  assert.equal((await readVisibleTable(page, 1, allowed, ['Key'], '', url)).error, 'WORKBENCH_PAGE_CHANGED');
});

test('same-origin redirect does not prove arrival at an observed destination', async () => {
  const origin = 'https://orders.example';
  let url = origin + '/home';
  let nextUrl = origin + '/sign-in';
  let detached = 0;
  const session = {
    send: async () => ({ frameTree: { frame: { id: 'root' } } }),
    on() {},
    detach: async () => { detached++; },
  };
  const page = {
    url: () => url,
    evaluate: async () => 'ok',
    context: () => ({ newCDPSession: async () => session }),
    goto: async () => { url = nextUrl; return { ok: () => true }; },
  };
  assert.equal((await followVisibleLink(page, '/orders', new Set([origin]))).error, 'WORKBENCH_PAGE_MISMATCH');
  nextUrl = origin + '/orders';
  assert.deepEqual(await followVisibleLink(page, '/orders', new Set([origin])), { ok: true });
  assert.equal(detached, 2);
});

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
    'workbench_nav_scan',
    'workbench_nav_verify',
    'workbench_nav_shot',
    'workbench_read_visible_table',
    'workbench_list_apis',
    'workbench_inspect_api_schema',
  ]);
  // The menu-navigation step tool mutates the page, so it is never offered read-only.
  assert.ok(!workbenchReadOnlyNames.includes('workbench_nav_act'));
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
  assert.ok(!unrestrictedNames.includes('workbench_inspect_api_schema'));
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
  for (const args of [{ accept: true }, { accept: false }, { promptText: 'x' }, {}]) {
    assert.equal(isHighRiskActionArgs('browser_handle_dialog', args), true);
    for (const policy of ['read_only', 'guided_auto']) {
      const denied = blockedToolResponse({
        jsonrpc: '2.0', id: 9, method: 'tools/call', params: { name: 'browser_handle_dialog', arguments: args },
      }, policy);
      assert.equal(denied?.result?.isError, true);
    }
  }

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
  assert.equal(isHighRiskElementMetadata({ tag: 'button', type: 'submit', inForm: true, innerText: '搜索' }), true);
  assert.equal(isHighRiskElementMetadata({ tag: 'input', type: 'image', inForm: true, inNav:true, title:'Next' }), true);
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

test('workbench_capture_api policy, observation-only POST, pagination params, and post-action delta signals', async () => {
  const {
    blockedToolResponse,
    detectApiPaginationParams,
    paginationCapabilities,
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

  assert.deepEqual(paginationCapabilities('GET'), { paginatable: true, observationOnly: false });
  for (const method of ['POST', 'PUT', 'DELETE', 'unknown']) {
    assert.deepEqual(paginationCapabilities(method), { paginatable: false, observationOnly: true });
  }
  assert.deepEqual(paginationCapabilities('GET', true), { paginatable: false, observationOnly: true });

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
  assert.equal(formApis[0].paginatable, false);
  assert.equal(formApis[0].observationOnly, true);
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
      body: { innerText: '共 156 条' },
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
  assert.deepEqual(Array.from(out.sharedColumns), ['部门']);
});

test('a second in-flight, failed or evicted request cannot leave a unique replay receipt', async () => {
  const { createNetworkRingCollector } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const origin = 'https://order.example';
  const main = {};
  const documentUrl = origin + '/orders';
  const hooks = {};
  const ring = createNetworkRingCollector(new Set([origin]));
  ring.attachPage({mainFrame:()=>main, url:()=>documentUrl, on:(event, fn)=>{hooks[event]=fn;}}, 'one');
  const request = (frame = main) => ({method:()=>'GET', url:()=>origin + '/api', frame:()=>frame});
  const answer = async req => {
    hooks.request(req);
    await hooks.response({request:()=>req, url:req.url, status:()=>200, headers:()=>({'content-type':'application/json'}),
      text:async()=>JSON.stringify({items:[{key:'ok'}]})});
  };
  const exact = () => ring.exactResponses('one', documentUrl, '/api');
  await answer(request());
  assert.equal(exact().length, 1);
  hooks.request(request());
  assert.notEqual(exact().length, 1);
  for (let i=0; i<40; i++) ring.pushEntry('one', {url:origin+'/other'});
  await answer(request());
  assert.notEqual(exact().length, 1);
  hooks.framenavigated(main);
  await answer(request({}));
  assert.notEqual(exact().length, 1);
  hooks.framenavigated(main);
  await answer(request());
  assert.equal(exact().length, 1);
});


test('a changed login invalidates the whole browser lease without disclosing credentials', async () => {
  const { createIdentityGuard } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  let token = 'alpha';
  const page = {
    url: () => 'https://orders.example.test/list',
    context: () => ({ newCDPSession: async () => ({
      send: async name => name === 'Network.getCookies'
        ? { cookies: [{ name: 'sid', domain: 'orders.example.test', path: '/', value: token }] } : { entries: [] },
      detach: async () => {},
    }) }),
  };
  const guard = createIdentityGuard([page]);
  assert.equal(await guard(), true);
  token = 'beta';
  assert.equal(await guard(), false);
  assert.equal(guard.getLastFailure().reason, 'cookie_changed');
  assert.deepEqual(guard.getLastFailure().changed_keys, ['sid']);
  token = 'alpha';
  assert.equal(await guard(), false);
  assert.equal(await createIdentityGuard([{ ...page, context: () => { throw Error(); } }])(), false);
});

test('createIdentityGuard ignores SPA UI/navigation storage drift while catching real auth/identity changes and transient CDP retries', async () => {
  const { createIdentityGuard } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  let cookies = [
    { name: 'Admin-Token', domain: 'cert.example.test', path: '/', value: 'jwt-user-a' },
    { name: 'sidebarStatus', domain: 'cert.example.test', path: '/', value: '1' },
  ];
  let localEntries = [
    ['current', 'account-a'],
    ['activeMenu', '/index'],
    ['pro__sidebarStatus', 'expanded'],
    ['firstLogin', '1'],
    ['tags-view', '["/index"]'],
    ['active-menu', '/index'],
  ];
  let sessionEntries = [
    ['Admin-Token', 'jwt-user-a'],
    ['visitedViews', '["/index"]'],
    ['sessionObj', '{"url":"/index","time":1000}'],
    ['customTabCache', 'tab-1'],
  ];
  let failCdpOnce = false;

  const page = {
    url: () => 'https://cert.example.test/cert/apply',
    context: () => ({
      newCDPSession: async () => ({
        send: async (method, params) => {
          if (failCdpOnce) {
            failCdpOnce = false;
            throw new Error('Execution context was destroyed');
          }
          if (method === 'Network.getCookies') return { cookies };
          if (method === 'DOMStorage.getDOMStorageItems') {
            return { entries: params.storageId.isLocalStorage ? localEntries : sessionEntries };
          }
          return {};
        },
        detach: async () => {},
      }),
    }),
  };

  const guard = createIdentityGuard([page]);
  assert.equal(await guard(), true);

  // 1. Typical SPA menu navigation mutates UI cookie, volatile localStorage keys, and non-auth sessionStorage.
  cookies = [
    { name: 'Admin-Token', domain: 'cert.example.test', path: '/', value: 'jwt-user-a' },
    { name: 'sidebarStatus', domain: 'cert.example.test', path: '/', value: '0' },
  ];
  localEntries = [
    ['current', 'account-a'],
    ['activeMenu', '/cert/apply'],
    ['pro__sidebarStatus', 'collapsed'],
    ['firstLogin', '0'],
    ['tags-view', '["/index","/cert/apply"]'],
    ['active-menu', '/cert/apply'],
    // Arbitrary business/peripheral/app localStorage keys written on route mount must NOT false-trigger identity drift.
    ['GPY_PhotoPath_KEY', 'C:/temp/capture'],
    ['printer_preset_v2', '{"tray":1}'],
    ['dict_cache_2026', '[{"k":1}]'],
    ['lastLoginTime', '1798444270000'],
  ];
  sessionEntries = [
    ['Admin-Token', 'jwt-user-a'],
    ['visitedViews', '["/index","/cert/apply"]'],
    ['sessionObj', '{"url":"/api/cert/list","time":2000}'],
    ['customTabCache', 'tab-2'],
  ];
  assert.equal(await guard(), true);

  // 2. Single transient CDP error during navigation recovers on 1 retry.
  failCdpOnce = true;
  assert.equal(await guard(), true);

  // 3. Real identity change in sessionStorage token MUST invalidate and report safe key-only diagnostics.
  sessionEntries = [
    ['Admin-Token', 'jwt-user-b-SECRET-VALUE'],
    ['visitedViews', '["/index","/cert/apply"]'],
  ];
  assert.equal(await guard(), false);
  const failure = guard.getLastFailure();
  assert.equal(failure.reason, 'sessionStorage_changed');
  assert.deepEqual(failure.changed_keys, ['Admin-Token']);
  assert.ok(!JSON.stringify(failure).includes('SECRET-VALUE'));

  // 4. Real identity localStorage key ('current') change still invalidates as required by P5.0 contract.
  const localGuard = createIdentityGuard([page]);
  assert.equal(await localGuard(), true);
  localEntries = [
    ['current', 'account-b-SECRET'],
    ['activeMenu', '/cert/apply'],
  ];
  assert.equal(await localGuard(), false);
  assert.equal(localGuard.getLastFailure().reason, 'localStorage_changed');
  assert.deepEqual(localGuard.getLastFailure().changed_keys, ['current']);
  assert.ok(!JSON.stringify(localGuard.getLastFailure()).includes('SECRET'));

  // 5. Even an arbitrarily named localStorage key holding a JWT value MUST invalidate on change without leaking JWT.
  const jwtHeader = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9';
  const jwtPayloadA = 'eyJzdWIiOiJ1c2VyX2EiLCJuYW1lIjoiQWxpY2UifQ';
  const jwtPayloadB = 'eyJzdWIiOiJ1c2VyX2IiLCJuYW1lIjoiQm9iIn0';
  localEntries = [
    ['opaque_box', `${jwtHeader}.${jwtPayloadA}.sigA`],
    ['random_ui_widget', 'open'],
  ];
  const jwtGuard = createIdentityGuard([page]);
  assert.equal(await jwtGuard(), true);
  localEntries = [
    ['opaque_box', `${jwtHeader}.${jwtPayloadA}.sigA`],
    ['random_ui_widget', 'closed'],
    ['another_page_cache', '123'],
  ];
  assert.equal(await jwtGuard(), true);
  localEntries = [
    ['opaque_box', `${jwtHeader}.${jwtPayloadB}.sigB`],
    ['random_ui_widget', 'closed'],
  ];
  assert.equal(await jwtGuard(), false);
  assert.equal(jwtGuard.getLastFailure().reason, 'localStorage_changed');
  assert.deepEqual(jwtGuard.getLastFailure().changed_keys, ['opaque_box']);
  assert.ok(!JSON.stringify(jwtGuard.getLastFailure()).includes(jwtPayloadB));
});

test('extractSampleKeys and inferApiMeta flatten nested objects to scalar dot-paths and omit bare containers', () => {
  const {
    extractSampleKeys,
    inferApiMeta,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  // Row 0 has null for issuingDept, Row 1 has nested object -> must NOT emit bare "issuingDept"
  // and must emit scalar dot-paths "issuingDept.id" / "issuingDept.name".
  const rows = [
    {
      id: 1,
      issuingDept: null,
      status: { code: 'APPROVED', label: '已通过' },
      tags: ['urgent'],
      password: 'secret',
      auth: { token: 'tok', role: 'admin' },
      'a.b': 'flat',
      a: { b: 'nested-collision', c: 'safe' },
    },
    {
      id: 2,
      issuingDept: { id: 12, name: '市场服务审批股', meta: { level: 2 } },
      status: { code: 'PENDING', label: '待审核' },
      tags: ['normal'],
      emptyObj: {},
    },
  ];
  const meta = inferApiMeta({ data: { rows, total: 399 } });
  assert.equal(meta.itemsPath, 'data.rows');
  assert.equal(meta.totalCount, 399);
  assert.equal(meta.itemCount, 2);

  // Bare object/array/secret keys must NOT appear as groupable scalar keys.
  assert.ok(!meta.sampleKeys.includes('issuingDept'));
  assert.ok(!meta.sampleKeys.includes('status'));
  assert.ok(!meta.sampleKeys.includes('tags'));
  assert.ok(!meta.sampleKeys.includes('emptyObj'));
  assert.ok(!meta.sampleKeys.includes('password'));
  assert.ok(!meta.sampleKeys.includes('auth.token'));
  assert.ok(!meta.sampleKeys.includes('a'));

  // Scalar top-level and nested dot-paths must appear (and flat "a.b" wins over nested a.b).
  assert.ok(meta.sampleKeys.includes('id'));
  assert.ok(meta.sampleKeys.includes('a.b'));
  assert.ok(meta.sampleKeys.includes('a.c'));
  assert.ok(meta.sampleKeys.includes('issuingDept.id'));
  assert.ok(meta.sampleKeys.includes('issuingDept.name'));
  assert.ok(meta.sampleKeys.includes('issuingDept.meta.level'));
  assert.ok(meta.sampleKeys.includes('status.code'));
  assert.ok(meta.sampleKeys.includes('status.label'));
  assert.ok(meta.sampleKeys.includes('auth.role'));

  // BFS priority: >16 top-level scalar columns (up to 40) must not be crowded out by a fat nested object at key #2.
  const wideRow = { id: 1, creator: {} };
  for (let i = 0; i < 20; i += 1) wideRow.creator[`sub${i}`] = `v${i}`;
  for (let i = 1; i <= 25; i += 1) wideRow[`col${i}`] = i;
  const wideKeys = extractSampleKeys([wideRow], 40, 2);
  assert.equal(wideKeys.length, 40);
  assert.ok(wideKeys.includes('col25'));
  assert.ok(!wideKeys.includes('creator'));
  assert.ok(wideKeys.indexOf('col25') < wideKeys.indexOf('creator.sub0'));

  // 112-column wide API: populated columns at the tail must rank ahead of 60 all-null columns,
  // and observedKeyCount / schemaTruncated / nonScalarKeys must be accurately reported.
  const wide112 = { id: 1, tags: ['a', 'b'] };
  for (let i = 1; i <= 60; i += 1) wide112[`emptyCol${i}`] = null;
  for (let i = 1; i <= 50; i += 1) wide112[`bizCol${i}`] = `val-${i}`;
  wide112.issuingDept = { id: 9, name: '行政审批局' };
  const meta112 = inferApiMeta({ data: { rows: [wide112], total: 399 } });
  assert.equal(meta112.schemaTruncated, false);
  assert.equal(meta112.observedKeyCount, 113);
  assert.ok(meta112.sampleKeys.includes('issuingDept.name'));
  assert.ok(meta112.sampleKeys.includes('bizCol50'));
  assert.ok(meta112.sampleKeys.indexOf('bizCol50') < meta112.sampleKeys.indexOf('emptyCol1'));
  assert.ok(meta112.sampleKeys.indexOf('issuingDept.name') < meta112.sampleKeys.indexOf('emptyCol1'));
  assert.ok(meta112.nonScalarKeys.includes('tags'));
  assert.ok(meta112.nonScalarKeys.includes('issuingDept'));
  assert.equal(meta112.populatedKeyCount, 53);
});

test('alignDomTablesWithApi aligns UI headers to API fields across exact, nested, ellipsis, date, and enum partitions without leaking raw values', () => {
  const {
    alignDomTablesWithApi,
    extractSampleKeysMeta,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  const apiItems = [
    {
      id: 101,
      deleted: 0,
      issueDeptName: '上犹县',
      orgMirror: '上犹县',
      projectName: '翡翠云府电力专线工程',
      owner: { name: '陈河生' },
      applyTime: '2026-12-01 17:30:02',
      statusCode: 4,
      statusLabel: '已超时',
      secretToken: '上犹县',
    },
    {
      id: 102,
      deleted: 0,
      issueDeptName: '自然资源局',
      orgMirror: '自然资源局',
      projectName: '翡翠云府给水主管道安装工程',
      owner: { name: '周飞龙' },
      applyTime: '2026-12-02 09:15:00',
      statusCode: 2,
      statusLabel: '待审核',
      secretToken: '自然资源局',
    },
    {
      id: 103,
      deleted: 0,
      issueDeptName: '行政审批局',
      orgMirror: '行政审批局',
      projectName: '测试项目甲',
      owner: { name: '罗娟' },
      applyTime: '2026-12-03 10:00:00',
      statusCode: 1,
      statusLabel: '已办结',
      secretToken: '行政审批局',
    },
    {
      id: 104,
      deleted: 0,
      issueDeptName: '行政审批局',
      orgMirror: '行政审批局',
      projectName: '测试项目乙',
      owner: { name: '胡静' },
      applyTime: '2026-12-04 11:20:00',
      statusCode: 4,
      statusLabel: '已超时',
      secretToken: '行政审批局',
    },
  ];
  const { sampleKeys } = extractSampleKeysMeta(apiItems, 120, 2);

  // 1. Exact value alignment (including nested dot-path, ellipsis-truncated cell, date prefix)
  //    plus ambiguity detection and zero raw business data leakage.
  const domTables = [
    {
      table_index: 1,
      headers: ['颁证部门', '项目名称', '证明所属人', '申请日期', '状态', '操作'],
      sampleColumns: {
        颁证部门: ['上犹县', '自然资源局', '行政审批局', '行政审批局'],
        项目名称: ['翡翠云府电力专线工程', '翡翠云府给水主管道安...', '测试项目甲', '测试项目乙'],
        证明所属人: ['陈河生', '周飞龙', '罗娟', '胡静'],
        申请日期: ['2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04'],
        状态: ['已超时', '待审核', '已办结', '已超时'],
        操作: ['查看', '查看', '查看', '查看'],
      },
    },
  ];

  const aligned = alignDomTablesWithApi(domTables, apiItems, sampleKeys);
  assert.ok(aligned);
  assert.equal(aligned.tableIndex, 1);
  assert.equal(aligned.matchedColumns, 5);
  assert.deepEqual(aligned.unmatchedHeaders, ['操作']);

  const byHeader = Object.fromEntries(aligned.columns.map(c => [c.header, c]));
  assert.equal(byHeader['颁证部门'].field, 'issueDeptName');
  assert.equal(byHeader['颁证部门'].match, 'exact_value');
  assert.deepEqual(byHeader['颁证部门'].ambiguousWith, ['orgMirror']);
  assert.equal(byHeader['项目名称'].field, 'projectName');
  assert.equal(byHeader['证明所属人'].field, 'owner.name');
  assert.equal(byHeader['申请日期'].field, 'applyTime');
  // Readable label field ('statusLabel') must beat encoded partition field ('statusCode').
  assert.equal(byHeader['状态'].field, 'statusLabel');
  assert.equal(byHeader['状态'].match, 'exact_value');

  // Sensitive keys and raw cell values must NEVER appear in alignment output.
  const serialized = JSON.stringify(aligned);
  assert.ok(!serialized.includes('secretToken'));
  assert.ok(!serialized.includes('陈河生'));
  assert.ok(!serialized.includes('上犹县'));
  assert.ok(!serialized.includes('翡翠云府'));

  // 2. When API only exposes numeric enum code (no statusLabel), partition_match aligns '状态' -> 'statusCode'
  //    while refusing to align constant columns (all '已超时' vs deleted=0) or row-unique IDs.
  const codeOnlyRows = apiItems.map(({ statusLabel, orgMirror, ...rest }) => rest);
  const codeOnlyKeys = extractSampleKeysMeta(codeOnlyRows, 120, 2).sampleKeys;
  const codeAligned = alignDomTablesWithApi(domTables, codeOnlyRows, codeOnlyKeys);
  const codeByHeader = Object.fromEntries(codeAligned.columns.map(c => [c.header, c]));
  assert.equal(codeByHeader['状态'].field, 'statusCode');
  assert.equal(codeByHeader['状态'].match, 'partition_match');

  // Constant DOM column must NOT falsely partition-match constant API field (deleted=0).
  const constTables = [
    {
      table_index: 1,
      headers: ['状态'],
      sampleColumns: { 状态: ['已超时', '已超时', '已超时', '已超时'] },
    },
  ];
  const constAligned = alignDomTablesWithApi(constTables, codeOnlyRows, codeOnlyKeys);
  assert.equal(constAligned, null);

  // 3. Verify workbench_views.cjs injected listCapturedApis alignment script parses & runs cleanly
  //    with a leading empty row-number column (no header-to-cell off-by-one shift).
  const fs = require('node:fs');
  const viewsSrc = fs.readFileSync(
    require.resolve('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs'),
    'utf8',
  );
  const startMarker = 'const script = `((kw) => {';
  const startIdx = viewsSrc.indexOf(startMarker);
  const endIdx = viewsSrc.indexOf('})(${safeJsonArg(kw)})`;', startIdx);
  assert.ok(startIdx > 0 && endIdx > startIdx);
  const rawBody = viewsSrc.slice(startIdx + 'const script = `'.length, endIdx + 2) + '("")';
  const evalBody = rawBody.replace(/\\\\/g, '\\');
  const mkCell = (text) => ({ innerText: text, getClientRects: () => [1] });
  const hdr = { cells: [mkCell(''), mkCell('颁证部门'), mkCell('状态')], getClientRects: () => [1] };
  const row1 = { cells: [mkCell('1'), mkCell('上犹县'), mkCell('已超时')], getClientRects: () => [1] };
  const row2 = { cells: [mkCell('2'), mkCell('自然资源局'), mkCell('待审核')], getClientRects: () => [1] };
  const fakeTable = {
    tHead: { rows: [hdr] },
    tBodies: [{ rows: [row1, row2] }],
    rows: [hdr, row1, row2],
    getClientRects: () => [1],
    closest: () => null,
  };
  const fakeWin = {
    __genesisApiRing: [
      {
        reqId: 'api-1',
        method: 'GET',
        urlPath: '/api/cert/list',
        status: 200,
        itemsPath: 'rows',
        itemCount: 2,
        totalCount: 2,
        sampleKeys: ['issueDept', 'statusLabel'],
        populatedKeyCount: 2,
        data: {
          rows: [
            { issueDept: '上犹县', statusLabel: '已超时' },
            { issueDept: '自然资源局', statusLabel: '待审核' },
          ],
        },
      },
    ],
  };
  const fakeDoc = { querySelectorAll: () => [fakeTable] };
  const injectedResult = new Function('window', 'document', 'getComputedStyle', 'return ' + evalBody)(
    fakeWin,
    fakeDoc,
    () => ({ visibility: 'visible' }),
  );
  assert.equal(injectedResult.length, 1);
  assert.equal(injectedResult[0].tableAlignment.matchedColumns, 2);
  assert.deepEqual(
    injectedResult[0].tableAlignment.columns.map(c => [c.header, c.field]),
    [['颁证部门', 'issueDept'], ['状态', 'statusLabel']],
  );
});

test('extractEnumDictionaries extracts compact generic code-label dicts while skipping tables and redacted values', () => {
  const { extractEnumDictionaries } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const dicts = extractEnumDictionaries([
    {
      urlPath: '/api/system/dict/data/type/proof_apply_status',
      totalCount: 4,
      data: {
        code: 200,
        data: [
          { dictValue: '0', dictLabel: '待提交' },
          { dictValue: '2', dictLabel: '办理中' },
          { dictValue: '4', dictLabel: '已超时' },
          { dictValue: '5', dictLabel: '已办结' },
        ],
      },
    },
    {
      urlPath: '/api/meta/enums',
      data: {
        data: {
          orderState: [
            { code: 'A', name: '新建' },
            { code: 'B', name: '已完成' },
          ],
          secret_token: [
            { code: '1', name: '[REDACTED]' },
            { code: '2', name: '敏感' },
          ],
        },
      },
    },
    {
      // Paginated large business table (>60 rows) must be skipped
      urlPath: '/api/cert/apply/list?pageNum=1&pageSize=10',
      totalCount: 399,
      data: {
        rows: [
          { code: '1', name: '不应被当作字典1' },
          { code: '2', name: '不应被当作字典2' },
        ],
      },
    },
  ]);

  const byName = Object.fromEntries(dicts.map(d => [d.name, d]));
  assert.ok(byName.proof_apply_status, 'RuoYi dictValue/dictLabel dict should be extracted');
  assert.deepEqual(byName.proof_apply_status.map, {
    '0': '待提交',
    '2': '办理中',
    '4': '已超时',
    '5': '已办结',
  });
  assert.ok(byName.orderState, 'Nested code/name dict should be extracted');
  assert.deepEqual(byName.orderState.map, { A: '新建', B: '已完成' });
  assert.equal(byName.secret_token, undefined, 'Sensitive/redacted dicts must be skipped');
  assert.equal(dicts.some(d => Object.values(d.map).includes('不应被当作字典1')), false);
});

test('inspectApiSchema expands >120 wide-table keys up to 400 with depth-3 nesting, keyword ranking, and secret redaction', () => {
  const {
    createNetworkRingCollector,
    inferApiMeta,
    inspectApiSchema,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const ring = createNetworkRingCollector();
  const wideRow = {};
  for (let i = 1; i <= 155; i += 1) {
    wideRow[`col_${String(i).padStart(3, '0')}`] = `val_${i}`;
  }
  wideRow.awardingDeptName = '自然资源局';
  wideRow.org = { branch: { dept: { title: '行政审批局' } } };
  wideRow.auth_token = 'secret_should_never_expose';

  const payload = { code: 200, rows: [wideRow], total: 1 };
  const initialMeta = inferApiMeta(payload);
  assert.equal(initialMeta.sampleKeys.length, 120);
  assert.equal(initialMeta.schemaTruncated, true);
  assert.ok(initialMeta.observedKeyCount >= 156);
  assert.equal(initialMeta.sampleKeys.includes('awardingDeptName'), false);

  ring.pushEntry('tab-wide', {
    seq: 1,
    reqId: 'cdp-api-wide',
    method: 'GET',
    url: 'https://erp.example/api/wide/list',
    urlPath: '/api/wide/list',
    status: 200,
    ...initialMeta,
    data: payload,
    sizeBytes: 8192,
    capturedAt: Date.now(),
  });

  const expanded = inspectApiSchema(ring, 'tab-wide', 'cdp-api-wide', 'dept');
  assert.equal(expanded.error, undefined);
  assert.equal(expanded.schemaTruncated, false);
  assert.ok(expanded.sampleKeys.length >= 157);
  assert.ok(expanded.sampleKeys.includes('awardingDeptName'));
  assert.ok(expanded.sampleKeys.includes('org.branch.dept.title'), 'depth-3 scalar path must be discovered');
  assert.ok(
    expanded.sampleKeys.slice(0, 5).includes('awardingDeptName'),
    'keyword-matching keys must be prioritized first',
  );
  assert.equal(expanded.sampleKeys.includes('auth_token'), false, 'secret fields must be redacted');
  assert.equal(
    inspectApiSchema(ring, 'tab-wide', 'cdp-api-wide', '', 400, new Set(['https://other.example'])).error,
    'WORKBENCH_ORIGIN_NOT_ALLOWED',
  );
  assert.equal(inspectApiSchema(ring, 'tab-wide', 'missing-req').error, 'API_RECORD_NOT_FOUND');
});

test('reloadCurrentPage waits for live list API, blocks out-of-scope URLs, and aborts on write requests', async () => {
  const {
    createNetworkRingCollector,
    reloadCurrentPage,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  const allowed = new Set(['https://cloudcertify.remoteinquest.com:8443']);

  // 1. Happy path: reloads current allowed page and waits until a new GET list API arrives
  const ring = createNetworkRingCollector();
  let pageUrl = 'https://cloudcertify.remoteinquest.com:8443/staging/proofApply';
  const okPage = {
    url: () => pageUrl,
    reload: async () => {
      ring.pushEntry('tab-1', {
        seq: 10,
        reqId: 'cdp-reloaded-1',
        method: 'GET',
        url: 'https://cloudcertify.remoteinquest.com:8443/cloudcertify/cert/application/list',
        urlPath: '/cloudcertify/cert/application/list',
        status: 200,
        itemsPath: 'rows',
        itemCount: 3,
        totalCount: 3,
        sampleKeys: ['id', 'status'],
        paginatable: true,
        data: { rows: [{ id: 1, status: 2 }], total: 3 },
        sizeBytes: 128,
        capturedAt: Date.now(),
      });
    },
  };
  const seqBefore = ring.getSeq();
  const okRes = await reloadCurrentPage(okPage, ring, 'tab-1', allowed, { wait_ms: 800 });
  assert.equal(okRes.ok, true);
  assert.equal(okRes.reloaded, true);
  assert.equal(okRes.new_list_apis, 1);
  assert.equal(okRes.nav_start_seq, seqBefore);

  // 2. Out-of-scope URL must be rejected before reload
  const blockedPage = {
    url: () => 'https://untrusted.example/app',
    reload: async () => {
      throw new Error('should not reload unauthorized page');
    },
  };
  const blockedRes = await reloadCurrentPage(blockedPage, ring, 'tab-1', allowed, { wait_ms: 800 });
  assert.equal(blockedRes.ok, false);
  assert.equal(blockedRes.error, 'WORKBENCH_PAGE_OUTSIDE_SCOPE');

  // 3. Write request during reload must fail-closed with unsafe_effect: true
  const recordedWrites = [];
  const ringWrite = {
    getSeq: () => 5,
    getWriteSeq: () => 6,
    listWriteRequestsSince: (_targetKey, sinceSeq) => recordedWrites.filter(w => w.seq >= sinceSeq),
    listNewListApisSince: () => [],
  };
  const writePage = {
    url: () => 'https://cloudcertify.remoteinquest.com:8443/staging/proofApply',
    reload: async () => {
      recordedWrites.push({
        seq: 6,
        method: 'POST',
        urlPath: '/api/commit',
      });
    },
  };
  const writeRes = await reloadCurrentPage(writePage, ringWrite, 'tab-w', allowed, { wait_ms: 800 });
  assert.equal(writeRes.ok, false);
  assert.equal(writeRes.unsafe_effect, true);
  assert.equal(writeRes.error, 'UNSAFE_WRITE_REQUEST_DETECTED');
});

test('reloadCurrentPage uses independent response and write cursors in both directions', async () => {
  const { createNetworkRingCollector, reloadCurrentPage } =
    require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const allowed = new Set(['https://orders.test']);
  const hooks = {};
  const main = {};
  const write = () => hooks.request({ method: () => 'POST', url: () => 'https://orders.test/api/delete' });
  const page = {
    mainFrame: () => main, url: () => 'https://orders.test/list',
    on: (name, fn) => { hooks[name] = fn; }, reload: async () => write(),
  };
  const ring = createNetworkRingCollector(allowed);
  ring.attachPage(page, 'orders');
  const request = { frame: () => main, url: () => 'https://orders.test/api/list', method: () => 'GET' };
  hooks.request(request);
  await hooks.response({
    url: request.url, request: () => request, status: () => 200,
    headers: () => ({ 'content-type': 'application/json' }), text: async () => '{"rows":[{"id":1}]}',
  });
  assert.deepEqual([ring.getSeq(), ring.getWriteSeq()], [2, 1]);
  const unsafe = await reloadCurrentPage(page, ring, 'orders', allowed, { wait_ms: 800 });
  assert.equal(unsafe.error, 'UNSAFE_WRITE_REQUEST_DETECTED');
  assert.equal(unsafe.unsafe_effect, true);

  write();
  assert.deepEqual([ring.getSeq(), ring.getWriteSeq()], [2, 3]);
  page.reload = async () => ring.pushEntry('orders', { seq: 2, itemsPath: 'rows', itemCount: 0 });
  const clean = await reloadCurrentPage(page, ring, 'orders', allowed, { wait_ms: 800 });
  assert.equal(clean.ok, true);
  assert.equal(clean.nav_start_seq, 2);
  assert.equal(clean.new_list_apis, 1);
});

test('reload is neither advertised nor forwarded, even with plausible protocol fields', async () => {
  const { JsonLineStdioTransport, filterServerMessage } =
    require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const names = ['workbench_reload_current_page', 'workbench_prepare_reload', 'workbench_close_reload'];
  for (const policy of ['guided_auto', 'read_only', 'unrestricted']) {
    const tools = names.map(name => ({ name }));
    const msg = filterServerMessage({ result: { tools } }, policy, { includeWorkbenchTools: true });
    assert.ok(!msg.result.tools.some(tool => names.includes(tool.name)));
  }
  let calls = 0;
  const transport = new JsonLineStdioTransport({ handleCustomTool() { calls++; } });
  const replies = [];
  transport.send = async reply => replies.push(reply);
  for (const name of names) {
    for (const args of [{ wait_ms: 4500 }, { protocol: 1, expected_document_generation: 0, budget_ms: 5000 }]) {
      const id = replies.length + 1;
      await transport._handleMessage({ method: 'tools/call', id, params: { name, arguments: args } });
      assert.equal(replies.at(-1).id, id);
      assert.equal(replies.at(-1).result.isError, true);
      assert.deepEqual(JSON.parse(replies.at(-1).result.content[0].text), {
        ok: false, error: 'READ_ONLY_POLICY_BLOCKED', unsafe_effect: false, dispatch: 'not_dispatched',
      });
    }
  }
  assert.equal(calls, 0);
});

test('navigation identity checks distinguish preflight rejection from lost action receipts', async () => {
  const { JsonLineStdioTransport } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const request = { method: 'tools/call', id: 1, params: { name: 'workbench_nav_act' } };
  for (const preflight of [true, false]) {
    let checks = 0;
    let actions = 0;
    const transport = new JsonLineStdioTransport({
      checkIdentity: async () => !preflight && ++checks === 1,
      async handleCustomTool(message) {
        actions++;
        return { id: message.id, result: { content: [{ type: 'text', text: '{"ok":true}' }] } };
      },
    });
    const write = process.stdout.write;
    let reply;
    process.stdout.write = (chunk, done) => {
      reply = JSON.parse(chunk);
      done();
      return true;
    };
    try {
      await transport._handleMessage(request);
    } finally {
      process.stdout.write = write;
    }
    const payload = JSON.parse(reply.result.content[0].text);
    assert.equal(payload.error, 'WORKBENCH_IDENTITY_CHANGED');
    assert.equal(payload.dispatched, preflight ? false : undefined);
    assert.equal(actions, preflight ? 0 : 1);
  }
});

test('transport forwards cancellation to the matching navigation and releases its controller', async () => {
  const { JsonLineStdioTransport } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  let signal;
  const transport = new JsonLineStdioTransport({
    async handleCustomTool(message, activeSignal) {
      signal = activeSignal;
      await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
      return { id: message.id, result: {} };
    },
  });
  transport.send = async () => {};
  const call = transport._handleMessage({
    method: 'tools/call', id: 12, params: { name: 'workbench_nav_act' },
  });
  const cancel = requestId => transport._handleMessage({ method: 'notifications/cancelled', params: { requestId } });
  await cancel(11);
  assert.equal(signal.aborted, false);
  await cancel(12);
  assert.equal(signal.aborted, true);
  await call;
  assert.equal(transport._navigationCalls.size, 0);
});

const reloadFixture = require('./workbench_nav/fixtures.cjs');
test('Chromium reload detects a real POST after a read-heavy page even when it lands during settle', {
  skip: !reloadFixture.loadPlaywright(),
}, async t => {
  const { createNetworkRingCollector, reloadCurrentPage } =
    require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const system = await reloadFixture.startSystem({
    '/list': '<!doctype html><title>Orders</title><script>fetch("/api/list")</script>',
    '/api/list': (_req, res) => {
      res.setHeader('Content-Type', 'application/json');
      res.end('{"rows":[{"id":1}],"total":1}');
    },
    '/api/delete': (_req, res) => { res.writeHead(204); res.end(); },
  });
  let browser;
  t.after(async () => {
    try { await browser?.close(); } finally { await system.close(); }
  });
  browser = await reloadFixture.launchBrowser(reloadFixture.loadPlaywright());
  const page = await browser.newPage();
  const origins = new Set([system.origin]);
  const ring = createNetworkRingCollector(origins);
  ring.attachPage(page, 'orders');
  await page.goto(system.origin + '/list');
  await page.waitForLoadState('networkidle');
  assert.ok(ring.getSeq() > ring.getWriteSeq());
  const list = ring.listNewListApisSince;
  let posted;
  ring.listNewListApisSince = (target, seq) => {
    const records = list(target, seq);
    if (records.length && !posted) {
      posted = page.evaluate(async () => (await fetch('/api/delete', { method: 'POST' })).status);
    }
    return records;
  };
  const receipt = await reloadCurrentPage(page, ring, 'orders', origins);
  assert.equal(await posted, 204);
  assert.equal(system.hits.filter(hit => hit === 'POST /api/delete').length, 1);
  assert.equal(receipt.error, 'UNSAFE_WRITE_REQUEST_DETECTED');
  assert.equal(receipt.unsafe_effect, true);
});

test('reloadCurrentPage rechecks writes after discovering a list and on exceptional exits', async () => {
  const { reloadCurrentPage } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const allowed = new Set(['https://orders.test']);
  for (const scenario of [
    'settle', 'timeout-write', 'timeout', 'disconnect', 'cancel', 'cancel-write', 'closed', 'outside', 'lost', 'gap',
  ]) {
    const controller = new AbortController();
    const writes = [];
    let url = 'https://orders.test/list';
    let closed = false;
    const ring = {
      getSeq: () => 1, getWriteSeq: () => 1,
      listWriteRequestsSince: () => writes,
      listNewListApisSince: () => {
        // The event arrives after the first poll, without relying on wall-clock ordering.
        if (scenario === 'settle') queueMicrotask(() => writes.push({ method: 'POST' }));
        return [{}];
      },
    };
    const page = {
      url: () => url, isClosed: () => closed,
      reload: async () => {
        if (scenario.endsWith('-write')) writes.push({ method: 'POST' });
        if (scenario.startsWith('timeout')) throw Object.assign(new Error(), { name: 'TimeoutError' });
        if (scenario === 'disconnect') throw new Error('disconnected');
        if (scenario.startsWith('cancel')) controller.abort();
        if (scenario === 'gap') {
          ring.listWriteRequestsSince = () => {
            ring.listWriteRequestsSince = () => writes;
            return {};
          };
        }
        if (scenario === 'closed') closed = true;
        if (scenario === 'outside') url = 'https://other.test/';
        if (scenario === 'lost') ring.listWriteRequestsSince = () => { throw new Error('observer lost'); };
      },
    };
    const res = await reloadCurrentPage(page, ring, 'orders', allowed, { wait_ms: 800 }, controller.signal);
    assert.equal(res.ok, false, scenario);
    assert.equal(res.unsafe_effect, true, scenario);
    if (writes.length) assert.equal(res.error, 'UNSAFE_WRITE_REQUEST_DETECTED', scenario);
    if (scenario === 'timeout') assert.equal(res.error, 'RELOAD_TIMEOUT');
    if (scenario === 'lost' || scenario === 'gap') assert.equal(res.error, 'RELOAD_OBSERVATION_UNAVAILABLE');
  }
});

test('reloadCurrentPage never dispatches without write observation or after cancellation', async () => {
  const { reloadCurrentPage } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  let calls = 0;
  const page = { url: () => 'https://orders.test/', reload: async () => { calls++; } };
  const ring = {
    getSeq: () => 1, getWriteSeq: () => 1, listWriteRequestsSince: () => [], listNewListApisSince: () => [],
  };
  for (const [observer, signal] of [
    [null], [{ ...ring, getWriteSeq: undefined }], [{ ...ring, getWriteSeq: () => 0 }],
    [{ ...ring, listWriteRequestsSince: undefined }], [{ ...ring, listWriteRequestsSince: () => null }],
    [{ ...ring, listWriteRequestsSince: () => { throw new Error('observer lost'); } }], [ring, AbortSignal.abort()],
  ]) {
    const result = await reloadCurrentPage(page, observer, 'orders', new Set(['https://orders.test']), {}, signal);
    assert.equal(calls, 0);
    assert.equal(result.ok, false);
    assert.equal(result.unsafe_effect, false);
  }
});

test('P0-A scanOrdinary retries transient TimeoutError and HTTP 502/503/504, never retries 401/500, and aborts on page change', async () => {
  const { scanOrdinary } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const makeJsonResponse = (status, payload) => ({
    status: () => status,
    ok: () => status >= 200 && status < 300,
    headers: () => ({ 'content-type': 'application/json; charset=utf-8' }),
    body: async () => Buffer.from(JSON.stringify(payload), 'utf8'),
    dispose: async () => {},
  });

  // 1. Transient TimeoutError on page 2 (x2) + HTTP 503 on page 3 (x1) recover cleanly to exhausted full capture.
  const attemptCounts = new Map();
  const flakyPage = {
    request: {
      async get(href) {
        const p = new URL(href).searchParams.get('pageNum') || '1';
        const n = (attemptCounts.get(p) || 0) + 1;
        attemptCounts.set(p, n);
        if (p === '2' && n <= 2) {
          const err = new Error('request timed out');
          err.name = 'TimeoutError';
          throw err;
        }
        if (p === '3' && n === 1) {
          return makeJsonResponse(503, { error: 'busy' });
        }
        const pageNum = Number(p);
        return makeJsonResponse(200, {
          total: 6,
          rows: [
            { id: (pageNum - 1) * 2 + 1, name: `r${pageNum}a` },
            { id: (pageNum - 1) * 2 + 2, name: `r${pageNum}b` },
          ],
        });
      },
    },
  };
  const drain = async (gen) => {
    while (true) {
      const step = await gen.next();
      if (step.done) return step.value;
    }
  };
  const recovered = await drain(scanOrdinary(flakyPage, {
    start: new URL('https://app.example.test/api/list?pageNum=1&pageSize=2'),
    pageParam: 'pageNum',
    cursor: false,
    offset: false,
    base: 1,
    itemsPath: 'rows',
    maxPages: 10,
    maxRecords: 100,
    deadline: Date.now() + 10000,
    headers: {},
    changed: () => false,
    pageTimeoutMs: 2000,
    retryBackoffMs: [5, 10],
  }));
  assert.equal(recovered.reason, '');
  assert.equal(recovered.traversal, 'exhausted');
  assert.equal(recovered.pages, 3);
  assert.equal(recovered.records.length, 6);
  assert.equal(recovered.retries, 3);

  // 2. Non-retryable HTTP 401 & HTTP 500 fail immediately with 0 retries.
  for (const [status, expectedReason] of [[401, 'COLLECTION_AUTH_EXPIRED'], [500, 'COLLECTION_SOURCE_REJECTED']]) {
    let calls = 0;
    const errPage = {
      request: {
        async get() {
          calls++;
          return makeJsonResponse(status, { error: 'denied' });
        },
      },
    };
    const res = await drain(scanOrdinary(errPage, {
      start: new URL('https://app.example.test/api/list?pageNum=1'),
      pageParam: 'pageNum',
      cursor: false,
      offset: false,
      base: 1,
      itemsPath: 'rows',
      maxPages: 10,
      maxRecords: 100,
      deadline: Date.now() + 10000,
      headers: {},
      changed: () => false,
      retryBackoffMs: [5, 10],
    }));
    assert.equal(res.reason, expectedReason);
    assert.equal(calls, 1);
    assert.equal(res.retries, 0);
  }

  // 3. Page navigation detected during retry backoff immediately aborts with WORKBENCH_PAGE_CHANGED.
  let navCalls = 0;
  let pageChanged = false;
  const navPage = {
    request: {
      async get() {
        navCalls++;
        setTimeout(() => { pageChanged = true; }, 5);
        return makeJsonResponse(504, { error: 'gateway timeout' });
      },
    },
  };
  const aborted = await drain(scanOrdinary(navPage, {
    start: new URL('https://app.example.test/api/list?pageNum=1'),
    pageParam: 'pageNum',
    cursor: false,
    offset: false,
    base: 1,
    itemsPath: 'rows',
    maxPages: 10,
    maxRecords: 100,
    deadline: Date.now() + 10000,
    headers: {},
    changed: () => pageChanged,
    retryBackoffMs: [40, 80],
  }));
  assert.equal(aborted.reason, 'WORKBENCH_PAGE_CHANGED');
  assert.equal(navCalls, 1);
});

test('listMergedApis strictly honors sinceSeq > 0 without leaking stale pre-navigation page_tap APIs', async () => {
  const { listMergedApis } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const origin = 'https://cloudcertify.example.test';
  const staleHomeApi = {
    reqId: 'tap_home_1',
    method: 'GET',
    url: `${origin}/cloudcertify/home/pendingTasks`,
    urlPath: '/cloudcertify/home/pendingTasks',
    status: 200,
    itemsPath: 'rows',
    itemCount: 5,
    totalCount: 5,
    sampleKeys: ['taskId', 'taskName', 'startDeptName'],
  };
  const fakePage = {
    evaluate: async () => [staleHomeApi],
  };
  const emptyPostNavRing = {
    listApis: (_targetKey, _kw, minSeq) => (minSeq > 0 ? [] : [{ reqId: 'cdp_home_1', method: 'GET', urlPath: '/cloudcertify/home/stats' }]),
  };

  // Post-navigation (sinceSeq > 0) when target API has not landed yet: MUST return [] (never stale home page_tap!).
  const postNavEmpty = await listMergedApis(fakePage, emptyPostNavRing, 'tab1', '', new Set([origin]), 10);
  assert.deepEqual(postNavEmpty, []);

  // Baseline / non-post-nav (sinceSeq === 0): still merges pre-captured page_tap APIs normally.
  const baselineApis = await listMergedApis(fakePage, emptyPostNavRing, 'tab1', '', new Set([origin]), 0);
  assert.equal(baselineApis.length, 2);
  assert.ok(baselineApis.some(a => a.urlPath === '/cloudcertify/home/pendingTasks'));
});

test('listMergedApis drops cross-route page_tap entries from window.__genesisApiRing when SPA route changed', async () => {
  const vm = require('node:vm');
  const { listMergedApis } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const origin = 'https://cloudcertify.example.test:8443';
  const makePageAt = (href, ring) => ({
    evaluate: async (fn, arg) => {
      const sandbox = { window: { location: { href }, __genesisApiRing: ring }, URL };
      return JSON.parse(JSON.stringify(vm.runInNewContext(`(${fn.toString()})(${JSON.stringify(arg)})`, sandbox)));
    },
  });
  const emptyRing = { listApis: () => [] };
  const ring = [
    {
      reqId: 'api-9',
      method: 'GET',
      url: `${origin}/prod-api/cert/proofApply/list?pageNum=1`,
      urlPath: '/prod-api/cert/proofApply/list?pageNum=1',
      documentUrl: `${origin}/staging/proofApply?pageNum=1`,
      status: 200,
      itemsPath: 'rows',
      itemCount: 10,
      totalCount: 399,
      sampleKeys: ['id', 'status'],
    },
    {
      reqId: 'api-10',
      method: 'GET',
      url: `${origin}/prod-api/home/overview`,
      urlPath: '/prod-api/home/overview',
      documentUrl: `${origin}/index?firstLogin=1`,
      status: 200,
      itemsPath: 'rows',
      itemCount: 3,
      sampleKeys: ['id'],
    },
    {
      reqId: 'api-11',
      method: 'GET',
      url: `${origin}/prod-api/hash/orders`,
      urlPath: '/prod-api/hash/orders',
      documentUrl: `${origin}/app#/orders?status=open`,
      status: 200,
      itemsPath: 'rows',
      itemCount: 5,
      sampleKeys: ['orderId'],
    },
  ];

  // On /index: api-9 from previously visited /staging/proofApply MUST NOT leak!
  const onIndex = await listMergedApis(makePageAt(`${origin}/index`, ring), emptyRing, 't1', '', new Set([origin]), 0);
  assert.deepEqual(onIndex.map(a => a.reqId), ['api-10']);

  // On /staging/proofApply (different query & anchor): api-9 stays visible.
  const onProof = await listMergedApis(
    makePageAt(`${origin}/staging/proofApply?pageNum=2#top`, ring),
    emptyRing,
    't1',
    '',
    new Set([origin]),
    0,
  );
  assert.deepEqual(onProof.map(a => a.reqId), ['api-9']);
  assert.equal(onProof[0].source, 'page_tap');

  // Hash SPA route isolation: #/orders matches #/orders?page=2, NOT #/invoices.
  const onOrders = await listMergedApis(makePageAt(`${origin}/app#/orders?page=2`, ring), emptyRing, 't1', '', new Set([origin]), 0);
  assert.deepEqual(onOrders.map(a => a.reqId), ['api-11']);
  const onInvoices = await listMergedApis(makePageAt(`${origin}/app#/invoices`, ring), emptyRing, 't1', '', new Set([origin]), 0);
  assert.deepEqual(onInvoices, []);
});

test('temporary sandbox session relaxes generic search submit while keeping enterprise and high-risk guards', async () => {
  const {
    isTemporarySandboxSession,
    isHighRiskActionArgs,
    isHighRiskElementMetadata,
    blockedToolResponse,
    verifyLiveDomHighRisk,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  // Session detection: ONLY workbench:* with explicit empty WORKBENCH_EXPECTED_APP_ID.
  assert.equal(
    isTemporarySandboxSession({ PLAYWRIGHT_MCP_SESSION_ID: 'workbench:tab_1', WORKBENCH_EXPECTED_APP_ID: '' }),
    true,
  );
  assert.equal(
    isTemporarySandboxSession({ PLAYWRIGHT_MCP_SESSION_ID: 'workbench:tab_1', WORKBENCH_EXPECTED_APP_ID: 'app_gov' }),
    false,
  );
  assert.equal(
    isTemporarySandboxSession({ PLAYWRIGHT_MCP_SESSION_ID: 'workbench:tab_1' }),
    false,
  );
  assert.equal(
    isTemporarySandboxSession({ PLAYWRIGHT_MCP_SESSION_ID: 'sideview:tab_1', WORKBENCH_EXPECTED_APP_ID: '' }),
    false,
  );

  // Args policy: enterprise default still blocks browser_type(submit=true); sandbox allows search submit.
  assert.equal(isHighRiskActionArgs('browser_type', { element: '搜索框', text: 'openclaw', submit: true }), true);
  assert.equal(
    isHighRiskActionArgs('browser_type', { element: '搜索框', text: 'openclaw', submit: true }, { temporarySandbox: true }),
    false,
  );
  assert.equal(
    isHighRiskActionArgs('browser_type', { element: '确认支付', text: '100', submit: true }, { temporarySandbox: true }),
    true,
  );
  const searchTypeMsg = {
    jsonrpc: '2.0',
    id: 41,
    method: 'tools/call',
    params: { name: 'browser_type', arguments: { element: '百度搜索框', text: 'openclaw', submit: true } },
  };
  assert.equal(blockedToolResponse(searchTypeMsg, 'guided_auto', { temporarySandbox: true }), null);
  assert.match(
    blockedToolResponse(searchTypeMsg, 'guided_auto', { temporarySandbox: false }).result.content[0].text,
    /REQUIRES_HUMAN_CONFIRMATION/,
  );

  // Element metadata: sandbox allows <input type="submit" value="百度一下">, still blocks high-risk & guarded submit.
  const baiduBtn = { tag: 'input', type: 'submit', value: '百度一下', inForm: true, hasSubmitGuard: false };
  assert.equal(isHighRiskElementMetadata(baiduBtn), true);
  assert.equal(isHighRiskElementMetadata(baiduBtn, { temporarySandbox: true }), false);
  assert.equal(
    isHighRiskElementMetadata({ ...baiduBtn, hasSubmitGuard: true }, { temporarySandbox: true }),
    true,
  );
  assert.equal(
    isHighRiskElementMetadata({ tag: 'button', type: 'submit', innerText: '确认删除', inForm: true }, { temporarySandbox: true }),
    true,
  );

  // Live DOM gate: sandbox allows Enter in search input and clicking "百度一下", still blocks password & payment.
  const makeFakePage = meta => ({
    url: () => 'https://www.baidu.com/',
    locator: () => ({
      evaluate: async () => ({ origin: 'https://www.baidu.com', ...meta }),
    }),
  });
  const searchInputPage = makeFakePage({
    tag: 'input', type: 'text', inForm: true, implicitSubmit: true, hasSubmitGuard: false,
    fieldName: 'wd', ariaLabel: '搜索', innerText: '', value: '', title: '', autocomplete: 'off',
  });
  assert.equal(
    (await verifyLiveDomHighRisk(searchInputPage, 'browser_press_key', { key: 'Enter' }))?.code,
    'REQUIRES_HUMAN_CONFIRMATION',
  );
  assert.equal(
    await verifyLiveDomHighRisk(searchInputPage, 'browser_press_key', { key: 'Enter' }, { temporarySandbox: true }),
    null,
  );

  const pwdPage = makeFakePage({
    tag: 'input', type: 'password', inForm: true, implicitSubmit: false, hasSubmitGuard: false,
    fieldName: 'password', ariaLabel: '密码', innerText: '', value: '', title: '', autocomplete: 'current-password',
  });
  assert.equal(
    (await verifyLiveDomHighRisk(pwdPage, 'browser_type', { target: 'e1', text: 'abc' }, { temporarySandbox: true }))?.code,
    'SECRET_FIELD_BLOCKED',
  );

  const payBtnPage = makeFakePage({
    tag: 'button', type: 'submit', inForm: true, implicitSubmit: false, hasSubmitGuard: false,
    fieldName: '', ariaLabel: '', innerText: '确认支付', value: '', title: '', autocomplete: '',
  });
  assert.equal(
    (await verifyLiveDomHighRisk(payBtnPage, 'browser_click', { target: 'e2' }, { temporarySandbox: true }))?.code,
    'REQUIRES_HUMAN_CONFIRMATION',
  );

  // Legacy `ref` compatibility: normalizeTargetArgs and verifyLiveDomHighRisk map `ref` -> `target`
  // while still enforcing live DOM high-risk and secret-field gates.
  const { normalizeTargetArgs } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
  const clickWithRef = { element: '获取凭证', ref: 'e50' };
  normalizeTargetArgs('browser_click', clickWithRef);
  assert.deepEqual(clickWithRef, { element: '获取凭证', target: 'e50' });

  const fillFormWithRefs = { fields: [{ name: 'q', ref: 'e12', value: 'abc' }] };
  normalizeTargetArgs('browser_fill_form', fillFormWithRefs);
  assert.equal(fillFormWithRefs.fields[0].target, 'e12');
  assert.equal('ref' in fillFormWithRefs.fields[0], false);

  const safeBtnPage = makeFakePage({
    tag: 'button', type: 'button', inForm: true, implicitSubmit: false, hasSubmitGuard: false,
    fieldName: '', ariaLabel: '', innerText: '获取凭证', value: '', title: '', autocomplete: '',
  });
  assert.equal(
    await verifyLiveDomHighRisk(safeBtnPage, 'browser_click', { ref: 'e50', element: '获取凭证' }, { temporarySandbox: true }),
    null,
  );
  assert.equal(
    (await verifyLiveDomHighRisk(pwdPage, 'browser_type', { ref: 'e44', text: 'abc' }, { temporarySandbox: true }))?.code,
    'SECRET_FIELD_BLOCKED',
  );
});

test('extractVisibleTable avoids last-page pageCounts TDZ crash, accepts parent next_target container, and infers visibleMaxPage for auto_safe', async () => {
  const vm = require('node:vm');
  const {
    extractVisibleTable,
    advanceInteractivePager,
  } = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

  const makeAntdEnv = ({ currentPage, nextDisabled, nominatedMode = 'none' }) => {
    const cell = (text, tagName = 'TD') => ({
      tagName,
      innerText: text,
      colSpan: 1,
      rowSpan: 1,
      scope: '',
      getClientRects: () => [{ width: 40, height: 18 }],
      querySelector: () => null,
    });
    const row = (cells) => ({
      cells,
      getClientRects: () => [{ width: 300, height: 24 }],
      matches: () => false,
    });
    const table = {
      tHead: { rows: [row([cell('订单编号', 'TH'), cell('商品名称', 'TH')])] },
      tBodies: [{ rows: [row([cell(`U2021-P${currentPage}-1`), cell('短袖T恤')])] }],
      rows: [],
      getClientRects: () => [{ width: 600, height: 120 }],
      closest: () => null,
      querySelector: () => null,
    };
    const nextBtn = {
      localName: 'button',
      innerText: '',
      title: '',
      disabled: nextDisabled,
      getAttribute: (k) => (k === 'aria-label' ? '下一页' : k === 'type' ? 'button' : null),
      hasAttribute: () => false,
      matches: () => false,
      closest: (sel) => (nextDisabled && sel.includes('.ant-pagination-disabled') ? {} : null),
      querySelector: () => null,
      contains: (other) => other === nextBtn,
      getClientRects: () => [{ width: 32, height: 32 }],
    };
    const nextLi = {
      localName: 'li',
      innerText: '',
      title: '下一页',
      disabled: false,
      getAttribute: (k) => (k === 'aria-disabled' ? (nextDisabled ? 'true' : 'false') : null),
      hasAttribute: () => false,
      matches: () => false,
      closest: (sel) => (nextDisabled && sel.includes('.ant-pagination-disabled') ? {} : null),
      querySelector: () => null,
      contains: (other) => other === nextLi || other === nextBtn,
      getClientRects: () => [{ width: 32, height: 32 }],
    };
    const unrelatedBtn = {
      localName: 'button',
      innerText: '查询',
      title: '查询',
      disabled: false,
      getAttribute: () => null,
      hasAttribute: () => false,
      matches: () => false,
      closest: () => null,
      querySelector: () => null,
      contains: (other) => other === unrelatedBtn,
      getClientRects: () => [{ width: 60, height: 32 }],
    };
    const pageItems = [1, 2, 3, 4, 5].map((num) => ({
      textContent: String(num),
      innerText: String(num),
      getClientRects: () => [{ width: 32, height: 32 }],
      closest: () => null,
      disabled: false,
    }));
    const activeItem = pageItems[currentPage - 1];
    const sandbox = {
      window: { location: { href: 'https://shop.yingdao.com/list/table-list' } },
      getComputedStyle: () => ({ visibility: 'visible' }),
      document: {
        body: { innerText: '订单管理 1 2 3 4 5 跳至 页' },
        contains: () => true,
        querySelector: () => null,
        querySelectorAll: (sel) => {
          if (sel === 'table') return [table];
          if (sel.includes('.ant-pagination-item-active')) return [activeItem];
          if (sel.includes('.ant-pagination-next button')) return [nextBtn];
          if (sel.includes('.ant-pagination-item')) return pageItems;
          return [];
        },
      },
    };
    const nominated = nominatedMode === 'parent_li'
      ? { target: nextLi, root: sandbox.document }
      : nominatedMode === 'unrelated'
        ? { target: unrelatedBtn, root: sandbox.document }
        : nominatedMode === 'missing'
          ? { target: null, root: sandbox.document }
          : undefined;
    const out = vm.runInNewContext(`(${extractVisibleTable.toString()})(input)`, {
      ...sandbox,
      input: {
        index: 1,
        expectedUrl: 'https://shop.yingdao.com/list/table-list',
        expectedHeaders: ['订单编号', '商品名称'],
        requireUniqueTable: false,
        recognizeClassicHeaders: true,
        nominated,
      },
    });
    return { out, nextBtn };
  };

  // 1. Last page (page 5) with disabled Next button and NO "共X条" text must NOT throw ReferenceError (pageCounts TDZ)
  const lastPage = makeAntdEnv({ currentPage: 5, nextDisabled: true });
  assert.equal(lastPage.out.error, undefined);
  assert.equal(lastPage.out.records.length, 1);
  assert.equal(lastPage.out.pagination.page, 5);
  assert.equal(lastPage.out.pagination.hasNext, false);
  assert.equal(lastPage.out.pagination.visibleMaxPage, 5);

  // 2. Nominated parent <li class="ant-pagination-next"> wrapping <button> is accepted & normalized
  const parentNom = makeAntdEnv({ currentPage: 1, nextDisabled: false, nominatedMode: 'parent_li' });
  assert.equal(parentNom.out.pagination.invalid, undefined);
  assert.equal(parentNom.out.pagination.hasNext, true);
  assert.equal(parentNom.out.pagination.visibleMaxPage, 5);

  // 3. Nominated unrelated button is STILL rejected (ambiguous conflict with detected next[0]);
  //    nominated null target is rejected as invalid.
  const wrongNom = makeAntdEnv({ currentPage: 1, nextDisabled: false, nominatedMode: 'unrelated' });
  assert.equal(wrongNom.out.pagination.ambiguous, true);

  const missingNomEnv = makeAntdEnv({ currentPage: 1, nextDisabled: false, nominatedMode: 'missing' });
  assert.equal(missingNomEnv.out.pagination.invalid, true);

  // 3b. inspectTargets resolves Playwright snapshot `role: "listitem"` for Ant Design <li> pager wrapper
  //     to its unique inner <button>, while refusing ambiguous multi-control containers.
  const { inspectTargets } = require('../../jiuwenswarm/channels/desktop/electron/workbench_targets.cjs');
  const fakeDoc = {};
  const fakeInnerBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    ownerDocument: fakeDoc,
    getAttribute: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    closest: () => null,
    matches: () => false,
    contains: (other) => other === fakeInnerBtn,
    getBoundingClientRect: () => ({ x: 10, y: 10, width: 32, height: 32 }),
    checkVisibility: () => true,
  };
  const fakeLi = {
    tagName: 'LI',
    title: '下一页',
    innerText: '',
    isConnected: true,
    ownerDocument: fakeDoc,
    getAttribute: () => null,
    querySelector: () => null,
    querySelectorAll: (sel) => (sel.includes('button') ? [fakeInnerBtn] : []),
    closest: () => null,
    matches: () => false,
    contains: (other) => other === fakeLi || other === fakeInnerBtn,
    getBoundingClientRect: () => ({ x: 10, y: 10, width: 32, height: 32 }),
    checkVisibility: () => true,
  };
  fakeDoc.querySelectorAll = (sel) => (sel.includes('li') ? [fakeLi] : []);
  fakeDoc.contains = (other) => other === fakeLi || other === fakeInnerBtn;
  fakeDoc.elementFromPoint = () => fakeInnerBtn;
  const resolvedListItem = vm.runInNewContext(`(${inspectTargets.toString()})(req)`, {
    CSS: { escape: (v) => String(v) },
    document: fakeDoc,
    req: { action: 'resolve', spec: { locator: { by: 'role', role: 'listitem', name: '下一页' } } },
  });
  assert.equal(resolvedListItem.target, fakeInnerBtn);

  // Ambiguous <li> containing two buttons must resolve to null, not guess.
  fakeLi.querySelectorAll = (sel) => (sel.includes('button') ? [fakeInnerBtn, { ...fakeInnerBtn }] : []);
  const ambiguousListItem = vm.runInNewContext(`(${inspectTargets.toString()})(req)`, {
    CSS: { escape: (v) => String(v) },
    document: fakeDoc,
    req: { action: 'resolve', spec: { locator: { by: 'role', role: 'listitem', name: '下一页' } } },
  });
  assert.equal(ambiguousListItem.target, null);

  // 4. auto_safe allows non-form SPA pagination using visibleMaxPage (1 < 5), while still blocking inForm=true
  let clicked = 0;
  const fakeNodes = {
    evaluate: async (fn) => {
      const src = fn.toString();
      if (src.includes('target.click()')) {
        clicked += 1;
        return undefined;
      }
      if (src.includes('scrollAction')) return { scrollAction: 'none' };
      return { ok: true, subReason: 'reachable' };
    },
  };
  const makeCurrent = (inForm) => ({
    view: { page_fingerprint: 'fp1', frame_id: 'main' },
    pager: {
      url: 'https://shop.yingdao.com/list/table-list',
      nodes: fakeNodes,
      next: {
        hasNext: true,
        invalid: false,
        numbered: true,
        page: 1,
        visibleMaxPage: 5,
        inForm,
        label: '下一页',
        manual: true,
      },
    },
  });
  const fakePage = { on: () => {}, off: () => {} };
  const allowed = new Set(['https://shop.yingdao.com']);

  const blockedForm = await advanceInteractivePager(
    fakePage, makeCurrent(true), () => '', async () => makeCurrent(true),
    { allowInteractive: true, policy: 'auto_safe', allowedOrigins: allowed },
  );
  assert.equal(blockedForm, 'REQUIRES_HUMAN_CONFIRMATION');
  assert.equal(clicked, 0);

  const okSpa = await advanceInteractivePager(
    fakePage, makeCurrent(false), () => '', async () => makeCurrent(false),
    { allowInteractive: true, policy: 'auto_safe', allowedOrigins: allowed },
  );
  assert.equal(okSpa, '');
  assert.equal(clicked, 1);
});




