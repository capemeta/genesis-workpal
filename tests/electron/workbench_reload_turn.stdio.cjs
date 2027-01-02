'use strict';

// Standalone stdio fixture. Never install these tools on the desktop MCP server.
const { randomBytes } = require('node:crypto');
const { EventEmitter } = require('node:events');
const http = require('node:http');
const fs = require('node:fs');
const readline = require('node:readline');
const { setTimeout: sleep } = require('node:timers/promises');
const { createNetworkRingCollector, captureApiDataset } =
  require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');
const config = JSON.parse(process.env.RELOAD_TEST);
const origin = 'http://127.0.0.1:' + config.port;
const route = origin + '/list';
const token = () => randomBytes(16).toString('hex');
const secret = config.secret;
const trace = event => fs.appendFileSync(config.trace, JSON.stringify(event) + '\n');
const check = value => { if (!value) throw new Error('Rejected'); };
const page = new EventEmitter();
page.mainFrame = () => page;
page.url = () => route;
const ring = createNetworkRingCollector(new Set([origin]));
const key = config.tab;
ring.attachPage(page, key);
const starts = new Map();
const denied = [];
const initial = token();
let ready;
let release;
let invalid = false;

function observe(event) {
  const { id, url, method } = event;
  switch (event.event) {
    case 'commit':
      page.emit('framenavigated', page);
      check(ring.getCurrentDocumentGeneration(key) === event.seq);
      break;
    case 'start': {
      check(!starts.has(id) && starts.size < 12 && event.seq === ring.getCurrentDocumentGeneration(key));
      const request = { url: () => url, method: () => method, frame: () => page };
      starts.set(id, request);
      page.emit('request', request);
      break;
    }
    case 'body': {
      const request = starts.get(id);
      check(request?.url() === origin + '/rows' && request.method() === 'GET');
      page.emit('response', {
        request: () => request, url: request.url, status: () => 200,
        headers: () => ({ 'content-type': 'application/json' }), text: async () => event.text,
      });
      break;
    }
    case 'denied':
      check(starts.has(id) && !denied.includes(starts.get(id)));
      denied.push(starts.get(id));
      break;
    case 'ready':
      check(!ready && event.binding.tabId === key && event.binding.ownerPid === process.pid);
      ready = event;
      break;
    case 'release':
      release = event;
      trace(event);
      break;
    default: check(false);
  }
}

const feed = http.request({
  host: '127.0.0.1', port: config.hostPort, method: 'POST', path: '/observe',
  headers: { authorization: 'Bearer ' + secret, 'content-type': 'application/json', 'x-owner-pid': process.pid },
}, response => {
  if (response.statusCode !== 200) invalid = true;
  response.on('close', () => { if (!release) invalid = true; });
  response.on('error', () => { if (!release) invalid = true; });
  readline.createInterface({ input: response }).on('line', line => {
    try { observe(JSON.parse(line)); } catch { invalid = true; }
  });
});
feed.on('error', () => { invalid = true; });
feed.end();
process.stdin.on('end', () => process.exit(0));

const PROFILE = 'workbench_page_profile';
const LIST = 'workbench_list_apis';
const PREPARE = 'workbench_prepare_reload';
const EXECUTE = 'workbench_reload_current_page';
const CAPTURE = 'workbench_capture_api_dataset';
const CLOSE = 'workbench_close_reload';
const common = { protocol: 'integer', operation_id: 'string', budget_ms: 'integer' };
const bound = { ...common, observation_id: 'string', expected_document_generation: 'integer' };
const tools = Object.entries({
  [PROFILE]: {}, [LIST]: { observation_id: 'string' }, [PREPARE]: bound,
  [EXECUTE]: { ...bound, wait_ms: 'integer' }, [CLOSE]: { ...common, mode: 'string' },
  [CAPTURE]: { ...common, observation_id: 'string', nav_start_seq: 'integer' },
}).map(([name, fields]) => ({
  name, description: 'Isolated test only',
  inputSchema: {
    type: 'object', additionalProperties: false,
    required: Object.keys(fields).filter(f => f !== 'wait_ms'),
    properties: Object.fromEntries(Object.entries(fields).map(([field, type]) => [field, {
      type, ...(field === 'protocol' ? { const: 1 } : field === 'mode' ? { enum: ['close', 'stop'] } : {}),
    }])),
  },
}));

let remaining = 25000;
let incoming = 25000;
let deadline = performance.now() + remaining;
let paired = false;
let profiled = false;
let operation;
let grant;
let nav;
let write;
let fresh;
let executing;
let consumed = false;
let closing;
let action;
async function until(condition, end) {
  while (!condition()) {
    check(!invalid && performance.now() < end);
    await sleep(5);
  }
}

async function post(stage, mode) {
  const budget = Math.min(remaining, Math.floor(deadline - performance.now()));
  check(budget > 0);
  remaining = budget;
  const response = await fetch('http://127.0.0.1:' + ready.port + '/automation/reload-' + stage, {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(budget),
    headers: { authorization: 'Bearer ' + secret, 'content-type': 'application/json' },
    body: JSON.stringify({ ...ready.binding, operation_id: operation, budget_ms: budget, grant, mode }),
  });
  check(response.ok);
  return response.json();
}

function verify() {
  check(!invalid && action && action.generation === 2 && action.pending === 0 &&
    ring.getCurrentDocumentGeneration(key) === 2 && denied.length === action.blocked);
  const writes = ring.listWriteRequestsSince(key, write);
  check(ring.getWriteSeq() - write === writes.length);
  const unmatched = [...denied];
  for (const item of writes) {
    const index = unmatched.findIndex(req => req.method() === item.method && req.url() === item.url);
    check(index >= 0);
    unmatched.splice(index, 1);
  }
}

async function execute(args, base) {
  nav = ring.getSeq();
  write = ring.getWriteSeq();
  check(Number.isSafeInteger(nav) && nav > 0 && Number.isSafeInteger(write) && write > 0);
  action = await post('execute');
  if (config.scenario === 'disconnect') {
    process.exit(71);
  }
  const end = Math.min(deadline - 2400, performance.now() + (args.wait_ms ?? 4500));
  await until(() => ring.getCurrentDocumentGeneration(key) === 2 && denied.length === action.blocked &&
    ring.getAllRecords(key).length === Number(action.hasList), end);
  verify();
  check((await post('finish', 'complete')).sealed && !release && !closing);
  verify();
  if (action.blocked) return { ...base, ok: false, unsafe_effect: false, dispatch: 'dispatched', error: 'RELOAD_REQUEST_BLOCKED' };
  const hits = ring.getAllRecords(key);
  check(hits.length <= 1);
  fresh = token();
  return { ...base, ok: true, reloaded: true, unsafe_effect: false, dispatch: 'dispatched',
    document_generation: 2, url: route, nav_start_seq: nav, new_list_apis: hits.length, observation_id: fresh };
}

async function call(name, args) {
  const schema = tools.find(item => item.name === name)?.inputSchema;
  check(schema && schema.required.every(field => Object.hasOwn(args, field)));
  for (const [field, value] of Object.entries(args)) {
    const type = schema.properties[field]?.type;
    check(type === 'integer' ? Number.isSafeInteger(value) : type === 'string' && typeof value === 'string');
  }
  if (name === PROFILE || name === LIST) {
    await until(() => ready || release, deadline);
    check(!invalid && ready && !operation && !release && ring.getCurrentDocumentGeneration(key) === 1);
    if (name === PROFILE) profiled = true;
    else {
      check(profiled && args.observation_id === initial);
      paired = true;
    }
    return { observation_id: initial, documentGeneration: 1, queryGeneration: ring.getCurrentQueryGeneration(key),
      routeKey: 'list', truncated: false, hasCurrentBusinessApi: ring.getAllRecords(key).length > 0 };
  }
  check(args.protocol === 1 && /^[0-9a-f]{32}$/.test(args.operation_id) &&
    args.budget_ms > 0 && args.budget_ms <= incoming);
  incoming = args.budget_ms;
  remaining = Math.min(remaining, incoming);
  deadline = Math.min(deadline, performance.now() + remaining);
  const base = { protocol: 1, operation_id: args.operation_id };
  if (name === PREPARE || name === EXECUTE) {
    check(!invalid && !closing && !release && paired && args.observation_id === initial &&
      args.expected_document_generation === 1 && remaining > 2400);
  }
  if (name === PREPARE) {
    check(!operation && ring.getCurrentDocumentGeneration(key) === 1);
    operation = args.operation_id;
    grant = (await post('prepare')).grant;
    check(/^[0-9a-f]{32}$/.test(grant));
    return { ...base, prepared: true };
  }
  check(operation === args.operation_id && grant);
  if (name === EXECUTE) {
    check(args.wait_ms === undefined || (args.wait_ms >= 0 && args.wait_ms <= 8000));
    if (!executing) {
      check(ring.getCurrentDocumentGeneration(key) === 1);
      executing = execute(args, base);
    }
    return executing;
  }
  if (name === CAPTURE) {
    check(!closing && !release && !consumed && fresh === args.observation_id && args.nav_start_seq === nav);
    consumed = true;
    verify();
    const [record] = ring.getAllRecords(key);
    check(record && record.seq >= nav && record.initiationVerified && record.rootRequest &&
      !record.truncated && record.documentGeneration === 2 && record.queryGeneration === ring.getCurrentQueryGeneration(key) &&
      record.documentUrl === route && record.url === origin + '/rows' && record.itemsPath === 'items' &&
      record.method === 'GET' && record.queryScopeDigest && ring.isCurrentQuery(key, record));
    const snapshot = await captureApiDataset(page, ring, key, {
      req_id: record.reqId, expected_url: route, expected_api_path: '/rows', items_path: 'items',
      expected_query_scope_digest: record.queryScopeDigest, expected_document_generation: 2,
      expected_query_generation: record.queryGeneration, fetch_all_pages: false,
    }, new Set([origin]), 'read_only');
    check(snapshot.ok && !release && !closing && Buffer.byteLength(JSON.stringify(snapshot)) <= 1048576);
    verify();
    return { ...base, observation_id: fresh, req_id: record.reqId, nav_start_seq: nav,
      document_generation: config.scenario === 'stale' ? 1 : record.documentGeneration,
      query_generation: record.queryGeneration, scope: record.queryScopeDigest, snapshot };
  }
  check(name === CLOSE && ['close', 'stop'].includes(args.mode));
  if (!closing) closing = (async () => {
    const proof = await post('finish', args.mode);
    await until(() => release, deadline);
    check(release.released && release.destroyed && release.remainingViews === 0 && release.pending === 0);
    if (args.mode === 'close') verify();
    if (config.scenario === 'lost_close') throw new Error('No proof');
    return { ...base, ...proof };
  })();
  return closing;
}

readline.createInterface({ input: process.stdin }).on('line', async line => {
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) return;
  const send = message => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, ...message }) + '\n');
  try {
    if (method === 'initialize') {
      send({ result: { protocolVersion: params.protocolVersion, capabilities: { tools: {} },
        serverInfo: { name: 'isolated', version: '1' } } });
    } else if (method === 'tools/list') send({ result: { tools } });
    else {
      check(method === 'tools/call');
      trace({ event: params.name });
      const structuredContent = await call(params.name, params.arguments);
      send({ result: { content: [], isError: false, structuredContent } });
    }
  } catch {
    trace({ event: 'refused', tool: params?.name });
    send({ error: { code: -32602, message: 'Unavailable' } });
  }
});
