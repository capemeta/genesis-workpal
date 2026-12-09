#!/usr/bin/env node
'use strict';

// Target-scoped stdio adapter for @playwright/mcp. Electron exposes every
// WebContents on its CDP endpoint, so handing the raw BrowserContext to MCP
// would also expose Jiuwen's trusted UI. This adapter resolves one exact CDP
// TargetID and presents a guarded one-page context to MCP.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');
const { createRequire } = require('node:module');
const { createHash, randomUUID } = require('node:crypto');

const BLOCKED_TOOLS = new Set([
  'browser_close',
  'browser_install',
  'browser_tabs',
]);

// Workbench host-side execution policy guardrails:
// - unrestricted (default): preserves existing sideview browser MCP behavior
// - read_only: observes the current page without dispatching browser actions
// - guided_auto: blocks arbitrary JS evaluation and intercepts high-risk submit/pay/delete clicks
const WORKBENCH_READ_ONLY_TOOLS = new Set([
  'browser_snapshot',
  'workbench_list_visible_links',
  'workbench_read_visible_table',
  'workbench_page_profile',
  'workbench_frame_snapshot',
  'workbench_list_apis',
  'workbench_capture_api',
  'workbench_capture_screenshot_data',
]);

const WORKBENCH_SCOPED_ONLY_TOOLS = new Set([
  'workbench_read_visible_table',
  'workbench_follow_visible_link',
  'workbench_list_visible_links',
  'workbench_page_profile',
  'workbench_frame_snapshot',
  'workbench_frame_click',
  'workbench_capture_api',
  'workbench_collect_paginated_table',
  'workbench_capture_screenshot_data',
]);

const WRITE_API_PATH_RE = /(create|add|insert|save|update|edit|delete|remove|submit|approve|reject|pay|transfer|cancel|close|revoke|logout|login|auth|upload|import|新增|保存|修改|编辑|删除|提交|审批|驳回|支付|打款|作废|注销|退出|登录)/i;
const PAGE_SIZE_PARAM_KEYS = new Set([
  'pagesize', 'page_size', 'limit', 'size', 'rows', 'per_page', 'perpage', 'count',
]);

const WORKBENCH_GUIDED_BLOCKED_TOOLS = new Set([
  'browser_evaluate',
  'browser_run_code',
  'browser_run_code_unsafe',
  'browser_file_upload',
  'browser_console_messages',
  'browser_network_requests',
]);

const HIGH_RISK_ACTION_RE = /(提交|审批通过|批准|确认支付|立即支付|确认付款|付款|打款|转账|删除|彻底删除|驳回|作废|注销|归档并关闭|确认报送|submit|approve|pay\s*now|checkout|delete|remove\s*permanently|confirm\s*payment|reject)/i;
const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
const SECRET_JSON_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|pin|口令|密码)/i;
const ALLOWED_PAGE_PARAM_KEYS = new Set([
  'page', 'pagenum', 'page_num', 'pageno', 'page_no',
  'current', 'currentpage', 'current_page', 'pageindex', 'page_index', 'offset', 'cursor',
]);
const MAX_RING_ENTRIES = 30;
const MAX_RING_SINGLE_BYTES = 2 * 1024 * 1024;
const MAX_RING_TOTAL_BYTES = 16 * 1024 * 1024;

function redactJsonValue(val, depth = 0) {
  if (depth > 6 || val === null || val === undefined) return val;
  if (Array.isArray(val)) return val.slice(0, 2000).map(item => redactJsonValue(item, depth + 1));
  if (typeof val === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(val)) {
      out[k] = SECRET_JSON_KEY_RE.test(k) ? '[REDACTED]' : redactJsonValue(v, depth + 1);
    }
    return out;
  }
  return val;
}

function inferApiMeta(data) {
  if (!data || typeof data !== 'object') return { itemsPath: '', itemCount: 0, totalCount: null, sampleKeys: [] };
  const candidates = [
    { path: '$', arr: Array.isArray(data) ? data : null, host: data },
    { path: 'items', arr: Array.isArray(data.items) ? data.items : null, host: data },
    { path: 'list', arr: Array.isArray(data.list) ? data.list : null, host: data },
    { path: 'records', arr: Array.isArray(data.records) ? data.records : null, host: data },
    { path: 'rows', arr: Array.isArray(data.rows) ? data.rows : null, host: data },
    { path: 'data', arr: Array.isArray(data.data) ? data.data : null, host: data },
    { path: 'data.items', arr: Array.isArray(data.data?.items) ? data.data.items : null, host: data.data },
    { path: 'data.list', arr: Array.isArray(data.data?.list) ? data.data.list : null, host: data.data },
    { path: 'data.records', arr: Array.isArray(data.data?.records) ? data.data.records : null, host: data.data },
    { path: 'data.rows', arr: Array.isArray(data.data?.rows) ? data.data.rows : null, host: data.data },
    { path: 'result.items', arr: Array.isArray(data.result?.items) ? data.result.items : null, host: data.result },
    { path: 'result.list', arr: Array.isArray(data.result?.list) ? data.result.list : null, host: data.result },
    { path: 'result.records', arr: Array.isArray(data.result?.records) ? data.result.records : null, host: data.result },
    { path: 'result.rows', arr: Array.isArray(data.result?.rows) ? data.result.rows : null, host: data.result },
  ];
  const hit = candidates.find(c => Array.isArray(c.arr));
  if (!hit) return { itemsPath: '', itemCount: 0, totalCount: null, sampleKeys: Object.keys(data).slice(0, 12) };
  const host = hit.host && typeof hit.host === 'object' ? hit.host : {};
  const rawTotal = host.total ?? host.totalCount ?? host.total_count ?? host.count ?? data.total ?? data.totalCount ?? null;
  const totalCount = typeof rawTotal === 'number' && Number.isFinite(rawTotal) ? rawTotal : null;
  const firstObj = hit.arr.find(item => item && typeof item === 'object' && !Array.isArray(item));
  const sampleKeys = firstObj ? Object.keys(firstObj).slice(0, 16) : [];
  return { itemsPath: hit.path, itemCount: hit.arr.length, totalCount, sampleKeys };
}

function detectApiPaginationParams(fullUrl, reqBodyJson, reqBodyForm = null) {
  let pageParam = '';
  let pageSizeParam = '';
  try {
    const parsed = new URL(fullUrl);
    for (const key of parsed.searchParams.keys()) {
      const lower = key.toLowerCase();
      if (!pageParam && ALLOWED_PAGE_PARAM_KEYS.has(lower)) pageParam = key;
      if (!pageSizeParam && PAGE_SIZE_PARAM_KEYS.has(lower)) pageSizeParam = key;
    }
  } catch {}
  if (reqBodyJson && typeof reqBodyJson === 'object' && !Array.isArray(reqBodyJson)) {
    for (const key of Object.keys(reqBodyJson)) {
      const lower = key.toLowerCase();
      if (!pageParam && ALLOWED_PAGE_PARAM_KEYS.has(lower)) pageParam = key;
      if (!pageSizeParam && PAGE_SIZE_PARAM_KEYS.has(lower)) pageSizeParam = key;
    }
  }
  if (reqBodyForm && typeof reqBodyForm === 'object' && !Array.isArray(reqBodyForm)) {
    for (const key of Object.keys(reqBodyForm)) {
      const lower = key.toLowerCase();
      if (!pageParam && ALLOWED_PAGE_PARAM_KEYS.has(lower)) pageParam = key;
      if (!pageSizeParam && PAGE_SIZE_PARAM_KEYS.has(lower)) pageSizeParam = key;
    }
  }
  return { pageParam, pageSizeParam };
}

const FORBIDDEN_REPLAY_HEADERS = new Set([
  'host', 'origin', 'referer', 'cookie', 'content-length', 'connection',
  'accept-encoding', 'user-agent', 'upgrade-insecure-requests',
]);

function extractReplayHeaders(rawHeaders) {
  if (!rawHeaders || typeof rawHeaders !== 'object') return {};
  const out = {};
  for (const [k, v] of Object.entries(rawHeaders)) {
    const lower = String(k || '').toLowerCase();
    if (!lower || lower.startsWith(':') || lower.startsWith('sec-') || FORBIDDEN_REPLAY_HEADERS.has(lower)) continue;
    if (typeof v === 'string' && v.length <= 4096) {
      out[k] = v;
    }
  }
  return out;
}

function isSafeReadOnlyListPost(record) {
  if (!record || record.method !== 'POST') return false;
  if (!record.itemsPath) return false;
  const pathText = String(record.urlPath || record.url || '');
  if (!pathText || WRITE_API_PATH_RE.test(pathText)) return false;
  return true;
}

function extractItemsByPath(data, itemsPath) {
  if (!itemsPath || itemsPath === '$') {
    return Array.isArray(data) ? data.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [];
  }
  let cur = data;
  for (const seg of String(itemsPath).split('.')) {
    if (!cur || typeof cur !== 'object') return [];
    cur = cur[seg];
  }
  return Array.isArray(cur) ? cur.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [];
}

function isWorkbenchUrlAllowed(url, allowedOrigins) {
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) && !parsed.username && !parsed.password
      && allowedOrigins.has(parsed.origin);
  } catch {
    return false;
  }
}

function createNetworkRingCollector(allowedOrigins = null) {
  /** @type {Map<string, Array<any>>} */
  const ringsByTarget = new Map();
  let seq = 1;

  const pushEntry = (targetKey, record) => {
    if (!ringsByTarget.has(targetKey)) ringsByTarget.set(targetKey, []);
    const ring = ringsByTarget.get(targetKey);
    ring.push(record);
    let totalBytes = 0;
    for (const r of ringsByTarget.values()) {
      for (const item of r) totalBytes += Number(item.sizeBytes || 0);
    }
    while (ring.length > MAX_RING_ENTRIES || totalBytes > MAX_RING_TOTAL_BYTES) {
      const dropped = ring.shift();
      if (!dropped) break;
      totalBytes -= Number(dropped.sizeBytes || 0);
    }
  };

  const attachPage = (page, targetKey) => {
    if (!page || typeof page.on !== 'function') return;
    page.on('response', async response => {
      try {
        const fullUrl = String(response.url?.() || '');
        if (allowedOrigins && !isWorkbenchUrlAllowed(fullUrl, allowedOrigins)) return;
        const status = response.status();
        if (status < 200 || status >= 300) return;
        const headers = response.headers ? response.headers() : {};
        const ct = String(headers['content-type'] || '').toLowerCase();
        if (!ct.includes('json')) return;
        const text = await response.text();
        if (!text || Buffer.byteLength(text, 'utf8') > MAX_RING_SINGLE_BYTES) return;
        const parsed = JSON.parse(text);
        const safeData = redactJsonValue(parsed);
        const req = response.request ? response.request() : null;
        const method = String(req?.method?.() || 'GET').toUpperCase();
        let urlPath = fullUrl;
        try {
          const u = new URL(fullUrl);
          urlPath = u.pathname + u.search;
        } catch {}
        let reqBodyJson = null;
        let reqBodyForm = null;
        let reqContentType = '';
        let replayHeaders = {};
        try {
          const reqHeaders = req?.headers?.() || {};
          reqContentType = String(reqHeaders['content-type'] || '');
          // Keep live auth/custom headers in-memory ONLY for same-origin pagination replay; never expose to LLM.
          replayHeaders = extractReplayHeaders(reqHeaders);
          const postData = req?.postData?.();
          if (postData && postData.length <= 16384) {
            if (reqContentType.toLowerCase().includes('application/x-www-form-urlencoded') || (!postData.trim().startsWith('{') && !postData.trim().startsWith('[') && postData.includes('='))) {
              const formParams = new URLSearchParams(postData);
              const formObj = {};
              for (const [fk, fv] of formParams.entries()) {
                formObj[fk] = fv;
              }
              if (Object.keys(formObj).length > 0) reqBodyForm = formObj;
            } else {
              reqBodyJson = JSON.parse(postData);
            }
          }
        } catch {}
        const pageParams = detectApiPaginationParams(fullUrl, reqBodyJson, reqBodyForm);
        pushEntry(targetKey, {
          seq,
          reqId: `cdp-api-${seq++}`,
          targetKey,
          method,
          url: fullUrl,
          urlPath,
          status,
          ...inferApiMeta(safeData),
          reqBodyJson,
          reqBodyForm,
          reqContentType,
          replayHeaders,
          detectedPageParam: pageParams.pageParam,
          detectedPageSizeParam: pageParams.pageSizeParam,
          data: safeData,
          sizeBytes: Buffer.byteLength(text, 'utf8'),
          capturedAt: Date.now(),
        });
      } catch {
        // Never disrupt target page lifecycle.
      }
    });
  };

  const listApis = (targetKey, keyword = '') => {
    const ring = ringsByTarget.get(targetKey) || [];
    const kw = String(keyword || '').trim().toLowerCase();
    return ring
      .filter(r => !kw || String(r.urlPath || '').toLowerCase().includes(kw) || (r.sampleKeys || []).some(k => k.toLowerCase().includes(kw)))
      .slice(-20)
      .reverse()
      .map(r => ({
        reqId: r.reqId,
        method: r.method,
        urlPath: r.urlPath,
        status: r.status,
        itemsPath: r.itemsPath,
        itemCount: r.itemCount,
        totalCount: r.totalCount,
        sampleKeys: r.sampleKeys,
        ...(r.detectedPageParam ? { detectedPageParam: r.detectedPageParam } : {}),
        ...(r.detectedPageSizeParam ? { detectedPageSizeParam: r.detectedPageSizeParam } : {}),
        paginatable: r.method === 'GET' || isSafeReadOnlyListPost(r),
      }));
  };

  const getApiRecord = (targetKey, reqId) => {
    const ring = ringsByTarget.get(targetKey) || [];
    return ring.find(r => r.reqId === reqId) || null;
  };

  const getSeq = () => seq;

  const listNewListApisSince = (targetKey, sinceSeq) => {
    const ring = ringsByTarget.get(targetKey) || [];
    return ring
      .filter(r => Number(r.seq || 0) >= sinceSeq && r.itemsPath && r.itemCount >= 0)
      .slice(-5)
      .map(r => ({
        reqId: r.reqId,
        method: r.method,
        urlPath: r.urlPath,
        itemsPath: r.itemsPath,
        itemCount: r.itemCount,
        totalCount: r.totalCount,
        ...(r.detectedPageParam ? { detectedPageParam: r.detectedPageParam } : {}),
      }));
  };

  return { attachPage, listApis, getApiRecord, pushEntry, getSeq, listNewListApisSince };
}

const CUSTOM_WORKBENCH_MCP_TOOLS = [
  {
    name: 'workbench_page_profile',
    description: 'Inspect page structure: same-origin frames, visible tables, pagination kind, and captured list APIs.',
    inputSchema: { type: 'object', properties: { keyword: { type: 'string' } } },
  },
  {
    name: 'workbench_frame_snapshot',
    description: 'Inspect interactive controls, tables, and pagination inside a verified same-origin frame.',
    inputSchema: {
      type: 'object',
      properties: { frame_id: { type: 'string' } },
      required: ['frame_id'],
    },
  },
  {
    name: 'workbench_frame_click',
    description: 'Click a verified non-high-risk control inside a same-origin frame.',
    inputSchema: {
      type: 'object',
      properties: {
        frame_id: { type: 'string' },
        selector: { type: 'string' },
      },
      required: ['frame_id', 'selector'],
    },
  },
  {
    name: 'workbench_capture_api',
    description: 'Extract records from a captured same-origin read-only JSON API, optionally paginating across pages.',
    inputSchema: {
      type: 'object',
      properties: {
        req_id: { type: 'string' },
        items_path: { type: 'string' },
        fetch_all_pages: { type: 'boolean' },
        page_param: { type: 'string' },
        max_pages: { type: 'integer', minimum: 1, maximum: 50 },
        max_records: { type: 'integer', minimum: 1, maximum: 10000 },
      },
      required: ['req_id'],
    },
  },
  {
    name: 'workbench_collect_paginated_table',
    description: 'Collect visible table records across multiple pages using adaptive SPA/JSP pagination controls.',
    inputSchema: {
      type: 'object',
      properties: {
        frame_id: { type: 'string' },
        table_index: { type: 'integer', minimum: 1 },
        required_headers: { type: 'array', maxItems: 40, items: { type: 'string', maxLength: 120 } },
        next_selector: { type: 'string' },
        max_pages: { type: 'integer', minimum: 1, maximum: 50 },
        max_records: { type: 'integer', minimum: 1, maximum: 10000 },
      },
    },
  },
  {
    name: 'workbench_capture_screenshot_data',
    description: 'Capture a scoped JPEG screenshot data URL for visual inspection when all frames are in allowed origins.',
    inputSchema: {
      type: 'object',
      properties: { full_page: { type: 'boolean' } },
    },
  },
  {
    name: 'workbench_list_visible_links',
    description: 'List rendered same-origin links, including below the current viewport.',
    inputSchema: { type: 'object', properties: { query: { type: 'string' } } },
  },
  {
    name: 'workbench_follow_visible_link',
    description: 'Follow a live same-origin HTTP(S) link in the selected Workbench page.',
    inputSchema: {
      type: 'object',
      properties: { url: { type: 'string' } },
      required: ['url'],
    },
  },
  {
    name: 'workbench_read_visible_table',
    description: 'Read a visible HTML table in the authorized page or same-origin frame. Omit the index to require a unique table.',
    inputSchema: {
      type: 'object',
      properties: {
        frame_id: { type: 'string' },
        table_index: { type: 'integer', minimum: 1 },
        required_headers: { type: 'array', maxItems: 40, items: { type: 'string', maxLength: 120 } },
      },
    },
  },
  {
    name: 'workbench_list_apis',
    description: 'List recently captured read-only JSON API responses from the scoped workbench page.',
    inputSchema: {
      type: 'object',
      properties: { keyword: { type: 'string' } },
    },
  },
  {
    name: 'workbench_export_api_data',
    description: 'Write a captured JSON API response to disk under runs/<run_id>/data and return summary + 3 samples.',
    inputSchema: {
      type: 'object',
      properties: {
        req_id: { type: 'string' },
        run_id: { type: 'string' },
        filename: { type: 'string' },
      },
      required: ['req_id'],
    },
  },
  {
    name: 'workbench_switch_target',
    description: 'Switch active page among explicitly allowlisted workbench target IDs (never exposes host UI).',
    inputSchema: {
      type: 'object',
      properties: { target_id: { type: 'string' } },
      required: ['target_id'],
    },
  },
];

function extractVisibleTable({ index, expectedUrl, expectedHeaders, requireUniqueTable = false, recognizeClassicHeaders = requireUniqueTable }) {
  if (expectedUrl && window.location.href !== expectedUrl) return { error: 'WORKBENCH_PAGE_CHANGED' };
  const visible = element => Boolean(element && element.getClientRects && element.getClientRects().length)
    && getComputedStyle(element).visibility === 'visible';
  const FIXED_CLONE_SEL = '.el-table__fixed, .el-table__fixed-right, .el-table__fixed-left, .ant-table-fixed-left, .ant-table-fixed-right, .vxe-table--fixed-wrapper';
  const allVisibleTables = [...document.querySelectorAll('table')].filter(visible);
  const nonFixedTables = allVisibleTables.filter(el => !(typeof el.closest === 'function' && el.closest(FIXED_CLONE_SEL)));
  const tables = nonFixedTables.length ? nonFixedTables : allVisibleTables;

  const firstHeaderRow = (candidate) => {
    if (!recognizeClassicHeaders || candidate.tHead?.rows.length) return null;
    const row = [...candidate.rows].find(visible);
    const cells = row && [...row.cells].filter(visible);
    return cells?.length >= 2 && cells.every(cell => cell.tagName === 'TH' && cell.scope !== 'row') ? row : null;
  };
  const headerRows = (candidate) => {
    const implicit = firstHeaderRow(candidate);
    return implicit ? [implicit] : Array.from(candidate.tHead?.rows || []).filter(visible);
  };

  const detectPagination = (tableRef) => {
    const activeSelectors = [
      '[aria-current="page"]',
      '.pagination .active',
      '.pagination .current',
      '.el-pagination .number.active',
      '.ant-pagination-item-active',
      '.layui-laypage-curr',
      '.ivu-page-item-active',
      '.pager .active',
    ].join(', ');
    const current = [...new Set(
      [...document.querySelectorAll(activeSelectors)]
        .filter(visible)
        .map(element => (element.textContent || '').trim())
        .filter(value => /^\d+$/.test(value))
        .map(Number),
    )];
    const bodyText = (document.body?.innerText || '').slice(-120000);
    const fullMatches = [...new Set([...bodyText.matchAll(
      /(?:共(?:有)?\s*(\d+)\s*页[\s，,、]*[共有]?\s*(\d+)\s*条(?:记录|结果|数据)?|第\s*\d+\s*\/\s*(\d+)\s*页[\s，,、]*共\s*(\d+)\s*条|(?:Page\s+\d+\s+of\s+(\d+))[\s,·–-]*(\d+)\s+(?:records|results|items))/gi,
    )].map(match => `${match[1] || match[3] || match[5]}:${match[2] || match[4] || match[6]}`))];
    const rowOnlyMatches = fullMatches.length ? [] : [...new Set([...bodyText.matchAll(
      /(?:共(?:计|有)?\s*(\d+)\s*条(?:记录|结果|数据)?|Total\s+(\d+)\s*(?:records|results|items)?)/gi,
    )].map(match => Number(match[1] || match[2])).filter(n => Number.isSafeInteger(n) && n >= 0))];
    const isPagerControl = (el) => {
      if (!el || !visible(el)) return false;
      const tag = String(el.tagName || '').toUpperCase();
      return ['A', 'BUTTON', 'LI', 'SPAN'].includes(tag);
    };
    const nextCandidates = [
      ...document.querySelectorAll('.el-pagination .btn-next:not([disabled]):not(.disabled), .ant-pagination-next:not(.ant-pagination-disabled) button, .ant-pagination-next:not(.ant-pagination-disabled) a, .layui-laypage-next:not(.layui-disabled), a[rel="next"]'),
      ...[...document.querySelectorAll('a, button, li')].filter(el => {
        const txt = (el.innerText || el.getAttribute?.('aria-label') || '').trim();
        return /^(下一页|下页|Next|›|»)$/i.test(txt) && !el.disabled
          && !(typeof el.closest === 'function' && el.closest('[aria-disabled="true"], .disabled, .is-disabled, .ant-pagination-disabled'));
      }),
    ].filter(isPagerControl);
    const hasNext = nextCandidates.length > 0;
    const tablePos = tableRef ? tables.indexOf(tableRef) + 1 : 1;
    if (current.length === 1 && fullMatches.length === 1) {
      return { page: current[0], totals: fullMatches[0], table: tablePos, hasNext };
    }
    if (current.length === 1 && rowOnlyMatches.length === 1) {
      return { page: current[0], totalRowsOnly: rowOnlyMatches[0], table: tablePos, hasNext };
    }
    if (current.length === 1 || hasNext) {
      return { page: current.length === 1 ? current[0] : 1, table: tablePos, hasNext };
    }
    return null;
  };

  // Fallback for modern ARIA grid/table components (non-<table> div grids) when no <table> matches.
  const extractAriaGrid = () => {
    const grids = [...document.querySelectorAll('[role="grid"], [role="table"]')].filter(
      el => visible(el) && !el.querySelector('table'),
    );
    if (!grids.length) return null;
    const matchGrid = (grid) => {
      const hdrs = [...grid.querySelectorAll('[role="columnheader"]')].filter(visible).map(el => el.innerText.trim());
      if (!hdrs.length || hdrs.length > 40 || hdrs.some(h => !h || h.length > 120) || new Set(hdrs).size !== hdrs.length) {
        return null;
      }
      if (expectedHeaders.length && !expectedHeaders.every(h => hdrs.includes(h))) return null;
      const rows = [...grid.querySelectorAll('[role="row"]')].filter(visible);
      const recs = [];
      let size = 0;
      for (const r of rows) {
        if (r.querySelector('[role="columnheader"]')) continue;
        const cells = [...r.querySelectorAll('[role="gridcell"], [role="cell"]')].filter(visible);
        if (cells.length !== hdrs.length) continue;
        const vals = cells.map(c => c.innerText.trim());
        size += vals.reduce((acc, v) => acc + v.length + 8, 0);
        if (recs.length >= 2000 || size > 256 * 1024) return { error: 'TABLE_READ_LIMIT' };
        recs.push(Object.fromEntries(hdrs.map((h, i) => [h, vals[i]])));
      }
      return { columns: hdrs, records: recs, pagination: detectPagination(null), tableKind: 'aria_grid' };
    };
    const parsed = grids.map(matchGrid).filter(Boolean);
    if (!parsed.length) return null;
    if (requireUniqueTable && parsed.length > 1) return { error: 'AMBIGUOUS_TABLE' };
    return parsed[Math.max(0, (index || 1) - 1)] || parsed[0];
  };

  const matchingTables = expectedHeaders.length ? tables.filter(candidate => headerRows(candidate).some(row => {
    const headers = [...row.cells].filter(visible).map(cell => cell.innerText.trim());
    return expectedHeaders.every(header => headers.includes(header));
  })) : [];
  if (matchingTables.length > 1) return { error: 'AMBIGUOUS_TABLE' };
  const candidates = requireUniqueTable
    ? tables.filter(candidate => candidate.tHead?.rows.length || firstHeaderRow(candidate))
    : tables;
  if (requireUniqueTable && !expectedHeaders.length && candidates.length > 1) return { error: 'AMBIGUOUS_TABLE' };
  const table = expectedHeaders.length ? matchingTables[0] : candidates[index - 1];
  if (!table) {
    const gridFallback = extractAriaGrid();
    if (gridFallback) return gridFallback;
    return { error: 'TABLE_NOT_FOUND', table_count: tables.length };
  }
  if (table.querySelector('table')) return { error: 'NESTED_TABLE_UNSUPPORTED' };
  const implicitHeader = firstHeaderRow(table);
  const headers = headerRows(table);
  if (headers.length !== 1) return { error: 'TABLE_HEADER_REQUIRED' };
  const cells = [...headers[0].cells].filter(visible);
  const checkboxSelector = 'input[type="checkbox"], [role="checkbox"]';
  const selectionColumns = new Set(cells.flatMap((cell, position) =>
    !cell.innerText.trim() && cell.querySelector(checkboxSelector) ? [position] : []));
  const columns = cells.filter((_, position) => !selectionColumns.has(position)).map(cell => cell.innerText.trim());
  if (!columns.length || columns.length > 40 || cells.some(cell => cell.colSpan !== 1 || cell.rowSpan !== 1)
      || columns.some(label => !label || label.length > 120) || new Set(columns).size !== columns.length) {
    return { error: 'TABLE_HEADERS_UNSUPPORTED' };
  }
  const rowOverhead = columns.reduce((size, column) => size + column.length + 6, 0);
  const records = [];
  let textSize = 0;
  let bodies = [...table.tBodies];
  if (recognizeClassicHeaders && !bodies.some(body => body.rows.length)) {
    const wrapper = typeof table.closest === 'function'
      ? table.closest('.ant-table-container, .ant-table, .el-table, .layui-table-box, .vxe-table')
      : null;
    const bodyTables = tables.filter(candidate => candidate !== table && !candidate.tHead?.rows.length
      && wrapper?.contains(candidate) && [...candidate.tBodies].some(body => body.rows.length));
    if (bodyTables.length > 1) return { error: 'AMBIGUOUS_TABLE' };
    if (bodyTables.length === 1) {
      if (bodyTables[0].querySelector('table')) return { error: 'NESTED_TABLE_UNSUPPORTED' };
      bodies = [...bodyTables[0].tBodies];
    }
  }
  // Support clean rectangular rowspan/colspan expansion (common in legacy JSP tables)
  // while still rejecting ragged/malformed rows with TABLE_ROWS_UNSUPPORTED.
  for (const body of bodies) {
    const activeSpans = [];
    for (const row of body.rows) {
      if (row === implicitHeader || !visible(row)) continue;
      if (recognizeClassicHeaders && typeof row.matches === 'function' && row.matches('[aria-hidden="true"], .ant-table-measure-row, .ant-table-placeholder, .el-table__empty-block')) {
        continue;
      }
      const rowCells = [...row.cells].filter(visible);
      if (rowCells.length === 1 && rowCells[0].colSpan === cells.length && !rowCells[0].innerText.trim()) {
        continue;
      }
      const expanded = new Array(cells.length);
      let colCursor = 0;
      let cellIdx = 0;
      let invalid = false;
      while (colCursor < cells.length) {
        if (activeSpans[colCursor] && activeSpans[colCursor].remaining > 0) {
          expanded[colCursor] = activeSpans[colCursor].text;
          activeSpans[colCursor].remaining -= 1;
          colCursor += 1;
          continue;
        }
        if (cellIdx >= rowCells.length) {
          invalid = true;
          break;
        }
        const cell = rowCells[cellIdx++];
        const cs = Math.max(1, Number(cell.colSpan) || 1);
        const rs = Math.max(1, Number(cell.rowSpan) || 1);
        if (colCursor + cs > cells.length) {
          invalid = true;
          break;
        }
        const textVal = cell.innerText.trim();
        for (let k = 0; k < cs; k += 1) {
          if (activeSpans[colCursor + k] && activeSpans[colCursor + k].remaining > 0) {
            invalid = true;
            break;
          }
          expanded[colCursor + k] = textVal;
          if (rs > 1) {
            activeSpans[colCursor + k] = { remaining: rs - 1, text: textVal };
          }
        }
        if (invalid) break;
        colCursor += cs;
      }
      if (invalid || cellIdx !== rowCells.length) {
        return { error: 'TABLE_ROWS_UNSUPPORTED' };
      }
      if ([...selectionColumns].some(position => expanded[position])) {
        return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      }
      const values = expanded.filter((_, position) => !selectionColumns.has(position));
      textSize += rowOverhead + values.reduce((size, value) => size + value.length, 0);
      if (records.length >= 2000 || textSize > 256 * 1024 || values.some(value => value.length > 4096)) {
        return { error: 'TABLE_READ_LIMIT' };
      }
      records.push(Object.fromEntries(columns.map((label, position) => [label, values[position]])));
    }
  }
  const pagination = detectPagination(table);
  return { columns, records, ...(pagination && { pagination }) };
}

function listSameOriginFrames(page, allowedOrigins) {
  const frames = typeof page.frames === 'function' ? page.frames() : [];
  const mainFrame = typeof page.mainFrame === 'function' ? page.mainFrame() : null;
  const sameOrigin = [];
  let crossOriginCount = 0;
  let idx = 0;
  for (const frame of frames) {
    const isMain = mainFrame ? frame === mainFrame : idx === 0;
    const rawUrl = String(frame.url?.() || '');
    if (isMain) {
      sameOrigin.push({ frame_id: 'main', frame, name: frame.name?.() || '', url: rawUrl, isMain: true });
      idx += 1;
      continue;
    }
    if (!rawUrl || rawUrl === 'about:blank') continue;
    if (isWorkbenchUrlAllowed(rawUrl, allowedOrigins)) {
      sameOrigin.push({ frame_id: `frame_${idx}`, frame, name: frame.name?.() || '', url: rawUrl, isMain: false });
      idx += 1;
    } else {
      crossOriginCount += 1;
    }
  }
  return { sameOrigin, crossOriginCount };
}

function resolveAuthorizedFrame(page, frameId, allowedOrigins) {
  const cleanId = String(frameId || '').trim();
  if (!cleanId || cleanId === 'main') {
    const main = typeof page.mainFrame === 'function' ? page.mainFrame() : page;
    const url = String(main.url?.() || page.url?.() || '');
    if (!isWorkbenchUrlAllowed(url, allowedOrigins)) return null;
    return { frame: main, frameId: 'main', url };
  }
  const { sameOrigin } = listSameOriginFrames(page, allowedOrigins);
  const hit = sameOrigin.find(item => item.frame_id === cleanId || (item.name && item.name === cleanId));
  if (!hit || !isWorkbenchUrlAllowed(hit.url, allowedOrigins)) return null;
  return { frame: hit.frame, frameId: hit.frame_id, url: hit.url };
}

async function readVisibleTable(page, tableIndex, allowedOrigins, requiredHeaders, frameId = '') {
  if (tableIndex != null && (!Number.isSafeInteger(tableIndex) || tableIndex < 1 || tableIndex > 100)) {
    return { error: 'INVALID_TABLE_INDEX' };
  }
  const resolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!resolved) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const targetFrame = resolved.frame;
  const start = new URL(resolved.url);
  const result = await targetFrame.evaluate(extractVisibleTable, {
    index: tableIndex ?? 1,
    expectedUrl: start.href,
    expectedHeaders: requiredHeaders,
    requireUniqueTable: tableIndex == null,
    recognizeClassicHeaders: true,
  });
  if (page.isClosed?.() || String(targetFrame.url?.() || '') !== start.href) return { error: 'WORKBENCH_PAGE_CHANGED' };
  if (result.columns) {
    const secret = /(?:^|[^a-z0-9])(?:password|passwd|pwd|secret|token|api[_ -]?key|access[_ -]?key|private[_ -]?key|authorization|cookies?|credentials?|pin|cvv|passcode)(?:$|[^a-z0-9])|密码|口令/i;
    result.columns = result.columns.filter(label => !secret.test(label.replace(/([a-z0-9])([A-Z])/g, '$1_$2')));
    result.records = result.records.map(record => Object.fromEntries(result.columns.map(label => [label, record[label]])));
  }
  const pageFingerprint = result.columns
    ? createHash('sha256').update(JSON.stringify([start.href, result.columns, result.records])).digest('hex')
    : undefined;
  const { pagination, ...table } = result;
  let pageEvidence;
  if (pagination && result.columns) {
    const pageParams = [...start.searchParams].filter(([key]) => ALLOWED_PAGE_PARAM_KEYS.has(key.toLowerCase()));
    const scopeParams = [...start.searchParams].filter(([key]) => !ALLOWED_PAGE_PARAM_KEYS.has(key.toLowerCase()));
    const scope = createHash('sha256').update(JSON.stringify([
      start.origin, start.pathname, resolved.frameId, scopeParams, pagination.table, table.columns,
    ])).digest('hex');
    if (pagination.totals) {
      const [totalPages, totalRows] = pagination.totals.split(':').map(Number);
      const urlMatches = pageParams.length <= 1 && (pageParams.length
        ? /^\d+$/.test(pageParams[0][1]) && Number(pageParams[0][1]) === pagination.page
        : pagination.page === 1);
      if (Number.isSafeInteger(totalRows) && totalRows >= table.records.length
          && Number.isSafeInteger(totalPages) && pagination.page > 0 && pagination.page <= totalPages) {
        pageEvidence = {
          page: pagination.page,
          total_pages: totalPages,
          total_rows: totalRows,
          scope,
          ...(urlMatches ? {} : { pagination_mode: 'ui' }),
        };
      }
    } else if (Number.isSafeInteger(pagination.totalRowsOnly) && pagination.totalRowsOnly >= table.records.length) {
      const perPage = Math.max(1, table.records.length);
      const inferredTotalPages = Math.max(pagination.page, Math.ceil(pagination.totalRowsOnly / perPage));
      pageEvidence = {
        page: pagination.page,
        total_pages: inferredTotalPages,
        total_rows: pagination.totalRowsOnly,
        scope,
        pagination_mode: 'ui',
      };
    }
  }
  return {
    ...table,
    frame_id: resolved.frameId,
    source_url: `${start.origin}${start.pathname}`,
    page_fingerprint: pageFingerprint,
    page_evidence: pageEvidence,
    pagination_hint: pagination ? { page: pagination.page, has_next: Boolean(pagination.hasNext) } : undefined,
  };
}

async function readPreCapturedPageApis(page, allowedOrigins, keyword = '') {
  try {
    const raw = await page.evaluate((kw) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      const needle = String(kw || '').trim().toLowerCase();
      return ring
        .filter(r => !needle || String(r.urlPath || '').toLowerCase().includes(needle)
          || (Array.isArray(r.sampleKeys) && r.sampleKeys.some(k => String(k).toLowerCase().includes(needle))))
        .slice(-20)
        .reverse()
        .map(r => ({
          reqId: r.reqId,
          method: r.method,
          url: r.url,
          urlPath: r.urlPath,
          status: r.status,
          itemsPath: r.itemsPath,
          itemCount: r.itemCount,
          totalCount: r.totalCount,
          sampleKeys: r.sampleKeys,
          reqBodyJson: r.reqBodyJson || null,
        }));
    }, keyword);
    if (!Array.isArray(raw)) return [];
    return raw
      .filter(r => r && r.url && (!allowedOrigins || isWorkbenchUrlAllowed(r.url, allowedOrigins)))
      .map(r => {
        const params = detectApiPaginationParams(r.url, r.reqBodyJson);
        return {
          reqId: r.reqId,
          method: r.method,
          urlPath: r.urlPath,
          status: r.status,
          itemsPath: r.itemsPath,
          itemCount: r.itemCount,
          totalCount: r.totalCount,
          sampleKeys: r.sampleKeys || [],
          ...(params.pageParam ? { detectedPageParam: params.pageParam } : {}),
          ...(params.pageSizeParam ? { detectedPageSizeParam: params.pageSizeParam } : {}),
          paginatable: r.method === 'GET' || isSafeReadOnlyListPost(r),
          source: 'page_tap',
        };
      });
  } catch {
    return [];
  }
}

async function listMergedApis(page, networkRing, targetKey, keyword, allowedOrigins) {
  const cdpApis = networkRing ? networkRing.listApis(targetKey, keyword) : [];
  const pageApis = await readPreCapturedPageApis(page, allowedOrigins, keyword);
  const seen = new Set(cdpApis.map(a => `${a.method}:${a.urlPath}`));
  const merged = [...cdpApis];
  for (const item of pageApis) {
    const key = `${item.method}:${item.urlPath}`;
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  return merged.slice(0, 20);
}

async function inspectPageProfile(page, networkRing, targetKey, allowedOrigins, keyword = '') {
  const mainUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(mainUrl, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }
  const { sameOrigin, crossOriginCount } = listSameOriginFrames(page, allowedOrigins);
  const framesSummary = [];
  const tablesSummary = [];
  let primaryPagination = null;
  let loginSuspected = false;

  for (const item of sameOrigin) {
    try {
      const probe = await item.frame.evaluate(() => {
        const vis = el => Boolean(el && el.getClientRects && el.getClientRects().length)
          && getComputedStyle(el).visibility === 'visible';
        const fixedSel = '.el-table__fixed, .el-table__fixed-right, .el-table__fixed-left, .ant-table-fixed-left, .ant-table-fixed-right';
        const htmlTables = [...document.querySelectorAll('table')].filter(el => vis(el) && !el.closest(fixedSel));
        const tables = [];
        for (let i = 0; i < htmlTables.length; i += 1) {
          const t = htmlTables[i];
          const hdrRow = t.tHead?.rows?.[0] || [...t.rows].find(r => vis(r) && [...r.cells].every(c => c.tagName === 'TH'));
          if (!hdrRow) continue;
          const headers = [...hdrRow.cells].filter(vis).map(c => c.innerText.trim()).filter(Boolean).slice(0, 20);
          if (!headers.length) continue;
          let rowCount = 0;
          for (const b of t.tBodies) rowCount += [...b.rows].filter(vis).length;
          if (!rowCount) {
            const wrapper = t.closest('.ant-table-container, .ant-table, .el-table, .layui-table-box');
            const bodyT = htmlTables.find(c => c !== t && !c.tHead?.rows?.length && wrapper?.contains(c));
            if (bodyT) {
              for (const b of bodyT.tBodies) rowCount += [...b.rows].filter(vis).length;
            }
          }
          tables.push({ table_index: tables.length + 1, kind: 'html_table', headers, row_count: rowCount });
        }
        if (!tables.length) {
          const grids = [...document.querySelectorAll('[role="grid"], [role="table"]')].filter(el => vis(el) && !el.querySelector('table'));
          for (const g of grids) {
            const headers = [...g.querySelectorAll('[role="columnheader"]')].filter(vis).map(c => c.innerText.trim()).filter(Boolean).slice(0, 20);
            if (!headers.length) continue;
            const rowCount = [...g.querySelectorAll('[role="row"]')].filter(r => vis(r) && !r.querySelector('[role="columnheader"]')).length;
            tables.push({ table_index: tables.length + 1, kind: 'aria_grid', headers, row_count: rowCount });
          }
        }
        const activeEl = [...document.querySelectorAll(
          '[aria-current="page"], .pagination .active, .pagination .current, .el-pagination .number.active, .ant-pagination-item-active, .layui-laypage-curr, .ivu-page-item-active',
        )].find(el => vis(el) && /^\d+$/.test((el.textContent || '').trim()));
        const hasUrlPager = [...document.querySelectorAll('.pagination a[href], nav a[href]')].some(el => vis(el) && /^(下一页|下页|Next|\d+)$/i.test((el.innerText || '').trim()));
        const hasJsPager = Boolean(document.querySelector('.el-pagination, .ant-pagination, .layui-laypage, .ivu-page'));
        const bodyText = (document.body?.innerText || '').slice(-120000);
        const totalMatch = bodyText.match(/共(?:计|有)?\s*(\d+)\s*条|Total\s+(\d+)/i);
        const pagesMatch = bodyText.match(/共(?:有)?\s*(\d+)\s*页|第\s*\d+\s*\/\s*(\d+)\s*页|Page\s+\d+\s+of\s+(\d+)/i);
        const hasPwd = [...document.querySelectorAll('input[type="password"]')].some(vis);
        const pagKind = hasUrlPager ? 'url_link' : (hasJsPager || activeEl ? 'js_button' : 'none');
        return {
          title: document.title || '',
          tables: tables.slice(0, 8),
          pagination: pagKind !== 'none' || totalMatch ? {
            kind: pagKind,
            current_page: activeEl ? Number(activeEl.textContent.trim()) : 1,
            total_pages: pagesMatch ? Number(pagesMatch[1] || pagesMatch[2] || pagesMatch[3]) : null,
            total_rows: totalMatch ? Number(totalMatch[1] || totalMatch[2]) : null,
          } : null,
          hasPwd,
        };
      });
      if (probe.hasPwd) loginSuspected = true;
      let urlPath = item.url;
      try { const u = new URL(item.url); urlPath = u.pathname + u.search; } catch {}
      framesSummary.push({
        frame_id: item.frame_id,
        name: item.name,
        url_path: urlPath,
        title: probe.title,
        table_count: probe.tables.length,
        has_pagination: Boolean(probe.pagination),
      });
      for (const t of probe.tables) {
        tablesSummary.push({ frame_id: item.frame_id, ...t });
      }
      if (!primaryPagination && probe.pagination) {
        primaryPagination = { frame_id: item.frame_id, ...probe.pagination };
      }
    } catch {
      // Ignore transient frame navigation during profile probe.
    }
  }

  const apis = await listMergedApis(page, networkRing, targetKey, keyword, allowedOrigins);
  let mainTitle = '';
  try { mainTitle = await page.title(); } catch {}
  return {
    url: `${new URL(mainUrl).origin}${new URL(mainUrl).pathname}`,
    title: mainTitle,
    page_state: loginSuspected ? 'login_suspected' : 'ready',
    same_origin_frames: framesSummary,
    cross_origin_frame_count: crossOriginCount,
    tables: tablesSummary.slice(0, 12),
    pagination: primaryPagination,
    apis: apis.slice(0, 15),
  };
}

async function inspectSameOriginFrame(page, frameId, allowedOrigins) {
  const resolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!resolved) return { error: 'WORKBENCH_FRAME_OUTSIDE_SCOPE' };
  const snapshot = await resolved.frame.evaluate(() => {
    const vis = el => Boolean(el && el.getClientRects && el.getClientRects().length)
      && getComputedStyle(el).visibility === 'visible';
    const SECRET_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
    const cssSelector = (el) => {
      if (el.id) return `#${CSS.escape(el.id)}`;
      const dt = el.getAttribute('data-testid');
      if (dt) return `[data-testid="${CSS.escape(dt)}"]`;
      const name = el.getAttribute('name');
      if (name && !SECRET_RE.test(name)) return `${el.tagName.toLowerCase()}[name="${CSS.escape(name)}"]`;
      const segs = [];
      let cur = el;
      for (let depth = 0; cur && cur.nodeType === 1 && depth < 5; depth += 1) {
        const tag = cur.tagName.toLowerCase();
        if (tag === 'body' || tag === 'html') break;
        if (cur.id) { segs.unshift(`#${CSS.escape(cur.id)}`); break; }
        const parent = cur.parentElement;
        let seg = tag;
        if (parent) {
          const same = [...parent.children].filter(c => c.tagName === cur.tagName);
          if (same.length > 1) seg += `:nth-of-type(${same.indexOf(cur) + 1})`;
        }
        segs.unshift(seg);
        cur = parent;
      }
      return segs.join(' > ');
    };
    const controls = [];
    const interactiveSel = 'a[href], button, [role="button"], [role="menuitem"], [role="tab"], .el-menu-item, .el-submenu__title, .ant-menu-item, .ant-menu-submenu-title, input[type="button"], input[type="submit"]';
    for (const el of document.querySelectorAll(interactiveSel)) {
      if (!vis(el)) continue;
      const text = (el.getAttribute('aria-label') || el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 80);
      if (!text || SECRET_RE.test(text)) continue;
      controls.push({
        tag: el.tagName.toLowerCase(),
        role: el.getAttribute('role') || '',
        text,
        selector: cssSelector(el),
      });
      if (controls.length >= 60) break;
    }
    const textExcerpt = (document.body?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 3000);
    return { title: document.title || '', controls, text_excerpt: textExcerpt };
  });
  return { ok: true, frame_id: resolved.frameId, url: `${new URL(resolved.url).origin}${new URL(resolved.url).pathname}`, ...snapshot };
}

async function clickInSameOriginFrame(page, frameId, selector, allowedOrigins) {
  if (typeof selector !== 'string' || !selector.trim() || selector.length > 300) {
    return { error: 'INVALID_SELECTOR' };
  }
  const resolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!resolved) return { error: 'WORKBENCH_FRAME_OUTSIDE_SCOPE' };
  const targetFrame = resolved.frame;
  const matchCount = await targetFrame.locator(selector).count().catch(() => 0);
  if (matchCount !== 1) return { error: 'WORKBENCH_TARGET_UNVERIFIED' };
  const highRisk = await verifyLiveDomHighRisk(targetFrame, 'browser_click', { target: selector });
  if (highRisk) return { error: highRisk.code };
  await targetFrame.locator(selector).click({ timeout: 10000 });
  await new Promise(resolve => setTimeout(resolve, 450));
  const afterUrl = String(targetFrame.url?.() || '');
  if (!isWorkbenchUrlAllowed(afterUrl, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }
  return { ok: true, frame_id: resolved.frameId, url: `${new URL(afterUrl).origin}${new URL(afterUrl).pathname}` };
}

async function captureApiDataset(page, networkRing, targetKey, args, allowedOrigins, policy) {
  const reqId = String(args.req_id || '').trim();
  if (!reqId) return { error: 'API_REQ_ID_REQUIRED' };
  const fetchAll = Boolean(args.fetch_all_pages);
  if (fetchAll && policy === 'read_only') {
    return { error: 'READ_ONLY_POLICY_BLOCKED' };
  }

  let rec = networkRing ? networkRing.getApiRecord(targetKey, reqId) : null;
  let fromPageTap = false;
  if (!rec) {
    rec = await page.evaluate((targetReqId) => {
      const ring = Array.isArray(window.__genesisApiRing) ? window.__genesisApiRing : [];
      const hit = ring.find(item => item && item.reqId === targetReqId);
      if (!hit) return null;
      const replay = window.__genesisApiReplayTemplates instanceof Map
        ? window.__genesisApiReplayTemplates.get(targetReqId)
        : null;
      return {
        reqId: hit.reqId,
        method: hit.method,
        url: hit.url,
        urlPath: hit.urlPath,
        itemsPath: hit.itemsPath,
        itemCount: hit.itemCount,
        totalCount: hit.totalCount,
        reqBodyJson: (replay && replay.rawBodyJson) || hit.reqBodyJson || null,
        reqContentType: (replay && replay.contentType) || '',
        data: hit.data,
      };
    }, reqId);
    fromPageTap = Boolean(rec);
  }
  if (!rec || !rec.url) return { error: 'API_RECORD_NOT_FOUND' };
  if (!isWorkbenchUrlAllowed(rec.url, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }

  const itemsPath = String(args.items_path || rec.itemsPath || '').trim() || '$';
  const sourceUrl = `${new URL(rec.url).origin}${new URL(rec.url).pathname}`;

  if (!fetchAll) {
    const rawItems = extractItemsByPath(rec.data, itemsPath);
    const records = redactJsonValue(rawItems);
    const columns = records.length ? Object.keys(records[0]).slice(0, 40) : [];
    const expectedTotal = typeof rec.totalCount === 'number' && Number.isFinite(rec.totalCount) ? rec.totalCount : null;
    const status = expectedTotal != null
      ? (records.length >= expectedTotal ? 'complete' : 'partial')
      : 'unknown';
    return {
      ok: true,
      records,
      columns,
      source_url: sourceUrl,
      pages_fetched: 1,
      total_count: expectedTotal,
      items_path: itemsPath,
      coverage: {
        status,
        channel: 'api_capture',
        captured_pages: 1,
        captured_rows: records.length,
        ...(expectedTotal != null ? { expected_rows: expectedTotal } : {}),
      },
    };
  }

  // Paginated replay: allow GET or verified safe read-only list POST.
  if (rec.method !== 'GET' && !isSafeReadOnlyListPost({ ...rec, itemsPath })) {
    return { error: 'POST_PAGINATION_BLOCKED' };
  }
  const detected = detectApiPaginationParams(rec.url, rec.reqBodyJson, rec.reqBodyForm);
  const pageParam = String(args.page_param || detected.pageParam || 'pageNum').trim();
  if (!ALLOWED_PAGE_PARAM_KEYS.has(pageParam.toLowerCase())) {
    return { error: 'INVALID_PAGE_PARAM' };
  }
  const maxPages = Math.max(1, Math.min(50, Number(args.max_pages) || 50));
  const maxRecords = Math.max(1, Math.min(10000, Number(args.max_records) || 10000));

  const paginated = await page.evaluate(async ({
    url, method, reqBodyJson, reqBodyForm, reqContentType, replayHeaders, itemsPath: pathExpr, pageParam: paramKey,
    maxPages: pageCap, maxRecords: rowCap, initialData, expectedTotal, fromPageTap: useTap, reqId: tapReqId,
    allowedOriginList,
  }) => {
    const allowedSet = new Set(allowedOriginList);
    const extractArr = (obj, expr) => {
      if (!expr || expr === '$') return Array.isArray(obj) ? obj.filter(x => x && typeof x === 'object' && !Array.isArray(x)) : [];
      let cur = obj;
      for (const seg of expr.split('.')) {
        if (!cur || typeof cur !== 'object') return [];
        cur = cur[seg];
      }
      return Array.isArray(cur) ? cur.filter(x => x && typeof x === 'object' && !Array.isArray(x)) : [];
    };
    const nextCursor = (obj) => {
      if (!obj || typeof obj !== 'object') return null;
      const cands = [obj.next_cursor, obj.nextCursor, obj.cursor, obj.data?.next_cursor, obj.data?.nextCursor, obj.data?.cursor, obj.result?.next_cursor];
      for (const c of cands) {
        if ((typeof c === 'string' && c.trim()) || (typeof c === 'number' && Number.isFinite(c))) return String(c).trim();
      }
      return null;
    };
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const baseUrl = new URL(url);
    if (!allowedSet.has(baseUrl.origin)) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };

    const replayMeta = useTap && window.__genesisApiReplayTemplates instanceof Map
      ? window.__genesisApiReplayTemplates.get(tapReqId)
      : null;
    const baseBody = (replayMeta && replayMeta.rawBodyJson && typeof replayMeta.rawBodyJson === 'object')
      ? replayMeta.rawBodyJson
      : (reqBodyJson && typeof reqBodyJson === 'object' ? reqBodyJson : null);
    const baseForm = (reqBodyForm && typeof reqBodyForm === 'object') ? reqBodyForm : null;
    const baseHeaders = {
      Accept: 'application/json',
      ...(replayMeta && replayMeta.headers && typeof replayMeta.headers === 'object' ? replayMeta.headers : {}),
      ...(replayHeaders && typeof replayHeaders === 'object' ? replayHeaders : {}),
    };

    const isOffset = paramKey.toLowerCase() === 'offset';
    const isCursor = paramKey.toLowerCase() === 'cursor';
    const rawStart = baseUrl.searchParams.get(paramKey)
      ?? (baseBody && baseBody[paramKey])
      ?? (baseForm && baseForm[paramKey]);
    const startNum = rawStart !== null && rawStart !== undefined && rawStart !== '' && Number.isFinite(Number(rawStart))
      ? Number(rawStart)
      : (isOffset ? 0 : 1);
    const firstItems = extractArr(initialData, pathExpr);
    const pageSize = firstItems.length > 0 ? firstItems.length : 20;

    const collected = [];
    let pagesFetched = 0;
    let lastPageCount = 0;
    let lastFingerprint = '';
    let stoppedReason = '';
    let hasMoreCursor = false;

    const isFirstCaptured = isCursor || (isOffset ? startNum === 0 : startNum === 1);
    if (isFirstCaptured && firstItems.length > 0) {
      collected.push(...firstItems.slice(0, rowCap));
      pagesFetched = 1;
      lastPageCount = firstItems.length;
      lastFingerprint = JSON.stringify(firstItems.slice(0, 3)) + ':' + firstItems.length;
    }

    let cursorVal = isCursor ? nextCursor(initialData) : null;
    let nextVal = isFirstCaptured ? (isOffset ? startNum + pageSize : startNum + 1) : (isOffset ? 0 : 1);

    while (pagesFetched < pageCap && collected.length < rowCap) {
      if (typeof expectedTotal === 'number' && expectedTotal >= 0 && collected.length >= expectedTotal) {
        break;
      }
      if (isCursor && !cursorVal) break;
      if (pagesFetched > 0) await sleep(220);

      const reqUrl = new URL(baseUrl.href);
      const init = { method, credentials: 'include', headers: { ...baseHeaders } };
      if (method === 'POST') {
        if (baseBody && typeof baseBody === 'object') {
          const nextBody = { ...baseBody, [paramKey]: isCursor ? cursorVal : nextVal };
          init.headers['Content-Type'] = reqContentType || 'application/json';
          init.body = JSON.stringify(nextBody);
        } else if (baseForm && typeof baseForm === 'object') {
          const formParams = new URLSearchParams();
          for (const [fk, fv] of Object.entries(baseForm)) {
            formParams.set(fk, String(fv));
          }
          formParams.set(paramKey, String(isCursor ? cursorVal : nextVal));
          init.headers['Content-Type'] = reqContentType || 'application/x-www-form-urlencoded; charset=UTF-8';
          init.body = formParams.toString();
        } else {
          reqUrl.searchParams.set(paramKey, String(isCursor ? cursorVal : nextVal));
        }
      } else {
        reqUrl.searchParams.set(paramKey, String(isCursor ? cursorVal : nextVal));
      }
      if (!allowedSet.has(reqUrl.origin)) {
        stoppedReason = 'origin_blocked';
        break;
      }
      const resp = await fetch(reqUrl.href, init);
      if (!resp.ok) {
        stoppedReason = `http_${resp.status}`;
        break;
      }
      const payload = await resp.json();
      const batch = extractArr(payload, pathExpr);
      pagesFetched += 1;
      lastPageCount = batch.length;
      if (!batch.length) break;
      const fp = JSON.stringify(batch.slice(0, 3)) + ':' + batch.length;
      if (fp === lastFingerprint) {
        stoppedReason = 'repeated_page';
        break;
      }
      lastFingerprint = fp;
      const remaining = rowCap - collected.length;
      collected.push(...batch.slice(0, remaining));
      if (isCursor) {
        cursorVal = nextCursor(payload);
        hasMoreCursor = Boolean(cursorVal);
      } else {
        nextVal = isOffset ? nextVal + pageSize : nextVal + 1;
      }
      if (typeof expectedTotal === 'number' && expectedTotal >= 0 && collected.length >= expectedTotal) {
        break;
      }
      if (!isCursor && batch.length < pageSize) {
        break;
      }
    }

    return {
      records: collected,
      pages_fetched: pagesFetched,
      last_page_count: lastPageCount,
      page_size: pageSize,
      has_more_cursor: hasMoreCursor,
      stopped_reason: stoppedReason,
    };
  }, {
    url: rec.url,
    method: rec.method,
    reqBodyJson: rec.reqBodyJson,
    reqBodyForm: rec.reqBodyForm || null,
    reqContentType: rec.reqContentType || '',
    replayHeaders: rec.replayHeaders || {},
    itemsPath,
    pageParam,
    maxPages,
    maxRecords,
    initialData: rec.data,
    expectedTotal: typeof rec.totalCount === 'number' ? rec.totalCount : null,
    fromPageTap,
    reqId,
    allowedOriginList: [...allowedOrigins],
  });

  if (paginated?.error) return paginated;
  const records = redactJsonValue(paginated.records || []);
  const columns = records.length ? Object.keys(records[0]).slice(0, 40) : [];
  const expectedTotal = typeof rec.totalCount === 'number' && Number.isFinite(rec.totalCount) ? rec.totalCount : null;
  let covStatus = 'unknown';
  let covReason = paginated.stopped_reason || '';
  if (expectedTotal != null) {
    if (records.length >= expectedTotal) {
      covStatus = 'complete';
    } else {
      covStatus = 'partial';
      if (!covReason) covReason = `已采集 ${records.length}/${expectedTotal} 条`;
    }
  } else if (paginated.pages_fetched >= 1 && paginated.pages_fetched < maxPages && records.length < maxRecords
      && !paginated.has_more_cursor && !paginated.stopped_reason) {
    covStatus = 'complete';
  } else if (paginated.pages_fetched >= maxPages || records.length >= maxRecords) {
    covStatus = 'partial';
    covReason = covReason || `达到单次分页上限（${paginated.pages_fetched} 页 / ${records.length} 条）`;
  }
  return {
    ok: true,
    records,
    columns,
    source_url: sourceUrl,
    pages_fetched: Math.max(1, paginated.pages_fetched || 1),
    total_count: expectedTotal,
    items_path: itemsPath,
    coverage: {
      status: covStatus,
      channel: 'api_capture',
      captured_pages: Math.max(1, paginated.pages_fetched || 1),
      captured_rows: records.length,
      ...(expectedTotal != null ? { expected_rows: expectedTotal } : {}),
      ...(covReason ? { reason: covReason } : {}),
    },
  };
}

async function collectPaginatedTable(page, args, allowedOrigins) {
  const frameId = String(args.frame_id || '').trim();
  const tableIndex = args.table_index;
  const requiredHeaders = Array.isArray(args.required_headers)
    ? args.required_headers.slice(0, 40).filter(h => typeof h === 'string' && h.length <= 120)
    : [];
  const nextSelector = typeof args.next_selector === 'string' ? args.next_selector.trim() : '';
  const maxPages = Math.max(1, Math.min(50, Number(args.max_pages) || 20));
  const maxRecords = Math.max(1, Math.min(10000, Number(args.max_records) || 5000));

  const allRecords = [];
  const seenFingerprints = new Set();
  let columns = null;
  let sourceUrl = '';
  let expectedRows = null;
  let expectedPages = null;
  let paginationChannel = 'ui_pagination';
  let pagesFetched = 0;
  let stopReason = '';

  const findAutoNextSelector = async (targetFrame, currentPage) => {
    return await targetFrame.evaluate((curPage) => {
      const vis = el => Boolean(el && el.getClientRects && el.getClientRects().length)
        && getComputedStyle(el).visibility === 'visible';
      const isDisabled = el => Boolean(
        el.disabled
        || el.getAttribute('aria-disabled') === 'true'
        || el.classList.contains('disabled')
        || el.classList.contains('is-disabled')
        || el.closest('[aria-disabled="true"], .disabled, .is-disabled, .ant-pagination-disabled, .layui-disabled'),
      );
      const uniqueCss = (el) => {
        if (el.id) return `#${CSS.escape(el.id)}`;
        const segs = [];
        let cur = el;
        for (let d = 0; cur && cur.nodeType === 1 && d < 6; d += 1) {
          const tag = cur.tagName.toLowerCase();
          if (tag === 'body' || tag === 'html') break;
          if (cur.id) { segs.unshift(`#${CSS.escape(cur.id)}`); break; }
          const parent = cur.parentElement;
          let seg = tag;
          if (parent) {
            const same = [...parent.children].filter(c => c.tagName === cur.tagName);
            if (same.length > 1) seg += `:nth-of-type(${same.indexOf(cur) + 1})`;
          }
          segs.unshift(seg);
          cur = parent;
        }
        return segs.join(' > ');
      };
      const directSelectors = [
        '.el-pagination .btn-next',
        '.ant-pagination-next button',
        '.ant-pagination-next a',
        '.layui-laypage-next',
        '.ivu-page-next a',
        '.ivu-page-next',
        'a[rel="next"]',
      ];
      for (const sel of directSelectors) {
        const hit = [...document.querySelectorAll(sel)].find(el => vis(el) && !isDisabled(el));
        if (hit) return { selector: uniqueCss(hit), isLink: hit.tagName === 'A' && Boolean(hit.getAttribute('href')) };
      }
      const nextTextEl = [...document.querySelectorAll('a, button, li')].find(el => {
        if (!vis(el) || isDisabled(el)) return false;
        const txt = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
        return /^(下一页|下页|Next|›|»)$/i.test(txt);
      });
      if (nextTextEl) {
        return { selector: uniqueCss(nextTextEl), isLink: nextTextEl.tagName === 'A' && Boolean(nextTextEl.getAttribute('href')) };
      }
      const nextNumStr = String((curPage || 1) + 1);
      const numEl = [...document.querySelectorAll('.pagination a, .el-pagination .number, .ant-pagination-item a, .ant-pagination-item, .layui-laypage a, nav a')]
        .find(el => vis(el) && !isDisabled(el) && (el.innerText || '').trim() === nextNumStr);
      if (numEl) {
        return { selector: uniqueCss(numEl), isLink: numEl.tagName === 'A' && Boolean(numEl.getAttribute('href')) };
      }
      return null;
    }, currentPage);
  };

  for (let step = 0; step < maxPages; step += 1) {
    const pageData = await readVisibleTable(page, tableIndex, allowedOrigins, requiredHeaders, frameId);
    if (pageData.error) {
      if (pagesFetched === 0) return pageData;
      stopReason = pageData.error;
      break;
    }
    if (!sourceUrl) sourceUrl = pageData.source_url;
    if (columns === null) {
      columns = pageData.columns;
    } else if (JSON.stringify(columns) !== JSON.stringify(pageData.columns)) {
      stopReason = 'COLUMNS_CHANGED';
      break;
    }
    if (pageData.page_fingerprint && seenFingerprints.has(pageData.page_fingerprint)) {
      stopReason = 'REPEATED_PAGE';
      break;
    }
    if (pageData.page_fingerprint) seenFingerprints.add(pageData.page_fingerprint);

    const remaining = maxRecords - allRecords.length;
    allRecords.push(...pageData.records.slice(0, remaining));
    pagesFetched += 1;

    if (pageData.page_evidence) {
      expectedRows = pageData.page_evidence.total_rows;
      expectedPages = pageData.page_evidence.total_pages;
      if (!pageData.page_evidence.pagination_mode) paginationChannel = 'url_pagination';
    }
    if (expectedRows != null && allRecords.length >= expectedRows) break;
    if (expectedPages != null && pagesFetched >= expectedPages) break;
    if (allRecords.length >= maxRecords) {
      stopReason = 'ROW_LIMIT_REACHED';
      break;
    }
    if (pagesFetched >= maxPages) {
      stopReason = 'PAGE_LIMIT_REACHED';
      break;
    }

    const resolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
    if (!resolved) {
      stopReason = 'WORKBENCH_PAGE_OUTSIDE_SCOPE';
      break;
    }
    const currentPageNum = pageData.page_evidence?.page || pageData.pagination_hint?.page || pagesFetched;
    const nextInfo = nextSelector
      ? { selector: nextSelector, isLink: false }
      : await findAutoNextSelector(resolved.frame, currentPageNum);
    if (!nextInfo || !nextInfo.selector) break;

    const matchCount = await resolved.frame.locator(nextInfo.selector).count().catch(() => 0);
    if (matchCount !== 1) {
      stopReason = 'WORKBENCH_TARGET_UNVERIFIED';
      break;
    }
    const risk = await verifyLiveDomHighRisk(resolved.frame, 'browser_click', { target: nextInfo.selector });
    if (risk) {
      stopReason = risk.code;
      break;
    }
    const prevFp = pageData.page_fingerprint;
    const prevUrl = String(resolved.frame.url?.() || '');
    try {
      await resolved.frame.locator(nextInfo.selector).click({ timeout: 8000 });
    } catch {
      stopReason = 'NEXT_CLICK_FAILED';
      break;
    }

    // Wait up to 8s for table content or URL to advance (tolerates full JSP navigation reloads).
    let advanced = false;
    const deadline = Date.now() + 8000;
    while (Date.now() < deadline) {
      await new Promise(r => setTimeout(r, 300));
      const checkResolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
      if (!checkResolved) {
        stopReason = 'WORKBENCH_PAGE_OUTSIDE_SCOPE';
        break;
      }
      const isLoading = await checkResolved.frame.evaluate(() => Boolean(
        document.querySelector('.el-loading-mask:not([style*="display: none"]), .ant-spin-spinning, .ivu-spin-show-text'),
      )).catch(() => true);
      if (isLoading) continue;
      let probe;
      try {
        probe = await readVisibleTable(page, tableIndex, allowedOrigins, requiredHeaders, frameId);
      } catch {
        continue;
      }
      if (!probe.error && probe.page_fingerprint && probe.page_fingerprint !== prevFp) {
        advanced = true;
        break;
      }
      if (String(checkResolved.frame.url?.() || '') !== prevUrl && !probe.error && probe.records?.length) {
        advanced = true;
        break;
      }
    }
    if (!advanced) {
      if (!stopReason) stopReason = 'NO_PAGE_PROGRESS';
      break;
    }
  }

  let covStatus = 'unknown';
  if (expectedRows != null) {
    covStatus = allRecords.length === expectedRows ? 'complete' : 'partial';
  } else if (expectedPages != null) {
    covStatus = pagesFetched === expectedPages && !stopReason ? 'complete' : 'partial';
  } else if (!stopReason && pagesFetched >= 1) {
    covStatus = 'complete';
  } else if (stopReason === 'PAGE_LIMIT_REACHED' || stopReason === 'ROW_LIMIT_REACHED') {
    covStatus = 'partial';
  }
  return {
    ok: true,
    records: allRecords,
    columns: columns || [],
    source_url: sourceUrl,
    pages_fetched: pagesFetched,
    coverage: {
      status: covStatus,
      channel: paginationChannel,
      captured_pages: pagesFetched,
      captured_rows: allRecords.length,
      ...(expectedRows != null ? { expected_rows: expectedRows } : {}),
      ...(stopReason ? { reason: stopReason } : {}),
    },
  };
}

async function captureScopedScreenshotData(page, args, allowedOrigins) {
  const mainUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(mainUrl, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }
  const frames = typeof page.frames === 'function' ? page.frames() : [];
  if (frames.some(frame => {
    const fUrl = String(frame.url?.() || '');
    return fUrl && fUrl !== 'about:blank' && !isWorkbenchUrlAllowed(fUrl, allowedOrigins);
  })) {
    return { error: 'WORKBENCH_SCREENSHOT_OUTSIDE_SCOPE' };
  }
  const buf = await page.screenshot({
    type: 'jpeg',
    quality: 75,
    fullPage: Boolean(args.full_page),
  });
  if (!buf || buf.length > 4 * 1024 * 1024) {
    return { error: 'SCREENSHOT_TOO_LARGE' };
  }
  let title = '';
  try { title = await page.title(); } catch {}
  return {
    ok: true,
    data_url: `data:image/jpeg;base64,${buf.toString('base64')}`,
    url: `${new URL(mainUrl).origin}${new URL(mainUrl).pathname}`,
    title,
  };
}

async function listVisibleLinks(page, query) {
  const source = page.url();
  const result = await page.evaluate(({ query, secret }) => {
    const links = new Map();
    const secretPattern = new RegExp(secret, 'i');
    for (const link of document.querySelectorAll('a[href]')) {
      let url;
      try { url = new URL(link.href); } catch { continue; }
      if (url.origin !== location.origin || url.username || url.password || !link.getClientRects().length
          || getComputedStyle(link).visibility !== 'visible'
          || link.closest('[aria-disabled="true"], [hidden], [inert]')
          || link.hasAttribute('download') || [...url.searchParams.keys()].some(key => secretPattern.test(key))) continue;
      const path = url.pathname + url.search + url.hash;
      const label = (link.getAttribute('aria-label') || link.innerText || '').trim().slice(0, 120);
      if (path.length > 2048 || (query && !(label + ' ' + path).toLowerCase().includes(query))) continue;
      const navigation = Boolean(link.closest('nav, [role="navigation"], .pagination')) || /^\d+$/.test(label);
      if (!links.has(path) && (links.size < 80 || navigation)) links.set(path, { label, url: path, navigation });
      if (links.size >= 160) break;
    }
    return [...links.values()].sort((a, b) => Number(b.navigation) - Number(a.navigation)).slice(0, 40);
  }, { query: typeof query === 'string' ? query.trim().toLowerCase().slice(0, 120) : '', secret: SECRET_JSON_KEY_RE.source });
  return page.url() === source ? { links: result } : { error: 'WORKBENCH_PAGE_CHANGED' };
}

async function followVisibleLink(page, rawUrl, allowedOrigins) {
  if (typeof rawUrl !== 'string' || !rawUrl || rawUrl.length > 2048) return { error: 'INVALID_LINK' };
  const source = page.url();
  const url = new URL(rawUrl, source);
  if ([...url.searchParams.keys()].some(key => SECRET_JSON_KEY_RE.test(key))) return { error: 'LINK_REQUIRES_MANUAL_ACTION' };
  if (!isWorkbenchUrlAllowed(source, allowedOrigins) || !isWorkbenchUrlAllowed(url.href, allowedOrigins)
      || url.origin !== new URL(source).origin) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  if (url.href === source) return { error: 'NO_PAGE_PROGRESS' };
  const status = await page.evaluate(({ expectedSource, destination, risk }) => {
    if (location.href !== expectedSource) return 'WORKBENCH_PAGE_CHANGED';
    const riskPattern = new RegExp(risk, 'i');
    for (const link of document.querySelectorAll('a[href]')) {
      if (link.href !== destination || !link.getClientRects().length
          || getComputedStyle(link).visibility !== 'visible'
          || link.closest('[aria-disabled="true"], [hidden], [inert]')) continue;
      if (link.hasAttribute('download') || riskPattern.test([
        link.textContent, link.getAttribute('title'), link.getAttribute('aria-label'), link.pathname,
      ].join(' '))) return 'LINK_REQUIRES_MANUAL_ACTION';
      return 'ok';
    }
    return 'LINK_NOT_OBSERVED';
  }, { expectedSource: source, destination: url.href, risk: HIGH_RISK_ACTION_RE.source + '|登出|退出登录|logout|sign.out' });
  if (status !== 'ok' || page.url() !== source) {
    return { error: status === 'ok' ? 'WORKBENCH_PAGE_CHANGED' : status };
  }
  const session = await page.context().newCDPSession(page);
  let blockedRedirect = false;
  try {
    const { frameTree } = await session.send('Page.getFrameTree');
    session.on('Fetch.requestPaused', ({ requestId, request, frameId }) => {
      if (frameId === frameTree.frame.id && !isWorkbenchUrlAllowed(request.url, allowedOrigins)) {
        blockedRedirect = true;
        void session.send('Fetch.failRequest', { requestId, errorReason: 'BlockedByClient' }).catch(() => {});
      } else {
        void session.send('Fetch.continueRequest', { requestId }).catch(() => {});
      }
    });
    await session.send('Fetch.enable', { patterns: [{ resourceType: 'Document', requestStage: 'Request' }] });
    try {
      await page.goto(url.href, { waitUntil: 'domcontentloaded', timeout: 20000 });
    } catch (error) {
      if (blockedRedirect) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
      throw error;
    }
  } finally {
    await session.detach().catch(() => {});
  }
  if (!isWorkbenchUrlAllowed(page.url(), allowedOrigins)) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  return page.url() === source ? { error: 'NO_PAGE_PROGRESS' } : { ok: true };
}

function readControlMetadata(el, { enter }) {
  if (!el) return null;
  const tag = el.tagName.toLowerCase();
  const ownType = String(el.getAttribute('type') || '').trim().toLowerCase();
  const inForm = Boolean(el.closest('form')) && !el.closest('form[role="search"]');
  return {
    origin: el.ownerDocument.location.origin,
    tag,
    type: ownType || (tag === 'input' ? String(el.type || '').toLowerCase() : ''),
    inForm,
    inNav: Boolean(el.closest('nav, header, aside, [role="navigation"], [role="tablist"], [role="menubar"]')),
    implicitSubmit: enter && inForm && tag === 'input' && !['checkbox', 'radio', 'button'].includes(el.type),
    hasSubmitGuard: el.hasAttribute('data-genesis-submit-id'),
    innerText: String(el.innerText || '').slice(0, 120),
    value: ['button', 'submit', 'reset', 'image'].includes(ownType) ? String(el.value || '').slice(0, 120) : '',
    ariaLabel: String(el.getAttribute('aria-label') || '').slice(0, 120),
    title: String(el.getAttribute('title') || '').slice(0, 120),
    fieldName: String(el.getAttribute('name') || '').slice(0, 120),
    autocomplete: String(el.getAttribute('autocomplete') || '').slice(0, 120),
  };
}

async function verifyLiveDomHighRisk(page, toolName, args) {
  const key = String(args?.key || '').toLowerCase();
  const keyboardActivation = toolName === 'browser_press_key' && ['enter', 'numpadenter', 'space', ' '].includes(key);
  const fieldTool = ['browser_type', 'browser_select_option', 'browser_fill_form'].includes(toolName);
  const scopedTarget = args?.target && ['browser_snapshot', 'browser_hover', 'browser_take_screenshot'].includes(toolName);
  const dragging = toolName === 'browser_drag';
  if (!keyboardActivation && toolName !== 'browser_click' && !fieldTool && !scopedTarget && !dragging) return null;
  const targets = toolName === 'browser_fill_form'
    ? (Array.isArray(args?.fields) ? args.fields.map(field => field?.target) : [])
    : dragging ? [args?.startTarget, args?.endTarget] : [keyboardActivation ? ':focus' : args?.target];
  const unverified = { code: 'WORKBENCH_TARGET_UNVERIFIED' };
  if (!page?.locator || !targets.length || targets.length > 40) return unverified;

  let origin;
  try {
    origin = new URL(page.url()).origin;
  } catch {
    return unverified;
  }
  for (const target of targets) {
    if (typeof target !== 'string' || !target.trim()) return unverified;
    const selector = /^(?:f\d+)?e\d+$/.test(target) ? 'aria-ref=' + target : target;
    try {
      const meta = await page.locator(selector).evaluate(
        readControlMetadata, { enter: key === 'enter' || key === 'numpadenter' }, { timeout: 1500 },
      );
      if (!meta || meta.origin !== origin || ['iframe', 'frame'].includes(meta.tag)) return unverified;
      if (fieldTool && SECRET_FIELD_RE.test([meta.type, meta.fieldName, meta.autocomplete, meta.ariaLabel].join(' '))) {
        return { code: 'SECRET_FIELD_BLOCKED' };
      }
      if ((keyboardActivation || toolName === 'browser_click' || dragging) && (meta.implicitSubmit || isHighRiskElementMetadata(meta))) {
        return { ...meta, code: 'REQUIRES_HUMAN_CONFIRMATION' };
      }
    } catch {
      return unverified;
    }
  }
  return null;
}

function resolveAllowedTargetIds(env = process.env) {
  const raw = String(env?.PLAYWRIGHT_MCP_ALLOWED_TARGETS || '').trim();
  if (!raw) return [];
  return raw
    .split(',')
    .map(item => item.trim())
    .filter(Boolean);
}

function isHighRiskElementMetadata(meta) {
  if (!meta || typeof meta !== 'object') return false;
  if (meta.hasSubmitGuard === true) return true;
  const combined = [meta.innerText, meta.text, meta.value, meta.ariaLabel, meta.title]
    .filter(v => typeof v === 'string' && v.trim())
    .join(' ');
  if (HIGH_RISK_ACTION_RE.test(combined)) return true;
  const SAFE_FORM_BTN_RE = /^(搜索|查询|检索|筛选|重置|刷新|取消|返回|关闭|展开|收起|search|filter|reset|cancel|back|close)$/i;
  if (meta.inNav === true || SAFE_FORM_BTN_RE.test(combined.trim())) return false;
  const typeVal = String(meta.type || '').trim().toLowerCase();
  const tagVal = String(meta.tag || '').trim().toLowerCase();
  if (tagVal === 'input' && typeVal === 'submit') return true;
  if (typeVal === 'submit' && meta.inForm !== false) return true;
  if (tagVal === 'button' && !typeVal && meta.inForm === true) return true;
  return false;
}

function resolveWorkbenchActionPolicy(env = process.env) {
  const raw = String(env?.WORKBENCH_ACTION_POLICY || '').trim().toLowerCase();
  if (raw === 'read_only' || raw === 'guided_auto') return raw;
  return 'unrestricted';
}

function isWorkbenchSession(env = process.env) {
  const sid = String(env?.PLAYWRIGHT_MCP_SESSION_ID || '').trim();
  if (sid.startsWith('workbench:')) return true;
  const policy = resolveWorkbenchActionPolicy(env);
  if (policy === 'read_only' || policy === 'guided_auto') return true;
  return resolveAllowedTargetIds(env).length > 0;
}

function isSecretFieldActionArgs(toolName, args) {
  if (!args || typeof args !== 'object') return false;
  if (toolName === 'browser_type' || toolName === 'browser_select_option') {
    const target = [args.element, args.target, args.label, args.name]
      .filter(v => typeof v === 'string' && v.trim())
      .join(' ');
    return SECRET_FIELD_RE.test(target);
  }
  if (toolName === 'browser_fill_form' && Array.isArray(args.fields)) {
    return args.fields.some(f => {
      if (!f || typeof f !== 'object') return false;
      const target = [f.name, f.element, f.label, f.type, f.target]
        .filter(v => typeof v === 'string' && v.trim())
        .join(' ');
      return SECRET_FIELD_RE.test(target);
    });
  }
  return false;
}

function isHighRiskActionArgs(toolName, args) {
  if (!args || typeof args !== 'object') return false;
  if (toolName === 'browser_handle_dialog') return args.accept !== false;
  if (toolName === 'browser_type') return args.submit === true;
  if (toolName === 'browser_click') {
    const haystack = [args.element, args.target, args.text, args.label]
      .filter(v => typeof v === 'string' && v.trim())
      .join(' ');
    return HIGH_RISK_ACTION_RE.test(haystack);
  }
  if (toolName === 'browser_press_key') {
    const key = String(args.key || '').trim().toLowerCase();
    const target = String(args.element || args.target || '').trim();
    if (key === 'enter' && HIGH_RISK_ACTION_RE.test(target)) {
      return true;
    }
  }
  return false;
}

function resolveDiagnosticPath(env = process.env, homeDir = os.homedir()) {
  const configured = String(env.PLAYWRIGHT_MCP_DIAGNOSTIC_LOG || '').trim();
  return configured || path.join(homeDir, '.jiuwenswarm', 'agent', '.logs', 'target_mcp_wrapper.log');
}

function writeDiagnostic(event, details = {}) {
  try {
    const diagnosticPath = resolveDiagnosticPath();
    fs.mkdirSync(path.dirname(diagnosticPath), { recursive: true });
    fs.appendFileSync(
      diagnosticPath,
      `${JSON.stringify({
        timestamp: new Date().toISOString(),
        pid: process.pid,
        event,
        ...details,
      })}\n`,
      'utf8',
    );
  } catch {
    // Diagnostics must never interfere with the MCP stdio protocol.
  }
}

function filterServerMessage(message, policy = resolveWorkbenchActionPolicy(), options = {}) {
  const tools = message?.result?.tools;
  if (!Array.isArray(tools)) return message;
  const visibleTools = tools.filter(tool => {
    const name = tool?.name;
    if (BLOCKED_TOOLS.has(name)) return false;
    if (policy === 'read_only' && !WORKBENCH_READ_ONLY_TOOLS.has(name)) return false;
    if (policy === 'guided_auto' && WORKBENCH_GUIDED_BLOCKED_TOOLS.has(name)) return false;
    return true;
  });
  // 0.0.78 renamed this tool; keep the SDK's older name as an honest alias.
  const runCode = visibleTools.find(tool => tool.name === 'browser_run_code_unsafe');
  if (runCode && !visibleTools.some(tool => tool.name === 'browser_run_code')) {
    visibleTools.push({ ...runCode, name: 'browser_run_code' });
  }
  if (options.includeWorkbenchTools) {
    for (const customTool of CUSTOM_WORKBENCH_MCP_TOOLS) {
      if (policy === 'read_only' && !WORKBENCH_READ_ONLY_TOOLS.has(customTool.name)) continue;
      if (policy === 'unrestricted' && WORKBENCH_SCOPED_ONLY_TOOLS.has(customTool.name)) continue;
      if (!visibleTools.some(t => t.name === customTool.name)) {
        visibleTools.push(customTool);
      }
    }
  }
  return {
    ...message,
    result: {
      ...message.result,
      tools: visibleTools,
    },
  };
}

function blockedToolResponse(message, policy = resolveWorkbenchActionPolicy()) {
  const toolName = message?.params?.name;
  if (message?.method !== 'tools/call') return null;
  if (BLOCKED_TOOLS.has(toolName)) {
    return {
      jsonrpc: '2.0',
      id: message.id,
      result: {
        content: [
          {
            type: 'text',
            text: `${toolName} is disabled for the Electron-owned sideview`,
          },
        ],
        isError: true,
      },
    };
  }
  if (policy === 'read_only' && (
    !WORKBENCH_READ_ONLY_TOOLS.has(toolName)
    || (toolName === 'workbench_capture_api' && Boolean(message?.params?.arguments?.fetch_all_pages))
  )) {
    return {
      jsonrpc: '2.0',
      id: message.id,
      result: {
        content: [
          {
            type: 'text',
            text: `READ_ONLY_POLICY_BLOCKED: ${toolName} is blocked while Workbench AI Assistant is in read_only mode`,
          },
        ],
        isError: true,
      },
    };
  }
  if (policy === 'guided_auto' && WORKBENCH_GUIDED_BLOCKED_TOOLS.has(toolName)) {
    return {
      jsonrpc: '2.0',
      id: message.id,
      result: {
        content: [
          {
            type: 'text',
            text: `GUIDED_AUTO_POLICY_BLOCKED: ${toolName} is disabled in guided_auto workbench mode`,
          },
        ],
        isError: true,
      },
    };
  }
  const filename = message?.params?.arguments?.filename;
  if (policy === 'guided_auto' && typeof filename === 'string' && !/^[\p{L}\p{N}_-]+(?:\.[\p{L}\p{N}_-]+)*$/u.test(filename)) {
    return {
      jsonrpc: '2.0', id: message.id,
      result: { content: [{ type: 'text', text: 'WORKBENCH_FILENAME_REQUIRED: Use a filename without a directory.' }], isError: true },
    };
  }
  if (policy === 'guided_auto' && isSecretFieldActionArgs(toolName, message?.params?.arguments)) {
    return {
      jsonrpc: '2.0',
      id: message.id,
      result: {
        content: [
          {
            type: 'text',
            text: `SECRET_FIELD_BLOCKED: ${toolName} cannot read or write password/credential fields`,
          },
        ],
        isError: true,
      },
    };
  }
  if (policy === 'guided_auto' && isHighRiskActionArgs(toolName, message?.params?.arguments)) {
    return {
      jsonrpc: '2.0',
      id: message.id,
      result: {
        content: [
          {
            type: 'text',
            text: `REQUIRES_HUMAN_CONFIRMATION: ${toolName} targets a high-risk submit/approve/payment/delete control and must be clicked manually by the user`,
          },
        ],
        isError: true,
      },
    };
  }
  return null;
}

function findMcpEntryPoint() {
  const candidates = [];
  for (const binDir of String(process.env.PATH || '').split(path.delimiter)) {
    if (!binDir) continue;
    candidates.push(path.resolve(binDir, '..', '@playwright', 'mcp', 'index.js'));
  }
  try {
    candidates.unshift(require.resolve('@playwright/mcp'));
  } catch {
    // npx installs the package beside the temporary .bin directory rather
    // than in this script's ancestor tree, so PATH discovery is expected.
  }
  const entryPoint = candidates.find(candidate => fs.existsSync(candidate));
  if (!entryPoint) {
    throw new Error(
      'Unable to locate the pinned @playwright/mcp package: packaged builds install it beside this script (resources/app/node_modules); dev builds resolve it from the npx PATH',
    );
  }
  return entryPoint;
}

async function findTargetPage(browser, targetId) {
  const seenTargetIds = [];
  for (const context of browser.contexts()) {
    for (const page of context.pages()) {
      let cdpSession;
      try {
        cdpSession = await context.newCDPSession(page);
        const result = await cdpSession.send('Target.getTargetInfo');
        const candidateId = String(result?.targetInfo?.targetId || '');
        if (candidateId) seenTargetIds.push(candidateId);
        if (candidateId === targetId) return { context, page };
      } catch {
        // A target may disappear while Electron is navigating or recovering a
        // crashed renderer. Keep scanning the remaining targets.
      } finally {
        if (cdpSession) await cdpSession.detach().catch(() => {});
      }
    }
  }
  throw new Error(
    `Electron sideview target ${targetId} is unavailable; visible CDP targets: ${seenTargetIds.join(', ') || '(none)'}`,
  );
}

function removeFrameContentsFromSnapshot(snapshot) {
  if (typeof snapshot !== 'string') return snapshot;
  let frameIndent = null;
  return snapshot.split('\n').filter(line => {
    const indent = line.match(/^\s*/)[0].length;
    if (frameIndent !== null && !line.trim()) return false;
    if (frameIndent !== null && indent > frameIndent) return false;
    frameIndent = /^\s*- iframe\b/.test(line) ? indent : null;
    return true;
  }).join('\n');
}

function guardedContext(realContext, realPage, extraAllowedPages = [], { rootSnapshotsOnly = false } = {}) {
  let contextProxy;
  let pageProxy;
  const pageProxies = new Map();

  const bind = (target, value) => (typeof value === 'function' ? value.bind(target) : value);
  const noClose = async () => undefined;
  const withPageCdp = async action => {
    const cdp = await realContext.newCDPSession(realPage);
    try {
      return await action(cdp);
    } finally {
      await cdp.detach().catch(() => {});
    }
  };
  // Electron can expose all partitions as one Playwright default context.
  // Network commands on the exact page address its partition's cookie store.
  const cookies = urls => withPageCdp(async cdp => {
    const result = urls === undefined
      ? await cdp.send('Network.getAllCookies')
      : await cdp.send('Network.getCookies', { urls: Array.isArray(urls) ? urls : [urls] });
    return result.cookies;
  });
  const denyCdp = () => { throw new Error('Browser-wide CDP is unavailable in a target-bound panel'); };
  const wrapped = new WeakMap();
  const wrapMethod = (owner, property, method) => {
    if (rootSnapshotsOnly && property === 'ariaSnapshot') {
      return async (...args) => removeFrameContentsFromSnapshot(await method.apply(owner, args));
    }
    return (...args) => wrap(method.apply(owner, args));
  };
  const makePageProxy = targetPage => {
    if (pageProxies.has(targetPage)) return pageProxies.get(targetPage);
    const proxy = new Proxy(targetPage, {
      get(target, property) {
        if (property === 'close') return noClose;
        if (property === 'context') return () => contextProxy;
        const value = Reflect.get(target, property, target);
        return typeof value === 'function' ? wrapMethod(target, property, value) : wrap(value);
      },
    });
    pageProxies.set(targetPage, proxy);
    return proxy;
  };
  // Scope ordinary locator/frame operations to this page (or explicit allowlisted targets).
  // This is NOT a JavaScript sandbox: upstream run_code_unsafe intentionally retains its RCE semantics.
  const wrap = value => {
    if (pageProxies.has(value)) return pageProxies.get(value);
    if (value === realPage) return pageProxy;
    if (value === realContext) return contextProxy;
    if (value instanceof Promise) return value.then(wrap);
    if (Array.isArray(value)) return value.map(wrap);
    if (!value || typeof value !== 'object') return value;
    if (wrapped.has(value)) return wrapped.get(value);
    if (Object.getPrototypeOf(value) === Object.prototype || Buffer.isBuffer(value)) return value;
    const proxy = new Proxy(value, {
      get(target, property) {
        const result = Reflect.get(target, property, target);
        return typeof result === 'function' ? wrapMethod(target, property, result) : wrap(result);
      },
    });
    wrapped.set(value, proxy);
    return proxy;
  };

  pageProxy = makePageProxy(realPage);
  const allowedList = [pageProxy];
  for (const extraPage of Array.isArray(extraAllowedPages) ? extraAllowedPages : []) {
    if (extraPage && extraPage !== realPage) {
      allowedList.push(makePageProxy(extraPage));
    }
  }

  contextProxy = new Proxy(realContext, {
    get(target, property) {
      if (property === 'pages') return () => allowedList.slice();
      if (property === 'newPage') return async () => pageProxy;
      if (property === 'close') return noClose;
      if (property === 'cookies') return cookies;
      if (property === 'addCookies') return values => withPageCdp(cdp => cdp.send('Network.setCookies', { cookies: values }));
      if (property === 'clearCookies') return (filters = {}) => withPageCdp(async cdp => {
        const result = await cdp.send('Network.getAllCookies');
        for (const cookie of result.cookies) {
          const matches = Object.entries(filters).every(([key, value]) =>
            Object.prototype.toString.call(value) === '[object RegExp]'
              ? new RegExp(value.source, value.flags).test(cookie[key]) : value === cookie[key]);
          if (matches) await cdp.send('Network.deleteCookies', {
            name: cookie.name, domain: cookie.domain, path: cookie.path,
            ...(cookie.partitionKey ? { partitionKey: cookie.partitionKey } : {}),
          });
        }
      });
      if (property === 'newCDPSession') return denyCdp;
      if (property === 'backgroundPages' || property === 'serviceWorkers') return () => [];
      if (['addInitScript', 'route', 'unroute', 'unrouteAll'].includes(property)) {
        return bind(realPage, realPage[property]);
      }
      if (property === 'browser') {
        return () => {
          const realBrowser = target.browser();
          if (!realBrowser) return null;
          return new Proxy(realBrowser, {
            get(browser, browserProperty) {
              if (browserProperty === 'contexts') return () => [contextProxy];
              if (browserProperty === 'newContext') return async () => contextProxy;
              if (browserProperty === 'close') return noClose;
              if (browserProperty === 'newPage') return async () => pageProxy;
              if (browserProperty === 'newBrowserCDPSession') return denyCdp;
              return bind(browser, Reflect.get(browser, browserProperty, browser));
            },
          });
        };
      }
      if (['on', 'once', 'addListener', 'prependListener', 'prependOnceListener'].includes(property)) {
        return (eventName, listener) => {
          // A page event can only represent a detached target. Never surface it.
          if (eventName === 'page') return contextProxy;
          target[property](eventName, listener);
          return contextProxy;
        };
      }
      return bind(target, Reflect.get(target, property, target));
    },
  });

  return contextProxy;
}

class JsonLineStdioTransport {
  constructor(runtimeHooks = null) {
    this.onclose = undefined;
    this.onerror = undefined;
    this.onmessage = undefined;
    this._readline = undefined;
    this._hooks = runtimeHooks;
    this._scopeCheckedCalls = new Set();
    this._actionBeforeState = new Map();
  }

  async _handleMessage(message) {
    if (message.method === 'tools/call' && message.params?.name === 'browser_run_code') {
      message.params.name = 'browser_run_code_unsafe';
    }
    const blockedResponse = blockedToolResponse(message);
    if (blockedResponse) {
      await this.send(blockedResponse);
      return;
    }
    if (message.method === 'tools/call' && this._hooks) {
      const toolName = message.params?.name;
      const args = message.params?.arguments || {};
      const canUsePage = toolName === 'browser_navigate' && this._hooks.canNavigateTo
        ? this._hooks.canNavigateTo(args.url)
        : !this._hooks.canReadPage || this._hooks.canReadPage();
      if (!canUsePage) {
        await this.send(this._outsideScope(message.id));
        return;
      }
      if (resolveWorkbenchActionPolicy() === 'guided_auto'
          || (this._hooks.canReadPage && toolName === 'browser_snapshot' && args.target)) {
        const activePage = this._hooks.getActivePage?.();
        if (toolName === 'browser_take_screenshot' && this._hooks.canNavigateTo && activePage?.frames?.().some(
          frame => !this._hooks.canNavigateTo(frame.url()),
        )) {
          await this.send({
            jsonrpc: '2.0', id: message.id,
            result: { content: [{ type: 'text', text: 'WORKBENCH_SCREENSHOT_OUTSIDE_SCOPE: The page contains an embedded frame outside the allowed origins.' }], isError: true },
          });
          return;
        }
        const highRiskMeta = await verifyLiveDomHighRisk(activePage, toolName, args);
        if (highRiskMeta) {
          await this.send({
            jsonrpc: '2.0',
            id: message.id,
            result: {
              content: [{ type: 'text', text: {
                WORKBENCH_TARGET_UNVERIFIED: 'WORKBENCH_TARGET_UNVERIFIED: Use a current snapshot reference or a unique selector in the authorized page.',
                SECRET_FIELD_BLOCKED: 'SECRET_FIELD_BLOCKED: This field must be filled manually.',
                REQUIRES_HUMAN_CONFIRMATION: 'REQUIRES_HUMAN_CONFIRMATION: Complete this operation in the page manually.',
              }[highRiskMeta.code] }],
              isError: true,
            },
          });
          return;
        }
      }
      if (typeof this._hooks.handleCustomTool === 'function') {
        const customResp = await this._hooks.handleCustomTool(message);
        if (customResp) {
          await this.send(customResp);
          return;
        }
      }
      if (this._hooks.canReadPage && message.id != null) this._scopeCheckedCalls.add(message.id);
      if (
        message.id != null
        && typeof this._hooks.captureActionBefore === 'function'
        && ['browser_click', 'browser_navigate', 'browser_press_key'].includes(toolName)
      ) {
        this._actionBeforeState.set(message.id, this._hooks.captureActionBefore());
      }
    }
    this.onmessage?.(message);
  }

  async start() {
    if (this._readline) throw new Error('stdio transport already started');
    this._readline = readline.createInterface({ input: process.stdin, terminal: false });
    this._readline.on('line', line => {
      if (!line.trim()) return;
      let message;
      try {
        message = JSON.parse(line);
      } catch (error) {
        this.onerror?.(error);
        return;
      }
      void this._handleMessage(message).catch(error => this.onerror?.(error));
    });
    this._readline.on('close', () => this.onclose?.());
  }

  async send(message) {
    if (this._scopeCheckedCalls.delete(message.id) && !this._hooks.canReadPage()) {
      this._actionBeforeState.delete(message.id);
      message = this._outsideScope(message.id);
    } else if (message?.id != null && this._actionBeforeState.has(message.id)) {
      const before = this._actionBeforeState.get(message.id);
      this._actionBeforeState.delete(message.id);
      if (!message?.result?.isError && typeof this._hooks?.buildActionDelta === 'function') {
        try {
          const delta = await this._hooks.buildActionDelta(before);
          if (delta && Array.isArray(message?.result?.content)) {
            message = {
              ...message,
              result: {
                ...message.result,
                content: [
                  ...message.result.content,
                  { type: 'text', text: `\n### Workbench Post-Action Signals\n${JSON.stringify(delta)}` },
                ],
              },
            };
          }
        } catch {
          // Never fail a completed browser action due to post-action signal collection.
        }
      }
    }
    const filteredMessage = filterServerMessage(message, resolveWorkbenchActionPolicy(), {
      includeWorkbenchTools: Boolean(this._hooks?.includeWorkbenchTools),
    });
    await new Promise((resolve, reject) => {
      process.stdout.write(`${JSON.stringify(filteredMessage)}\n`, error =>
        error ? reject(error) : resolve(),
      );
    });
  }

  _outsideScope(id) {
    return {
      jsonrpc: '2.0', id,
      result: { content: [{ type: 'text', text: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' }], isError: true },
    };
  }

  async close() {
    this._readline?.close();
  }
}

async function acquireTarget(env = process.env) {
  const resolver = String(env.PLAYWRIGHT_MCP_TARGET_RESOLVER || '').trim();
  if (!resolver) {
    const targetId = String(env.PLAYWRIGHT_MCP_TARGET_ID || '').trim();
    if (!targetId) throw new Error('An Electron target resolver or exact TargetID is required');
    return { targetId, release: async () => {} };
  }
  const sid = String(env.PLAYWRIGHT_MCP_SESSION_ID || '').trim();
  if (!sid) throw new Error('PLAYWRIGHT_MCP_SESSION_ID is required with the Electron resolver');
  const url = new URL(`${resolver.replace(/\/$/, '')}/${encodeURIComponent(sid)}`);
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1') {
    throw new Error('Electron resolver must use loopback HTTP');
  }
  const params = new URLSearchParams({
    member: env.PLAYWRIGHT_MCP_MEMBER_ID || '',
    label: env.PLAYWRIGHT_MCP_PANEL_LABEL || '',
    lease: randomUUID(),
    pid: String(process.pid),
  });
  if (String(env.PLAYWRIGHT_MCP_AUTO_OPEN || '').trim() === '1') {
    params.set('auto_open', '1');
  }
  if (sid.startsWith('workbench:') && Object.hasOwn(env, 'WORKBENCH_EXPECTED_APP_ID')) {
    params.set('app_id', env.WORKBENCH_EXPECTED_APP_ID);
  }
  url.search = params.toString();
  const headers = { Authorization: `Bearer ${env.PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN || ''}` };
  const response = await fetch(url, { method: 'POST', headers, signal: AbortSignal.timeout(15_000) });
  if (!response.ok) throw new Error(`Electron target acquisition failed: HTTP ${response.status}`);
  const payload = await response.json();
  if (!payload.targetId) throw new Error('Electron resolver returned no TargetID');
  return {
    targetId: payload.targetId,
    release: async () => {
      await fetch(url, { method: 'DELETE', headers, signal: AbortSignal.timeout(3_000) }).catch(() => {});
    },
  };
}

async function main() {
  const endpoint = String(process.env.PLAYWRIGHT_MCP_CDP_ENDPOINT || '').trim();
  if (!endpoint) throw new Error('PLAYWRIGHT_MCP_CDP_ENDPOINT is required');
  const { targetId, release } = await acquireTarget();
  writeDiagnostic('startup', { endpoint, targetId });
  let connection;
  let closing;
  const shutdown = () => closing ||= (async () => {
    await connection?.close().catch(() => {});
    await release();
    // Never send Browser.close to the Electron-owned endpoint.
  })();
  process.once('SIGINT', () => void shutdown().finally(() => process.exit(130)));
  process.once('SIGTERM', () => void shutdown().finally(() => process.exit(143)));
  process.stdin.once('end', () => void shutdown().finally(() => process.exit(0)));
  try {
    const mcpEntryPoint = findMcpEntryPoint();
    writeDiagnostic('mcp-package-resolved', { mcpEntryPoint });
    const requireFromMcp = createRequire(mcpEntryPoint);
    const { createConnection } = requireFromMcp(mcpEntryPoint);
    const { chromium } = requireFromMcp('playwright');
    const browser = await chromium.connectOverCDP(endpoint, {
      timeout: Number(process.env.PLAYWRIGHT_MCP_CDP_TIMEOUT || 30_000),
    });
    browser.once('disconnected', () => void shutdown().finally(() => process.exit(1)));
    writeDiagnostic('cdp-connected');
    const { context, page } = await findTargetPage(browser, targetId);
    writeDiagnostic('target-resolved', { url: page.url() });
    const workbenchMode = isWorkbenchSession();
    const scopedWorkbench = workbenchMode && resolveWorkbenchActionPolicy() !== 'unrestricted';
    const allowedOrigins = new Set(String(process.env.WORKBENCH_ALLOWED_ORIGINS || '').split(',').filter(Boolean));
    const extraPages = [];
    const allowedPagesById = new Map([[targetId, page]]);
    const networkRing = workbenchMode ? createNetworkRingCollector(scopedWorkbench ? allowedOrigins : null) : null;
    if (networkRing) {
      networkRing.attachPage(page, targetId);
    }
    for (const extraTargetId of resolveAllowedTargetIds()) {
      if (extraTargetId === targetId) continue;
      try {
        const extra = await findTargetPage(browser, extraTargetId);
        if (extra?.page && extra.page !== page) {
          extraPages.push(extra.page);
          allowedPagesById.set(extraTargetId, extra.page);
          if (networkRing) {
            networkRing.attachPage(extra.page, extraTargetId);
          }
        }
      } catch {
        // Ignore unavailable secondary target so primary session keeps running.
      }
    }
    let activeTargetId = targetId;
    const contextProxy = guardedContext(context, page, extraPages, { rootSnapshotsOnly: scopedWorkbench });
    connection = await createConnection(
      {
        capabilities: ['core', 'core-navigation', 'core-input'],
        codegen: 'typescript',
        outputDir: process.cwd(),
      },
      async () => contextProxy,
    );
    const transportHooks = workbenchMode
      ? {
          ...(scopedWorkbench && {
            canReadPage: () => isWorkbenchUrlAllowed((allowedPagesById.get(activeTargetId) || page).url(), allowedOrigins),
            canNavigateTo: url => isWorkbenchUrlAllowed(url, allowedOrigins),
          }),
          includeWorkbenchTools: true,
          getActivePage: () => allowedPagesById.get(activeTargetId) || page,
          captureActionBefore: scopedWorkbench ? () => ({
            url: String((allowedPagesById.get(activeTargetId) || page).url?.() || ''),
            apiSeq: networkRing ? networkRing.getSeq() : 0,
            targetId: activeTargetId,
          }) : undefined,
          buildActionDelta: scopedWorkbench ? async (before) => {
            await new Promise(resolve => setTimeout(resolve, 260));
            const active = allowedPagesById.get(before.targetId) || page;
            const afterUrl = String(active.url?.() || '');
            if (!isWorkbenchUrlAllowed(afterUrl, allowedOrigins)) return null;
            const newApis = networkRing ? networkRing.listNewListApisSince(before.targetId, before.apiSeq) : [];
            const urlChanged = afterUrl !== before.url;
            if (!urlChanged && !newApis.length) return null;
            return {
              url_changed: urlChanged,
              current_url: `${new URL(afterUrl).origin}${new URL(afterUrl).pathname}`,
              ...(newApis.length ? { new_list_apis: newApis } : {}),
            };
          } : undefined,
          handleCustomTool: async message => {
            const toolName = message?.params?.name;
            const args = message?.params?.arguments || {};
            const selectedPage = allowedPagesById.get(activeTargetId) || page;
            const currentPolicy = resolveWorkbenchActionPolicy();
            if (scopedWorkbench && toolName === 'workbench_page_profile') {
              let data;
              try {
                data = await inspectPageProfile(selectedPage, networkRing, activeTargetId, allowedOrigins, args.keyword || '');
              } catch {
                data = { error: 'PAGE_PROFILE_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && toolName === 'workbench_frame_snapshot') {
              let data;
              try {
                data = await inspectSameOriginFrame(selectedPage, args.frame_id, allowedOrigins);
              } catch {
                data = { error: 'FRAME_SNAPSHOT_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && toolName === 'workbench_frame_click') {
              let data;
              try {
                const beforeSeq = networkRing ? networkRing.getSeq() : 0;
                data = await clickInSameOriginFrame(selectedPage, args.frame_id, args.selector, allowedOrigins);
                if (data.ok && networkRing) {
                  const newApis = networkRing.listNewListApisSince(activeTargetId, beforeSeq);
                  if (newApis.length) data.new_list_apis = newApis;
                }
              } catch {
                data = { error: 'FRAME_CLICK_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && toolName === 'workbench_capture_api') {
              let data;
              try {
                data = await captureApiDataset(selectedPage, networkRing, activeTargetId, args, allowedOrigins, currentPolicy);
              } catch {
                data = { error: 'API_CAPTURE_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && toolName === 'workbench_collect_paginated_table') {
              let data;
              try {
                data = await collectPaginatedTable(selectedPage, args, allowedOrigins);
              } catch {
                data = { error: 'PAGINATED_TABLE_COLLECT_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && toolName === 'workbench_capture_screenshot_data') {
              let data;
              try {
                data = await captureScopedScreenshotData(selectedPage, args, allowedOrigins);
              } catch {
                data = { error: 'SCREENSHOT_CAPTURE_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (scopedWorkbench && (toolName === 'workbench_follow_visible_link' || toolName === 'workbench_list_visible_links')) {
              let data;
              try {
                data = toolName === 'workbench_follow_visible_link'
                  ? await followVisibleLink(selectedPage, args.url, allowedOrigins)
                  : await listVisibleLinks(selectedPage, args.query);
              } catch {
                data = { error: 'LINK_NAVIGATION_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (toolName === 'workbench_read_visible_table' && currentPolicy !== 'unrestricted') {
              let data;
              try {
                const requiredHeaders = Array.isArray(args.required_headers)
                  ? args.required_headers.slice(0, 40).filter(header => typeof header === 'string' && header.length <= 120)
                  : [];
                data = await readVisibleTable(selectedPage, args.table_index, allowedOrigins, requiredHeaders, args.frame_id || '');
              } catch {
                data = { error: 'WORKBENCH_TABLE_READ_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (toolName === 'workbench_list_apis') {
              const apis = scopedWorkbench
                ? await listMergedApis(selectedPage, networkRing, activeTargetId, args.keyword || '', allowedOrigins)
                : networkRing.listApis(activeTargetId, args.keyword || '');
              return {
                jsonrpc: '2.0',
                id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify({ target_id: activeTargetId, apis }) }] },
              };
            }
            if (toolName === 'workbench_export_api_data') {
              const rec = networkRing.getApiRecord(activeTargetId, String(args.req_id || ''));
              if (!rec) {
                return {
                  jsonrpc: '2.0',
                  id: message.id,
                  result: { content: [{ type: 'text', text: 'API_RECORD_NOT_FOUND' }], isError: true },
                };
              }
              const dataDir = path.resolve(
                String(process.env.JIUWENSWARM_DATA_DIR || '').trim()
                  ? path.join(path.resolve(process.env.JIUWENSWARM_DATA_DIR), 'profile', 'workbench', 'runs')
                  : path.join(os.homedir(), '.jiuwenswarm', 'profile', 'workbench', 'runs'),
              );
              const strippedRun = String(args.run_id || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 64);
              const cleanRun = strippedRun || `mcp_${Date.now()}`;
              const strippedFile = String(args.filename || '').replace(/[^A-Za-z0-9_-]/g, '_').replace(/^_+|_+$/g, '').slice(0, 64);
              const safeFile = `${strippedFile || 'api_export'}.json`;
              const outDir = path.resolve(dataDir, cleanRun, 'data');
              if (!outDir.startsWith(dataDir + path.sep)) {
                return {
                  jsonrpc: '2.0',
                  id: message.id,
                  result: { content: [{ type: 'text', text: 'INVALID_EXPORT_PATH' }], isError: true },
                };
              }
              fs.mkdirSync(outDir, { recursive: true });
              const outPath = path.join(outDir, safeFile);
              fs.writeFileSync(outPath, JSON.stringify(rec.data, null, 2), 'utf8');
              const sample = Array.isArray(rec.data) ? rec.data.slice(0, 3) : rec.data;
              return {
                jsonrpc: '2.0',
                id: message.id,
                result: {
                  content: [{
                    type: 'text',
                    text: JSON.stringify({ file_path: outPath, item_count: rec.itemCount, total_count: rec.totalCount, sample }).slice(0, 8000),
                  }],
                },
              };
            }
            if (toolName === 'workbench_switch_target') {
              const requested = String(args.target_id || '').trim();
              const nextPage = allowedPagesById.get(requested);
              if (!nextPage || (scopedWorkbench && !isWorkbenchUrlAllowed(nextPage.url(), allowedOrigins))) {
                return {
                  jsonrpc: '2.0',
                  id: message.id,
                  result: { content: [{ type: 'text', text: `TARGET_NOT_IN_ALLOWLIST: ${requested}` }], isError: true },
                };
              }
              activeTargetId = requested;
              await nextPage.bringToFront?.().catch(() => {});
              return {
                jsonrpc: '2.0',
                id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify({ switched: true, target_id: activeTargetId, url: nextPage.url() }) }] },
              };
            }
            return null;
          },
        }
      : null;
    const transport = new JsonLineStdioTransport(transportHooks);
    await connection.connect(transport);
    writeDiagnostic('mcp-ready');
  } catch (error) {
    await shutdown();
    throw error;
  }
}

if (require.main === module) {
  main().catch(error => {
    writeDiagnostic('fatal', {
      message: String(error?.message || error),
      stack: String(error?.stack || error),
    });
    process.stderr.write(`[playwright-target-mcp] ${error?.stack || error}\n`);
    process.exit(1);
  });
}

module.exports = {
  extractVisibleTable,
  blockedToolResponse,
  filterServerMessage,
  findTargetPage,
  guardedContext,
  JsonLineStdioTransport,
  resolveDiagnosticPath,
  writeDiagnostic,
  acquireTarget,
  isWorkbenchSession,
  resolveWorkbenchActionPolicy,
  resolveAllowedTargetIds,
  isWorkbenchUrlAllowed,
  isHighRiskActionArgs,
  isHighRiskElementMetadata,
  isSecretFieldActionArgs,
  verifyLiveDomHighRisk,
  createNetworkRingCollector,
  detectApiPaginationParams,
  extractReplayHeaders,
  isSafeReadOnlyListPost,
  extractItemsByPath,
  CUSTOM_WORKBENCH_MCP_TOOLS,
  ALLOWED_PAGE_PARAM_KEYS,
  WORKBENCH_READ_ONLY_TOOLS,
  WORKBENCH_SCOPED_ONLY_TOOLS,
  WORKBENCH_GUIDED_BLOCKED_TOOLS,
};
