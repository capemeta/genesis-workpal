#!/usr/bin/env node
'use strict';

// Target-scoped stdio adapter for @playwright/mcp. Electron exposes every
// WebContents on its CDP endpoint, so handing the raw BrowserContext to MCP
// would also expose Jiuwen's trusted UI. This adapter resolves one exact CDP
// TargetID and presents a guarded one-page context to MCP.

const fs = require('node:fs');
const { inspectTargets, nextTargetSchema, validTarget, recordLayoutSchema, validLayout } = require('./workbench_targets.cjs');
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
  'workbench_inspect_api_schema',
  'workbench_capture_api',
  'workbench_capture_screenshot_data',
]);

const WORKBENCH_SCOPED_ONLY_TOOLS = new Set([
  'workbench_read_visible_table',
  'workbench_follow_visible_link',
  'workbench_list_visible_links',
  'workbench_navigate_menu',
  'workbench_reload_current_page',
  'workbench_page_profile',
  'workbench_frame_snapshot',
  'workbench_frame_click',
  'workbench_inspect_api_schema',
  'workbench_capture_api',
  'workbench_collect_paginated_table',
  'workbench_capture_screenshot_data',
]);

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
const MENU_UNSAFE_ACTION_RE = /(提交|审批|通过|拒绝|驳回|删除|作废|撤销|付款|支付|打款|转账|确认|保存|发布|导出全部|退出|注销|submit|approve|reject|delete|remove|cancel|pay|transfer|confirm|save|publish|logout|sign\s*out)/i;
const NAV_WRITE_HTTP_METHODS = new Set(['DELETE', 'PUT', 'PATCH']);
const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
const SECRET_JSON_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|(?:^|[^a-z0-9])pin(?:$|[^a-z0-9])|passcode|credentials?|access[_-]?key|口令|密码)/i;
const ALLOWED_PAGE_PARAM_KEYS = new Set([
  'page', 'pagenum', 'page_num', 'pageno', 'page_no',
  'current', 'currentpage', 'current_page', 'pageindex', 'page_index', 'offset', 'cursor', 'skip', 'after', 'page[number]',
]);
const MAX_RING_ENTRIES = 30;
const MAX_RING_SINGLE_BYTES = 2 * 1024 * 1024;
const MAX_RING_TOTAL_BYTES = 16 * 1024 * 1024;
const MAX_COLLECTION_BYTES = 3 * 1024 * 1024;

function redactJsonValue(val, depth = 0, limits = {}) {
  if (val === null || typeof val !== 'object') return val;
  if (depth > 6) {
    limits.truncated = true;
    return null;
  }
  if (Array.isArray(val)) {
    const cap = depth === 0 && limits.collection ? 10000 : 2000;
    if (val.length > cap) limits.truncated = true;
    return val.slice(0, cap).map(item => redactJsonValue(item, depth + 1, limits));
  }
  if (typeof val === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(val)) {
      if (k === '__proto__') {
        limits.truncated = true;
        continue;
      }
      out[k] = SECRET_JSON_KEY_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2')) ? '[REDACTED]' : redactJsonValue(v, depth + 1, limits);
    }
    return out;
  }
  return val;
}

function extractSampleKeysMeta(items, maxKeys = 120, maxDepth = 2) {
  const empty = { sampleKeys: [], populatedKeyCount: 0, observedKeyCount: 0, schemaTruncated: false, nonScalarKeys: [] };
  if (!Array.isArray(items) || items.length === 0) return empty;
  const rows = [];
  for (let i = 0; i < items.length && rows.length < 8; i += 1) {
    const item = items[i];
    if (item && typeof item === 'object' && !Array.isArray(item)) rows.push(item);
  }
  if (rows.length === 0) return empty;

  const isSecretSegment = seg => SECRET_JSON_KEY_RE.test(String(seg || '').replace(/([a-z0-9])([A-Z])/g, '$1_$2'));
  const pathOrder = [];
  const pathStats = new Map();
  const topLevelKeys = new Set();

  const touch = (p, depth) => {
    let st = pathStats.get(p);
    if (!st) {
      st = { depth, hasObject: false, hasArray: false, hasScalar: false };
      pathStats.set(p, st);
      pathOrder.push(p);
    }
    return st;
  };

  const walk = (obj, prefix, depth) => {
    for (const [k, v] of Object.entries(obj)) {
      if (!k || k === '__proto__' || k.length > 120 || isSecretSegment(k)) continue;
      if (depth > 0 && k.includes('.')) continue;
      const p = prefix ? `${prefix}.${k}` : k;
      if (p.length > 120) continue;
      if (depth > 0 && topLevelKeys.has(p)) continue;
      const st = touch(p, depth);
      if (v === null || v === undefined) continue;
      if (Array.isArray(v)) {
        st.hasArray = true;
      } else if (typeof v === 'object') {
        st.hasObject = true;
        if (depth < maxDepth) walk(v, p, depth + 1);
      } else {
        st.hasScalar = true;
      }
    }
  };

  for (const row of rows) {
    for (const k of Object.keys(row)) {
      if (k && k !== '__proto__' && k.length <= 120) topLevelKeys.add(k);
    }
  }
  for (const row of rows) walk(row, '', 0);

  // 3-tier value-first ordering so populated business columns are never crowded out by all-null fields:
  // Tier 1: top-level populated scalars -> Tier 2: nested populated dot-paths -> Tier 3: all-null fallbacks.
  const tier1 = [];
  const tier2 = [];
  const tier3 = [];
  const nonScalarKeys = [];
  for (const p of pathOrder) {
    const st = pathStats.get(p);
    if (!st) continue;
    if (st.hasObject || st.hasArray) {
      if (st.depth === 0 && nonScalarKeys.length < 20) nonScalarKeys.push(p);
      continue;
    }
    if (st.hasScalar) {
      if (st.depth === 0) tier1.push(p);
      else tier2.push({ p, depth: st.depth });
    } else {
      tier3.push({ p, depth: st.depth });
    }
  }
  tier2.sort((a, b) => a.depth - b.depth);
  tier3.sort((a, b) => a.depth - b.depth);
  const ordered = [
    ...tier1,
    ...tier2.map(item => item.p),
    ...tier3.map(item => item.p),
  ];
  const sampleKeys = ordered.slice(0, maxKeys);
  const populatedKeyCount = Math.min(tier1.length + tier2.length, sampleKeys.length);
  return {
    sampleKeys,
    populatedKeyCount,
    observedKeyCount: ordered.length,
    schemaTruncated: ordered.length > sampleKeys.length,
    nonScalarKeys,
  };
}

function extractSampleKeys(items, maxKeys = 120, maxDepth = 2) {
  return extractSampleKeysMeta(items, maxKeys, maxDepth).sampleKeys;
}

function readScalarPath(row, pathStr) {
  if (!row || typeof row !== 'object' || !pathStr) return null;
  if (Object.prototype.hasOwnProperty.call(row, pathStr)) {
    const direct = row[pathStr];
    return direct !== null && typeof direct === 'object' ? null : direct;
  }
  const segs = String(pathStr).split('.');
  let cur = row;
  for (const seg of segs) {
    if (!cur || typeof cur !== 'object' || Array.isArray(cur) || !Object.prototype.hasOwnProperty.call(cur, seg)) {
      return null;
    }
    cur = cur[seg];
  }
  return cur !== null && typeof cur === 'object' ? null : cur;
}

function normalizeAlignCell(val) {
  if (val === null || val === undefined) return '';
  const s = String(val).replace(/[\u200B-\u200D\uFEFF]/g, '').replace(/\s+/g, ' ').trim();
  return s === '[REDACTED]' ? '' : s;
}

function cellValuesMatch(domVal, apiVal) {
  if (!domVal || !apiVal) return false;
  if (domVal === apiVal) return true;
  if ((domVal.endsWith('...') || domVal.endsWith('…')) && domVal.length >= 4) {
    const prefix = domVal.replace(/(?:\.\.\.|…)+$/, '').trim();
    if (prefix.length >= 3 && apiVal.startsWith(prefix)) return true;
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(domVal) && (apiVal.startsWith(`${domVal} `) || apiVal.startsWith(`${domVal}T`))) {
    return true;
  }
  if (domVal.length <= 18 && apiVal.length <= 18 && /^[-+]?[\d,]+(?:\.\d+)?$/.test(domVal) && /^[-+]?[\d,]+(?:\.\d+)?$/.test(apiVal)) {
    const dn = Number(domVal.replace(/,/g, ''));
    const an = Number(apiVal.replace(/,/g, ''));
    if (Number.isFinite(dn) && Number.isFinite(an) && Math.abs(dn) < 1e15 && dn === an) return true;
  }
  return false;
}

function alignDomTablesWithApi(domTables, apiItems, sampleKeys) {
  if (!Array.isArray(domTables) || !domTables.length || !Array.isArray(apiItems) || !apiItems.length) {
    return null;
  }
  const rows = apiItems.filter(r => r && typeof r === 'object' && !Array.isArray(r)).slice(0, 20);
  if (!rows.length) return null;
  const keys = (Array.isArray(sampleKeys) ? sampleKeys : [])
    .filter(k => typeof k === 'string' && k && !SECRET_JSON_KEY_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2')))
    .slice(0, 120);
  if (!keys.length) return null;

  const apiColVals = new Map();
  for (const key of keys) {
    const vals = rows.map(r => normalizeAlignCell(readScalarPath(r, key)));
    if (vals.some(Boolean)) apiColVals.set(key, vals);
  }
  if (!apiColVals.size) return null;

  let bestTableResult = null;
  for (const tbl of domTables.slice(0, 4)) {
    const headers = Array.isArray(tbl?.headers) ? tbl.headers.slice(0, 20) : [];
    const colsMap = tbl?.sampleColumns && typeof tbl.sampleColumns === 'object' ? tbl.sampleColumns : null;
    if (!headers.length || !colsMap) continue;
    const matchedCols = [];
    const unmatchedHeaders = [];

    for (const header of headers) {
      const rawDomVals = Array.isArray(colsMap[header]) ? colsMap[header].slice(0, 8) : [];
      const domVals = rawDomVals.map(normalizeAlignCell);
      const nonEmptyDom = domVals.filter(Boolean);
      if (!nonEmptyDom.length) {
        unmatchedHeaders.push(header);
        continue;
      }

      const candidates = [];
      for (const [key, apiVals] of apiColVals.entries()) {
        const pairLen = Math.min(domVals.length, apiVals.length);
        let posHits = 0;
        for (let i = 0; i < pairLen; i += 1) {
          if (domVals[i] && cellValuesMatch(domVals[i], apiVals[i])) posHits += 1;
        }
        const pool = apiVals.filter(Boolean);
        const usedPool = new Array(pool.length).fill(false);
        let setHits = 0;
        for (const dv of nonEmptyDom) {
          for (let j = 0; j < pool.length; j += 1) {
            if (!usedPool[j] && cellValuesMatch(dv, pool[j])) {
              usedPool[j] = true;
              setHits += 1;
              break;
            }
          }
        }
        const posRate = posHits / nonEmptyDom.length;
        const setRate = setHits / nonEmptyDom.length;
        const exactScore = Math.max(posRate, setRate * 0.92);
        const minHitsOk = Math.max(posHits, setHits) >= 2
          || (nonEmptyDom.length === 1 && nonEmptyDom[0].length >= 2 && posHits === 1);
        if (exactScore >= 0.6 && minHitsOk) {
          candidates.push({ key, match: 'exact_value', score: Math.round(exactScore * 100) / 100 });
          continue;
        }

        // Code-to-label equivalence (partition_match): requires >= 4 paired rows,
        // >= 2 distinct values, and < N distinct values (rules out constants & unique IDs).
        if (pairLen >= 4) {
          const pairs = [];
          for (let i = 0; i < pairLen; i += 1) {
            if (domVals[i] && apiVals[i]) pairs.push([domVals[i], apiVals[i]]);
          }
          if (pairs.length >= 4) {
            const dToA = new Map();
            const aToD = new Map();
            let consistent = true;
            for (const [dv, av] of pairs) {
              if (dToA.has(dv) && dToA.get(dv) !== av) { consistent = false; break; }
              if (aToD.has(av) && aToD.get(av) !== dv) { consistent = false; break; }
              dToA.set(dv, av);
              aToD.set(av, dv);
            }
            if (consistent && dToA.size >= 2 && dToA.size < pairs.length && aToD.size === dToA.size) {
              candidates.push({ key, match: 'partition_match', score: 0.78 });
            }
          }
        }
      }

      if (!candidates.length) {
        unmatchedHeaders.push(header);
        continue;
      }
      candidates.sort((a, b) => {
        if (a.match !== b.match) return a.match === 'exact_value' ? -1 : 1;
        return b.score - a.score;
      });
      const top = candidates[0];
      const tied = candidates
        .slice(1)
        .filter(c => c.match === top.match && top.score - c.score <= 0.05)
        .map(c => c.key)
        .slice(0, 3);
      matchedCols.push({
        header: String(header).slice(0, 80),
        field: top.key,
        match: top.match,
        score: top.score,
        ...(tied.length ? { ambiguousWith: tied } : {}),
      });
    }

    if (matchedCols.length > 0) {
      const exactCount = matchedCols.filter(c => c.match === 'exact_value').length;
      const candidateResult = {
        matchedColumns: matchedCols.length,
        exactColumns: exactCount,
        totalTableColumns: headers.length,
        tableIndex: Number(tbl.table_index || 1),
        columns: matchedCols.slice(0, 20),
        ...(unmatchedHeaders.length ? { unmatchedHeaders: unmatchedHeaders.slice(0, 12) } : {}),
      };
      if (
        !bestTableResult
        || candidateResult.exactColumns > bestTableResult.exactColumns
        || (candidateResult.exactColumns === bestTableResult.exactColumns
          && candidateResult.matchedColumns > bestTableResult.matchedColumns)
      ) {
        bestTableResult = candidateResult;
      }
    }
  }
  if (!bestTableResult) return null;
  const { exactColumns: _ignored, ...cleanResult } = bestTableResult;
  return cleanResult;
}

const ENUM_PAIR_CANDIDATES = [
  ['dictValue', 'dictLabel'],
  ['dict_value', 'dict_label'],
  ['value', 'label'],
  ['code', 'label'],
  ['code', 'name'],
  ['code', 'desc'],
  ['key', 'label'],
  ['key', 'name'],
  ['id', 'label'],
  ['id', 'name'],
];
const ENUM_PII_RE = /(?:^\d{11}$|^\d{15,18}[0-9Xx]?$|@|https?:\/\/)/;

function _extractEnumMapFromArray(arr) {
  if (!Array.isArray(arr) || arr.length < 2 || arr.length > 60) return null;
  const objects = arr.filter(x => x && typeof x === 'object' && !Array.isArray(x));
  if (objects.length !== arr.length) return null;
  // Dictionary entries are compact metadata objects, not wide 50-column business records.
  const firstKeys = Object.keys(objects[0]);
  if (firstKeys.length > 24) return null;
  for (const [codeKey, labelKey] of ENUM_PAIR_CANDIDATES) {
    const map = {};
    const seenLabels = new Set();
    let valid = true;
    for (const obj of objects) {
      const rawCode = obj[codeKey];
      const rawLabel = obj[labelKey];
      if (rawCode === null || rawCode === undefined || typeof rawCode === 'object') { valid = false; break; }
      if (typeof rawLabel !== 'string') { valid = false; break; }
      const code = String(rawCode).trim();
      const label = rawLabel.replace(/\s+/g, ' ').trim();
      if (!code || !label || code.length > 24 || label.length > 40) { valid = false; break; }
      if (code === '[REDACTED]' || label === '[REDACTED]') { valid = false; break; }
      if (ENUM_PII_RE.test(code) || ENUM_PII_RE.test(label)) { valid = false; break; }
      if (code === label && /^\d+$/.test(code)) { valid = false; break; }
      if (Object.prototype.hasOwnProperty.call(map, code) || seenLabels.has(label)) { valid = false; break; }
      map[code] = label;
      seenLabels.add(label);
    }
    if (valid && Object.keys(map).length >= 2) {
      const dictType = typeof objects[0].dictType === 'string' ? objects[0].dictType.trim().slice(0, 60)
        : typeof objects[0].dict_type === 'string' ? objects[0].dict_type.trim().slice(0, 60)
        : '';
      return { map, dictType };
    }
  }
  return null;
}

function extractEnumDictionaries(apiRecords) {
  if (!Array.isArray(apiRecords) || !apiRecords.length) return [];
  const dicts = [];
  const seenSig = new Set();
  const pushDict = (name, map, source) => {
    if (dicts.length >= 12) return;
    const entries = Object.entries(map);
    if (entries.length < 2 || entries.length > 40) return;
    const sig = JSON.stringify(entries.sort((a, b) => a[0].localeCompare(b[0])));
    if (seenSig.has(sig)) return;
    seenSig.add(sig);
    dicts.push({ source, name: String(name || '').slice(0, 80), map });
  };

  for (const rec of apiRecords.slice(0, 20)) {
    if (!rec || !rec.data || typeof rec.data !== 'object') continue;
    // Skip paginated large business tables (dict endpoints have small itemCount & usually no large total).
    if (typeof rec.totalCount === 'number' && rec.totalCount > 60) continue;
    const urlPath = String(rec.urlPath || '').split('?')[0];
    const urlSeg = urlPath.split('/').filter(Boolean).pop() || '';
    const candidates = [
      { arr: Array.isArray(rec.data) ? rec.data : null, hint: urlSeg },
      { arr: Array.isArray(rec.data.data) ? rec.data.data : null, hint: urlSeg },
      { arr: Array.isArray(rec.data.rows) ? rec.data.rows : null, hint: urlSeg },
      { arr: Array.isArray(rec.data.list) ? rec.data.list : null, hint: urlSeg },
      { arr: Array.isArray(rec.data.items) ? rec.data.items : null, hint: urlSeg },
      { arr: Array.isArray(rec.data.result) ? rec.data.result : null, hint: urlSeg },
    ];
    let matched = false;
    for (const c of candidates) {
      if (!c.arr) continue;
      const found = _extractEnumMapFromArray(c.arr);
      if (found) {
        pushDict(found.dictType || c.hint, found.map, 'api_dict');
        matched = true;
        break;
      }
    }
    if (!matched && rec.data.data && typeof rec.data.data === 'object' && !Array.isArray(rec.data.data)) {
      for (const [k, v] of Object.entries(rec.data.data)) {
        if (dicts.length >= 12) break;
        if (!k || SECRET_JSON_KEY_RE.test(k.replace(/([a-z0-9])([A-Z])/g, '$1_$2'))) continue;
        const found = _extractEnumMapFromArray(v);
        if (found) pushDict(found.dictType || k, found.map, 'api_dict');
      }
    }
  }
  return dicts;
}

function inferApiMeta(data) {
  if (!data || typeof data !== 'object') {
    return { itemsPath: '', itemCount: 0, totalCount: null, sampleKeys: [], observedKeyCount: 0, schemaTruncated: false, nonScalarKeys: [] };
  }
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
  if (!hit) {
    const objMeta = extractSampleKeysMeta([data], 24, 1);
    return { itemsPath: '', itemCount: 0, totalCount: null, ...objMeta };
  }
  const host = hit.host && typeof hit.host === 'object' ? hit.host : {};
  const rawTotal = host.total ?? host.totalCount ?? host.total_count ?? data.total ?? data.totalCount ?? null;
  const totalCount = typeof rawTotal === 'number' && Number.isFinite(rawTotal) ? rawTotal : null;
  const keyMeta = extractSampleKeysMeta(hit.arr, 120, 2);
  return { itemsPath: hit.path, itemCount: hit.arr.length, totalCount, ...keyMeta };
}

function inspectApiSchema(networkRing, targetKey, reqId, keyword = '', maxKeys = 400, allowedOrigins = null) {
  const cleanReqId = String(reqId || '').trim();
  if (!networkRing || !cleanReqId) return { error: 'API_RECORD_NOT_FOUND' };
  const rec = networkRing.getApiRecord(targetKey, cleanReqId);
  if (!rec || !rec.data || typeof rec.data !== 'object') return { error: 'API_RECORD_NOT_FOUND' };
  if (allowedOrigins && rec.url && !isWorkbenchUrlAllowed(rec.url, allowedOrigins)) {
    return { error: 'WORKBENCH_ORIGIN_NOT_ALLOWED' };
  }
  const items = rec.itemsPath ? extractItemsByPath(rec.data, rec.itemsPath) : [rec.data];
  const sampleRows = Array.isArray(items) && items.length ? items : [rec.data];
  const boundedMax = Math.max(120, Math.min(400, Number(maxKeys) || 400));
  const meta = extractSampleKeysMeta(sampleRows, boundedMax, 3);
  let orderedKeys = meta.sampleKeys;
  const kwTokens = String(keyword || '')
    .trim()
    .toLowerCase()
    .split(/[\s,，;；]+/)
    .filter(tok => tok.length >= 2)
    .slice(0, 8);
  if (kwTokens.length && orderedKeys.length) {
    const matched = [];
    const rest = [];
    for (const k of orderedKeys) {
      const low = k.toLowerCase();
      if (kwTokens.some(tok => low.includes(tok))) matched.push(k);
      else rest.push(k);
    }
    orderedKeys = [...matched, ...rest];
  }
  return {
    reqId: rec.reqId,
    itemsPath: rec.itemsPath || '',
    sampleKeys: orderedKeys.slice(0, boundedMax),
    populatedKeyCount: meta.populatedKeyCount,
    observedKeyCount: meta.observedKeyCount,
    schemaTruncated: Boolean(meta.schemaTruncated),
    nonScalarKeys: meta.nonScalarKeys,
  };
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

function paginationCapabilities(method, fromPageTap = false) {
  // Match captureApiDataset. A list-shaped POST or page-provided response
  // is observable, but neither grants the host a replayable GET template.
  const paginatable = !fromPageTap && method === 'GET';
  return { paginatable, observationOnly: !paginatable };
}

function extractItemsByPath(data, itemsPath) {
  const records = readRecordArray(data, itemsPath);
  return records || [];
}

function readRecordArray(data, itemsPath) {
  let cur = data;
  for (const seg of !itemsPath || itemsPath === '$' ? [] : String(itemsPath).split('.')) {
    if (!cur || typeof cur !== 'object' || !Object.hasOwn(cur, seg)) return null;
    cur = cur[seg];
  }
  return Array.isArray(cur) && cur.every(row => row && typeof row === 'object' && !Array.isArray(row)) ? cur : null;
}

function classifyObservedCoverage(rows, expected, stopReason) {
  if (expected != null && rows > expected) return { status: 'unknown', reason: 'ROW_COUNT_CONFLICT' };
  if (stopReason) return { status: 'partial', reason: stopReason };
  if (expected != null && rows < expected) return { status: 'partial', reason: 'ROWS_MISSING' };
  return { status: 'unknown', reason: 'FULL_SCOPE_UNVERIFIED' };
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
  // Retained bodies can be evicted, pending, or rejected. Uniqueness belongs to
  // request starts in this document, never to the count of successful responses.
  const startsByTarget = new Map();
  const writeRequestsByTarget = new Map();
  const requestKey = url => createHash('sha256').update(url).digest('hex');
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
    let generation = 0;
    let pendingReads = 0;
    const requestPages = new WeakMap();
    const starts = new Map();
    startsByTarget.set(targetKey, starts);
    page.on('framenavigated', frame => {
      if (page.mainFrame?.() !== frame) return;
      generation += 1;
      ringsByTarget.delete(targetKey);
      starts.clear();
    });
    page.on('request', request => {
      let root = false;
      try {
        const method = String(request.method?.() || 'GET').toUpperCase();
        if (NAV_WRITE_HTTP_METHODS.has(method)) {
          if (!writeRequestsByTarget.has(targetKey)) writeRequestsByTarget.set(targetKey, []);
          const list = writeRequestsByTarget.get(targetKey);
          list.push({ seq, method, url: String(request.url?.() || '').slice(0, 240) });
          if (list.length > 64) list.shift();
        }
        root = !!page.mainFrame?.() && request.frame?.() === page.mainFrame();
        if (root && request.url) {
          const key = requestKey(request.url());
          if (starts.has(key)) starts.set(key, 2);
          else if (starts.size < 4096) starts.set(key, 1);
        }
      } catch { /* Unattributed requests cannot prove a workflow condition. */ }
      requestPages.set(request, { generation, url: page.url?.(), root });
    });
    page.on('response', async response => {
      try {
        const fullUrl = String(response.url?.() || '');
        const req = response.request ? response.request() : null;
        const document = req && requestPages.get(req);
        const responseGeneration = generation;
        if (document && document.generation !== responseGeneration) return;
        if (allowedOrigins && !isWorkbenchUrlAllowed(fullUrl, allowedOrigins)) return;
        const status = response.status();
        if (status < 200 || status >= 300) return;
        const headers = response.headers ? response.headers() : {};
        const ct = String(headers['content-type'] || '').toLowerCase();
        if (!ct.includes('json') || Number(headers['content-length']) > MAX_RING_SINGLE_BYTES ||
            pendingReads >= MAX_RING_TOTAL_BYTES / MAX_RING_SINGLE_BYTES) return;
        let text;
        pendingReads++;
        try {
          text = await response.text();
        } finally {
          pendingReads--;
        }
        if (generation !== responseGeneration) return;
        if (!text || Buffer.byteLength(text, 'utf8') > MAX_RING_SINGLE_BYTES) return;
        const parsed = parseSnapshotJson(text);
        const limits = {};
        const safeData = redactJsonValue(parsed, 0, limits);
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
          truncated: Boolean(limits.truncated),
          documentUrl: document?.url,
          rootRequest: document?.root === true,
          snapshotProtocol: headers['x-workpal-collection'] === '1',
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

  // Check the entire retained ring before projecting the limited discovery list.
  const exactResponses = (targetKey, source, path) => {
    const url = new URL(source).origin + path;
    if (startsByTarget.get(targetKey)?.get(requestKey(url)) !== 1) return [];
    return (ringsByTarget.get(targetKey) || []).filter(r => r.rootRequest && r.documentUrl === source && r.url === url)
      .map(r => ({reqId:r.reqId, method:r.method, urlPath:r.urlPath, status:r.status, truncated:r.truncated}));
  };

  const listApis = (targetKey, keyword = '', sinceSeq = 0) => {
    const ring = ringsByTarget.get(targetKey) || [];
    const kw = String(keyword || '').trim().toLowerCase();
    const minSeq = Number.isFinite(Number(sinceSeq)) ? Math.max(0, Number(sinceSeq)) : 0;
    return ring
      .filter(r => Number(r.seq || 0) >= minSeq)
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
        ...(typeof r.populatedKeyCount === 'number' ? { populatedKeyCount: r.populatedKeyCount } : {}),
        ...(typeof r.observedKeyCount === 'number' ? { observedKeyCount: r.observedKeyCount } : {}),
        ...(r.schemaTruncated ? { schemaTruncated: true } : {}),
        ...(Array.isArray(r.nonScalarKeys) && r.nonScalarKeys.length ? { nonScalarKeys: r.nonScalarKeys } : {}),
        seq: Number(r.seq || 0),
        ...(r.detectedPageParam ? { detectedPageParam: r.detectedPageParam } : {}),
        ...(r.detectedPageSizeParam ? { detectedPageSizeParam: r.detectedPageSizeParam } : {}),
        ...paginationCapabilities(r.method),
      }));
  };

  const getApiRecord = (targetKey, reqId) => {
    const ring = ringsByTarget.get(targetKey) || [];
    return ring.find(r => r.reqId === reqId) || null;
  };

  const getAllRecords = (targetKey) => [...(ringsByTarget.get(targetKey) || [])];

  const getSeq = () => seq;

  const listWriteRequestsSince = (targetKey, sinceSeq) => {
    const list = writeRequestsByTarget.get(targetKey) || [];
    const minSeq = Number.isFinite(Number(sinceSeq)) ? Math.max(0, Number(sinceSeq)) : 0;
    return list.filter(item => Number(item.seq || 0) >= minSeq);
  };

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

  return {
    attachPage, exactResponses, listApis, getApiRecord, getAllRecords, pushEntry, getSeq,
    listNewListApisSince, listWriteRequestsSince,
  };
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
    description: 'Follow one observed same-origin document link inside a direct child frame. Scripts, queries and submissions require manual action.',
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
        expected_scope_digest: { type: 'string', pattern: '^[a-f0-9]{64}$' },
        observed_page_ids: { type: 'array', minItems: 1, maxItems: 29, items: { type: 'string', maxLength: 120 } },
        expected_api_path: { type: 'string' },
        expected_url: { type: 'string' },
        items_path: { type: 'string' },
        fetch_all_pages: { type: 'boolean' },
        page_param: { type: 'string' },
        scope_filters: { type: 'object', additionalProperties: { type: 'string' }, maxProperties: 32 },
        record_key: { oneOf: [
          { type: 'string', maxLength: 120 },
          { type: 'array', minItems: 1, maxItems: 8, items: { type: 'string', maxLength: 120 } },
        ] },
        max_pages: { type: 'integer', minimum: 1, maximum: 2000 },
        max_records: { type: 'integer', minimum: 1, maximum: 1000000 },
        stream_pages: { type: 'boolean' },
        continuation: { type: 'string', maxLength: 36 },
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
        next_target: nextTargetSchema,
        record_layout: recordLayoutSchema,
        mode: { enum: ['detail', 'page_total', 'count', 'project'] },
        columns: { type: 'array', maxItems: 40, items: { type: 'string', maxLength: 120 } },
        record_key: { oneOf: [
          { type: 'string', maxLength: 120 },
          { type: 'array', minItems: 1, maxItems: 8, items: { type: 'string', maxLength: 120 } },
        ] },
        max_pages: { type: 'integer', minimum: 1, maximum: 200 },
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
      properties: { url: { type: 'string' }, accept_current: { type: 'boolean' } },
      required: ['url'],
    },
  },
  {
    name: 'workbench_navigate_menu',
    description: 'Safely activate a visible SPA navigation menu item matching the user-requested menu path.',
    inputSchema: {
      type: 'object',
      properties: {
        label: { type: 'string' },
        expected_parent: { type: 'string' },
        allowed_labels: { type: 'array', items: { type: 'string' }, maxItems: 8 },
        expect_list_api: { type: 'boolean' },
      },
      required: ['label'],
    },
  },
  {
    name: 'workbench_reload_current_page',
    description: 'Host-private safe same-origin reload of the active Workbench page to capture a fresh CDP networkRing list API.',
    inputSchema: {
      type: 'object',
      properties: {
        wait_ms: { type: 'integer', minimum: 500, maximum: 8000 },
      },
    },
  },
  {
    name: 'workbench_read_visible_table',
    description: 'Read a visible HTML table in the authorized page or same-origin frame. Omit the index to require a unique table.',
    inputSchema: {
      type: 'object',
      properties: {
        record_layout: recordLayoutSchema,
        record_key: { oneOf: [{type:'string'}, {type:'array',items:{type:'string'},maxItems:8}] },
        total_only: { type: 'boolean' },
        expected_url: { type: 'string' },
        expected_row: {
          type: 'object',
          properties: { column: { type: 'string' }, value: { type: 'string' } },
          required: ['column', 'value'],
          additionalProperties: false,
        },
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
      properties: {
        keyword: { type: 'string' },
        expected_url: { type: 'string' },
        since_seq: { type: 'integer', minimum: 0 },
      },
    },
  },
  {
    name: 'workbench_inspect_api_schema',
    description: 'Host-private read-only inspection of desensitized scalar schema keys (up to 400 keys, depth 3) for a captured wide-table API.',
    inputSchema: {
      type: 'object',
      properties: {
        req_id: { type: 'string' },
        keyword: { type: 'string' },
      },
      required: ['req_id'],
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

function extractVisibleTable({ index, expectedUrl, expectedHeaders, requireUniqueTable = false, recognizeClassicHeaders = requireUniqueTable, totalOnly = false, nominated, pin = false, layout, rule, keys }) {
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

  const readCell = cell => {
    const controls = [...(cell.querySelectorAll?.('input, select, textarea') || [])].filter(visible);
    if (!controls.length) return cell.innerText.trim();
    const [control] = controls;
    if (controls.length !== 1 || !control.matches('input, select, textarea') ||
        /password|passwd|pwd|secret|token|credential|pin|cvv|passcode|one-time-code|密码|口令/i.test(
          [control.type, control.name, control.id, control.autocomplete, control.getAttribute('aria-label')].join(' '))) return null;
    if (control.matches('select')) {
      if (control.multiple || control.selectedOptions.length !== 1) return null;
      return control.selectedOptions[0].label.trim();
    }
    if (control.type === 'checkbox') return control.indeterminate ? null : String(control.checked);
    if (!['text', 'number', 'date', 'time', 'datetime-local', 'month', 'textarea'].includes(control.type)
        || (!control.readOnly && !control.disabled) || control.validity?.badInput) return null;
    if (control.tagName === 'INPUT' && cell.innerText.trim()) return null;
    return control.value;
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
    // Old server-rendered pages often put both the result table and pager inside a layout table.
    const inRow = el => {
      if (layout && tableRef?.contains(el)) return true;
      const owner = el.closest?.('table');
      return !!el.closest?.('[role="row"]') || (!!owner && !el.closest('tfoot') &&
        (owner === tableRef || headerRows(owner).length > 0 || !owner.contains(tableRef)));
    };
    const nextName = el => [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title'),
      el.getAttribute('alt'), el.querySelector?.('img[alt]')?.alt].some(v => /^(下一页|下页|Next|›|»)$/i.test((v || '').trim()));
    const actions = 'a, button, input[type="submit"], input[type="button"], input[type="image"], img[onclick]';
    // Prefer the closest table panel, never another table's pager.
    let panel = document;
    for (let root = tableRef?.parentElement; root; root = root.parentElement) {
      if (tables.some(other => other !== tableRef && root.contains(other) && headerRows(other).length)) {
        return { ambiguous: true };
      }
      if (root.querySelector(activeSelectors + ',[rel="next"],.pagination,.el-pagination,.ant-pagination') ||
          [...root.querySelectorAll(actions)].some(el => visible(el) && !inRow(el) && nextName(el))) {
        panel = root;
        break;
      }
    }
    if (nominated?.ambiguous) return { ambiguous: true };
    const scoped = nominated?.root && nominated.root !== document ? nominated.root : panel;
    if (scoped !== panel && (!panel.contains(scoped) || inRow(scoped))) return { ambiguous: true };
    const current = [...new Set(
      [...scoped.querySelectorAll(activeSelectors)]
        .filter(el => visible(el) && !inRow(el))
        .map(element => (element.textContent || '').trim())
        .filter(value => /^\d+$/.test(value))
        .map(Number),
    )];
    // A cell can itself contain a snippet such as "Total 99 records". Only read
    // declarations outside data rows; fall back to unknown on an oversized view.
    const panelBody = panel === document ? document.body : panel;
    let bodyText = '';
    if (document.createTreeWalker && panelBody) {
      const walker = document.createTreeWalker(panelBody, NodeFilter.SHOW_TEXT);
      let visited = 0;
      while (walker.nextNode()) {
        if (++visited > 30000 || bodyText.length > 120000) return { ambiguous: true };
        const node = walker.currentNode;
        const parent = node.parentElement;
        if (!parent || !node.textContent.trim() ||
            inRow(parent) || parent.closest('script,style,template,textarea,select,[aria-hidden="true"]') ||
            !visible(parent)) continue;
        bodyText += ' ' + node.textContent.trim();
      }
    } else bodyText = (panelBody?.innerText || '').slice(-120000);
    bodyText = bodyText.replace(/\b\d{1,3}(?:,\d{3})+\b/g, value => value.replaceAll(',', ''));
    for (const match of bodyText.matchAll(/(?:第\s*(\d+)\s*(?:页|\/\s*\d+\s*页)|Page\s+(\d+)\s+of\s+\d+)/gi)) {
      const value = Number(match[1] || match[2]);
      if (!current.includes(value)) current.push(value);
    }
    const fullMatches = [...new Set([...bodyText.matchAll(
      /(?:共(?:有)?\s*(\d+)\s*页[\s，,、]*[共有]?\s*(\d+)\s*条(?:记录|结果|数据)?|第\s*\d+\s*\/\s*(\d+)\s*页[\s，,、]*共\s*(\d+)\s*条|(?:Page\s+\d+\s+of\s+(\d+))[\s,·–-]*(\d+)\s+(?:records|results|items))/gi,
    )].map(match => `${match[1] || match[3] || match[5]}:${match[2] || match[4] || match[6]}`))];
    const rowOnlyMatches = [...new Set([...bodyText.matchAll(
      /(?:共(?:计|有)?\s*(\d+)\s*条(?:记录|结果|数据)?|\bTotal\s+(\d+)(?![\d,.])\s*(?:records|results|items)?)/gi,
    )].map(match => Number(match[1] || match[2])).filter(n => Number.isSafeInteger(n) && n >= 0))];
    const eligible = el => visible(el) && !el.disabled && !el.closest(
      '[aria-disabled="true"],[inert], .disabled, .is-disabled, .ant-pagination-disabled, .layui-disabled',
    ) && !inRow(el);
    const direct = [...scoped.querySelectorAll([
      '.el-pagination .btn-next', '.ant-pagination-next button', '.ant-pagination-next a',
      '.layui-laypage-next', '.ivu-page-next a', 'a[rel~="next"]',
    ].join(', '))].filter(eligible);
    const candidates = [...scoped.querySelectorAll(actions)].filter(el => eligible(el) && nextName(el))
      .map(el => el.closest('a[href],button') || el);
    const next = [...new Set([...direct, ...candidates])];
    if (!next.length && current.length === 1) {
      next.push(...[...scoped.querySelectorAll(
        '.pagination a, .el-pagination .number, .ant-pagination-item a, .layui-laypage a',
      )].filter(el => eligible(el) && el.innerText.trim() === String(current[0] + 1)));
    }
    if (next.length > 1) return { ambiguous: true };
    if (scoped === panel && [...panel.querySelectorAll('nav,[role="navigation"],.pagination,.pager')]
      .filter(zone => visible(zone) && !inRow(zone) && zone.querySelector(actions) &&
        !zone.querySelector('nav,[role="navigation"],.pagination,.pager')).length > 1) return { ambiguous:true };
    const target = nominated ? nominated.target : next[0];
    const invalid = nominated && (!target || !scoped.contains(target) || !eligible(target) ||
      (next.length && target !== next[0]));
    const pageCounts = new Set([...bodyText.matchAll(
      /(?:共(?:有)?\s*(\d+)\s*页|第\s*\d+\s*\/\s*(\d+)\s*页|Page\s+\d+\s+of\s+(\d+)\b)/gi,
    )].map(match => Number(match[1] || match[2] || match[3])).filter(Number.isSafeInteger));
    const known = { hasNext: !!next.length || !!target, ...(invalid && { invalid:true }), numbered: current.length === 1,
      ...(pageCounts.size === 1 ? { declaredPages: [...pageCounts][0] } : {}) };
    if (current.length > 1 || pageCounts.size > 1 || fullMatches.length > 1 || rowOnlyMatches.length > 1 ||
        (fullMatches.length && rowOnlyMatches.length && Number(fullMatches[0].split(':')[1]) !== rowOnlyMatches[0]) ||
        (next.length && target && next[0] !== target)) return { ambiguous: true };
    if (target && !invalid) {
      const link = target.matches('a[href]') && target;
      known.href = link ? link.href : null;
      known.manual = !link || link.hasAttribute('download') || link.hasAttribute('ping') ||
        !!link.closest('form,[onclick],[onmousedown],[onpointerdown],[onkeydown]') ||
        !!link.querySelector('[onclick],[onmousedown],[onpointerdown]') ||
        !!document.querySelector('base[target]') || !!(link.target && link.target !== '_self');
      known.label = [target.innerText, target.title, target.getAttribute('aria-label'),
        target.querySelector('img[alt]')?.alt].filter(Boolean).join(' ').trim();
      if (pin) known.nodes = {target, table:tableRef, scoped};
    }
    const tablePos = layout ? 1 : tableRef ? tables.indexOf(tableRef) + 1 : 1;
    if (current.length === 1 && fullMatches.length === 1) {
      return { page: current[0], totals: fullMatches[0], table: tablePos, ...known };
    }
    if (current.length === 1 && rowOnlyMatches.length === 1) {
      return { page: current[0], totalRowsOnly: rowOnlyMatches[0], table: tablePos, ...known };
    }
    return { page: current[0] || 1, table: tablePos, ...known,
      declared: fullMatches.length ? Number(fullMatches[0].split(':')[1]) : rowOnlyMatches[0] };
  };

  // One snapshot and one loop over record containers. Never zip independent field arrays.
  if (layout) {
    const bad = (position, error = 'TABLE_ROWS_UNSUPPORTED') => ({error, ...(position && {position})});
    const lookup = (root, locator) => [...root.querySelectorAll('[' + (locator.by === 'id' ? 'id' : 'data-testid') +
      '="' + CSS.escape(locator.value) + '"]')];
    const regions = lookup(document, layout.region);
    if (regions.length !== 1) return bad(0, regions.length ? 'AMBIGUOUS_TABLE' : 'TABLE_NOT_FOUND');
    const [region] = regions;
    const busy = '[aria-busy="true"],[role="alert"],[role="progressbar"],.el-loading-mask,.ant-spin-spinning';
    if (!visible(region) || region.closest(busy + ',[aria-hidden="true"]') ||
        [...region.querySelectorAll(busy)].some(visible) || !region.children.length) return bad(0, 'FULL_SCOPE_UNVERIFIED');
    if (region.matches('[aria-rowcount],[aria-setsize]') ||
        region.querySelector('[aria-setsize],[aria-posinset],[aria-rowindex]')) return bad(0,'VIRTUAL_VIEWPORT_ONLY');
    if (region.children.length > 2000 || region.querySelectorAll('*').length > 30000) return bad(0,'TABLE_READ_LIMIT');
    const matches = (node, spec) => {
      if (spec.by === 'tag') return node.localName === spec.value;
      if (spec.by === 'class') return node.classList.contains(spec.value);
      const attr = {test_id:'data-testid',data_field:'data-field',itemprop:'itemprop',role:'role'}[spec.by];
      return node.getAttribute(attr) === spec.value;
    };
    const describe = node => ({
      tag:node.localName, role:node.getAttribute('role'), item:node.getAttribute('itemtype'),
      classes:[...node.classList].filter(c => c.length <= 80).sort(),
    });
    const fits = (node, pattern) => pattern.tag === node.localName &&
      pattern.role === node.getAttribute('role') && pattern.item === node.getAttribute('itemtype') &&
      pattern.classes.every(c => node.classList.contains(c));
    const directRow = locator => {
      const hits = lookup(region, locator);
      if (hits.length !== 1 || !visible(hits[0])) return null;
      let row = hits[0];
      while (row && row.parentElement !== region) row = row.parentElement;
      return row;
    };
    if (!rule) {
      const positive = (layout.samples || []).map(directRow);
      const negative = (layout.exclude || []).map(directRow);
      const all = [...positive,...negative];
      if (all.some(node => !node) || new Set(all).size !== all.length) return bad(0,'WORKBENCH_TARGET_UNVERIFIED');
      const pattern = positive.length ? describe(positive[0]) : null;
      if (pattern) {
        pattern.classes = pattern.classes.filter(token => positive[1].classList.contains(token));
        if (!fits(positive[1], pattern)) return bad(0);
      }
      rule = { pattern, negative:negative.map(describe) };
    }
    const columns = layout.fields.map(f => f.name);
    if (!expectedHeaders.every(h => columns.includes(h))) return bad(0,'TABLE_HEADERS_UNSUPPORTED');
    const records = [];
    const seen = new Set();
    let examined = 0, excluded = 0, size = 0;
    const sensitive = /password|passwd|secret|credential|token|one-time-code|cvv|passcode|密码|口令|验证码|密钥/i;
    for (const row of region.children) {
      examined++;
      if (!visible(row) || row.closest('[hidden],[aria-hidden="true"]') ||
          !row.checkVisibility({opacityProperty:true,visibilityProperty:true})) return bad(examined);
      const include = rule.pattern ? fits(row,rule.pattern) : matches(row,layout.row);
      const omit = rule.negative.some(pattern => fits(row,pattern));
      if (include === omit) return bad(examined);
      const elements = [...row.querySelectorAll('*')];
      const values = [], consumed = new Set(), containers = new Set();
      for (const spec of layout.fields) {
        const hits = elements.filter(el => matches(el,spec));
        if (omit) {
          if (keys.includes(spec.name) && hits.length) return bad(examined);
          continue;
        }
        if ((spec.cardinality === 'one' && hits.length !== 1) || (spec.cardinality !== 'many' && hits.length > 1)
            || hits.length > 100) return bad(examined);
        const cells = [];
        for (const el of hits) {
          if (!visible(el) || el.closest('[hidden],[aria-hidden="true"]') ||
              !el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
              el.matches('input,textarea,select,[contenteditable]') || el.querySelector('input,textarea,select,[contenteditable]') ||
              sensitive.test([spec.name,spec.value,el.id,el.getAttribute('aria-label')].join(' ')) ||
              consumed.has(el) || containers.has(el)) return bad(examined);
          for (let parent = el.parentElement; parent && parent !== row; parent = parent.parentElement) {
            if (consumed.has(parent)) return bad(examined);
            if (containers.has(parent)) break;
            containers.add(parent);
          }
          consumed.add(el);
          const value = el.innerText?.trim();
          if (value == null || (!value && spec.cardinality === 'one')) return bad(examined);
          if (value.length > 4096 || (size += value.length + spec.name.length + 6) > 256*1024) return bad(examined,'TABLE_READ_LIMIT');
          cells.push(value);
        }
        values.push([spec.name, spec.cardinality === 'many' ? cells : cells[0] ?? null]);
      }
      if (omit) { excluded++; continue; }
      const record = Object.fromEntries(values);
      const parts = keys.map(k => record[k]);
      if (parts.some(v => !v || v.length > 512 || v.toUpperCase() === '[REDACTED]')) return bad(examined,'COLLECTION_KEY_MISSING');
      const identity = JSON.stringify(parts);
      if (seen.has(identity)) return bad(examined,'COLLECTION_DUPLICATE_KEY');
      seen.add(identity);
      records.push(record);
    }
    if (!records.length) return bad(0,'FULL_SCOPE_UNVERIFIED');
    return {columns, records, pagination:detectPagination(region), rule,
      record_evidence:{examined, excluded, matched:records.length}};
  }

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
      const rowCount = Number(grid.getAttribute('aria-rowcount'));
      const indices = rows.map(row => Number(row.getAttribute('aria-rowindex'))).filter(n => Number.isInteger(n) && n > 0);
      const virtual = (!rowCount && grid.scrollHeight > grid.clientHeight) || rowCount === -1 || rowCount > rows.length || (indices.length > 0 &&
        (indices[0] > 2 || indices.some((index, i) => i > 0 && index !== indices[i - 1] + 1)));
      const recs = [];
      const positions = [];
      let size = 0;
      for (const r of rows) {
        if (r.querySelector('[role="columnheader"]')) continue;
        const cells = [...r.querySelectorAll('[role="gridcell"], [role="cell"]')].filter(visible);
        if (cells.length !== hdrs.length) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        const vals = cells.map(readCell);
        if (vals.includes(null)) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        size += vals.reduce((acc, v) => acc + v.length + 8, 0);
        if (recs.length >= 2000 || size > 256 * 1024) return { error: 'TABLE_READ_LIMIT' };
        positions.push(Number(r.getAttribute('aria-rowindex')) - 1);
        recs.push(Object.fromEntries(hdrs.map((h, i) => [h, vals[i]])));
      }
      if (!recs.length || grid.closest?.('[aria-busy="true"]')) return {error:'FULL_SCOPE_UNVERIFIED'};
      return { columns: hdrs, records: recs, pagination: detectPagination(grid), tableKind: 'aria_grid', virtual,
        ...(virtual ? { grid_indices: positions, grid_total: rowCount - 1 } : {}) };
    };
    const parsed = (requireUniqueTable ? grids : grids.slice(index - 1,index)).map(matchGrid).filter(Boolean);
    if (!parsed.length) return null;
    if (requireUniqueTable && parsed.length > 1) return { error: 'AMBIGUOUS_TABLE' };
    return parsed[0];
  };

  const matchingTables = expectedHeaders.length ? tables.filter(candidate => headerRows(candidate).some(row => {
    const headers = [...row.cells].filter(visible).map(cell => cell.innerText.trim());
    return expectedHeaders.every(header => headers.includes(header));
  })) : [];
  if (requireUniqueTable && matchingTables.length > 1) return { error: 'AMBIGUOUS_TABLE' };
  const candidates = requireUniqueTable
    ? tables.filter(candidate => candidate.tHead?.rows.length || firstHeaderRow(candidate))
    : tables;
  if (requireUniqueTable && !expectedHeaders.length && candidates.length > 1) return { error: 'AMBIGUOUS_TABLE' };
  const table = requireUniqueTable && expectedHeaders.length ? matchingTables[0] : candidates[index - 1];
  if (table && expectedHeaders.length && !matchingTables.includes(table)) return {error:'TABLE_NOT_FOUND'};
  const gridFallback = requireUniqueTable || !tables.length ? extractAriaGrid() : null;
  if (table && gridFallback) return {error:'AMBIGUOUS_TABLE'};
  if (!table) {
    if (gridFallback) return gridFallback;
    return { error: 'TABLE_NOT_FOUND', table_count: tables.length };
  }
  if (table.closest?.('[aria-busy="true"],[aria-hidden="true"]') ||
      table.querySelector('[role="alert"],[aria-busy="true"],[role="progressbar"]')) return {error:'FULL_SCOPE_UNVERIFIED'};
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
  if (totalOnly) return { columns, records, pagination: detectPagination(table) };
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
      if (rowCells.length === 1 && rowCells[0].colSpan === cells.length && !rowCells[0].innerText.trim() &&
          !rowCells[0].querySelector('input, select, textarea')) {
        continue;
      }
      if (rowCells.length === 1 && cells.length > 1 && rowCells[0].colSpan === cells.length) {
        return { error:'TABLE_ROWS_UNSUPPORTED' };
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
        const textVal = selectionColumns.has(colCursor) ? cell.innerText.trim() : readCell(cell);
        if (textVal === null) return { error: 'TABLE_ROWS_UNSUPPORTED' };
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
    if (activeSpans.some(span => span?.remaining)) return {error:'TABLE_ROWS_UNSUPPORTED'};
  }
  if (!records.length) return {error:'FULL_SCOPE_UNVERIFIED'};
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
  const matches = sameOrigin.filter(item => item.frame_id === cleanId || (item.name && item.name === cleanId));
  const [hit] = matches;
  if (matches.length !== 1 || !isWorkbenchUrlAllowed(hit.url, allowedOrigins) ||
      !isWorkbenchUrlAllowed(page.url(), allowedOrigins) || new URL(hit.url).origin !== new URL(page.url()).origin) return null;
  return { frame: hit.frame, frameId: hit.frame_id, url: hit.url };
}

function domKey(row, fields) {
  const parts = fields.map(key => row[key]);
  if (parts.some(v => typeof v !== 'string' || !v.trim() || v.length > 512 ||
      v.trim().toUpperCase() === '[REDACTED]')) return null;
  return createHash('sha256').update(JSON.stringify(parts)).digest('hex');
}

async function readVisibleTable(page, tableIndex, allowedOrigins, requiredHeaders, frameId = '', expectedUrl, expectedRow, pager, layout, recordKey) {
  const keys = recordKey ? [].concat(recordKey) : [];
  if (recordKey !== undefined && (!keys.length || keys.length > 8 || new Set(keys).size !== keys.length ||
      keys.some(k => typeof k !== 'string' || !k.trim() || k.length > 120))) return {error:'COLLECTION_KEY_MISSING'};
  if (layout !== undefined && (!validLayout(layout, keys) || tableIndex != null || pager?.totalOnly)) {
    return {error:'TABLE_HEADERS_UNSUPPORTED'};
  }
  if (tableIndex != null && (!Number.isSafeInteger(tableIndex) || tableIndex < 1 || tableIndex > 100)) {
    return { error: 'INVALID_TABLE_INDEX' };
  }
  const resolved = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!resolved) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const targetFrame = resolved.frame;
  const start = new URL(resolved.url);
  if (expectedUrl !== undefined) {
    try {
      if (typeof expectedUrl !== 'string' || !isWorkbenchUrlAllowed(expectedUrl, allowedOrigins)
          || new URL(expectedUrl).href !== start.href) {
        return { error: 'WORKBENCH_PAGE_MISMATCH' };
      }
    } catch {
      return { error: 'WORKBENCH_PAGE_MISMATCH' };
    }
  }
  const input = {
    index: tableIndex ?? 1,
    expectedUrl: start.href,
    expectedHeaders: requiredHeaders,
    requireUniqueTable: tableIndex == null,
    recognizeClassicHeaders: true,
    totalOnly: pager?.totalOnly, layout, keys, rule:pager?.rule,
  };
  let result;
  if (pager?.handles && targetFrame.evaluateHandle && !pager.totalOnly) {
    const nominated = pager.nextTarget && await targetFrame.evaluateHandle(inspectTargets, {
      action: 'resolve', spec: pager.nextTarget,
    });
    try {
      const snapshot = await targetFrame.evaluateHandle(extractVisibleTable, { ...input, nominated, pin: true });
      try {
        result = await snapshot.evaluate(value => {
          if (!value.pagination?.nodes) return value;
          const { nodes, ...pagination } = value.pagination;
          return { ...value, pagination };
        });
        if (result.pagination?.href) {
          pager.nodes = await snapshot.evaluateHandle(value => value.pagination.nodes);
          pager.handles.add(pager.nodes);
        }
      } finally { await snapshot.dispose().catch(() => {}); }
    } finally { await nominated?.dispose().catch(() => {}); }
  } else {
    result = await targetFrame.evaluate(extractVisibleTable, input);
  }
  if (page.isClosed?.() || String(targetFrame.url?.() || '') !== start.href ||
      resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== targetFrame) return { error: 'WORKBENCH_PAGE_CHANGED' };
  if (result.rule) {
    if (pager) pager.rule = result.rule;
    delete result.rule;
  }
  if (result.columns) {
    const secret = /(?:^|[^a-z0-9])(?:password|passwd|pwd|secret|token|api[_ -]?key|access[_ -]?key|private[_ -]?key|authorization|cookies?|credentials?|pin|cvv|passcode)(?:$|[^a-z0-9])|密码|口令/i;
    const originalCount = result.columns.length;
    result.columns = result.columns.filter(label => !secret.test(label.replace(/([a-z0-9])([A-Z])/g, '$1_$2')));
    if (layout && originalCount !== result.columns.length) return {error:'TABLE_HEADERS_UNSUPPORTED'};
    result.records = result.records.map(record => Object.fromEntries(result.columns.map(label => [label, record[label]])));
  }
  if (result.error) return result;
  if (expectedRow !== undefined) {
    const { column, value } = expectedRow || {};
    if (!expectedUrl || typeof column !== 'string' || typeof value !== 'string' || !value.trim()
        || !result.columns?.includes(column)
        || result.records.filter(record => record[column] === value).length !== 1) {
      return { error: 'WORKBENCH_ROW_UNVERIFIED' };
    }
  }
  if (!pager && keys.length && !layout) {
    const seen = new Set();
    for (const row of result.records) {
      const key = domKey(row, keys);
      if (!key) return {error:'COLLECTION_KEY_MISSING'};
      if (seen.has(key)) return {error:'COLLECTION_DUPLICATE_KEY'};
      seen.add(key);
    }
  }
  const binding = [resolved.frameId, tableIndex, result.pagination?.table, layout, keys];
  const pageFingerprint = result.columns
    ? createHash('sha256').update(JSON.stringify([start.href, binding, result.columns, result.records])).digest('hex')
    : undefined;
  const { pagination, ...table } = result;
  if (pager && pagination) {
    pager.next = pagination;
    pager.url = start.href;
  }
  let pageEvidence;
  if (pagination && result.columns) {
    const pageParams = [...start.searchParams].filter(([key]) => ALLOWED_PAGE_PARAM_KEYS.has(key.toLowerCase()));
    const scopeParams = [...start.searchParams].filter(([key]) => !ALLOWED_PAGE_PARAM_KEYS.has(key.toLowerCase()));
    const scope = createHash('sha256').update(JSON.stringify([
      start.origin, start.pathname, binding, scopeParams, table.columns,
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
          populatedKeyCount: r.populatedKeyCount,
          observedKeyCount: r.observedKeyCount,
          schemaTruncated: r.schemaTruncated,
          nonScalarKeys: r.nonScalarKeys,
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
          ...(typeof r.populatedKeyCount === 'number' ? { populatedKeyCount: r.populatedKeyCount } : {}),
          ...(typeof r.observedKeyCount === 'number' ? { observedKeyCount: r.observedKeyCount } : {}),
          ...(r.schemaTruncated ? { schemaTruncated: true } : {}),
          ...(Array.isArray(r.nonScalarKeys) && r.nonScalarKeys.length ? { nonScalarKeys: r.nonScalarKeys } : {}),
          ...(params.pageParam ? { detectedPageParam: params.pageParam } : {}),
          ...(params.pageSizeParam ? { detectedPageSizeParam: params.pageSizeParam } : {}),
          ...paginationCapabilities(r.method, true),
          source: 'page_tap',
        };
      });
  } catch {
    return [];
  }
}

async function listMergedApis(page, networkRing, targetKey, keyword, allowedOrigins, sinceSeq = 0) {
  const minSeq = Number.isFinite(Number(sinceSeq)) ? Math.max(0, Number(sinceSeq)) : 0;
  const cdpApis = networkRing ? networkRing.listApis(targetKey, keyword, minSeq) : [];
  if (minSeq > 0 && cdpApis.length > 0) {
    return cdpApis.slice(0, 20);
  }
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
  const domTablesForAlign = [];
  const domSelectDicts = [];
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
          const visHdrCells = [...hdrRow.cells].filter(vis);
          const indexedHeaders = [];
          for (let ci = 0; ci < visHdrCells.length && indexedHeaders.length < 20; ci += 1) {
            const label = (visHdrCells[ci].innerText || '').trim();
            if (label) indexedHeaders.push({ idx: ci, label });
          }
          const headers = indexedHeaders.map(h => h.label);
          if (!headers.length) continue;
          let rowCount = 0;
          let dataRows = [];
          for (const b of t.tBodies) {
            const vRows = [...b.rows].filter(vis);
            rowCount += vRows.length;
            if (dataRows.length < 8) dataRows.push(...vRows.slice(0, 8 - dataRows.length));
          }
          if (!rowCount) {
            const wrapper = t.closest('.ant-table-container, .ant-table, .el-table, .layui-table-box');
            const bodyT = htmlTables.find(c => c !== t && !c.tHead?.rows?.length && wrapper?.contains(c));
            if (bodyT) {
              for (const b of bodyT.tBodies) {
                const vRows = [...b.rows].filter(vis);
                rowCount += vRows.length;
                if (dataRows.length < 8) dataRows.push(...vRows.slice(0, 8 - dataRows.length));
              }
            }
          }
          // Extract up to 8 visible row cell values strictly for local DOM<->API alignment;
          // stripped before returning inspectPageProfile payload.
          const sampleColumns = {};
          for (const h of indexedHeaders) sampleColumns[h.label] = [];
          for (const r of dataRows) {
            const visCells = [...r.cells].filter(vis);
            const useCompactIdx = visCells.length === indexedHeaders.length && visHdrCells.length !== visCells.length;
            for (let hi = 0; hi < indexedHeaders.length; hi += 1) {
              const h = indexedHeaders[hi];
              const cell = visCells[useCompactIdx ? hi : h.idx];
              sampleColumns[h.label].push((cell?.innerText || '').trim().slice(0, 120));
            }
          }
          tables.push({ table_index: tables.length + 1, kind: 'html_table', headers, row_count: rowCount, sampleColumns });
        }
        if (!tables.length) {
          const grids = [...document.querySelectorAll('[role="grid"], [role="table"]')].filter(el => vis(el) && !el.querySelector('table'));
          for (const g of grids) {
            const hdrEls = [...g.querySelectorAll('[role="columnheader"]')].filter(vis);
            const indexedHeaders = [];
            for (let ci = 0; ci < hdrEls.length && indexedHeaders.length < 20; ci += 1) {
              const label = (hdrEls[ci].innerText || '').trim();
              if (label) indexedHeaders.push({ idx: ci, label });
            }
            const headers = indexedHeaders.map(h => h.label);
            if (!headers.length) continue;
            const gridRows = [...g.querySelectorAll('[role="row"]')].filter(r => vis(r) && !r.querySelector('[role="columnheader"]'));
            const sampleColumns = {};
            for (const h of indexedHeaders) sampleColumns[h.label] = [];
            for (const r of gridRows.slice(0, 8)) {
              const cells = [...r.querySelectorAll('[role="gridcell"], [role="cell"]')].filter(vis);
              const useCompactIdx = cells.length === indexedHeaders.length && hdrEls.length !== cells.length;
              for (let hi = 0; hi < indexedHeaders.length; hi += 1) {
                const h = indexedHeaders[hi];
                const cell = cells[useCompactIdx ? hi : h.idx];
                sampleColumns[h.label].push((cell?.innerText || '').trim().slice(0, 120));
              }
            }
            tables.push({ table_index: tables.length + 1, kind: 'aria_grid', headers, row_count: gridRows.length, sampleColumns });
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
        const selectDicts = [];
        try {
          const selects = [...document.querySelectorAll('select')].slice(0, 12);
          for (const sel of selects) {
            if (!vis(sel)) continue;
            let name = (sel.getAttribute('aria-label') || sel.getAttribute('name') || '').trim();
            if (!name && sel.id) {
              const lbl = document.querySelector(`label[for="${CSS.escape(sel.id)}"]`);
              if (lbl) name = (lbl.innerText || '').trim();
            }
            if (!name) {
              const formItem = sel.closest('.el-form-item, .ant-form-item, .form-group, td, div');
              const lbl = formItem?.querySelector?.('.el-form-item__label, .ant-form-item-label, label');
              if (lbl) name = (lbl.innerText || '').replace(/[：:]+$/, '').trim();
            }
            const map = {};
            const labels = new Set();
            let valid = true;
            for (const opt of [...sel.options].slice(0, 40)) {
              const code = String(opt.value ?? '').trim();
              const label = (opt.textContent || '').replace(/\s+/g, ' ').trim();
              if (!code || !label || /^(?:全部|请选择|all|select)/i.test(label)) continue;
              if (code.length > 24 || label.length > 40 || Object.prototype.hasOwnProperty.call(map, code) || labels.has(label)) {
                valid = false;
                break;
              }
              map[code] = label;
              labels.add(label);
            }
            if (valid && Object.keys(map).length >= 2) {
              selectDicts.push({ source: 'dom_select', name: name.slice(0, 80), map });
            }
          }
        } catch {}
        return {
          title: document.title || '',
          tables: tables.slice(0, 8),
          selectDicts: selectDicts.slice(0, 8),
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
        const { sampleColumns, ...safeTable } = t;
        tablesSummary.push({ frame_id: item.frame_id, ...safeTable });
        if (sampleColumns && domTablesForAlign.length < 4) {
          domTablesForAlign.push({ frame_id: item.frame_id, table_index: safeTable.table_index, headers: safeTable.headers, sampleColumns });
        }
      }
      if (Array.isArray(probe.selectDicts)) {
        for (const sd of probe.selectDicts) {
          if (domSelectDicts.length < 8 && sd && sd.map) domSelectDicts.push(sd);
        }
      }
      if (!primaryPagination && probe.pagination) {
        primaryPagination = { frame_id: item.frame_id, ...probe.pagination };
      }
    } catch {
      // Ignore transient frame navigation during profile probe.
    }
  }

  const rawApis = await listMergedApis(page, networkRing, targetKey, keyword, allowedOrigins);
  const ringRecords = [];
  const apis = rawApis.map(api => {
    const rec = networkRing ? networkRing.getApiRecord(targetKey, api.reqId) : null;
    if (rec && rec.data) ringRecords.push(rec);
    if (!domTablesForAlign.length || !api.itemsPath || !rec || !rec.data) return api;
    const apiItems = extractItemsByPath(rec.data, api.itemsPath);
    const alignment = alignDomTablesWithApi(domTablesForAlign, apiItems, api.sampleKeys);
    return alignment ? { ...api, tableAlignment: alignment } : api;
  });
  const allRingRecords = networkRing && typeof networkRing.getAllRecords === 'function'
    ? networkRing.getAllRecords(targetKey)
    : ringRecords;
  const apiDicts = extractEnumDictionaries(allRingRecords.length ? allRingRecords : ringRecords);
  const enumDictionaries = [...domSelectDicts, ...apiDicts].slice(0, 12);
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
    ...(enumDictionaries.length ? { enum_dictionaries: enumDictionaries } : {}),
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
  const {frame, url:source} = resolved;
  const parent = page.url();
  if (frame === page.mainFrame() || frame.parentFrame() !== page.mainFrame()) return { error:'WORKBENCH_TARGET_UNVERIFIED' };
  const stopped = () => page.isClosed() || page.url() !== parent ||
    resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== frame ? 'WORKBENCH_PAGE_CHANGED' : '';
  const node = await frame.evaluateHandle(css => {
    const found = document.querySelectorAll(css);
    return found.length === 1 ? found[0] : null;
  }, selector);
  try {
    if (!node.asElement()) return {error:'WORKBENCH_TARGET_UNVERIFIED'};
    const inspect = () => node.evaluate((el, css) => {
      const found = document.querySelectorAll(css);
      if (!el.isConnected || found.length !== 1 || found[0] !== el || !el.matches('a[href]') ||
          el.closest('form,[inert],[aria-disabled="true"],[onclick],[onmousedown],[onpointerdown]') ||
          el.querySelector('[onclick],[onmousedown],[onpointerdown]') || el.hasAttribute('download') ||
          el.hasAttribute('ping') || (el.target && el.target !== '_self') || document.querySelector('base[target]')) return null;
      const rect = el.getBoundingClientRect();
      const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
      const host = window.frameElement;
      if (!host || !el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          !host.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          !el.contains(document.elementFromPoint(x, y))) return null;
      const bounds = host.getBoundingClientRect();
      if (parent.document.elementFromPoint(bounds.x + host.clientLeft + x, bounds.y + host.clientTop + y) !== host) return null;
      return { href:el.href, label:[el.innerText, el.title, el.getAttribute('aria-label')].join(' ') };
    }, selector);
    const observed = await inspect();
    if (!observed) return {error:'REQUIRES_HUMAN_CONFIRMATION'};
    const url = new URL(observed.href);
    if (!isWorkbenchUrlAllowed(url.href, allowedOrigins) || url.origin !== new URL(source).origin ||
        url.href === source || url.search || url.hash || HIGH_RISK_ACTION_RE.test(url.pathname + ' ' + observed.label)) {
      return {error:'REQUIRES_HUMAN_CONFIRMATION'};
    }
    const error = await navigateBoundDocument(page, frame, source, url.href, stopped, async () =>
      JSON.stringify(await inspect()) === JSON.stringify(observed) ? '' : 'WORKBENCH_TARGET_UNVERIFIED');
    return error ? {error} : {ok:true, frame_id:resolved.frameId, url:url.href};
  } finally { await node.dispose().catch(() => {}); }
}

function snapshotRowKey(row, keyPath) {
  if (typeof keyPath !== 'string' || !keyPath || keyPath.length > 120) return null;
  let value = row;
  for (const part of keyPath.split('.')) {
    if (!value || typeof value !== 'object' || !Object.hasOwn(value, part)) return null;
    value = value[part];
  }
  if (Number.isSafeInteger(value)) return JSON.stringify(value);
  if (typeof value === 'string' && value.trim() && value.trim().toUpperCase() !== '[REDACTED]' && value.length <= 512) return JSON.stringify(value);
  return null;
}

function observedKeyCounts(rows, path) {
  if (!path) return {};
  const keys = new Set();
  let missing = 0;
  let duplicates = 0;
  for (const row of rows) {
    const key = observationKeys(row, path);
    if (key === null) missing++;
    else if (keys.has(key)) duplicates++;
    else keys.add(key);
  }
  return {
    distinct_keys: keys.size, missing_keys: missing, duplicate_keys: duplicates,
    ...(duplicates ? { reason: 'COLLECTION_DUPLICATE_KEY' } : missing ? { reason: 'COLLECTION_KEY_MISSING' } : {}),
  };
}

function sortedScopeFilters(entries) {
  return [...entries].sort(([a, x], [b, y]) => a < b ? -1 : a > b ? 1 : x < y ? -1 : x > y ? 1 : 0);
}

function displayScope(scope) {
  // Never publish a partial filter set or a lossy replacement as the user's scope.
  const restricted = /bearer|session|signature|(?:^|[_-])(?:auth|sid|jwt|key|sig|otp)(?:$|[_-])|phone|mobile|email|身份证|电话|手机|邮箱|姓名|证件|地址|地址码/i;
  for (const [key, value] of scope) {
    if (!/^[\p{L}\p{N}_.-]{1,80}$/u.test(key) || !/^[\p{L}\p{N} _.,:+-]{0,80}$/u.test(value) ||
        [key, value].some(text => SECRET_JSON_KEY_RE.test(text) || restricted.test(text) ||
          /\d{10}|[A-Za-z0-9_-]{32}/.test(text)) || value !== value.trim()) return undefined;
  }
  const values = Object.fromEntries(scope);
  return Buffer.byteLength(JSON.stringify(values)) <= 2048 ? values : undefined;
}

function parseSnapshotJson(body) {
  const text = typeof body === 'string' ? body : new TextDecoder('utf-8', { fatal: true }).decode(body);
  // Keep numeric lexemes intact. Reject ambiguous objects before JSON.parse can overwrite a field.
  const objects = [];
  return JSON.parse(text.replace(
    /"(?:[^"\\]|\\[\s\S])*"(?:\s*:)?|[{}]|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/g,
    token => {
      if (token === '{') objects.push(new Set());
      else if (token === '}') objects.pop();
      else if (token.endsWith(':')) {
        const key = JSON.parse(token.slice(0, -1));
        if (!objects.length || objects.at(-1).has(key)) throw new SyntaxError('Ambiguous response field');
        objects.at(-1).add(key);
      } else if (!token.startsWith('"') && !/^-?(?:0|[1-9][0-9]{0,14})$/.test(token)) {
        return JSON.stringify(token);
      }
      return token;
    },
  ));
}

async function* captureSnapshotPages(page, rec, args, itemsPath, pageParam, maxPages, maxRecords) {
  // This contract is enabled by the actual HTTP source. DOM text and tool input cannot enable it.
  const originUrl = new URL(rec.url);
  const documentUrl = page.url();
  if (originUrl.origin !== new URL(documentUrl).origin || rec.documentUrl !== documentUrl) {
    return { error: 'WORKBENCH_PAGE_MISMATCH' };
  }
  if (!args.scope_filters || typeof args.scope_filters !== 'object' || Array.isArray(args.scope_filters)) {
    return { error: 'COLLECTION_SCOPE_REQUIRED' };
  }
  if (originUrl.searchParams.getAll(pageParam).length > 1 || originUrl.searchParams.has('workpal_snapshot')
      || [...originUrl.searchParams.keys()].some(key => key !== pageParam && ALLOWED_PAGE_PARAM_KEYS.has(key.toLowerCase()))) {
    return { error: 'COLLECTION_START_REQUIRED' };
  }
  const isCursor = /^(cursor|after)$/i.test(pageParam);
  const isOffset = /^(offset|skip)$/i.test(pageParam);
  const start = originUrl.searchParams.get(pageParam);
  if (isCursor ? Boolean(start) : (start !== null && start !== (isOffset ? '0' : '1'))) {
    return { error: 'COLLECTION_START_REQUIRED' };
  }
  const scope = [...originUrl.searchParams].filter(([key]) => key !== pageParam && !PAGE_SIZE_PARAM_KEYS.has(key.toLowerCase()));
  const requested = Object.entries(args.scope_filters);
  if (scope.length > 32 || scope.some(([key, value]) => key.length > 80 || SECRET_JSON_KEY_RE.test(key) || value.length > 256)
      || requested.some(([key, value]) => SECRET_JSON_KEY_RE.test(key) || typeof value !== 'string')
      || JSON.stringify(sortedScopeFilters(scope)) !== JSON.stringify(sortedScopeFilters(requested))) {
    return { error: 'COLLECTION_SCOPE_MISMATCH' };
  }
  if (isCursor && start === '') originUrl.searchParams.delete(pageParam);
  const streaming = args.stream_pages === true;
  const rows = streaming ? { length: 0 } : [];
  const pageRows = [];
  const keys = new Set();
  const seenPositions = new Set();
  const observedKeys = createHash('sha256').update('[');
  let snapshot, keyPath, snapshotTotal, grain, keyDigest;
  let expectedRows = null;
  let conflict;
  let end = false;
  let reason = '';
  let receivedRows = 0;
  let next = start;
  let capturedBytes = 2;
  const deadline = Date.now() + (streaming ? 900000 : 75000);
  const cut = (why) => { reason = why; };
  const navigate = (frame) => { if (frame === page.mainFrame()) cut('WORKBENCH_PAGE_CHANGED'); };
  page.on('framenavigated', navigate);
  try {
    while (!end && pageRows.length < maxPages && !reason) {
      if (page.url() !== documentUrl || page.isClosed()) {
        cut('WORKBENCH_PAGE_CHANGED');
        break;
      }
      const position = next;
      if (seenPositions.has(position)) {
        cut('CURSOR_LOOP');
        break;
      }
      seenPositions.add(position);
      const url = new URL(originUrl);
      if (position !== null && position !== '') url.searchParams.set(pageParam, position);
      if (snapshot) url.searchParams.set('workpal_snapshot', snapshot);
      const timeout = Math.min(8000, deadline - Date.now());
      if (timeout <= 0) { cut('COLLECTION_TIMEOUT'); break; }
      let response;
      let payload;
      try {
        response = await page.request.get(url.href, {
          headers: { ...rec.replayHeaders, Accept: 'application/json' }, maxRedirects: 0, timeout,
        });
        if (!response.ok() || response.headers()['x-workpal-collection'] !== '1') {
          cut([401, 403].includes(response.status()) ? 'COLLECTION_AUTH_EXPIRED' : 'COLLECTION_SOURCE_REJECTED');
          break;
        }
        if (Number(response.headers()['content-length']) > MAX_RING_SINGLE_BYTES) { cut('API_CAPTURE_LIMIT'); break; }
        const body = await response.body();
        if (body.length > MAX_RING_SINGLE_BYTES) { cut('API_CAPTURE_LIMIT'); break; }
        payload = parseSnapshotJson(body);
      } catch {
        cut('COLLECTION_RESPONSE_INVALID');
        break;
      } finally {
        await response?.dispose().catch(() => {});
      }
      if (reason || page.isClosed() || page.url() !== documentUrl) { cut('WORKBENCH_PAGE_CHANGED'); break; }
      const info = payload?.workpal_collection;
      const envelope = inspectPage(payload, itemsPath);
      if (!envelope || envelope.reason) {
        cut(envelope?.reason || 'COLLECTION_RESPONSE_INVALID');
        break;
      }
      const batch = envelope.rows;
      if (!info || info.items_path !== itemsPath ||
          typeof info.snapshot !== 'string' || !/^[A-Za-z0-9_.-]{1,128}$/.test(info.snapshot) ||
          !info.filters || typeof info.filters !== 'object' || Array.isArray(info.filters) ||
          typeof info.grain !== 'string' || !/^[A-Za-z0-9_.-]{1,80}$/.test(info.grain) ||
          typeof info.key_digest !== 'string' || !/^[a-f0-9]{64}$/.test(info.key_digest) ||
          typeof info.key !== 'string' || !/^[^\s.]+(?:\.[^\s.]+)*$/.test(info.key) || info.key.length > 120 ||
          info.key.split('.').some(part => SECRET_JSON_KEY_RE.test(part)) ||
          !Number.isSafeInteger(info.start_row) || !Object.hasOwn(info, 'next') || !Object.hasOwn(info, 'total') ||
          (info.total !== null && (!Number.isSafeInteger(info.total) || info.total < 0))) {
        cut('COLLECTION_CONTRACT_INVALID');
        break;
      }
      if (JSON.stringify(sortedScopeFilters(Object.entries(info.filters))) !== JSON.stringify(sortedScopeFilters(scope))) {
        cut('COLLECTION_SCOPE_MISMATCH');
        break;
      }
      if (!snapshot) {
        snapshot = info.snapshot;
        keyPath = info.key;
        snapshotTotal = info.total;
        expectedRows = info.total;
        grain = info.grain;
        keyDigest = info.key_digest;
      } else if (snapshot !== info.snapshot || keyPath !== info.key || snapshotTotal !== info.total ||
          grain !== info.grain || keyDigest !== info.key_digest) {
        cut('COLLECTION_SNAPSHOT_CHANGED');
        break;
      }
      // A nullable manifest total cannot erase any count already observed for this query.
      if (envelope.total != null) {
        expectedRows ??= envelope.total;
        if (expectedRows !== envelope.total) {
          conflict = { conflicting_rows: envelope.total, conflicting_page: pageRows.length + 1 };
          cut('COLLECTION_TOTAL_CONFLICT');
          break;
        }
      }
      if ((envelope.more !== undefined && envelope.more !== (info.next !== null)) ||
          (isCursor && info.next !== null && envelope.cursorPresent && envelope.next !== info.next)) {
        cut('COLLECTION_TOTAL_CONFLICT');
        break;
      }
      receivedRows += batch.length;
      if (info.start_row !== rows.length || (!batch.length && info.next !== null)) {
        cut('COLLECTION_PAGE_GAP');
        break;
      }
      const limits = { collection: true };
      // Per-page and total limits are independent. A limit aborts the batch at its last verified boundary.
      const safeRows = redactJsonValue(batch, 0, limits);
      if (limits.truncated || rows.length + safeRows.length > maxRecords) {
        cut('ROW_LIMIT_REACHED');
        break;
      }
      const pageKeys = new Set();
      for (const row of safeRows) {
        const key = snapshotRowKey(row, keyPath);
        if (key === null) { cut('COLLECTION_KEY_MISSING'); break; }
        if (keys.has(key) || pageKeys.has(key)) { cut('COLLECTION_DUPLICATE_KEY'); break; }
        if (rows.length || pageKeys.size) observedKeys.update(',');
        observedKeys.update(key);
        pageKeys.add(key);
      }
      if (reason) break;
      const totalAfterPage = rows.length + safeRows.length;
      if (expectedRows !== null && (totalAfterPage > expectedRows || (info.next === null && totalAfterPage !== expectedRows)
          || (info.next !== null && totalAfterPage === expectedRows))) {
        cut('COLLECTION_TOTAL_CONFLICT');
        break;
      }
      if (info.next !== null && (typeof info.next !== 'string' || !info.next || info.next.length > 512 ||
          (!isCursor && info.next !== String(isOffset ? totalAfterPage : pageRows.length + 2)))) {
        cut('COLLECTION_PAGE_GAP');
        break;
      }
      const pageBytes = Buffer.byteLength(JSON.stringify(safeRows), 'utf8');
      if ((streaming ? 0 : capturedBytes) + pageBytes > MAX_COLLECTION_BYTES) {
        cut('API_CAPTURE_LIMIT');
        break;
      }
      if (streaming) {
        yield { records: safeRows, pass: 1, snapshot_key: keyPath };
        rows.length += safeRows.length;
      } else rows.push(...safeRows);
      capturedBytes += pageBytes;
      pageRows.push(safeRows.length);
      if (!streaming) for (const key of pageKeys) keys.add(key);
      next = info.next;
      end = next === null;
    }
  } finally {
    page.off('framenavigated', navigate);
  }
  if (end && (page.isClosed() || page.url() !== documentUrl)) {
    reason = 'WORKBENCH_PAGE_CHANGED';
  } else if (end && observedKeys.update(']').digest('hex') !== keyDigest) {
    reason = 'COLLECTION_KEY_SET_CONFLICT';
  }
  if (!end && !reason) reason = 'PAGE_LIMIT_REACHED';
  if (!pageRows.length && reason) {
    return { error: reason };
  }
  return {
    ok: true,
    records: streaming ? [] : rows,
    source_url: originUrl.origin + originUrl.pathname,
    pages_fetched: pageRows.length,
    coverage: {
      status: end && !reason ? 'complete' : 'partial',
      channel: 'api_capture',
      captured_pages: pageRows.length,
      captured_rows: rows.length,
      distinct_keys: streaming ? rows.length : keys.size,
      missing_keys: 0,
      duplicate_keys: 0,
      ...(expectedRows !== null ? { expected_rows: expectedRows } : {}),
      ...conflict,
      ...(reason ? { reason } : {}),
    },
    collection: {
      protocol: 'snapshot_v1',
      scope_digest: createHash('sha256').update(JSON.stringify([originUrl.origin, originUrl.pathname, itemsPath, sortedScopeFilters(scope)])).digest('hex'),
      comparison_scope_digest: scope.some(([key, value]) =>
        key === 'as_of' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(value) &&
        Number.isFinite(Date.parse(value)) && new Date(value).toISOString().replace('.000Z', 'Z') === value)
        ? createHash('sha256').update(JSON.stringify(sortedScopeFilters(scope))).digest('hex')
        : undefined,
      scope_fields: scope.map(([key]) => key),
      scope_values: displayScope(scope),
      items_path: itemsPath,
      snapshot_digest: createHash('sha256').update(snapshot).digest('hex'),
      key_path: keyPath,
      grain,
      key_digest: keyDigest,
      page_rows: pageRows,
      received_rows: receivedRows,
      terminated: end && !reason,
    },
  };
}

function observationKeys(row, path) {
  const paths = Array.isArray(path) ? path : [path];
  if (!paths.length || paths.length > 8) return null;
  const parts = paths.map(key => snapshotRowKey(row, key));
  return parts.includes(null) ? null : JSON.stringify(parts);
}

function observationCoverage(records, path, facts) {
  const keys = observedKeyCounts(records, path);
  const issues = [...new Set([facts.reason, keys.reason,
    keys.missing_keys && 'COLLECTION_KEY_MISSING',
    !path && 'COLLECTION_KEY_REQUIRED',
    facts.scopeMissing && 'COLLECTION_SCOPE_REQUIRED',
  ].filter(Boolean))];
  const exhausted = facts.traversal === 'exhausted';
  return {
    ...keys, channel: facts.channel, captured_pages: facts.pages, captured_rows: records.length,
    ...(facts.total != null ? { expected_rows: facts.total } : {}),
    ...(facts.digest ? { scope_digest: facts.digest } : {}),
    status: !exhausted || facts.reason || keys.reason ? 'partial' : 'unknown',
    traversal: facts.traversal, consistency: facts.consistency || 'unchecked',
    passes: facts.passes || 1, issues, reason: issues[0] || 'FULL_SCOPE_UNVERIFIED',
  };
}

function canonicalRow(value) {
  if (Array.isArray(value)) return value.map(canonicalRow);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonicalRow(value[key])]));
  }
  return value;
}

function sameObservation(first, second, path) {
  if (!first.length || first.length !== second.length) return false;
  const index = new Map(first.map(row => [observationKeys(row, path), JSON.stringify(canonicalRow(row))]));
  if (index.has(null) || index.size !== first.length) return false;
  return second.every(row => {
    const key = observationKeys(row, path);
    return index.get(key) === JSON.stringify(canonicalRow(row)) && index.delete(key);
  });
}

function inspectPage(payload, itemsPath) {
  const rows = readRecordArray(payload, itemsPath);
  if (!rows) return null;
  const containers = [payload];
  for (const name of itemsPath.split('.').slice(0, -1)) containers.push(containers.at(-1)[name]);
  if (containers.some(item => item.success === false || item.ok === false || item.error ||
      (item.errors && (!Array.isArray(item.errors) || item.errors.length)))) return null;
  const metadata = containers.flatMap(item => item.pageInfo ? [item, item.pageInfo] : [item]);
  const values = names => metadata.flatMap(item => names.filter(name => Object.hasOwn(item, name)).map(name => item[name]));
  const totals = values(['total', 'totalCount', 'total_count']).map(value =>
    typeof value === 'string' && /^(0|[1-9]\d*)$/.test(value) ? Number(value) : value);
  const more = values(['hasMore', 'has_more', 'hasNextPage', 'hasNext']);
  // Relay endCursor names the last edge, even on the last page. Only an explicit
  // next cursor is a continuation signal in its own right.
  const cursors = values(['nextCursor', 'next_cursor']);
  const edges = values(['endCursor']);
  if (totals.some(n => !Number.isSafeInteger(n) || n < 0) || more.some(v => typeof v !== 'boolean') ||
      [...cursors, ...edges].some(v => v !== null && (typeof v !== 'string' || v.length > 2048))) return null;
  for (const token of cursors) more.push(Boolean(token));
  if ([totals, more, cursors, edges].some(list => new Set(list).size > 1)) {
    return { reason: 'COLLECTION_TOTAL_CONFLICT' };
  }
  const continuation = cursors.length ? cursors : edges;
  return { rows, total: totals[0], more: more[0], next: continuation[0], cursorPresent: continuation.length > 0 };
}

const RETRYABLE_ORDINARY_PAGE_REASONS = new Set(['COLLECTION_TIMEOUT', 'COLLECTION_INTERRUPTED']);
const ORDINARY_PAGE_TIMEOUT_MS = 15000;
const ORDINARY_PAGE_RETRY_BACKOFF_MS = [400, 1200];

async function readOrdinaryPage(page, url, headers, timeout, itemsPath) {
  let response;
  try {
    response = await page.request.get(url.href, {
      headers: {
        ...headers,
        Accept: 'application/json',
        'Cache-Control': 'no-cache',
        Pragma: 'no-cache',
      },
      maxRedirects: 0,
      timeout,
    });
    const status = response.status();
    if ([401, 403].includes(status)) return { reason: 'COLLECTION_AUTH_EXPIRED' };
    if (status === 504) return { reason: 'COLLECTION_TIMEOUT' };
    if (status === 502 || status === 503) return { reason: 'COLLECTION_INTERRUPTED' };
    if (!response.ok() || !response.headers()['content-type']?.includes('json')) {
      return { reason: 'COLLECTION_SOURCE_REJECTED' };
    }
    if (Number(response.headers()['content-length']) > MAX_RING_SINGLE_BYTES) return { reason: 'API_CAPTURE_LIMIT' };
    const body = await response.body();
    if (body.length > MAX_RING_SINGLE_BYTES) return { reason: 'API_CAPTURE_LIMIT' };
    try {
      return inspectPage(parseSnapshotJson(body), itemsPath) || { reason: 'COLLECTION_RESPONSE_INVALID' };
    } catch {
      return { reason: 'COLLECTION_RESPONSE_INVALID' };
    }
  } catch (error) {
    return { reason: error.name === 'TimeoutError' ? 'COLLECTION_TIMEOUT' : 'COLLECTION_INTERRUPTED' };
  } finally {
    await response?.dispose().catch(() => {});
  }
}

// A traversal proves only what was observed. Even identical traversals cannot confer snapshot authority.
async function* scanOrdinary(page, plan) {
  const { start, pageParam, cursor, offset, base, maxPages, maxRecords, deadline, changed } = plan;
  const pageTimeoutMs = Math.max(1000, Number(plan.pageTimeoutMs || ORDINARY_PAGE_TIMEOUT_MS));
  const retryBackoffMs = Array.isArray(plan.retryBackoffMs) ? plan.retryBackoffMs : ORDINARY_PAGE_RETRY_BACKOFF_MS;
  const records = plan.streaming ? { length: 0 } : [];
  const seen = new Set();
  let pages = 0;
  let bytes = 2;
  let retries = 0;
  let total;
  let position = start.searchParams.get(pageParam);
  const finish = (reason, traversal = 'interrupted') => ({ records, pages, total, reason, traversal, retries });
  while (pages < maxPages) {
    if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
    const url = new URL(start);
    if (position !== null) url.searchParams.set(pageParam, position);
    if (seen.has(position)) return finish('CURSOR_LOOP');
    seen.add(position);
    let batch = null;
    for (let attempt = 0; attempt <= retryBackoffMs.length; attempt++) {
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
      const timeout = Math.min(pageTimeoutMs, deadline - Date.now());
      if (timeout <= 0) return finish('COLLECTION_TIMEOUT');
      batch = await readOrdinaryPage(page, url, plan.headers, timeout, plan.itemsPath);
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
      if (!batch.reason) break;
      if (!RETRYABLE_ORDINARY_PAGE_REASONS.has(batch.reason) || attempt >= retryBackoffMs.length) {
        return finish(batch.reason);
      }
      const remainingBudget = deadline - Date.now() - 500;
      if (remainingBudget <= 0) return finish(batch.reason);
      const waitMs = Math.min(Math.max(0, Number(retryBackoffMs[attempt]) || 0), remainingBudget);
      retries++;
      if (waitMs > 0) {
        await new Promise(resolve => setTimeout(resolve, waitMs));
      }
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
    }
    if (!batch || batch.reason) return finish(batch?.reason || 'COLLECTION_INTERRUPTED');
    if (pages && total !== batch.total) return finish('COLLECTION_TOTAL_CONFLICT');
    total = batch.total;
    const limits = { collection: true };
    const safe = redactJsonValue(batch.rows, 0, limits);
    const size = Buffer.byteLength(JSON.stringify(safe));
    if (limits.truncated || (plan.streaming ? 0 : bytes) + size > MAX_COLLECTION_BYTES) return finish('API_CAPTURE_LIMIT');
    bytes += size;
    pages++;
    const remaining = maxRecords - records.length;
    if (plan.streaming) {
      if (safe.length > remaining) return finish('ROW_LIMIT_REACHED');
      yield { records: safe, pass: plan.pass };
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
      records.length += safe.length;
    } else records.push(...safe.slice(0, remaining));
    if (safe.length > remaining) return finish('ROW_LIMIT_REACHED');
    const next = batch.next;
    const hasCursor = next !== null && next !== undefined && next !== '';
    const more = batch.more ?? (cursor && batch.cursorPresent ? hasCursor : undefined);
    if (total != null && (records.length > total || (more === true && records.length >= total) ||
        ((more === false || !safe.length) && records.length !== total))) return finish('COLLECTION_TOTAL_CONFLICT');
    if (more === false || records.length === total || (!safe.length && more !== true && !cursor)) {
      return finish('', 'exhausted');
    }
    if (!safe.length) return finish('COLLECTION_PAGE_GAP');
    if (records.length === maxRecords) return finish('ROW_LIMIT_REACHED');
    if (cursor && (!hasCursor || typeof next !== 'string' || next.length > 2048)) return finish('COLLECTION_PAGE_GAP');
    position = cursor ? next : String(offset ? records.length : base + pages);
  }
  return finish('PAGE_LIMIT_REACHED');
}

async function* captureOrdinaryPages(page, rec, args, itemsPath, pageParam, maxPages, maxRecords) {
  const start = new URL(rec.url);
  const documentUrl = page.url();
  if (start.origin !== new URL(documentUrl).origin || rec.documentUrl !== documentUrl) {
    return { error: 'WORKBENCH_PAGE_MISMATCH' };
  }
  const cursor = /^(cursor|after)$/i.test(pageParam);
  const offset = /^(offset|skip)$/i.test(pageParam);
  const position = start.searchParams.get(pageParam);
  if (start.searchParams.getAll(pageParam).length > 1 ||
      [...start.searchParams.keys()].some(k => k !== pageParam && ALLOWED_PAGE_PARAM_KEYS.has(k.toLowerCase())) ||
      (cursor ? Boolean(position) : position !== null && position !== '0' && (offset || position !== '1'))) {
    return { error: 'COLLECTION_START_REQUIRED' };
  }
  const scope = sortedScopeFilters([...start.searchParams].filter(([key]) =>
    key !== pageParam && !PAGE_SIZE_PARAM_KEYS.has(key.toLowerCase())));
  const supplied = args.scope_filters;
  if (supplied != null && (typeof supplied !== 'object' || Array.isArray(supplied) ||
      scope.some(([key]) => SECRET_JSON_KEY_RE.test(key)) ||
      JSON.stringify(scope) !== JSON.stringify(sortedScopeFilters(Object.entries(supplied))))) {
    return { error: 'COLLECTION_SCOPE_MISMATCH' };
  }
  const digest = createHash('sha256').update(JSON.stringify([start.origin, start.pathname, itemsPath, scope, args.record_key, pageParam])).digest('hex');
  if (args.expected_scope_digest && args.expected_scope_digest !== digest) return { error: 'COLLECTION_SCOPE_MISMATCH' };
  let moved = false;
  const navigate = frame => { if (frame === page.mainFrame()) moved = true; };
  const changed = () => moved || page.isClosed() || page.url() !== documentUrl;
  const plan = { start, pageParam, cursor, offset, base: position === '0' ? 0 : 1,
    itemsPath, maxPages, maxRecords, deadline: Date.now() + 110000, headers: rec.replayHeaders, changed };
  page.on('framenavigated', navigate);
  try {
    if (args.stream_pages === true) {
      plan.streaming = true;
      plan.deadline = Date.now() + 900000;
      plan.pass = 1;
      if (!supplied || !args.record_key) return { error: 'COLLECTION_KEY_REQUIRED' };
      const first = yield* scanOrdinary(page, plan);
      if (first.reason) return { error: first.reason };
      plan.pass = 2;
      const second = yield* scanOrdinary(page, plan);
      if (second.reason) return { error: second.reason };
      if (second.total !== first.total || second.records.length !== first.records.length || changed()) {
        return { error: 'COLLECTION_DATA_CHANGED' };
      }
      return { ok: true, source_url: start.origin + start.pathname, pages_fetched: first.pages,
        second_pages: second.pages, scope_digest: digest, total: first.total, count: first.records.length };
    }
    const first = yield* scanOrdinary(page, plan);
    if (changed()) return { error: 'WORKBENCH_PAGE_CHANGED' };
    if (!first.pages) return { error: first.reason || 'COLLECTION_RESPONSE_INVALID' };
    const { records } = first;
    const facts = { ...first, scopeMissing: supplied == null, channel: 'api_capture', digest };
    const key = args.record_key;
    if (supplied && key && !first.reason && records.length && !observedKeyCounts(records, key).reason) {
      const second = yield* scanOrdinary(page, plan);
      if (changed()) return { error: 'WORKBENCH_PAGE_CHANGED' };
      facts.passes = 2;
      if (second.reason) facts.reason = second.reason;
      else if (second.total !== first.total || !sameObservation(records, second.records, key)) {
        facts.consistency = 'changed';
        facts.reason = 'COLLECTION_DATA_CHANGED';
      } else facts.consistency = 'matched';
    }
    return {
      ok: true, records, columns: Object.keys(records[0] || {}).slice(0, 40),
      source_url: start.origin + start.pathname, pages_fetched: first.pages,
      total_count: first.total ?? null, items_path: itemsPath, coverage: observationCoverage(records, key, facts),
    };
  } finally {
    page.off('framenavigated', navigate);
  }
}

// Native POST/GraphQL pagination is evidence only. This path has no network client.
function readObservedPostPages(first, ring, targetKey, args, itemsPath, documentUrl) {
  const ids = args.observed_page_ids;
  if (args.fetch_all_pages || !Array.isArray(ids) || !ids.length || ids.length > 29 ||
      new Set([first.reqId, ...ids]).size !== ids.length + 1 || first.method !== 'POST') {
    return { error: 'POST_PAGINATION_BLOCKED' };
  }
  const pages = [first, ...ids.map(id => ring.getApiRecord(targetKey, id))];
  const url = new URL(first.url);
  const param = args.page_param || detectApiPaginationParams(first.url, first.reqBodyJson, first.reqBodyForm).pageParam;
  if (!param || !ALLOWED_PAGE_PARAM_KEYS.has(param.toLowerCase())) return { error: 'INVALID_PAGE_PARAM' };
  const cursor = /^(cursor|after)$/i.test(param);
  const offset = /^(offset|skip)$/i.test(param);
  const records = [];
  let total;
  let expected;
  let digest;
  let ended = false;
  let bytes = 2;
  const positions = new Set();
  for (const [index, rec] of pages.entries()) {
    if (!rec || rec.url !== first.url || rec.documentUrl !== documentUrl || rec.method !== 'POST' ||
        url.origin !== new URL(documentUrl).origin || rec.truncated || rec.status !== 200) {
      return { error: 'COLLECTION_SCOPE_MISMATCH' };
    }
    const body = rec.reqBodyJson || rec.reqBodyForm;
    const params = body?.variables || body;
    if (!params || typeof params !== 'object' || Array.isArray(params)) return { error: 'COLLECTION_SCOPE_MISMATCH' };
    const { [param]: position, ...filters } = params;
    const fixed = body.variables ? { ...body, variables: filters } : filters;
    const identity = createHash('sha256').update(JSON.stringify([first.url, itemsPath, canonicalRow(fixed)])).digest('hex');
    const scope = [...url.searchParams, ...Object.entries(filters)].filter(([k]) => !PAGE_SIZE_PARAM_KEYS.has(k.toLowerCase()));
    if ((index && digest !== identity) || !args.scope_filters ||
        scope.some(([k, v]) => SECRET_JSON_KEY_RE.test(k) || !['string', 'number', 'boolean'].includes(typeof v)) ||
        JSON.stringify(sortedScopeFilters(scope.map(([k, v]) => [k, String(v)]))) !==
          JSON.stringify(sortedScopeFilters(Object.entries(args.scope_filters)))) {
      return { error: 'COLLECTION_SCOPE_MISMATCH' };
    }
    digest = identity;
    const actual = String(position ?? '');
    if (!index && (cursor ? actual : actual !== '0' && (offset || actual !== '1'))) {
      return { error: 'COLLECTION_START_REQUIRED' };
    }
    if (ended || positions.has(actual) || (index && actual !== expected)) return { error: 'COLLECTION_PAGE_GAP' };
    positions.add(actual);
    const batch = inspectPage(rec.data, itemsPath);
    if (!batch || batch.reason) return { error: batch?.reason || 'COLLECTION_RESPONSE_INVALID' };
    if (index && total !== batch.total) return { error: 'COLLECTION_TOTAL_CONFLICT' };
    total = batch.total;
    const limits = { collection: true };
    const safe = redactJsonValue(batch.rows, 0, limits);
    if (limits.truncated) return { error: 'API_CAPTURE_LIMIT' };
    bytes += Buffer.byteLength(JSON.stringify(safe));
    if (bytes > MAX_COLLECTION_BYTES || records.length + safe.length > Math.min(10000, args.max_records || 10000) ||
        pages.length > (args.max_pages || 50)) return { error: 'API_CAPTURE_LIMIT' };
    records.push(...safe);
    ended = batch.more === false || records.length === total || (cursor && batch.cursorPresent && !batch.next);
    if ((ended && batch.more === true) || (total != null && (records.length > total || ended && records.length !== total))) {
      return { error: 'COLLECTION_TOTAL_CONFLICT' };
    }
    if (!ended && (!safe.length || cursor && !batch.next)) return { error: 'COLLECTION_PAGE_GAP' };
    expected = cursor ? batch.next : String(offset ? records.length : Number(actual) + 1);
  }
  return {
    ok: true, records, source_url: url.origin + url.pathname, pages_fetched: pages.length,
    columns: Object.keys(records[0] || {}).slice(0, 40), items_path: itemsPath,
    coverage: observationCoverage(records, args.record_key, {
      channel: 'api_capture', pages: pages.length, total, digest,
      traversal: ended ? 'exhausted' : 'interrupted', reason: ended ? '' : 'PAGES_MISSING',
    }),
  };
}

// The host pulls one bounded page per authorized call. No source cursor leaves this process.
const pageStreams = new WeakMap();
async function pullPage(page, target, args, create) {
  const { continuation, ...plan } = args;
  const binding = JSON.stringify([target, page.url(), plan]);
  let state = pageStreams.get(page);
  if (continuation) {
    if (!state || state.busy || state.binding !== binding || state.token !== continuation) {
      return { error: 'COLLECTION_SCOPE_MISMATCH' };
    }
    clearTimeout(state.timer);
  } else {
    if (state?.busy) return { error: 'DATASET_BUSY' };
    if (state) {
      clearTimeout(state.timer);
      await state.iterator.return();
    }
    state = { binding, iterator: create(), busy: false, sequence: 0 };
    pageStreams.set(page, state);
  }
  state.busy = true;
  try {
    const { done, value } = await state.iterator.next();
    if (done) {
      pageStreams.delete(page);
      return { ...value, done: true, sequence: state.sequence };
    }
    state.token = randomUUID();
    state.timer = setTimeout(() => {
      if (pageStreams.get(page) === state) {
        pageStreams.delete(page);
        state.iterator.return().catch(() => {});
      }
    }, 30000);
    state.timer.unref?.();
    return { ok: true, ...value, sequence: state.sequence++, continuation: state.token, done: false };
  } catch (error) {
    pageStreams.delete(page);
    throw error;
  } finally {
    state.busy = false;
  }
}

async function captureApiDataset(page, networkRing, targetKey, args, allowedOrigins, policy) {
  const reqId = String(args.req_id || '').trim();
  if (!reqId) return { error: 'API_REQ_ID_REQUIRED' };
  const sourcePage = page.url?.();
  let expectedPage;
  if (args.expected_url !== undefined) {
    if (typeof args.expected_url !== 'string' || !isWorkbenchUrlAllowed(args.expected_url, allowedOrigins)) {
      return { error: 'WORKBENCH_PAGE_MISMATCH' };
    }
    expectedPage = new URL(args.expected_url).href;
    if (sourcePage !== expectedPage) return { error: 'WORKBENCH_PAGE_MISMATCH' };
  }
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
        truncated: hit.truncated === true,
        documentUrl: hit.documentUrl,
        reqBodyJson: (replay && replay.rawBodyJson) || hit.reqBodyJson || null,
        reqContentType: (replay && replay.contentType) || '',
        data: hit.data,
      };
    }, reqId);
    fromPageTap = Boolean(rec);
  }
  if (!rec || !rec.url) return { error: 'API_RECORD_NOT_FOUND' };
  if (args.expected_api_path !== undefined) {
    if (!expectedPage || fromPageTap || !networkRing?.exactResponses ||
        rec.method !== 'GET' || rec.status !== 200 || rec.truncated) return {error:'API_RECORD_NOT_FOUND'};
    const matches = networkRing.exactResponses(targetKey, expectedPage, args.expected_api_path);
    if (matches.length !== 1 || matches[0].reqId !== reqId) return {error:'API_RECORD_NOT_FOUND'};
  }
  if (expectedPage && (page.url() !== expectedPage || rec.documentUrl !== expectedPage)) {
    return { error: 'WORKBENCH_PAGE_CHANGED' };
  }
  if (!isWorkbenchUrlAllowed(rec.url, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }

  const itemsPath = String(args.items_path || rec.itemsPath || '').trim() || '$';
  const sourceUrl = `${new URL(rec.url).origin}${new URL(rec.url).pathname}`;

  if (args.observed_page_ids !== undefined) {
    if (fromPageTap || !sourcePage) return { error: 'API_RECORD_NOT_FOUND' };
    return readObservedPostPages(rec, networkRing, targetKey, args, itemsPath, sourcePage);
  }

  if (!fetchAll) {
    const rawItems = readRecordArray(rec.data, itemsPath);
    if (!rawItems) return { error: 'API_RECORD_SCHEMA_MISMATCH' };
    const envelope = inspectPage(rec.data, itemsPath);
    if (!envelope || envelope.reason) return { error: envelope?.reason || 'COLLECTION_RESPONSE_INVALID' };
    const limits = {};
    const records = redactJsonValue(rawItems, 0, limits);
    const columns = records.length ? Object.keys(records[0]).slice(0, 40) : [];
    const expectedTotal = envelope.total ?? (rec.itemsPath === itemsPath && Number.isSafeInteger(rec.totalCount)
      ? rec.totalCount : null);
    return {
      ok: true,
      records,
      columns,
      source_url: sourceUrl,
      pages_fetched: 1,
      total_count: expectedTotal,
      items_path: itemsPath,
      coverage: {
        ...classifyObservedCoverage(records.length, expectedTotal,
          rec.truncated || limits.truncated ? 'API_CAPTURE_LIMIT' : ''),
        channel: 'api_capture',
        captured_pages: 1,
        captured_rows: records.length,
        ...observedKeyCounts(records, args.record_key),
        ...(expectedTotal != null ? { expected_rows: expectedTotal } : {}),
      },
    };
  }

  // Existing POST responses can be observed without redispatching the request.
  if (rec.method !== 'GET') {
    return { error: 'POST_PAGINATION_BLOCKED' };
  }
  const detected = detectApiPaginationParams(rec.url, rec.reqBodyJson, rec.reqBodyForm);
  const pageParam = String(args.page_param || detected.pageParam || 'pageNum').trim();
  if (!ALLOWED_PAGE_PARAM_KEYS.has(pageParam.toLowerCase())) {
    return { error: 'INVALID_PAGE_PARAM' };
  }
  const stream = args.stream_pages === true;
  const maxPages = Math.max(1, Math.min(stream ? 2000 : 50, Number(args.max_pages) || 50));
  const maxRecords = Math.max(1, Math.min(stream ? 1000000 : 10000, Number(args.max_records) || 10000));
  if (fromPageTap) return { error: 'API_RECORD_NOT_FOUND' };
  if (rec.snapshotProtocol && args.expected_scope_digest) return { error: 'COLLECTION_SCOPE_MISMATCH' };
  const create = () => (rec.snapshotProtocol ? captureSnapshotPages : captureOrdinaryPages)(
    page, rec, args, itemsPath, pageParam, maxPages, maxRecords);
  if (stream) return pullPage(page, targetKey, args, create);
  return (await create().next()).value;
}

async function collectVirtualGrid(page, args, origins, initial, maxPages, maxRecords, signal, budget) {
  const target = resolveAuthorizedFrame(page, initial.frame_id, origins);
  if (!target || !args.record_key || !Number.isSafeInteger(initial.grid_total) || initial.grid_total <= 0) return null;
  const { frame, url } = target;
  if (new URL(url).origin !== new URL(page.url()).origin) return null;
  const grids = frame.locator('[role="grid"]:visible, [role="table"]:visible');
  if (await grids.count() !== 1) return null;
  const grid = await grids.elementHandle({ timeout: 1500 });
  const original = await grid.evaluate(el => el.scrollHeight > el.clientHeight && el.clientHeight ? el.scrollTop : null);
  if (original == null) { await grid.dispose(); return null; }
  const documentUrl = page.url();
  const deadline = Date.now() + Math.min(65000, budget.remaining());
  const changed = () => signal?.aborted || page.isClosed() || page.url() !== documentUrl || frame.url() !== url ||
    resolveAuthorizedFrame(page, initial.frame_id, origins)?.frame !== frame;
  const scan = async () => {
    const records = [];
    let pages = 0;
    let bytes = 2;
    let top = 0;
    const finish = reason => ({ records, pages, reason, traversal: reason ? 'interrupted' : 'exhausted' });
    while (pages < maxPages && Date.now() < deadline) {
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
      const position = await grid.evaluate((el, y) => {
        if (!el.isConnected) return null;
        el.scrollTop = y;
        return { top: el.scrollTop, height: el.clientHeight, end: el.scrollHeight - el.clientHeight };
      }, top);
      if (!position) return finish('WORKBENCH_PAGE_CHANGED');
      let prior;
      let window;
      for (let attempt = 0; attempt < 8; attempt++) {
        await page.waitForTimeout(60);
        const view = await readVisibleTable(page, args.table_index, origins, args.required_headers || [], initial.frame_id, url);
        if (changed() || view.error) return finish(view.error || 'WORKBENCH_PAGE_CHANGED');
        if (view.grid_total !== initial.grid_total || JSON.stringify(view.columns) !== JSON.stringify(initial.columns)) {
          return finish('COLLECTION_DATA_CHANGED');
        }
        const signature = JSON.stringify([view.grid_indices, view.records]);
        if (prior === signature && view.grid_indices.length && (pages || view.grid_indices[0] === 1)) {
          window = view;
          break;
        }
        prior = signature;
      }
      if (budget.expired() || Date.now() >= deadline) return finish('COLLECTION_TIMEOUT');
      if (!window || (pages && window.grid_indices[0] > records.length)) return finish('COLLECTION_PAGE_GAP');
      pages++;
      for (const [i, row] of window.records.entries()) {
        const index = window.grid_indices[i] - 1;
        if (!Number.isSafeInteger(index) || index < 0 || index >= initial.grid_total || index > records.length ||
            (i && window.grid_indices[i - 1] !== index)) return finish('COLLECTION_PAGE_GAP');
        if (index < records.length) {
          if (JSON.stringify(records[index]) !== JSON.stringify(row)) return finish('COLLECTION_DATA_CHANGED');
          continue;
        }
        if (records.length >= maxRecords) return finish('ROW_LIMIT_REACHED');
        bytes += Buffer.byteLength(JSON.stringify(row)) + (records.length ? 1 : 0);
        if (bytes >= budget.bytes) return finish('API_CAPTURE_LIMIT');
        records.push(row);
      }
      if (records.length >= maxRecords) return finish('ROW_LIMIT_REACHED');
      if (pages >= maxPages) return finish('PAGE_LIMIT_REACHED');
      if (position.top >= position.end - 1) {
        return finish(records.length === initial.grid_total ? '' : 'COLLECTION_PAGE_GAP');
      }
      top = Math.min(position.end, position.top + Math.max(1, Math.floor(position.height / 2)));
    }
    return finish(pages >= maxPages ? 'PAGE_LIMIT_REACHED' : 'COLLECTION_TIMEOUT');
  };
  try {
    const first = await scan();
    if (!first.pages || changed()) return { error: changed() ? 'WORKBENCH_PAGE_CHANGED' : first.reason };
    const facts = { ...first, channel: 'virtual_grid', total: initial.grid_total,
      digest: createHash('sha256').update(JSON.stringify([url, initial.frame_id, initial.columns])).digest('hex') };
    if (!first.reason && !observedKeyCounts(first.records, args.record_key).reason) {
      const second = await scan();
      if (changed()) return { error: 'WORKBENCH_PAGE_CHANGED' };
      facts.passes = 2;
      if (second.reason) facts.reason = second.reason;
      else if (!sameObservation(first.records, second.records, args.record_key)) {
        facts.reason = 'COLLECTION_DATA_CHANGED';
        facts.consistency = 'changed';
      } else facts.consistency = 'matched';
    }
    return { ok: true, records: first.records, pages_fetched: first.pages, columns: initial.columns,
      source_url: initial.source_url, coverage: observationCoverage(first.records, args.record_key, facts) };
  } finally {
    if (!changed()) await grid.evaluate((el, y) => { el.scrollTop = y; }, original).catch(() => {});
    await grid.dispose();
  }
}

// Learn a page parameter from the next link or matching page counters.
// A different filter, duplicate query parameter, hash or endpoint is not a page transition.
const PAGE_NUMBER_KEYS = new Set(['p', 'page', 'pagenum', 'page_num', 'pageno', 'page_no',
  'current', 'currentpage', 'current_page', 'pageindex', 'page_index', 'page[number]']);

function pageTransition(before, after, current, parameter) {
  if (before === after) return null;
  const a = new URL(before);
  const b = new URL(after);
  if (a.origin !== b.origin || a.pathname !== b.pathname || a.hash !== b.hash) return null;
  const keys = new Set([...a.searchParams.keys(), ...b.searchParams.keys()]);
  const changed = [...keys].filter(key =>
    JSON.stringify(a.searchParams.getAll(key)) !== JSON.stringify(b.searchParams.getAll(key)));
  if (changed.length !== 1 || (parameter && parameter !== changed[0])) return null;
  const [key] = changed;
  if (!PAGE_NUMBER_KEYS.has(key.toLowerCase()) ||
      [...keys].some(k => k !== key && (PAGE_NUMBER_KEYS.has(k.toLowerCase()) || ALLOWED_PAGE_PARAM_KEYS.has(k.toLowerCase())))) return null;
  const from = a.searchParams.getAll(key);
  const to = b.searchParams.getAll(key);
  if (!key || from.length > 1 || to.length !== 1 || !/^\d+$/.test(to[0]) || Number(to[0]) !== current + 1 ||
      (from.length ? !/^\d+$/.test(from[0]) || Number(from[0]) !== current : current !== 1)) return null;
  return key;
}

// A locator is only a hint. The built-in adapter can follow one numbered, same-resource
// document link. No control events, script buttons, form submissions or redirects.
async function advanceDocument(page, current, stopped, read) {
  const { view, pager } = current;
  const nav = pager.next;
  if (nav.manual || !nav.numbered || view.frame_id !== 'main' ||
      HIGH_RISK_ACTION_RE.test(nav.label + ' ' + new URL(nav.href).pathname)) return 'REQUIRES_HUMAN_CONFIRMATION';
  if (!pager.nodes) return 'WORKBENCH_TARGET_UNVERIFIED';
  return navigateBoundDocument(page, page.mainFrame(), pager.url, nav.href, stopped, async () => {
    await pager.nodes.evaluate(({target}) => {
      const rect = target.getBoundingClientRect();
      if (rect.bottom > innerHeight || rect.top < 0 || rect.right > innerWidth || rect.left < 0) {
        target.scrollIntoView({ block:'nearest', inline:'nearest', behavior:'instant' });
      }
    });
    const check = await read();
    if (check.view.page_fingerprint !== view.page_fingerprint || check.pager.url !== pager.url ||
        JSON.stringify(check.pager.next) !== JSON.stringify(nav) || !check.pager.nodes) return 'WORKBENCH_TARGET_UNVERIFIED';
    const live = await pager.nodes.evaluate(({target, table, scoped}, other) => {
      if (target !== other.target || table !== other.table || scoped !== other.scoped ||
          !target.isConnected || !table?.isConnected || !target.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
      const rect = target.getBoundingClientRect();
      const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
      return !!hit && target.contains(hit);
    }, check.pager.nodes);
    return live ? '' : 'WORKBENCH_TARGET_UNVERIFIED';
  });
}

// Bind the request and its outcome to one existing document. Do not dispatch a DOM click,
// follow a redirect, or let a second navigation stand in for the requested destination.
async function navigateBoundDocument(page, frame, source, destination, stopped, verify) {
  const session = await page.context().newCDPSession(page);
  let blocked = false, sent = false, ready = false;
  try {
    const { frameTree } = await session.send('Page.getFrameTree');
    const matching = [];
    const visit = tree => {
      if (tree.frame.url === source) matching.push(tree.frame.id);
      for (const child of tree.childFrames || []) visit(child);
    };
    visit(frameTree);
    const id = frame === page.mainFrame() ? frameTree.frame.id : matching.length === 1 && matching[0];
    if (!id) return 'WORKBENCH_TARGET_UNVERIFIED';
    session.on('Fetch.requestPaused', ({ requestId, request, frameId, responseHeaders, responseStatusCode }) => {
      const ours = frameId === id;
      const response = responseStatusCode !== undefined;
      const download = responseHeaders?.some(h => h.name.toLowerCase() === 'content-disposition' && /attachment/i.test(h.value));
      const deny = ours && (!ready || (!response && sent) || download || request.method !== 'GET' ||
        request.url !== destination || !!stopped());
      if (deny) blocked = true;
      if (ours && !response) sent = true;
      void session.send(deny ? 'Fetch.failRequest' : 'Fetch.continueRequest',
        deny ? { requestId, errorReason: 'BlockedByClient' } : { requestId }).catch(() => {});
    });
    await session.send('Fetch.enable', { patterns: ['Request','Response'].map(requestStage => ({
      resourceType: 'Document', requestStage,
    })) });
    const issue = await verify() || stopped();
    if (issue) return issue;
    if (blocked || frame.url() !== source) return 'WORKBENCH_TARGET_UNVERIFIED';
    ready = true;
    const response = await frame.goto(destination, { waitUntil:'domcontentloaded', timeout:8000 });
    if (stopped()) return stopped();
    if (!sent || blocked || frame.url() !== destination) return 'COLLECTION_SCOPE_MISMATCH';
    return response?.ok() && response.url() === destination ? '' : 'NEXT_CLICK_FAILED';
  } catch {
    return stopped() || (blocked ? 'COLLECTION_SCOPE_MISMATCH' : 'NEXT_CLICK_FAILED');
  } finally {
    await session.detach().catch(() => {});
  }
}

// Compact JSON has one pair of brackets and one comma between adjacent rows.
function domBudget(args, now = () => performance.now()) {
  const cap = (value, hard) => value === undefined ? hard :
    Number.isSafeInteger(value) && value > 0 ? Math.min(value, hard) : 0;
  const bytes = cap(args.max_bytes, MAX_COLLECTION_BYTES);
  const deadline = now() + cap(args.timeout_ms, 270000);
  let used = 2;
  return {
    maxPages:cap(args.max_pages,200), maxRecords:cap(args.max_records,10000), bytes,
    remaining: () => Math.max(0, deadline - now()),
    expired: () => now() >= deadline,
    append(rows) {
      if (!rows.length) return true;
      used += Buffer.byteLength(JSON.stringify(rows),'utf8') - 2 + (used > 2 ? 1 : 0);
      return used < bytes;
    },
  };
}

async function collectPaginatedTable(page, args, allowedOrigins, signal) {
  if (Object.hasOwn(args, 'next_selector') || (Object.hasOwn(args, 'next_target') && !validTarget(args.next_target))) {
    return { error: 'WORKBENCH_TARGET_UNVERIFIED' };
  }
  const handles = new Set();
  try {
    return await collectObservedPages(page, args, allowedOrigins, signal, handles);
  } finally {
    for (const handle of handles) await handle.dispose().catch(() => {});
  }
}

async function collectObservedPages(page, args, allowedOrigins, signal, handles) {
  const frameId = String(args.frame_id || '').trim();
  const tableIndex = args.table_index;
  const requiredHeaders = Array.isArray(args.required_headers)
    ? args.required_headers.slice(0, 40).filter(h => typeof h === 'string' && h.length <= 120)
    : [];
  const nextTarget = args.next_target;
  const budget = domBudget(args);
  const { maxPages, maxRecords } = budget;
  if (!maxPages || !maxRecords || !budget.bytes) return {error:'DOM_LIMIT_PREDICTED'};
  const mode = args.mode ?? 'detail';
  const keyColumns = args.record_key ? [].concat(args.record_key) : [];
  const requested = mode === 'project' ? args.columns : [];
  if (!['page_total', 'count', 'detail', 'project'].includes(mode) ||
      !Array.isArray(requested) || requested.length > 40 || (mode === 'project' && !requested.length) ||
      keyColumns.length > 8 || [...requested, ...keyColumns].some(k => typeof k !== 'string' || !k || k.length > 120)) {
    return { error: 'TABLE_HEADERS_UNSUPPORTED' };
  }
  const projected = [...new Set([...requested, ...keyColumns])];
  const project = rows => mode === 'detail' ? rows : mode === 'count' ? [] :
    rows.map(row => Object.fromEntries(projected.map(k => [k, row[k]])));
  const records = [];
  const fingerprints = new Set();
  const keys = new Set();
  let rule;
  const target = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!target) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const mainUrl = page.url();
  const stopped = () => signal?.aborted ? 'COLLECTION_INTERRUPTED' :
    budget.expired() ? 'COLLECTION_TIMEOUT' :
    page.isClosed?.() || resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== target.frame ||
    target.frameId !== 'main' && page.url() !== mainUrl ? 'WORKBENCH_PAGE_CHANGED' : '';
  const read = async () => {
    const pager = { nextTarget, handles, rule, totalOnly: mode === 'page_total' };
    const view = await readVisibleTable(page, tableIndex, allowedOrigins, requiredHeaders, frameId, undefined, undefined, pager,
      args.record_layout, args.record_key);
    rule ||= pager.rule;
    return { view, pager };
  };
  let current;
  let first;
  let issue;
  const tally = {examined:0, matched:0, excluded:0};
  let parameter = '';
  let pages = 0;
  let captured = 0;
  let duplicates = 0;
  let missing = 0;

  let reason = '';
  while (pages < maxPages) {
    reason = stopped();
    if (reason) break;
    current ||= await read();
    const { view, pager } = current;
    const nav = pager.next;
    reason = stopped() || view.error;
    if (reason) {
      if (view.position) issue = {page:pages+1, position:view.position};
      break;
    }
    if (!view.columns?.length || (mode !== 'page_total' && projected.some(key => !view.columns.includes(key)))) {
      reason = 'TABLE_HEADERS_UNSUPPORTED';
      break;
    }
    const evidence = view.page_evidence;
    if (mode === 'page_total') {
      const expected = evidence?.total_rows ?? nav?.declared;
      if (nav?.ambiguous || !Number.isSafeInteger(expected) || expected < 0) return { error: 'FULL_SCOPE_UNVERIFIED' };
      return { ok: true, mode, frame_id:view.frame_id, records: [], pages_fetched: 1, columns: view.columns, source_url: view.source_url,
        coverage: { status: 'unknown', reason: 'FULL_SCOPE_UNVERIFIED', channel: 'visible_table',
          captured_rows: 0, captured_pages: 1, expected_rows: expected } };
    }
    // Never infer a page count from the first page size. The final page can
    // be short and some systems change page sizes as the query progresses.
    const declaredRows = evidence?.total_rows ?? nav?.declared ?? view.grid_total;
    if (!pages && (declaredRows >= maxRecords || nav?.declaredPages >= maxPages)) {
      return { error: 'DOM_LIMIT_PREDICTED', expected_pages: nav?.declaredPages, expected_rows: declaredRows };
    }
    if (!pages && view.virtual && args.record_key) {
      const grid = await collectVirtualGrid(page, args, allowedOrigins, view, maxPages, maxRecords, signal, budget);
      if (stopped()) return {error:stopped()};
      if (grid?.error) return grid;
      if (grid) return { ...grid, mode, frame_id:view.frame_id, records: project(grid.records), columns: mode === 'project' ? projected : grid.columns };
    }
    first ||= current;
    const initial = first.view.page_evidence;
    const expectedRows = initial?.total_rows ?? first.pager.next?.declared;
    if (nav?.numbered && nav.page !== pages + 1) {
      reason = 'COLLECTION_PAGE_GAP';
      break;
    }
    if (view.source_url !== first.view.source_url || nav?.table !== first.pager.next?.table) {
      reason = 'COLLECTION_SCOPE_MISMATCH';
      break;
    }
    if (JSON.stringify(first.view.columns) !== JSON.stringify(view.columns)) {
      reason = 'COLUMNS_CHANGED';
      break;
    }
    if (Boolean(initial) !== Boolean(evidence) || first.pager.next?.numbered && !nav?.numbered) {
      reason = 'COLLECTION_PAGE_EVIDENCE_LOST';
      break;
    }
    if (expectedRows !== (evidence?.total_rows ?? nav?.declared) ||
        nav?.declaredPages !== first.pager.next?.declaredPages) {
      reason = 'COLLECTION_SNAPSHOT_CHANGED';
      break;
    }
    const fingerprint = createHash('sha256').update(JSON.stringify(view.records)).digest('hex');
    if (fingerprints.has(fingerprint)) {
      reason = keyColumns.length ? 'COLLECTION_DUPLICATE_KEY' : 'REPEATED_PAGE';
      break;
    }
    fingerprints.add(fingerprint);
    const selected = view.records.slice(0, maxRecords - captured);
    const output = project(selected);
    if (!budget.append(output)) {
      reason = 'API_CAPTURE_LIMIT';
      break;
    }
    const pageKeys = new Set();
    if (keyColumns.length) {
      for (const row of selected) {
        const digest = domKey(row, keyColumns);
        if (!digest) {
          missing++;
          continue;
        }
        if (keys.has(digest) || pageKeys.has(digest)) duplicates++;
        else pageKeys.add(digest);
      }
    }
    if (duplicates || missing) {
      reason = duplicates ? 'COLLECTION_DUPLICATE_KEY' : 'COLLECTION_KEY_MISSING';
      break;
    }
    for (const key of pageKeys) keys.add(key);
    records.push(...output);
    pages++;
    captured += selected.length;
    if (args.record_layout) {
      for (const name of Object.keys(tally)) tally[name] += view.record_evidence[name];
    }
    if (view.virtual) { reason = 'VIRTUAL_VIEWPORT_ONLY'; break; }
    if (selected.length < view.records.length) { reason = 'ROW_LIMIT_REACHED'; break; }
    if (nav?.ambiguous) { reason = 'COLLECTION_NEXT_AMBIGUOUS'; break; }
    if (captured >= maxRecords) { reason = 'ROW_LIMIT_REACHED'; break; }
    if (pages >= maxPages) { reason = 'PAGE_LIMIT_REACHED'; break; }
    const declaredPages = first.pager.next?.declaredPages;
    if ((expectedRows != null && captured >= expectedRows) || (declaredPages != null && pages >= declaredPages)) {
      reason = nav?.hasNext || expectedRows != null && captured !== expectedRows || declaredPages !== undefined && pages !== declaredPages
        ? 'COLLECTION_TOTAL_CONFLICT' : '';
      break;
    }
    if (nav?.invalid) { reason = 'WORKBENCH_TARGET_UNVERIFIED'; break; }
    if (!nav?.hasNext) { reason = expectedRows != null || declaredPages != null ? 'PAGES_MISSING' : ''; break; }
    if (!selected.length) { reason = 'NO_PAGE_PROGRESS'; break; }
    if (!nav.href || nav.manual) { reason = 'REQUIRES_HUMAN_CONFIRMATION'; break; }
    if (!isWorkbenchUrlAllowed(nav.href, allowedOrigins) ||
        pageTransition(pager.url, nav.href, pages, parameter) === null) {
      reason = 'COLLECTION_SCOPE_MISMATCH';
      break;
    }
    reason = await advanceDocument(page, current, stopped, read);
    if (reason) break;
    for (const handle of handles) await handle.dispose().catch(() => {});
    handles.clear();

    const until = Date.now() + Math.min(budget.remaining(), 8000);
    current = null;
    while (Date.now() < until) {
      reason = stopped();
      if (reason) break;
      try {
        if (await target.frame.evaluate(() => [...document.querySelectorAll(
          '.el-loading-mask,.ant-spin-spinning,.ivu-spin-show-text,[aria-busy="true"]',
        )].some(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'))) {
          await page.waitForTimeout(120);
          continue;
        }
        const probe = await read();
        if (probe.view.error) {
          if (args.record_layout || ['TABLE_ROWS_UNSUPPORTED','TABLE_HEADERS_UNSUPPORTED','COLLECTION_DUPLICATE_KEY',
            'COLLECTION_KEY_MISSING','TABLE_READ_LIMIT','AMBIGUOUS_TABLE'].includes(probe.view.error)) {
            reason = probe.view.error;
            if (probe.view.position) issue = {page:pages+1, position:probe.view.position};
            break;
          }
          await page.waitForTimeout(120);
          continue;
        }
        if (probe.pager.url !== nav.href) { reason = 'COLLECTION_SCOPE_MISMATCH'; break; }
        if (!probe.view.error && probe.view.records.length && probe.pager.next?.numbered &&
            probe.pager.next.page !== nav.page) {
          const seenOnPage = new Set();
          const changed = JSON.stringify(probe.view.records) !== JSON.stringify(view.records);
          const fresh = !keyColumns.length || probe.view.records.every(row => {
            const digest = domKey(row, keyColumns);
            if (!digest) {
              reason = 'COLLECTION_KEY_MISSING';
              return false;
            }
            if (keys.has(digest) || seenOnPage.has(digest)) {
              if (changed) reason = 'COLLECTION_DUPLICATE_KEY';
              return false;
            }
            seenOnPage.add(digest);
            return true;
          });
          if (reason) break;
          if (fresh && changed) {
            current = probe;
            break;
          }
        }
        if (probe.pager.nodes) {
          handles.delete(probe.pager.nodes);
          await probe.pager.nodes.dispose().catch(() => {});
        }
      } catch { /* A full document navigation can detach the old execution context. */ }
      await page.waitForTimeout(120);
    }
    if (!current) { reason ||= stopped() || 'NO_PAGE_PROGRESS'; break; }
    const nextParam = pageTransition(pager.url, current.pager.url, pages, parameter);
    if (nextParam === null || (current.pager.url !== pager.url && !nav.numbered && current.pager.url !== nav.href)) {
      reason = 'COLLECTION_SCOPE_MISMATCH';
      break;
    }
    parameter = nextParam;
  }

  reason ||= stopped();
  if (!pages) return { error: reason || 'COLLECTION_PAGE_EVIDENCE_LOST', ...(issue && {issue}) };
  const expected = first.view.page_evidence?.total_rows ?? first.pager.next?.declared;
  return {
    ok: true, mode, records, columns: mode === 'project' ? projected : first.view.columns,
    source_url: first.view.source_url, frame_id:first.view.frame_id, pages_fetched: pages,
    ...(args.record_layout ? {record_evidence:tally} : {}),
    ...(issue && {issue}),
    coverage: {
      ...(reason ? {status:'partial', reason} : classifyObservedCoverage(captured, expected, reason)),
      channel: parameter ? 'url_pagination' : 'ui_pagination',
      captured_pages: pages, captured_rows: captured,
      ...(keyColumns.length ? { distinct_keys: keys.size, missing_keys: missing, duplicate_keys: duplicates } : {}),
      ...(expected != null ? { expected_rows: expected } : {}),
    },
  };
}

async function captureScopedScreenshotData(page, args, allowedOrigins) {
  const mainUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(mainUrl, allowedOrigins)) {
    return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }
  const frames = new Map(page.frames().map(frame => [frame, frame.url()]));
  if ([...frames.values()].some(url => url !== 'about:blank' && !isWorkbenchUrlAllowed(url, allowedOrigins))) {
    return { error: 'WORKBENCH_SCREENSHOT_OUTSIDE_SCOPE' };
  }
  let moved = false;
  const changed = () => { moved = true; };
  const stale = () => moved || page.isClosed() || page.url() !== mainUrl ||
    page.frames().length !== frames.size || page.frames().some(frame => frames.get(frame) !== frame.url());
  const events = ['frameattached', 'framedetached', 'framenavigated'];
  for (const event of events) page.on(event, changed);
  try {
    const fullPage = Boolean(args.full_page);
    const size = await page.evaluate(full => {
      const root = document.documentElement;
      return {
        width: full ? Math.max(root.scrollWidth, document.body?.scrollWidth || 0, innerWidth) : innerWidth,
        height: full ? Math.max(root.scrollHeight, document.body?.scrollHeight || 0, innerHeight) : innerHeight,
        scale: Math.max(devicePixelRatio, 1),
      };
    }, fullPage);
    if (![size.width, size.height, size.scale].every(v => Number.isFinite(v) && v > 0) ||
        size.width * size.height * size.scale ** 2 > 16_000_000 ||
        Math.max(size.width, size.height) * size.scale > 16384) {
      return { error: 'SCREENSHOT_TOO_LARGE' };
    }
    if (stale()) return { error: 'WORKBENCH_PAGE_CHANGED' };
    const mask = [...frames.keys()].map(frame => frame.locator(
      'input[type=password], input[autocomplete*="password"], input[autocomplete*="one-time-code"], input[autocomplete*="cc-csc"]',
    ));
    const buf = await page.screenshot({
      type: 'jpeg', quality: 75, fullPage, scale: 'css', mask, maskColor: '#333333',
      ...(fullPage && { clip: { x: 0, y: 0, width: size.width, height: size.height } }),
    });
    if (!buf || buf.length > 4 * 1024 * 1024) return { error: 'SCREENSHOT_TOO_LARGE' };
    const title = await page.title();
    if (stale()) return { error: 'WORKBENCH_PAGE_CHANGED' };
    return {
      ok: true,
      data_url: `data:image/jpeg;base64,${buf.toString('base64')}`,
      url: `${new URL(mainUrl).origin}${new URL(mainUrl).pathname}`,
      title,
    };
  } finally {
    for (const event of events) page.off(event, changed);
  }
}

async function navigateMenu(page, networkRing, targetKey, allowedOrigins, options = {}) {
  const rawLabel = String(options?.label || '').trim();
  if (!rawLabel || rawLabel.length > 120) {
    return { ok: false, error: 'INVALID_MENU_LABEL' };
  }
  const normalize = value => String(value || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const targetNorm = normalize(rawLabel);
  if (Array.isArray(options?.allowed_labels) && options.allowed_labels.length > 0) {
    const allowedSet = new Set(options.allowed_labels.map(normalize).filter(Boolean));
    if (!allowedSet.has(targetNorm)) {
      return { ok: false, error: 'UNREQUESTED_MENU_TARGET' };
    }
  }
  if (HIGH_RISK_ACTION_RE.test(rawLabel) || MENU_UNSAFE_ACTION_RE.test(rawLabel)) {
    return { ok: false, error: 'UNSAFE_ACTION_TARGET' };
  }
  const beforeUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(beforeUrl, allowedOrigins)) {
    return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  }
  const expectedParent = normalize(options?.expected_parent || '');
  const navStartSeq = networkRing ? networkRing.getSeq() : 0;

  const probe = await page.evaluate(({ labelNorm, parentNorm, unsafeSource, highRiskSource, secretSource }) => {
    const unsafeRe = new RegExp(unsafeSource, 'i');
    const highRiskRe = new RegExp(highRiskSource, 'i');
    const secretRe = new RegExp(secretSource, 'i');
    const piiLabelRe = /(?:\d{6,}|@|https?:\/\/)/i;
    const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
    const menuContainerSelector = [
      'nav', 'aside', '[role="navigation"]', '[role="menu"]', '[role="menubar"]', '[role="tree"]', '[role="tablist"]',
      '.el-menu', '.ant-menu', '.v-navigation-drawer', '.sidebar', '.side-menu', '.layout-sider', '.menu-wrapper',
    ].join(',');
    const forbiddenContainerSelector = 'form, [role="dialog"], [role="alertdialog"], .el-dialog, .ant-modal';
    const candidateSelector = [
      'a', 'button', '[role="menuitem"]', '[role="treeitem"]', '[role="tab"]',
      'li', '.el-menu-item', '.el-submenu__title', '.el-sub-menu__title',
      '.ant-menu-item', '.ant-menu-submenu-title',
    ].join(',');
    const containers = [...document.querySelectorAll(menuContainerSelector)];
    const seen = new Set();
    const matches = [];
    const availableSet = new Set();
    const availableMenus = [];
    for (const container of containers) {
      const nodes = [container, ...container.querySelectorAll(candidateSelector)];
      for (const el of nodes) {
        if (seen.has(el)) continue;
        seen.add(el);
        if (el.closest(forbiddenContainerSelector)) continue;
        const tag = el.tagName.toLowerCase();
        if (tag === 'input' || (tag === 'button' && String(el.getAttribute('type') || '').toLowerCase() === 'submit')) {
          continue;
        }
        const rect = el.getBoundingClientRect();
        if (!rect || rect.width < 8 || rect.height < 8) continue;
        const style = getComputedStyle(el);
        if (style.visibility !== 'visible' || style.display === 'none' || Number(style.opacity) === 0) continue;
        const directText = (el.getAttribute('aria-label') || el.innerText || el.textContent || '').trim();
        const firstLine = directText.split('\n').map(s => s.trim()).filter(Boolean)[0] || '';
        // Collect sanitized visible leaf menu labels as read-only fallback hints for bounded navigation repair.
        if (
          el !== container
          && availableMenus.length < 30
          && !el.disabled
          && el.getAttribute('aria-disabled') !== 'true'
          && firstLine
          && firstLine.length <= 40
          && !unsafeRe.test(firstLine)
          && !highRiskRe.test(firstLine)
          && !secretRe.test(firstLine)
          && !piiLabelRe.test(firstLine)
          && !el.querySelector(candidateSelector)
        ) {
          const availNorm = norm(firstLine);
          if (availNorm && !availableSet.has(availNorm)) {
            availableSet.add(availNorm);
            availableMenus.push(firstLine);
          }
        }
        const textNorm = norm(directText);
        const lineNorm = norm(firstLine);
        if (textNorm !== labelNorm && lineNorm !== labelNorm) continue;
        // Prefer the innermost clickable leaf when a parent <li> wraps a title element with identical text.
        const hasMatchingDescendant = [...el.querySelectorAll(candidateSelector)].some(child => {
          if (child === el) return false;
          const childText = norm(child.getAttribute('aria-label') || child.innerText || child.textContent || '');
          return childText === labelNorm;
        });
        if (hasMatchingDescendant) continue;
        if (unsafeRe.test(directText)) {
          return { error: 'UNSAFE_ACTION_TARGET' };
        }
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;
        if (cx >= 0 && cy >= 0 && cx <= window.innerWidth && cy <= window.innerHeight) {
          const hit = document.elementFromPoint(cx, cy);
          if (hit && !el.contains(hit) && !hit.contains(el)) {
            continue;
          }
        }
        const parentText = norm(el.closest('li, .el-submenu, .el-sub-menu, .ant-menu-submenu, [role="menu"]')?.innerText || '');
        matches.push({
          el,
          cx,
          cy,
          text: firstLine || directText.slice(0, 80),
          expanded: el.getAttribute('aria-expanded') || '',
          parentMatches: Boolean(parentNorm && parentText.includes(parentNorm)),
          tag,
        });
      }
    }
    if (!matches.length) {
      return { error: 'NOT_A_NAVIGATION_MENU', availableMenus };
    }
    let filtered = matches;
    if (filtered.length > 1 && parentNorm) {
      const byParent = filtered.filter(item => item.parentMatches);
      if (byParent.length) filtered = byParent;
    }
    if (filtered.length > 1) {
      return { error: 'AMBIGUOUS_MENU_TARGET', candidates: filtered.slice(0, 6).map(m => m.text) };
    }
    const chosen = filtered[0];
    if (typeof chosen.el.scrollIntoView === 'function') {
      chosen.el.scrollIntoView({ block: 'center', inline: 'nearest' });
    }
    const finalRect = chosen.el.getBoundingClientRect();
    const cx = finalRect.left + finalRect.width / 2;
    const cy = finalRect.top + finalRect.height / 2;
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) {
      return { error: 'NOT_A_NAVIGATION_MENU', availableMenus };
    }
    const finalHit = document.elementFromPoint(cx, cy);
    if (finalHit && !chosen.el.contains(finalHit) && !finalHit.contains(chosen.el)) {
      return { error: 'NOT_A_NAVIGATION_MENU', availableMenus };
    }
    const beforeHeading = (document.querySelector('h1, h2, .el-breadcrumb, .ant-breadcrumb')?.innerText || '').slice(0, 200);
    return { ok: true, chosen: { cx, cy, text: chosen.text, expanded: chosen.expanded, tag: chosen.tag }, beforeHeading };
  }, {
    labelNorm: targetNorm,
    parentNorm: expectedParent,
    unsafeSource: MENU_UNSAFE_ACTION_RE.source,
    highRiskSource: HIGH_RISK_ACTION_RE.source,
    secretSource: SECRET_FIELD_RE.source,
  });

  if (!probe || probe.error) {
    return {
      ok: false,
      error: probe?.error || 'NOT_A_NAVIGATION_MENU',
      ...(probe?.candidates ? { candidates: probe.candidates } : {}),
      ...(Array.isArray(probe?.availableMenus) && probe.availableMenus.length
        ? { available_menus: probe.availableMenus }
        : {}),
    };
  }

  await page.mouse.click(probe.chosen.cx, probe.chosen.cy);

  const expectListApi = options?.expect_list_api === true;
  const hasPaginatedListApi = (apis) => apis.some(
    a => String(a?.method || 'GET').toUpperCase() === 'GET'
      && Boolean(a?.itemsPath)
      && (Boolean(a?.detectedPageParam) || Number(a?.totalCount || 0) > 0),
  );
  const deadline = Date.now() + 4500;
  let effect = null;
  let listApiWaitDeadline = 0;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 250));
    const currentUrl = String(page.url?.() || '');
    if (!isWorkbenchUrlAllowed(currentUrl, allowedOrigins)) {
      return { ok: false, error: 'OUT_OF_SCOPE_NAVIGATION', unsafe_effect: true, url: currentUrl };
    }
    const writeReqs = networkRing ? networkRing.listWriteRequestsSince(targetKey, navStartSeq) : [];
    if (writeReqs.length > 0) {
      return {
        ok: false,
        error: 'UNSAFE_WRITE_REQUEST_DETECTED',
        unsafe_effect: true,
        methods: [...new Set(writeReqs.map(item => item.method))],
      };
    }
    const newListApis = networkRing ? networkRing.listNewListApisSince(targetKey, navStartSeq) : [];
    const postState = await page.evaluate(({ labelNorm }) => {
      const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const heading = (document.querySelector('h1, h2, .el-breadcrumb, .ant-breadcrumb')?.innerText || '').slice(0, 200);
      const expanded = [...document.querySelectorAll('[aria-expanded="true"]')].some(el =>
        norm(el.innerText || el.textContent || '').includes(labelNorm),
      );
      return { heading, expanded };
    }, { labelNorm: targetNorm });
    if (currentUrl !== beforeUrl || newListApis.length > 0 || postState.expanded || postState.heading !== probe.beforeHeading) {
      effect = {
        urlChanged: currentUrl !== beforeUrl,
        newListApiCount: newListApis.length,
        expanded: postState.expanded,
        headingChanged: postState.heading !== probe.beforeHeading,
      };
      if (expectListApi && !hasPaginatedListApi(newListApis)) {
        if (!listApiWaitDeadline) {
          listApiWaitDeadline = Math.min(deadline, Date.now() + 2200);
        }
        if (Date.now() < listApiWaitDeadline) {
          continue;
        }
        break;
      }
      // Wait briefly for SPA list API responses to settle after route/menu activation.
      await new Promise(resolve => setTimeout(resolve, expectListApi ? 400 : 600));
      break;
    }
  }

  const finalUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(finalUrl, allowedOrigins)) {
    return { ok: false, error: 'OUT_OF_SCOPE_NAVIGATION', unsafe_effect: true, url: finalUrl };
  }
  const finalWrites = networkRing ? networkRing.listWriteRequestsSince(targetKey, navStartSeq) : [];
  if (finalWrites.length > 0) {
    return {
      ok: false,
      error: 'UNSAFE_WRITE_REQUEST_DETECTED',
      unsafe_effect: true,
      methods: [...new Set(finalWrites.map(item => item.method))],
    };
  }
  if (!effect) {
    return { ok: false, error: 'NAVIGATION_NO_EFFECT', url: finalUrl, nav_start_seq: navStartSeq };
  }
  return {
    ok: true,
    navigated: true,
    url: finalUrl,
    nav_start_seq: navStartSeq,
    effect,
    new_apis: networkRing ? networkRing.listNewListApisSince(targetKey, navStartSeq) : [],
  };
}

async function reloadCurrentPage(page, networkRing, targetKey, allowedOrigins, args = {}) {
  const beforeUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(beforeUrl, allowedOrigins)) {
    return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE', url: beforeUrl };
  }
  const navStartSeq = networkRing ? networkRing.getSeq() : 0;
  try {
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 20000 });
  } catch (error) {
    return {
      ok: false,
      error: error?.name === 'TimeoutError' ? 'RELOAD_TIMEOUT' : 'RELOAD_FAILED',
      url: String(page.url?.() || beforeUrl),
      nav_start_seq: navStartSeq,
    };
  }
  const waitBudgetMs = Math.max(800, Math.min(8000, Number(args.wait_ms) || 4500));
  const deadline = Date.now() + waitBudgetMs;
  let newListApis = [];
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 250));
    const writes = networkRing ? networkRing.listWriteRequestsSince(targetKey, navStartSeq) : [];
    if (writes.length > 0) {
      return {
        ok: false,
        error: 'UNSAFE_WRITE_REQUEST_DETECTED',
        unsafe_effect: true,
        methods: [...new Set(writes.map(item => item.method))],
      };
    }
    newListApis = networkRing ? networkRing.listNewListApisSince(targetKey, navStartSeq) : [];
    if (newListApis.length > 0) {
      await new Promise(resolve => setTimeout(resolve, 400));
      break;
    }
  }
  const finalUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(finalUrl, allowedOrigins)) {
    return { ok: false, error: 'OUT_OF_SCOPE_NAVIGATION', unsafe_effect: true, url: finalUrl };
  }
  return {
    ok: true,
    reloaded: true,
    url: finalUrl,
    nav_start_seq: navStartSeq,
    new_list_apis: newListApis.length,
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

async function followVisibleLink(page, rawUrl, allowedOrigins, acceptCurrent = false) {
  if (typeof rawUrl !== 'string' || !rawUrl || rawUrl.length > 2048) return { error: 'INVALID_LINK' };
  const source = page.url();
  const url = new URL(rawUrl, source);
  if ([...url.searchParams.keys()].some(key => SECRET_JSON_KEY_RE.test(key))) return { error: 'LINK_REQUIRES_MANUAL_ACTION' };
  if (!isWorkbenchUrlAllowed(source, allowedOrigins) || !isWorkbenchUrlAllowed(url.href, allowedOrigins)
      || url.origin !== new URL(source).origin) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  if (url.href === source) return acceptCurrent ? { ok: true, already_at_destination: true } : { error: 'NO_PAGE_PROGRESS' };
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
      const response = await page.goto(url.href, { waitUntil: 'domcontentloaded', timeout: 20000 });
      if (response && !response.ok()) return { error: 'WORKBENCH_NAVIGATION_FAILED' };
    } catch (error) {
      if (blockedRedirect) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
      throw error;
    }
  } finally {
    await session.detach().catch(() => {});
  }
  if (!isWorkbenchUrlAllowed(page.url(), allowedOrigins)) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  if (page.url() === source) return { error: 'NO_PAGE_PROGRESS' };
  return page.url() === url.href ? { ok: true } : { error: 'WORKBENCH_PAGE_MISMATCH' };
}

function readControlMetadata(el, { enter }) {
  if (!el) return null;
  const tag = el.tagName.toLowerCase();
  const ownType = String(el.getAttribute('type') || '').trim().toLowerCase();
  const inForm = Boolean(el.form || el.closest('form'));
  return {
    origin: el.ownerDocument.location.origin,
    tag,
    type: ['button','input'].includes(tag) ? el.type : ownType,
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
  const typeVal = String(meta.type || '').trim().toLowerCase();
  const tagVal = String(meta.tag || '').trim().toLowerCase();
  if (tagVal === 'input' && ['submit','image'].includes(typeVal)) return true;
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

const VOLATILE_COOKIE_NAME_RE = /^(?:sidebarStatus|sidebar_status|size|theme|lang|language|locale|i18next|next-i18next|django_language|_ga(?:_.*)?|_gid|_gat.*|hm_lvt_.*|hm_lpvt_.*|__utm[a-z])$/i;
const SESSION_IDENTITY_KEY_RE = /(?:token|auth|jwt|ticket|session[_-]?id|jsessionid|\bsid\b|user(?:info|name|id|data|profile)?|account|tenant|org[_-]?id|login|identity|principal|credential|csrf|xsrf)/i;
const VOLATILE_STORAGE_KEY_RE = /^(?:sessionObj|sidebarStatus|sidebar_status|visitedViews|cachedViews|tagsView|tags_view|activeMenu|active_menu|defaultOpeneds|openKeys|selectedKeys|topNav|lastRoute|last_route|currentRoute|routeHistory|routerHistory|tabList|tabs|navState|menuState|menuCollapsed|collapsed|collapse|firstLogin|first_login|theme|layout|layoutSetting|layout-setting|settings|size|lang|language|locale|i18n|i18next|tableColumns|table_columns|pageSize|page_size|pagination|scrollPos|scroll_pos|searchParams|filterState|recent|history|lastVisit|lastActive|heartbeat|loglevel|debug|__.*__|hm_.*|_ga.*)$/i;
const VOLATILE_STORAGE_FRAGMENT_RE = /(?:sidebar|visited[_-]?views|cached[_-]?views|tags[_-]?view|active[_-]?menu|open[_-]?keys|selected[_-]?keys|layout[_-]?setting|first[_-]?login|scroll[_-]?pos|page[_-]?size|table[_-]?columns|loglevel)/i;

function compareCodePoints(left, right) {
  return left < right ? -1 : (left > right ? 1 : 0);
}

function isIdentityCookie(cookie) {
  const name = String(cookie?.name || '').trim();
  if (!name) return false;
  return !VOLATILE_COOKIE_NAME_RE.test(name);
}

function isIdentityStorageEntry(key, isLocalStorage) {
  const name = String(key || '').trim();
  if (!name) return false;
  if (VOLATILE_STORAGE_KEY_RE.test(name)) return false;
  if (!isLocalStorage) {
    return SESSION_IDENTITY_KEY_RE.test(name);
  }
  if (VOLATILE_STORAGE_FRAGMENT_RE.test(name) && !SESSION_IDENTITY_KEY_RE.test(name)) {
    return false;
  }
  return true;
}

function sanitizeIdentityDiagKey(rawKey) {
  const text = String(rawKey || '').trim();
  if (!text || text.length > 40 || /[\s=]/.test(text) || /[a-f0-9]{24,}/i.test(text) || /^eyJ[A-Za-z0-9_-]+/.test(text)) {
    return '[redacted]';
  }
  const cleaned = text.replace(/[^A-Za-z0-9_.\-:]/g, '').slice(0, 40);
  return cleaned || '[redacted]';
}

function diffKeyHashes(prevMap, nextMap) {
  const changed = [];
  const allKeys = new Set([...prevMap.keys(), ...nextMap.keys()]);
  for (const key of [...allKeys].sort(compareCodePoints)) {
    const prevEntry = prevMap.get(key);
    const nextEntry = nextMap.get(key);
    if (prevEntry?.digest !== nextEntry?.digest) {
      const label = nextEntry?.label || prevEntry?.label || key;
      changed.push(sanitizeIdentityDiagKey(label));
      if (changed.length >= 4) break;
    }
  }
  return changed;
}

// Keep raw cookie and storage values inside the local browser adapter. This is a change
// detector, not an assertion of a person's identity or an authorization grant.
function createIdentityGuard(pages, directory = '', tab = '') {
  const baseline = new Map();
  const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
  let invalid = false;
  let lastFailure = null;

  async function capturePageState(page, origin) {
    let lastErr = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      let cdp = null;
      try {
        cdp = await page.context().newCDPSession(page);
        const { cookies = [] } = await cdp.send('Network.getCookies', { urls: [origin + '/', page.url()] });
        const filteredCookies = cookies
          .filter(isIdentityCookie)
          .map(c => [c.domain, c.path, c.name, c.value])
          .sort((a, b) => compareCodePoints(JSON.stringify(a), JSON.stringify(b)));
        const cookieMap = new Map();
        for (const [domain, cookiePath, name, value] of filteredCookies) {
          cookieMap.set(JSON.stringify([domain, cookiePath, name]), {
            label: String(name),
            digest: hash([domain, cookiePath, name, value]),
          });
        }

        const storageBuckets = {};
        for (const isLocalStorage of [true, false]) {
          const { entries = [] } = await cdp.send('DOMStorage.getDOMStorageItems', {
            storageId: { securityOrigin: origin, isLocalStorage },
          });
          const filtered = entries
            .filter(entry => Array.isArray(entry) && isIdentityStorageEntry(entry[0], isLocalStorage))
            .sort((a, b) => compareCodePoints(String(a[0]), String(b[0])));
          const bucketMap = new Map();
          for (const [k, v] of filtered) {
            const keyStr = String(k);
            bucketMap.set(keyStr, { label: keyStr, digest: hash([keyStr, String(v ?? '')]) });
          }
          storageBuckets[isLocalStorage ? 'local' : 'session'] = {
            entries: filtered,
            keyHashes: bucketMap,
            digest: hash(filtered),
          };
        }

        const values = [filteredCookies, storageBuckets.local.entries, storageBuckets.session.entries];
        return {
          fingerprint: hash(values),
          cookiesDigest: hash(filteredCookies),
          localDigest: storageBuckets.local.digest,
          sessionDigest: storageBuckets.session.digest,
          cookieMap,
          localMap: storageBuckets.local.keyHashes,
          sessionMap: storageBuckets.session.keyHashes,
        };
      } catch (err) {
        lastErr = err;
        if (attempt === 0) {
          await new Promise(resolve => setTimeout(resolve, 150));
        }
      } finally {
        if (cdp) await cdp.detach().catch(() => {});
      }
    }
    throw lastErr || new Error('CDP_IDENTITY_CAPTURE_FAILED');
  }

  const guard = async () => {
    if (invalid) return false;
    try {
      for (const [index, page] of pages.entries()) {
        const origin = new URL(page.url()).origin;
        if (origin === 'null') {
          lastFailure = { reason: 'invalid_origin' };
          throw Error();
        }
        let state;
        try {
          state = await capturePageState(page, origin);
        } catch {
          lastFailure = { reason: 'cdp_error' };
          throw Error();
        }
        const key = hash([tab, index, origin]);
        if (directory && !baseline.has(key)) {
          const file = path.join(directory, '.identity-' + key);
          try {
            fs.writeFileSync(file, state.fingerprint, { flag: 'wx', mode: 0o600 });
          } catch (error) {
            if (error.code !== 'EEXIST' || fs.lstatSync(file).isSymbolicLink()
              || fs.statSync(file).size !== 64 || fs.readFileSync(file, 'utf8') !== state.fingerprint) {
              lastFailure = { reason: 'disk_baseline_mismatch' };
              throw Error();
            }
          }
        }
        const prev = baseline.get(key);
        if (prev && prev.fingerprint !== state.fingerprint) {
          const reasons = [];
          const changedKeys = [];
          if (prev.cookiesDigest !== state.cookiesDigest) {
            reasons.push('cookie_changed');
            changedKeys.push(...diffKeyHashes(prev.cookieMap, state.cookieMap));
          }
          if (prev.localDigest !== state.localDigest) {
            reasons.push('localStorage_changed');
            changedKeys.push(...diffKeyHashes(prev.localMap, state.localMap));
          }
          if (prev.sessionDigest !== state.sessionDigest) {
            reasons.push('sessionStorage_changed');
            changedKeys.push(...diffKeyHashes(prev.sessionMap, state.sessionMap));
          }
          lastFailure = {
            reason: reasons.length === 1 ? reasons[0] : (reasons.length > 1 ? 'multiple_changed' : 'fingerprint_changed'),
            changed_keys: [...new Set(changedKeys)].slice(0, 4),
          };
          throw Error();
        }
        baseline.set(key, state);
      }
      return !invalid;
    } catch {
      invalid = true;
      return false;
    }
  };
  guard.getLastFailure = () => lastFailure;
  return guard;
}

function identityError(id, failure = null) {
  const payload = { error: 'WORKBENCH_IDENTITY_CHANGED' };
  if (failure && typeof failure.reason === 'string' && failure.reason) {
    payload.reason = failure.reason;
  }
  if (failure && Array.isArray(failure.changed_keys) && failure.changed_keys.length > 0) {
    payload.changed_keys = failure.changed_keys.slice(0, 4);
  }
  return { jsonrpc: '2.0', id, result: { isError: true,
    content: [{ type: 'text', text: JSON.stringify(payload) }] } };
}

class JsonLineStdioTransport {
  constructor(runtimeHooks = null) {
    this.onclose = undefined;
    this.onerror = undefined;
    this.onmessage = undefined;
    this._readline = undefined;
    this._hooks = runtimeHooks;
    this._identityChecks = new Set();
    this._scopeCheckedCalls = new Set();
    this._navigationTargets = new Map();
    this._actionBeforeState = new Map();
    this._paginationCalls = new Map();
  }

  async _handleMessage(message) {
    if (message.method === 'notifications/cancelled') {
      const controller = this._paginationCalls.get(message.params?.requestId);
      if (controller) {
        controller.abort();
        return;
      }
    }
    if (message.method !== 'tools/call' || message.params?.name !== 'workbench_collect_paginated_table') {
      return this._dispatch(message);
    }
    if (this._paginationCalls.size) {
      return this.send({ jsonrpc: '2.0', id: message.id,
        result: { content: [{ type: 'text', text: JSON.stringify({ error: 'DATASET_BUSY' }) }], isError: true } });
    }
    const controller = new AbortController();
    this._paginationCalls.set(message.id, controller);
    try {
      return await this._dispatch(message, controller.signal);
    } finally {
      this._paginationCalls.delete(message.id);
    }
  }

  async _dispatch(message, signal) {
    if (message.method === 'tools/call' && message.params?.name === 'browser_run_code') {
      message.params.name = 'browser_run_code_unsafe';
    }
    const blockedResponse = blockedToolResponse(message);
    if (blockedResponse) {
      await this.send(blockedResponse);
      return;
    }
    if (message.method === 'tools/call' && this._hooks) {
      if (this._hooks.checkIdentity) {
        if (!await this._hooks.checkIdentity()) {
          return this.send(identityError(message.id, this._hooks.checkIdentity.getLastFailure?.()));
        }
        this._identityChecks.add(message.id);
      }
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
        const customResp = await this._hooks.handleCustomTool(message, signal);
        if (customResp) {
          await this.send(customResp);
          return;
        }
      }
      if (this._hooks.canReadPage && message.id != null) this._scopeCheckedCalls.add(message.id);
      if (this._hooks.canReadPage && message.id != null && toolName === 'browser_navigate') {
        this._navigationTargets.set(message.id, new URL(args.url).href);
      }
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
    this._readline.on('close', () => {
      this._stopPagination();
      this.onclose?.();
    });
  }

  async send(message) {
    const destination = this._navigationTargets.get(message.id);
    this._navigationTargets.delete(message.id);
    if (this._scopeCheckedCalls.delete(message.id) && !this._hooks.canReadPage()) {
      this._actionBeforeState.delete(message.id);
      message = this._outsideScope(message.id);
    } else if (destination && !message?.result?.isError && this._hooks.getActivePage?.()?.url() !== destination) {
      this._actionBeforeState.delete(message.id);
      message = {
        jsonrpc: '2.0', id: message.id,
        result: { content: [{ type: 'text', text: 'WORKBENCH_PAGE_MISMATCH: The browser did not reach the requested address.' }], isError: true },
      };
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
    if (this._identityChecks.delete(message.id) && !await this._hooks.checkIdentity()) {
      let alreadyUnsafeEffect = false;
      if (message?.result?.isError && Array.isArray(message.result.content)) {
        const textPayload = message.result.content.map(item => String(item?.text || '')).join('').trim();
        try {
          alreadyUnsafeEffect = JSON.parse(textPayload)?.unsafe_effect === true;
        } catch {
          alreadyUnsafeEffect = false;
        }
      }
      if (!alreadyUnsafeEffect) {
        message = identityError(message.id, this._hooks.checkIdentity.getLastFailure?.());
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

  _stopPagination() {
    for (const controller of this._paginationCalls.values()) controller.abort();
  }

  async close() {
    this._stopPagination();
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
    const checkIdentity = scopedWorkbench && createIdentityGuard(
      [...allowedPagesById.values()], process.env.WORKBENCH_IDENTITY_DIR, process.env.PLAYWRIGHT_MCP_SESSION_ID,
    );
    if (checkIdentity) await checkIdentity();
    const transportHooks = workbenchMode
      ? {
          ...(scopedWorkbench && {
            checkIdentity,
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
          handleCustomTool: async (message, signal) => {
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
                data = await collectPaginatedTable(selectedPage, args, allowedOrigins, {
                  get aborted() { return signal?.aborted || (allowedPagesById.get(activeTargetId) || page) !== selectedPage; },
                });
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
            if (scopedWorkbench && toolName === 'workbench_navigate_menu') {
              let data;
              try {
                data = await navigateMenu(selectedPage, networkRing, activeTargetId, allowedOrigins, args);
              } catch {
                data = { ok: false, error: 'MENU_NAVIGATION_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: data.ok !== true },
              };
            }
            if (scopedWorkbench && (toolName === 'workbench_follow_visible_link' || toolName === 'workbench_list_visible_links')) {
              let data;
              try {
                data = toolName === 'workbench_follow_visible_link'
                  ? await followVisibleLink(selectedPage, args.url, allowedOrigins, args.accept_current === true)
                  : await listVisibleLinks(selectedPage, args.query);
              } catch {
                data = { error: 'LINK_NAVIGATION_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (toolName === 'workbench_reload_current_page') {
              if (!scopedWorkbench || currentPolicy === 'read_only') {
                return {
                  jsonrpc: '2.0', id: message.id,
                  result: { content: [{ type: 'text', text: JSON.stringify({ ok: false, error: 'READ_ONLY_POLICY_BLOCKED' }) }], isError: true },
                };
              }
              const data = await reloadCurrentPage(selectedPage, networkRing, activeTargetId, allowedOrigins, args);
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
                data = args.total_only === true
                  ? await collectPaginatedTable(selectedPage, {
                    mode: 'page_total', required_headers: requiredHeaders, table_index: args.table_index, frame_id: args.frame_id,
                    record_layout: args.record_layout,
                  }, allowedOrigins, signal)
                  : await readVisibleTable(
                    selectedPage, args.table_index, allowedOrigins, requiredHeaders, args.frame_id || '',
                    args.expected_url, args.expected_row, undefined, args.record_layout, args.record_key,
                  );
              } catch {
                data = { error: 'WORKBENCH_TABLE_READ_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: Boolean(data.error) },
              };
            }
            if (toolName === 'workbench_list_apis') {
              if (scopedWorkbench && args.expected_url !== undefined) {
                const expected = args.expected_url;
                const valid = isWorkbenchUrlAllowed(expected, allowedOrigins) && selectedPage.url() === expected;
                const apis = valid ? networkRing.exactResponses(activeTargetId, expected, args.keyword) : [];
                return { jsonrpc: '2.0', id: message.id, result: {
                  content: [{type:'text', text:JSON.stringify(valid ? {apis} : {error:'WORKBENCH_PAGE_MISMATCH'})}],
                  isError: !valid,
                } };
              }
              const sinceSeq = Number.isInteger(args.since_seq) && args.since_seq > 0 ? args.since_seq : 0;
              const apis = scopedWorkbench
                ? await listMergedApis(selectedPage, networkRing, activeTargetId, args.keyword || '', allowedOrigins, sinceSeq)
                : networkRing.listApis(activeTargetId, args.keyword || '', sinceSeq);
              return {
                jsonrpc: '2.0',
                id: message.id,
                result: {
                  content: [{
                    type: 'text',
                    text: JSON.stringify({ target_id: activeTargetId, seq: networkRing.getSeq(), apis }),
                  }],
                },
              };
            }
            if (toolName === 'workbench_inspect_api_schema') {
              const expanded = inspectApiSchema(
                networkRing,
                activeTargetId,
                String(args.req_id || ''),
                String(args.keyword || ''),
                400,
                allowedOrigins,
              );
              return {
                jsonrpc: '2.0',
                id: message.id,
                result: {
                  content: [{ type: 'text', text: JSON.stringify(expanded) }],
                  isError: Boolean(expanded.error),
                },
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
  createIdentityGuard,
  captureApiDataset,
  readOrdinaryPage,
  scanOrdinary,
  captureScopedScreenshotData,
  collectPaginatedTable,
  domBudget,
  clickInSameOriginFrame,
  followVisibleLink,
  readVisibleTable,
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
  navigateMenu,
  reloadCurrentPage,
  createNetworkRingCollector,
  extractSampleKeys,
  extractSampleKeysMeta,
  inspectApiSchema,
  alignDomTablesWithApi,
  extractEnumDictionaries,
  inferApiMeta,
  detectApiPaginationParams,
  extractReplayHeaders,
  paginationCapabilities,
  extractItemsByPath,
  CUSTOM_WORKBENCH_MCP_TOOLS,
  ALLOWED_PAGE_PARAM_KEYS,
  WORKBENCH_READ_ONLY_TOOLS,
  WORKBENCH_SCOPED_ONLY_TOOLS,
  WORKBENCH_GUIDED_BLOCKED_TOOLS,
};
