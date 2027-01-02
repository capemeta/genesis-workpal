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
// Menu-navigation browser primitives live in their own module (design D-20261224-0905).
const workbenchNav = require('./workbench_nav/index.cjs');
const { inspectAuthentication } = require('./workbench_handoff.cjs');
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
  'workbench_nav_scan',
  'workbench_nav_verify',
  'workbench_nav_shot',
  'workbench_list_visible_links',
  'workbench_read_visible_table',
  'workbench_page_profile',
  'workbench_frame_snapshot',
  'workbench_list_apis',
  'workbench_inspect_api_schema',
  'workbench_capture_api',
  'workbench_capture_screenshot_data',
]);

// No production view can currently prove it is safe to discard and reload.
const DISABLED_RELOAD_TOOLS = new Set([
  'workbench_prepare_reload',
  'workbench_reload_current_page',
  'workbench_close_reload',
]);

const WORKBENCH_SCOPED_ONLY_TOOLS = new Set([
  'workbench_nav_scan',
  'workbench_nav_act',
  'workbench_nav_verify',
  'workbench_nav_shot',
  'workbench_read_visible_table',
  'workbench_follow_visible_link',
  'workbench_list_visible_links',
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
  'numperpage', 'maxresults', 'ps',
]);

const WORKBENCH_GUIDED_BLOCKED_TOOLS = new Set([
  'browser_handle_dialog',
  'browser_evaluate',
  'browser_run_code',
  'browser_run_code_unsafe',
  'browser_file_upload',
  'browser_console_messages',
  'browser_network_requests',
]);

const HIGH_RISK_ACTION_RE = /(提交|审批通过|批准|确认支付|立即支付|确认付款|付款|打款|转账|删除|彻底删除|驳回|作废|注销|归档并关闭|确认报送|submit|approve|pay\s*now|checkout|delete|remove\s*permanently|confirm\s*payment|reject)/i;
const NAV_WRITE_HTTP_METHODS = new Set(['DELETE', 'PUT', 'PATCH']);
const SECRET_FIELD_RE = /(password|passwd|pwd|secret|token|pin|cvv|passcode|密码|口令)/i;
const SECRET_JSON_KEY_RE = /(password|passwd|pwd|secret|token|cookie|authorization|apikey|api_key|private_key|cvv|(?:^|[^a-z0-9])pin(?:$|[^a-z0-9])|passcode|credentials?|access[_-]?key|口令|密码)/i;
const ALLOWED_PAGE_PARAM_KEYS = new Set([
  'p', 'pn', 'pg', 'cp', 'pno',
  'page', 'pagenum', 'page_num', 'pageno', 'page_no', 'pagenumber', 'page_number',
  'current', 'currentpage', 'current_page', 'curpage', 'cur_page', 'currpage', 'curr_page',
  'nowpage', 'now_page', 'gotopage', 'goto_page', 'topage', 'to_page',
  'pageindex', 'page_index', 'pageidx', 'page_idx',
  'offset', 'pager.offset', 'start', 'startrow', 'start_row',
  'cursor', 'skip', 'after', 'page[number]',
]);
const OFFSET_PARAM_KEYS = new Set([
  'offset', 'pager.offset', 'start', 'startrow', 'start_row', 'skip',
]);
const HIGH_RISK_QUERY_KEY_RE = /^(?:del|delete|remove|drop|destroy|purge|approve|reject|audit_?pass|pay|payment|transfer|submit|commit|save|update|insert|create|modify|edit|cancel|void|revoke|reset|logout|signout|login|auth|token|csrf|nonce|sig|signature|op|act|action|cmd|command|do|method|func|function|exec|run|redirect|return_?url|callback|next_?url|goto_?url|download|export)$/i;
const HIGH_RISK_SCRIPT_RE = /(?:delete|remove|drop|destroy|purge|approve|reject|pay|checkout|transfer|cancel|void|revoke|logout|signout|commit|save|update|insert|create|submit(?:order|pay|approve|delete|form)|删除|彻底删除|审批通过|批准|驳回|支付|付款|打款|转账|作废|注销|归档并关闭|确认报送)/i;
const observation = require('./workbench_observation.cjs');
const sourceBinding = require('./workbench_source.cjs');
const observedPost = require('./workbench_observed_post.cjs');
const postTracker = observedPost.createObservedPostTracker({
  parseJson: parseSnapshotJson, canonical: canonicalRow,
  positions: ALLOWED_PAGE_PARAM_KEYS, offsets: OFFSET_PARAM_KEYS, sizes: PAGE_SIZE_PARAM_KEYS, secret: SECRET_JSON_KEY_RE,
});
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
  const queryStateByTarget = new Map();
  const docGenByTarget = new Map();
  const requestKey = url => createHash('sha256').update(url).digest('hex');
  // Extra invalidation only. Never use this fingerprint to prove page continuity or replayability.
  const requestScope = (request, method, url, start) => {
    const query = new URL(url).search.slice(1).split('&');
    if (method === 'POST') {
      const body = request.postData?.();
      return body && body.length <= 16384 ? requestKey(JSON.stringify([query, body])) : `unknown:${start}`;
    }
    const positions = query.filter(segment => /^(?:page|pageNum|pageNo|pageIndex|offset|skip)=\d+$/i.test(segment));
    if (positions.length === 1) {
      const pos = query.indexOf(positions[0]);
      query[pos] = query[pos].split('=')[0] + '=';
    }
    return requestKey(JSON.stringify(query));
  };
  const NONCE_KEYS = new Set(['_', '_t', 't', 'ts', 'timestamp', 'nocache', 'cachebust', '_csrf', 'csrf', 'nonce', 'rnd', 'rand']);
  const PAGE_KEYS = new Set(['page', 'pagenum', 'pageno', 'pageindex', 'current', 'currentpage', 'p', 'pagesize', 'limit', 'per_page', 'perpage', 'size', 'rows', 'offset', 'skip', 'cursor', 'after', 'next_cursor', 'nextcursor']);
  const SORT_KEYS = new Set(['sort', 'sortby', 'sort_by', 'orderby', 'order_by', 'order', 'dir', 'direction', 'asc', 'desc']);
  const computeQueryMeta = (rawUrl) => {
    try {
      const u = new URL(rawUrl);
      const q = (u.search || '').replace(/^\?/, '');
      const scopeTriples = [];
      const sortPairs = [];
      let pagePos = '';
      for (const seg of q.split('&')) {
        if (!seg) continue;
        const eq = seg.indexOf('=');
        const k = eq >= 0 ? seg.slice(0, eq) : seg;
        const v = eq >= 0 ? seg.slice(eq + 1) : '';
        const hasEq = eq >= 0;
        const kl = k.toLowerCase();
        if (PAGE_KEYS.has(kl)) {
          pagePos += `${kl}=${v};`;
          continue;
        }
        if (NONCE_KEYS.has(kl)) {
          scopeTriples.push([k, v ? '__NONCE__' : '', hasEq]);
          continue;
        }
        if (SORT_KEYS.has(kl)) sortPairs.push([kl, v]);
        scopeTriples.push([k, v, hasEq]);
      }
      scopeTriples.sort((a, b) => a[0].toLowerCase().localeCompare(b[0].toLowerCase()));
      const scopeDigest = createHash('sha256').update(JSON.stringify(scopeTriples)).digest('hex').slice(0, 32);
      const sortSig = sortPairs.length ? createHash('sha256').update(JSON.stringify(sortPairs)).digest('hex').slice(0, 16) : '';
      const fixed = Array.from(u.searchParams).filter(([key]) =>
        !PAGE_KEYS.has(key.toLowerCase()) && !NONCE_KEYS.has(key.toLowerCase()));
      fixed.sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
      const fixedFiltersDigest = createHash('sha256').update(JSON.stringify(fixed)).digest('hex');
      return { apiPath: u.pathname || '/', scopeDigest, sortSig, pagePos, fixedFiltersDigest };
    } catch {
      return { apiPath: '', scopeDigest: '', sortSig: '', pagePos: '' };
    }
  };
  let seq = 1;
  let startSeqCounter = 1;
  let writeSeq = 1;
  const observations = new Map();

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
      observations.get(targetKey)?.lost(dropped.startSeq);
      totalBytes -= Number(dropped.sizeBytes || 0);
    }
  };

  let suspended = false;
  const suspend = () => {
    suspended = true;
    for (const state of observations.values()) state.retire();
    observations.clear();
    ringsByTarget.clear();
    startsByTarget.clear();
    docGenByTarget.clear();
    queryStateByTarget.clear();
    writeRequestsByTarget.clear();
  };

  const attachPage = (page, targetKey) => {
    if (!page || typeof page.on !== 'function') return;
    const state = new observation.PageObservation(page);
    const active = () => !suspended && observations.get(targetKey) === state;
    observations.get(targetKey)?.retire();
    const handlers = new Map();
    const on = (name, handler) => {
      handlers.set(name, handler);
      page.on(name, handler);
    };
    state.retire = () => {
      retireBoundStream(page, state.bindingId);
      state.reset();
      for (const [name, handler] of handlers) page.off?.(name, handler);
      handlers.clear();
    };
    observations.set(targetKey, state);
    ringsByTarget.delete(targetKey);
    on('close', () => {
      if (!active()) return;
      state.retire();
      observations.delete(targetKey);
      ringsByTarget.delete(targetKey);
      queryStateByTarget.delete(targetKey);
      docGenByTarget.delete(targetKey);
      startsByTarget.delete(targetKey);
      writeRequestsByTarget.delete(targetKey);
    });
    let generation = 0;
    let pendingReads = 0;
    const requestPages = new WeakMap();
    const starts = new Map();
    startsByTarget.set(targetKey, starts);
    docGenByTarget.set(targetKey, generation);
    queryStateByTarget.set(targetKey, { queryGeneration: 1, byPath: new Map() });
    on('framenavigated', frame => {
      if (!active() || page.mainFrame?.() !== frame) return;
      retireBoundStream(page, state.bindingId);
      state.reset();
      generation += 1;
      docGenByTarget.set(targetKey, generation);
      const prevQ = queryStateByTarget.get(targetKey);
      queryStateByTarget.set(targetKey, { queryGeneration: (prevQ?.queryGeneration || 1) + 1, byPath: new Map() });
      ringsByTarget.delete(targetKey);
      starts.clear();
    });
    on('request', request => {
      if (!active()) return;
      let root = false;
      let observedRoot = false;
      let post = null;
      const myStartSeq = startSeqCounter++;
      let qMeta = { apiPath: '', scopeDigest: '', sortSig: '', pagePos: '' };
      let reqQueryGen = queryStateByTarget.get(targetKey)?.queryGeneration || 1;
      try {
        const method = String(request.method?.() || 'GET').toUpperCase();
        const reqUrl = String(request.url?.() || '');
        if (workbenchNav.safety.isWriteRequest(method, reqUrl)) {
          if (!writeRequestsByTarget.has(targetKey)) writeRequestsByTarget.set(targetKey, []);
          const list = writeRequestsByTarget.get(targetKey);
          list.push({ seq: writeSeq++, method, url: reqUrl.slice(0, 240) });
          if (list.length > 64) list.shift();
        }
        root = !!page.mainFrame?.() && request.frame?.() === page.mainFrame();
        const resource = request.resourceType?.();
        observedRoot = root && (!resource || resource === 'fetch' || resource === 'xhr') &&
          ['GET', 'POST'].includes(method) && new URL(reqUrl).origin === new URL(page.url()).origin;
        if (observedRoot) state.begin(myStartSeq);
        if (root && request.url) {
          const key = requestKey(request.url());
          if (starts.has(key)) starts.set(key, 2);
          else if (starts.size < 4096) starts.set(key, 1);
        }
        if (root && (!resource || ['fetch', 'xhr'].includes(resource)) && reqUrl &&
            (!allowedOrigins || isWorkbenchUrlAllowed(reqUrl, allowedOrigins))) {
          qMeta = computeQueryMeta(reqUrl);
          const qs = queryStateByTarget.get(targetKey);
          if (qs && qMeta.apiPath) {
            const pathSig = `${method}:${new URL(reqUrl).origin}${qMeta.apiPath}`;
            const previous = qs.byPath.get(pathSig);
            if (observedRoot && method === 'POST') {
              post = postTracker.begin(request, reqUrl, myStartSeq, previous?.post);
            }
            const fingerprint = post?.scope || requestScope(request, method, reqUrl, myStartSeq);
            const curScope = `${qMeta.scopeDigest}|${qMeta.sortSig}|${fingerprint}`;
            const continuous = previous?.scope === curScope && !post?.first;
            if (previous && !continuous) {
              // Filter or sort changed for this endpoint -> advance queryGeneration (page-turn alone keeps same gen!)
              qs.queryGeneration += 1;
            }
            if (qs.byPath.size >= 256 && !qs.byPath.has(pathSig)) {
              qs.byPath.clear();
              state.lost();
            }
            reqQueryGen = continuous ? previous.generation : qs.queryGeneration;
            qs.byPath.set(pathSig, { scope: curScope, startSeq: myStartSeq, generation: reqQueryGen, post });
          }
        }
      } catch {
        state.lost();
        if (observedRoot) queryStateByTarget.get(targetKey)?.byPath.clear();
      }
      requestPages.set(request, {
        post,
        observedRoot,
        generation,
        queryGeneration: reqQueryGen,
        startSeq: myStartSeq,
        url: page.url?.(),
        root,
        fixedFiltersDigest: qMeta.fixedFiltersDigest,
        queryScopeDigest: qMeta.scopeDigest,
        sortSignature: qMeta.sortSig,
        pagePosition: qMeta.pagePos,
      });
    });
    on('requestfailed', request => {
      const doc = requestPages.get(request);
      if (active() && doc?.generation === generation && doc.observedRoot) {
        doc.failed = true;
        state.finish(doc.startSeq, false);
      }
    });
    on('response', async response => {
      if (!active()) return;
      let document;
      let accepted = false;
      try {
        const fullUrl = String(response.url?.() || '');
        const req = response.request ? response.request() : null;
        document = req && requestPages.get(req);
        const responseGeneration = generation;
        if (document && document.generation !== responseGeneration) return;
        if (allowedOrigins && !isWorkbenchUrlAllowed(fullUrl, allowedOrigins)) return;
        const status = response.status();
        if (status < 200 || status >= 300) return;
        const headers = response.headers ? response.headers() : {};
        const ct = String(headers['content-type'] || '').toLowerCase();
        if (!ct.includes('json') || Number(headers['content-length']) > MAX_RING_SINGLE_BYTES ||
            pendingReads >= MAX_RING_TOTAL_BYTES / MAX_RING_SINGLE_BYTES) return;
        // Validate declared charset before accepting the response (reject conflicting/unsupported charsets).
        extractDeclaredCharset(ct);
        let text;
        pendingReads++;
        try {
          text = await response.text();
        } finally {
          pendingReads--;
        }
        if (!active() || document?.failed || generation !== responseGeneration || !Number.isSafeInteger(seq)) return;
        if (!text || Buffer.byteLength(text, 'utf8') > MAX_RING_SINGLE_BYTES) return;
        // Chromium CDP already decodes declared charset (including GBK/GB18030) to UTF-8 and inserts U+FFFD on corruption.
        const parsed = parseSnapshotJson(text, { contentType: 'application/json; charset=utf-8' });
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
        let postData;
        let replayHeaders = {};
        try {
          const reqHeaders = req?.headers?.() || {};
          reqContentType = String(reqHeaders['content-type'] || '');
          // Keep live auth/custom headers in-memory ONLY for same-origin pagination replay; never expose to LLM.
          replayHeaders = extractReplayHeaders(reqHeaders);
          postData = req?.postData?.();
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
        const inferredMeta = inferApiMeta(safeData);
        if (document?.post) {
          pageParams.pageParam = document.post.param;
          if (!inferredMeta.itemsPath) {
            const graph = observedPost.graphItems(safeData);
            if (graph) Object.assign(inferredMeta, inferApiMeta(graph.rows), { itemsPath: graph.itemsPath });
          }
        }
        const envelope = inferredMeta.itemsPath && inspectPage(safeData, inferredMeta.itemsPath);
        const post = observedPost.complete(document?.post, postData, envelope);
        if (post && post.total !== undefined) inferredMeta.totalCount = post.total;
        const totalConflict = Boolean(inferredMeta.itemsPath && (!envelope || envelope.reason ||
          envelope.total < inferredMeta.itemCount || (envelope.more && envelope.total === 0) ||
          (inferredMeta.totalCount != null && inferredMeta.totalCount !== envelope.total)));
        const observedRoot = document?.observedRoot === true && !req.redirectedFrom?.() && req.url() === fullUrl;
        const verifiedEmpty = Boolean(
          inferredMeta.itemsPath && inferredMeta.itemCount === 0 && inferredMeta.totalCount === 0 && !limits.truncated
        );
        pushEntry(targetKey, {
          post,
          observedRoot,
          totalConflict,
          seq,
          reqId: `cdp-api-${seq++}`,
          targetKey,
          method,
          url: fullUrl,
          urlPath,
          status,
          ...inferredMeta,
          truncated: Boolean(limits.truncated),
          documentUrl: document?.url,
          documentGeneration: document ? document.generation : null,
          queryGeneration: document ? document.queryGeneration : null,
          startSeq: document ? document.startSeq : 0,
          fixedFiltersDigest: document?.fixedFiltersDigest,
          queryScopeDigest: document ? document.queryScopeDigest : null,
          sortSignature: document ? document.sortSignature : '',
          pagePosition: document ? document.pagePosition : null,
          initiationVerified: Boolean(document),
          verifiedEmpty,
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
        accepted = observedRoot && status === 200;
      } catch {
        // Never disrupt target page lifecycle.
      } finally {
        if (active() && document?.generation === generation && document.observedRoot) {
          state.finish(document.startSeq, accepted);
        } else if (active() && !document) {
          state.lost();
        }
      }
    });
  };

  // A newer start fences cached rows even when it fails or its body is still being read.
  const isCurrentQuery = (targetKey, record) => {
    const state = queryStateByTarget.get(targetKey);
    if (!state) return !docGenByTarget.has(targetKey);
    if (!record.initiationVerified || record.documentGeneration !== docGenByTarget.get(targetKey)) return false;
    const url = new URL(record.url);
    const latest = state.byPath.get(`${record.method}:${url.origin}${url.pathname}`);
    return latest?.generation === record.queryGeneration && latest?.startSeq === record.startSeq;
  };

  // Check the entire retained ring before projecting the limited discovery list.
  const exactResponses = (targetKey, source, path) => {
    const url = new URL(source).origin + path;
    if (startsByTarget.get(targetKey)?.get(requestKey(url)) !== 1) return [];
    return (ringsByTarget.get(targetKey) || []).filter(r => r.rootRequest && r.documentUrl === source && r.url === url)
      .map(r => ({reqId:r.reqId, method:r.method, urlPath:r.urlPath, status:r.status, truncated:r.truncated}));
  };

  const listApis = (targetKey, keyword = '', sinceSeq = 0, complete = false) => {
    const ring = ringsByTarget.get(targetKey) || [];
    const kw = String(keyword || '').trim().toLowerCase();
    const minSeq = Number.isFinite(Number(sinceSeq)) ? Math.max(0, Number(sinceSeq)) : 0;
    return ring
      .filter(r => Number(r.seq || 0) >= minSeq)
      .filter(r => !kw || String(r.urlPath || '').toLowerCase().includes(kw) || (r.sampleKeys || []).some(k => k.toLowerCase().includes(kw)))
      .slice(complete ? -MAX_RING_ENTRIES : -20)
      .reverse()
      .map(r => ({
        reqId: r.reqId,
        currentQuery: isCurrentQuery(targetKey, r),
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
        ...(typeof r.startSeq === 'number' && r.startSeq > 0 ? { startSeq: r.startSeq } : {}),
        ...(typeof r.documentGeneration === 'number' ? { documentGeneration: r.documentGeneration } : {}),
        ...(typeof r.queryGeneration === 'number' ? { queryGeneration: r.queryGeneration } : {}),
        ...(r.fixedFiltersDigest ? { fixedFiltersDigest: r.fixedFiltersDigest } : {}),
        ...(r.queryScopeDigest ? { queryScopeDigest: r.queryScopeDigest } : {}),
        ...(r.sortSignature ? { sortSignature: r.sortSignature } : {}),
        ...(typeof r.initiationVerified === 'boolean' ? { initiationVerified: r.initiationVerified } : {}),
        ...(r.verifiedEmpty ? { verifiedEmpty: true } : {}),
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

  const getWriteSeq = () => writeSeq;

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

  const getCurrentQueryGeneration = (targetKey) => queryStateByTarget.get(targetKey)?.queryGeneration || 0;
  const getCurrentDocumentGeneration = (targetKey) => docGenByTarget.get(targetKey) ?? 0;

  return {
    suspend,
    resume(page, targetKey) {
      if (!suspended) return;
      suspended = false;
      attachPage(page, targetKey);
    },
    attachPage, exactResponses, isCurrentQuery, listApis, getApiRecord, getAllRecords, pushEntry, getSeq, getWriteSeq,
    cursors: () => ({ seq, startSeq: startSeqCounter }),
    observationFor: target => observations.get(target),
    discoverObservedChains: (target, candidates) => observedPost.discover(
      candidates, id => getApiRecord(target, id), record => isCurrentQuery(target, record),
    ),
    listNewListApisSince, listWriteRequestsSince, getCurrentQueryGeneration, getCurrentDocumentGeneration,
  };
}

const NAV_EXPECTED_SCHEMA = {
  type: 'object',
  properties: {
    href_path: { type: 'string' },
    labels: { type: 'array', items: { type: 'string' }, minItems: 1, maxItems: 8 },
    known_href_paths: { type: 'array', items: { type: 'string' }, maxItems: 200 },
  },
  required: ['href_path', 'labels', 'known_href_paths'],
  additionalProperties: false,
};

const CUSTOM_WORKBENCH_MCP_TOOLS = [
  {
    name: 'workbench_page_profile',
    description: 'Inspect page structure: same-origin frames, visible tables, pagination kind, and captured list APIs.',
    inputSchema: {
      type: 'object',
      properties: {
        ...observation.fields,
        keyword: { type: 'string' },
        since_seq: { type: 'integer', minimum: 0 },
      },
    },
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
        ...sourceBinding.captureFields,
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
        resume_state: { type: 'object', properties: {
          version: { type: 'integer', enum: [1] },
          captured_pages: { type: 'integer' }, captured_rows: { type: 'integer' }, expected_rows: { type: 'integer' },
          scope_digest: { type: 'string' }, last_page_fingerprint: { type: 'string' }, canonical_url: { type: 'string' },
          columns: { type: 'array' }, seen_keys: { type: 'array' }, seen_fingerprints: { type: 'array' },
        } },
        allow_notice_dialog_dismiss: { type: 'boolean' },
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
    name: 'workbench_nav_scan',
    description: 'Read-only perception of the page navigation (including collapsed items and same-origin frames). Returns a candidate tree for the menu-navigation engine.',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string' },
        include_collapsed: { type: 'boolean' },
        point: {
          type: 'object',
          properties: { x: { type: 'number' }, y: { type: 'number' } },
          required: ['x', 'y'],
        },
      },
    },
  },
  {
    name: 'workbench_nav_act',
    description: 'Execute ONE safe navigation step (click, hover or same-origin goto) on a candidate from the latest workbench_nav_scan.',
    inputSchema: {
      type: 'object',
      properties: {
        generation: { type: 'integer' },
        candidate_id: { type: 'string' },
        via: { type: 'string', enum: ['click', 'hover', 'goto'] },
        kind_hint: { type: 'string' },
        expect_list_api: { type: 'boolean' },
        expected: NAV_EXPECTED_SCHEMA,
      },
      required: ['generation', 'candidate_id', 'expected'],
    },
  },
  {
    name: 'workbench_nav_verify',
    description: 'Read-only landing evidence (URL, active menu, heading) after a navigation step.',
    inputSchema: {
      type: 'object',
      properties: {
        expected: NAV_EXPECTED_SCHEMA,
        action_id: { type: 'string' },
      },
      required: ['action_id', 'expected'],
    },
  },
  {
    name: 'workbench_nav_shot',
    description: 'Viewport-only JPEG screenshot for the navigation visual fallback. Password-like inputs are masked; full-page capture is not supported.',
    inputSchema: {
      type: 'object',
      properties: {
        clip: {
          type: 'object',
          properties: {
            x: { type: 'number' },
            y: { type: 'number' },
            width: { type: 'number' },
            height: { type: 'number' },
          },
        },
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
        ...observation.listFields,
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
        ...sourceBinding.fields,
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
    && !element.closest?.('[hidden],[aria-hidden="true"],[inert]')
    && getComputedStyle(element).visibility === 'visible' && getComputedStyle(element).opacity !== '0';
  const FIXED_CLONE_SEL = '.el-table__fixed, .el-table__fixed-right, .el-table__fixed-left, .ant-table-fixed-left, .ant-table-fixed-right, .vxe-table--fixed-wrapper';
  const allVisibleTables = [...document.querySelectorAll('table')].filter(visible);
  const nonFixedTables = allVisibleTables.filter(el => !(typeof el.closest === 'function' && el.closest(FIXED_CLONE_SEL)));
  const tables = nonFixedTables.length ? nonFixedTables : allVisibleTables;

  const ownsNode = (node, candidate) => typeof node?.closest !== 'function' || node.closest('table') === candidate;
  const firstHeaderRow = (candidate) => {
    if (!recognizeClassicHeaders || candidate.tHead?.rows.length) return null;
    const directRows = [...candidate.rows].filter(r => visible(r) && ownsNode(r, candidate));
    const row = directRows[0];
    const cells = row && [...row.cells].filter(c => visible(c) && ownsNode(c, candidate));
    if (!cells || cells.length < 2) return null;
    if (cells.every(cell => cell.tagName === 'TH' && cell.scope !== 'row')) return row;
    // B11: Pure-<td> header is accepted ONLY when explicit expectedHeaders are bound and all match row 1.
    // Without expectedHeaders, row 1 may be real business data and must NEVER be silently dropped.
    if (Array.isArray(expectedHeaders) && expectedHeaders.length > 0 && cells.every(cell => cell.tagName === 'TD')) {
      const texts = cells.map(c => c.innerText.trim());
      if (texts.every(t => t && t.length <= 120) && new Set(texts).size === texts.length
          && expectedHeaders.every(h => texts.includes(h))) {
        return row;
      }
    }
    return null;
  };
  const headerRows = (candidate) => {
    const implicit = firstHeaderRow(candidate);
    return implicit ? [implicit] : Array.from(candidate.tHead?.rows || []).filter(r => visible(r) && ownsNode(r, candidate));
  };
  const isLayoutWrapperTable = (candidate) => {
    if (!candidate.querySelector?.('table')) return false;
    if (candidate.tHead?.rows.length) return false;
    const directRows = [...candidate.rows].filter(r => ownsNode(r, candidate));
    const hasOwnTh = directRows.some(r => [...r.cells].some(c => ownsNode(c, candidate) && c.tagName === 'TH'));
    return !hasOwnTh;
  };
  const validIndex = (el, attr, value) => {
    const raw = el.getAttribute?.(attr);
    return raw == null || (/^[1-9]\d*$/.test(raw) && Number(raw) === value);
  };
  const validSpan = (cell, name, value) => Number.isSafeInteger(value) && value > 0 &&
    validIndex(cell, name, value) && validIndex(cell, 'aria-' + name, value);
  const resolveHeaderGrid = (hdrRows) => {
    if (hdrRows.some(row => [...row.cells].some(cell => !visible(cell) ||
        !validSpan(cell, 'rowspan', cell.rowSpan) || !validSpan(cell, 'colspan', cell.colSpan)))) {
      return { error: 'TABLE_HEADERS_UNSUPPORTED' };
    }
    if (!hdrRows.length || hdrRows.length > 3) return { error: 'TABLE_HEADER_REQUIRED' };
    const checkboxSelector = 'input[type="checkbox"], [role="checkbox"]';
    if (hdrRows.length === 1) {
      const cells = [...hdrRows[0].cells].filter(visible);
      if (!cells.length || cells.some((cell, i) => cell.colSpan !== 1 || cell.rowSpan !== 1 ||
          !validIndex(cell, 'aria-colindex', i + 1))) {
        return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      }
      const selectionColumns = new Set(cells.flatMap((cell, position) =>
        !cell.innerText.trim() && cell.querySelector(checkboxSelector) ? [position] : []));
      const columns = cells.filter((_, position) => !selectionColumns.has(position)).map(cell => cell.innerText.trim());
      if (!columns.length || columns.length > 40 || columns.some(label => !label || label.length > 120)
          || new Set(columns).size !== columns.length) {
        return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      }
      return { columns, totalCols: cells.length, selectionColumns };
    }
    // B11: Multi-row merged headers (2-3 rows): expand rectangular rowSpan/colSpan and keep parent path for leaf names.
    const grid = Array.from({ length: hdrRows.length }, () => []);
    let totalCols = 0;
    for (let r = 0; r < hdrRows.length; r++) {
      let col = 0;
      const rowCells = [...hdrRows[r].cells].filter(visible);
      for (const cell of rowCells) {
        while (grid[r][col] !== undefined) col++;
        const cs = Math.max(1, Number(cell.colSpan) || 1);
        const rs = Math.max(1, Number(cell.rowSpan) || 1);
        if (r + rs > hdrRows.length || col + cs > 48 || !validIndex(cell, 'aria-colindex', col + 1)) {
          return { error: 'TABLE_HEADERS_UNSUPPORTED' };
        }
        const txt = cell.innerText.trim();
        const isChk = !txt && Boolean(cell.querySelector(checkboxSelector));
        for (let dr = 0; dr < rs; dr++) {
          for (let dc = 0; dc < cs; dc++) {
            if (grid[r + dr][col + dc] !== undefined) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
            grid[r + dr][col + dc] = { text: txt, isChk };
          }
        }
        col += cs;
      }
      totalCols = Math.max(totalCols, grid[r].length);
    }
    if (!totalCols || totalCols > 40) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
    const selectionColumns = new Set();
    const columns = [];
    for (let c = 0; c < totalCols; c++) {
      const parts = [];
      let allChk = true;
      for (let r = 0; r < hdrRows.length; r++) {
        const slot = grid[r][c];
        if (!slot) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
        if (!slot.isChk) allChk = false;
        if (slot.text && parts[parts.length - 1] !== slot.text) parts.push(slot.text);
      }
      if (allChk && !parts.length) {
        selectionColumns.add(c);
        continue;
      }
      if (parts.some(part => part.includes(' / '))) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      const label = parts.join(' / ');
      if (!label || label.length > 120) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      columns.push(label);
    }
    if (!columns.length || new Set(columns).size !== columns.length) {
      return { error: 'TABLE_HEADERS_UNSUPPORTED' };
    }
    return { columns, totalCols, selectionColumns };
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
      '.el-pagination .number.is-active',
      '.ant-pagination-item-active',
      '.layui-laypage-curr',
      '.ivu-page-item-active',
      '.pager .active',
      '.pager .current',
      '.page .current',
      '.page .cur',
    ].join(', ');
    // Old server-rendered pages often put both the result table and pager inside a layout table.
    const inRow = el => {
      if (layout && tableRef?.contains(el)) return true;
      const owner = el.closest?.('table');
      return !!el.closest?.('[role="row"]') || (!!owner && !el.closest('tfoot') &&
        (owner === tableRef || headerRows(owner).length > 0 || !owner.contains(tableRef)));
    };
    const nextName = el => [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title'),
      el.getAttribute('alt'), el.querySelector?.('img[alt]')?.alt].some(v =>
      /^(?:下一页|下页|后一页|后页|下一頁|next(?:\s*page)?|›|»)(?:\s*[›»>])?$/i.test((v || '').trim()));
    const actions = 'a, button, input[type="submit"], input[type="button"], input[type="image"], img[onclick]';
    const highRiskFormRe = /(提交|审批通过|批准|确认支付|立即支付|确认付款|付款|打款|转账|删除|彻底删除|驳回|作废|注销|归档并关闭|确认报送|submit|approve|pay\s*now|checkout|delete|remove\s*permanently|confirm\s*payment|reject)/i;
    const currentDocHref =
      (typeof location !== 'undefined' && location?.href) ||
      (typeof window !== 'undefined' && window?.location?.href) ||
      expectedUrl || '';
    const evaluateFormSafety = (formEl) => {
      if (!formEl || !currentDocHref) return { safe: false, resolvedAction: '' };
      try {
        const rawAction = (formEl.getAttribute('action') || '').trim();
        const resolved = new URL(rawAction || currentDocHref, currentDocHref);
        const cur = new URL(currentDocHref);
        if (resolved.origin !== cur.origin || resolved.pathname !== cur.pathname) {
          return { safe: false, resolvedAction: resolved.href };
        }
        if (highRiskFormRe.test(resolved.pathname) || formEl.querySelector?.('input[type="password"], input[type="file"]')) {
          return { safe: false, resolvedAction: resolved.href };
        }
        const submitBtns = [...(formEl.querySelectorAll?.('button:not([type="button"]):not([type="reset"]), input[type="submit"], input[type="image"]') || [])];
        for (const btn of submitBtns) {
          const txt = [btn.innerText, btn.value, btn.getAttribute?.('aria-label'), btn.getAttribute?.('title'), btn.getAttribute?.('alt')].join(' ');
          if (highRiskFormRe.test(txt)) return { safe: false, resolvedAction: resolved.href };
        }
        return { safe: true, resolvedAction: resolved.href };
      } catch {
        return { safe: false, resolvedAction: '' };
      }
    };
    const collectQueryFormValues = () => {
      const values = {};
      if (typeof document.querySelectorAll !== 'function') return values;
      let controlsRead = 0;
      const seenControls = new Set();
      const recordField = (field) => {
        if (controlsRead >= 60 || seenControls.has(field)) return;
        seenControls.add(field);
        const name = (field.getAttribute?.('name') || '').trim();
        if (!name || name.length > 80) return;
        const type = (field.getAttribute?.('type') || '').toLowerCase();
        if (['password', 'file', 'submit', 'button', 'image', 'reset'].includes(type)) return;
        if ((type === 'checkbox' || type === 'radio') && !field.checked) return;
        if (field.disabled) return;
        if (field.tagName === 'SELECT') {
          const selectedVals = [...(field.selectedOptions || [])].map(opt => String(opt.value ?? ''));
          if (!selectedVals.length) return;
          values[name] = (values[name] || []).concat(selectedVals);
        } else {
          values[name] = (values[name] || []).concat([String(field.value ?? '')]);
        }
        controlsRead += 1;
      };
      const forms = [...document.querySelectorAll('form')].slice(0, 10);
      for (const formEl of forms) {
        if (formEl.querySelector?.('input[type="password"], input[type="file"]')) continue;
        for (const field of (formEl.querySelectorAll?.('input[name], select[name], textarea[name]') || [])) {
          recordField(field);
        }
      }
      // Also support modern/jQuery search toolbars whose filter controls sit outside a <form> tag.
      for (const field of document.querySelectorAll('input[name], select[name], textarea[name]')) {
        if (controlsRead >= 60) break;
        if (seenControls.has(field)) continue;
        if (field.closest?.('form, table, [role="row"]')) continue;
        if (!visible(field)) continue;
        recordField(field);
      }
      return values;
    };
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
    const scoped = nominated?.root && nominated.root !== document ? nominated.root : panel;
    const belongs = el => {
      const owner = el.closest?.('[data-for-table],[aria-controls]');
      if (owner) {
        const id = owner.getAttribute('data-for-table') || owner.getAttribute('aria-controls');
        if (id && (id !== tableRef?.id || document.getElementById(id) !== tableRef)) return false;
      }
      const footer = el.closest?.('tfoot');
      return !footer || footer.closest('table') === tableRef;
    };
    if (scoped !== panel && (!panel.contains(scoped) || inRow(scoped))) return { ambiguous: true };
    const current = [...new Set(
      [...scoped.querySelectorAll(activeSelectors)]
        .filter(el => visible(el) && !inRow(el) && belongs(el) && !el.closest?.('[hidden],[aria-hidden="true"],[inert]'))
        .map(element => (element.textContent || '').trim())
        .filter(value => /^\d+$/.test(value))
        .map(Number),
    )];
    // Keep declarations local to their block. Inline formatting may split a number,
    // but cells, hidden subtrees and independent controls are hard boundaries.
    const panelBody = panel === document ? document.body : panel;
    const competing = panelBody?.querySelectorAll?.('[role="grid"],[role="table"],[role="list"],[role="treegrid"]') || [];
    if ([...competing].some(el => el !== tableRef && visible(el) && !tableRef?.contains?.(el))) {
      return { ambiguous: true };
    }
    const zones = 'nav,[role="navigation"],.pagination,.pager,.el-pagination,.ant-pagination,.layui-laypage,.ivu-page';
    const totalZone = '.el-pagination__total,.ant-pagination-total-text';
    const pageCounts = new Set();
    const rowCounts = new Set();
    const number = '(?:\\d{1,3}(?:,\\d{3})+|\\d+)';
    const rowsPattern = new RegExp('^(?:共(?:计|有)?\\s*(' + number + ')\\s*条(?:记录|结果|数据)?|Total\\s+(' + number +
      ')\\s+(?:records?|results?|items?))$', 'i');
    const dedicatedPattern = new RegExp('^(?:共|Total)\\s*(' + number + ')$', 'i');
    const englishPage = new RegExp('^Page\\s+(\\d+)\\s+of\\s+(\\d+)(?:\\s*[,·–-]\\s*(' + number +
      ')\\s+(?:records?|results?|items?))?$', 'i');
    const chinesePage = new RegExp('^(?:第\\s*(\\d+)\\s*(?:页\\s*)?)?(?:[/／]\\s*|共(?:有)?\\s*)(\\d+)\\s*页' +
      '(?:[\\s，,、]*共(?:计|有)?\\s*(' + number + ')\\s*条(?:记录|结果|数据)?)?$');
    const readNumber = value => Number(value.replaceAll(',', ''));
    const addCurrent = value => { if (!current.includes(value)) current.push(value); };
    const parseDeclaration = (raw, owner) => {
      const value = raw.replace(/\s+/g, ' ').trim();
      if (!value || value.length > 256) return;
      const zone = owner?.closest?.(zones);
      const dedicated = zone && owner.closest(totalZone);
      const footer = owner?.closest?.('tfoot');
      const page = value.match(englishPage) || value.match(chinesePage);
      if (page) {
        if (footer && !zone && (!page[1] || !page[3])) return;
        if (page[1]) addCurrent(Number(page[1]));
        pageCounts.add(Number(page[2]));
        if (page[3]) rowCounts.add(readNumber(page[3]));
        return;
      }
      if (footer && !zone) return;
      const single = value.match(/^第\s*(\d+)\s*页$/);
      if (single) addCurrent(Number(single[1]));
      const count = value.match(rowsPattern) || (dedicated && value.match(dedicatedPattern));
      if (count) rowCounts.add(readNumber(count[1] || count[2]));
    };
    if (document.createTreeWalker && panelBody) {
      const walker = document.createTreeWalker(panelBody, NodeFilter.SHOW_TEXT);
      let visited = 0;
      let size = 0;
      let block = null;
      let segment = '';
      const flush = () => {
        if (segment) parseDeclaration(segment, block);
        segment = '';
      };
      while (walker.nextNode()) {
        const node = walker.currentNode;
        const parent = node.parentElement;
        if (++visited > 30000 || (size += node.textContent.length) > 120000) return { ambiguous: true };
        if (!parent || inRow(parent) || parent.closest('script,style,template,textarea,select,button,a,[hidden],[aria-hidden="true"],[inert],.ant-table-summary,.summary-row,[data-row-type="summary"]') ||
            !visible(parent) || !belongs(parent) || (scoped !== panel && !scoped.contains(parent))) {
          flush();
          continue;
        }
        if (parent.matches('span') && parent.parentElement?.matches(zones) && /^\d+$/.test(node.textContent.trim()) &&
            !parent.closest(totalZone) && !parent.matches(activeSelectors) && !segment.trim()) {
          // A standalone page marker beside a declaration is not part of the count.
          if (/^(?:共|第|Page|Total)\b|^[共第]/i.test(parent.nextSibling?.textContent?.trim() || '')) {
            flush();
            continue;
          }
        }
        if (parent.matches('.cur') && /^\d+$/.test(node.textContent.trim())) {
          flush();
          continue;
        }
        const owner = parent.closest(totalZone + ',' + activeSelectors + ',td,th,div,p,li,section,nav,footer,main,article,form,body,' + zones) || parent;
        if (block !== owner) flush();
        block = owner;
        if (!owner.matches(activeSelectors)) segment += node.textContent;
      }
      flush();
    } else if (panelBody && !panelBody.children?.length) {
      // A text-only host can establish a single declaration, never a concatenation of cells.
      const raw = panelBody.innerText || '';
      if (raw.length <= 120000) parseDeclaration(raw, panelBody);
    }
    const rowOnlyMatches = [...rowCounts];
    const fullMatch = pageCounts.size === 1 && rowCounts.size === 1
      ? [...pageCounts][0] + ':' + rowOnlyMatches[0] : null;
    if (current.length > 1 || pageCounts.size > 1 || rowCounts.size > 1 ||
        [...current, ...pageCounts].some(n => !Number.isSafeInteger(n) || n < 1) ||
        rowOnlyMatches.some(n => !Number.isSafeInteger(n)) ||
        (current.length && pageCounts.size && current[0] > [...pageCounts][0])) {
      return { ambiguous: true, totalConflict: true };
    }
    const disabled = el => el.disabled || el.closest(
      '[aria-disabled="true"],.disabled,.is-disabled,.ant-pagination-disabled,.layui-disabled,.ivu-page-disabled',
    );
    const eligible = el => visible(el) && belongs(el) && !disabled(el) && !el.closest('[inert],[hidden],[aria-hidden="true"]') && !inRow(el);
    const direct = [...scoped.querySelectorAll([
      '.el-pagination .btn-next', '.ant-pagination-next button', '.ant-pagination-next a',
      '.layui-laypage-next', '.ivu-page-next a', 'a[rel~="next"]',
    ].join(', '))];
    const candidates = [...scoped.querySelectorAll(actions)].filter(nextName)
      .map(el => el.closest('a[href],button') || el);
    const controls = [...new Set([...direct, ...candidates])].filter(el => visible(el) && !inRow(el) && belongs(el));
    const next = controls.filter(eligible);
    const inactive = controls.filter(el => disabled(el) && !el.closest('[inert]'));
    if (!next.length && current.length === 1) {
      next.push(...[...scoped.querySelectorAll(
        '.pagination a, .el-pagination .number, .ant-pagination-item a, .layui-laypage a',
      )].filter(el => eligible(el) && el.innerText.trim() === String(current[0] + 1)));
    }
    if (!next.length && current.length === 1 && (rowOnlyMatches.length || pageCounts.size)) {
      const numericNext = [...scoped.querySelectorAll('a[href], button')].filter(el => {
        if (!eligible(el) || el.innerText.trim() !== String(current[0] + 1)) return false;
        const holder = el.parentElement?.parentElement || el.parentElement;
        if (!holder) return false;
        const peerNums = [...holder.querySelectorAll('a, button, span, li')].filter(
          peer => peer !== el && visible(peer) && !inRow(peer) && /^\d{1,6}$/.test((peer.textContent || '').trim()),
        );
        return peerNums.length >= 1;
      });
      if (numericNext.length === 1) next.push(numericNext[0]);
    }
    // Keep independently verified page and filter evidence when only the controls conflict.
    const conflictingControls = nominated?.ambiguous || next.length > 1 || inactive.length > 1 ||
      (inactive.length && next.length);
    if (scoped === panel && [...panel.querySelectorAll(zones)]
      .filter(zone => visible(zone) && belongs(zone) && !inRow(zone) && zone.querySelector(actions) &&
        !zone.querySelector(zones)).length > 1) return { ambiguous:true };
    const rawTarget = nominated ? nominated.target : next[0];
    const sameNextControl = Boolean(
      next.length && rawTarget && (
        rawTarget === next[0] ||
        (typeof rawTarget.contains === 'function' && rawTarget.contains(next[0])) ||
        (typeof next[0].contains === 'function' && next[0].contains(rawTarget))
      ),
    );
    const target = nominated ? (sameNextControl ? next[0] : rawTarget) : next[0];
    const invalid = nominated && (!rawTarget || !scoped.contains(rawTarget) ||
      (!sameNextControl && !eligible(rawTarget)) ||
      (next.length && !sameNextControl));
    const visiblePageNums = current.length === 1
      ? [...new Set(
        [...scoped.querySelectorAll(
          '.pagination a, .pagination li, .el-pagination .number, .ant-pagination-item, .ant-pagination-item a, .layui-laypage a, .ivu-page-item',
        )]
          .filter(el => visible(el) && !inRow(el))
          .map(el => (el.textContent || '').trim())
          .filter(txt => /^\d{1,5}$/.test(txt))
          .map(Number)
          .filter(n => Number.isSafeInteger(n) && n >= 1 && n <= 100000),
      )]
      : [];
    const visibleMaxPage = (
      current.length === 1 &&
      visiblePageNums.length >= 2 &&
      visiblePageNums.includes(current[0])
    ) ? Math.max(...visiblePageNums) : null;
    // A disabled next control is terminal only with a matching page marker.
    // Never reinterpret a missing or unrelated nominated control as the end.
    const atEnd = inactive.length === 1 && current.length === 1 &&
      (!nominated || rawTarget === inactive[0] || rawTarget?.contains?.(inactive[0])) &&
      !(visibleMaxPage > current[0]) && (!pageCounts.size || pageCounts.has(current[0]));
    const diagnostic = atEnd ? 'PAGINATION_END_CONFIRMED'
      : nominated?.missing ? 'NEXT_TARGET_NOT_FOUND'
      : nominated?.noControl ? 'NEXT_TARGET_NO_ACTIONABLE_CHILD'
      : inactive.length ? 'NEXT_TARGET_DISABLED'
      : invalid ? 'NEXT_TARGET_CONFLICT' : '';
    const hostNext = next.length === 1 && next[0].closest?.(zones);
    const known = { hasNext: !atEnd && (!!next.length || !!target),
      ...(!atEnd && (invalid || inactive.length || (!next.length && visibleMaxPage > current[0])) && { invalid:true }),
      ...(diagnostic && { diagnostic }),
      ...(nominated?.missing && hostNext && current.length === 1 && hostNext.querySelector(activeSelectors)
        && { canRefresh:true }),
      numbered: current.length === 1,
      ...(pageCounts.size === 1 ? { declaredPages: [...pageCounts][0] } : {}),
      ...(visibleMaxPage !== null ? { visibleMaxPage } : {}) };
    if (next.length && target && next[0] !== target) return { ambiguous: true };
    if (conflictingControls) {
      Object.assign(known, { ambiguous: true, diagnostic: 'NEXT_TARGET_CONFLICT', canRefresh: false });
    } else if (target && !invalid && !atEnd) {
      const link = target.matches('a[href]') && target;
      const rawHref = link ? (link.getAttribute('href') || '').trim() : '';
      const isJsOrHashHref = Boolean(link && (/^(?:javascript:|#)/i.test(rawHref) || !/^https?:/i.test(link.href || '')));
      const enclosingForm = target.closest?.('form') || null;
      const formEval = evaluateFormSafety(enclosingForm);
      const targetType = (target.getAttribute('type') || '').toLowerCase();
      const onclickEl = target.hasAttribute('onclick') ? target : target.closest?.('[onclick]') || null;
      known.href = link && !isJsOrHashHref ? link.href : null;
      // Pure HTTP(S) <a href> inside a safe read-only query <form> (classic JSP wrapper form) does not submit the form.
      const blockedByUnsafeForm = Boolean(enclosingForm && !formEval.safe);
      known.manual = !link || isJsOrHashHref || link.hasAttribute('download') || link.hasAttribute('ping') ||
        blockedByUnsafeForm ||
        !!link.closest('[onclick],[onmousedown],[onpointerdown],[onkeydown]') ||
        !!link.querySelector('[onclick],[onmousedown],[onpointerdown]') ||
        !!document.querySelector('base[target]') || !!(link.target && link.target !== '_self');
      known.label = [target.innerText, target.title, target.getAttribute('aria-label'),
        target.querySelector('img[alt]')?.alt].filter(Boolean).join(' ').trim();
      known.tag = target.localName;
      known.inForm = Boolean(enclosingForm);
      known.formMethod = (enclosingForm?.getAttribute('method') || '').toUpperCase();
      known.formAction = enclosingForm?.getAttribute('action') || '';
      known.resolvedFormAction = formEval.resolvedAction;
      known.formIsSafeQuery = formEval.safe;
      known.jsHrefText = isJsOrHashHref ? rawHref.slice(0, 240) : '';
      known.onclickText = onclickEl ? String(onclickEl.getAttribute('onclick') || '').slice(0, 240) : '';
      known.hasSubmitType = Boolean(
        (target.localName === 'button' && (!targetType || targetType === 'submit') && enclosingForm) ||
        (target.localName === 'input' && (targetType === 'submit' || targetType === 'image')),
      );
      if (pin) known.nodes = {target, table:tableRef, scoped};
    }
    // Layer 1: collect same-pager sibling HTTP(S) links so the host can mathematically infer
    // any pagination parameter name, progression (1-based / 0-based / offset / path), and canonical scope.
    const declaredPagesSingle = pageCounts.size === 1 ? [...pageCounts][0] : null;
    const siblingByPage = new Map();
    let siblingConflict = false;
    let curOrigin = '';
    try { curOrigin = currentDocHref ? new URL(currentDocHref).origin : ''; } catch { curOrigin = ''; }
    for (const el of (scoped.querySelectorAll?.('a[href]') || [])) {
      if (siblingByPage.size >= 20) break;
      if (!visible(el) || inRow(el) || el.hasAttribute?.('download') || el.hasAttribute?.('ping')) continue;
      if (el.target && el.target !== '_self') continue;
      if (el.closest?.('[onclick],[onmousedown],[onpointerdown],[onkeydown]') || el.querySelector?.('[onclick],[onmousedown],[onpointerdown]')) continue;
      const rawH = (el.getAttribute?.('href') || '').trim();
      if (!rawH || /^(?:javascript:|#)/i.test(rawH)) continue;
      let absHref;
      try {
        const parsed = currentDocHref ? new URL(el.href || rawH, currentDocHref) : new URL(el.href);
        if ((curOrigin && parsed.origin !== curOrigin) || !/^https?:$/i.test(parsed.protocol)) continue;
        absHref = parsed.href;
      } catch {
        continue;
      }
      const txt = [el.innerText, el.getAttribute?.('aria-label'), el.getAttribute?.('title')].map(v => (v || '').trim()).find(Boolean) || '';
      let pgNum = null;
      if (/^\d{1,6}$/.test(txt)) {
        pgNum = Number(txt);
      } else if (/^(?:首页|第一页|first(?:\s*page)?)$/i.test(txt)) {
        pgNum = 1;
      } else if (declaredPagesSingle && /^(?:末页|尾页|最后一页|last(?:\s*page)?)$/i.test(txt)) {
        pgNum = declaredPagesSingle;
      }
      if (!Number.isSafeInteger(pgNum) || pgNum < 1) continue;
      if (siblingByPage.has(pgNum)) {
        if (siblingByPage.get(pgNum) !== absHref) siblingConflict = true;
      } else {
        siblingByPage.set(pgNum, absHref);
      }
    }
    if (!siblingConflict && siblingByPage.size > 0) {
      known.siblingLinks = [...siblingByPage.entries()].map(([p, h]) => ({ page: p, href: h }));
    }
    const queryFormValues = collectQueryFormValues();
    if (Object.keys(queryFormValues).length) {
      known.queryFormValues = queryFormValues;
    }
    const genHost = (panel !== document && panel?.getAttribute?.('data-query-gen'))
      ? panel
      : tableRef?.closest?.('[data-query-gen]') || null;
    const rawGen = genHost ? Number(genHost.getAttribute('data-query-gen')) : NaN;
    if (Number.isInteger(rawGen)) known.queryGen = rawGen;
    const tablePos = layout ? 1 : tableRef ? tables.indexOf(tableRef) + 1 : 1;
    const declared = rowOnlyMatches[0];
    return { page: current[0] || 1, table: tablePos, ...known,
      ...(declared !== undefined ? { declared } : {}),
      ...(current.length === 1 && fullMatch ? { totals: fullMatch }
        : current.length === 1 && declared !== undefined ? { totalRowsOnly: declared } : {}) };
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
    const readGridCell = (cell) => {
      if (!cell.querySelector?.('input, select, textarea') &&
          cell.querySelector?.('.countdown-timer, [role="timer"], [data-live-timer="true"]')) {
        const clone = cell.cloneNode(true);
        for (const t of clone.querySelectorAll('.countdown-timer, [role="timer"], [data-live-timer="true"]')) {
          t.remove();
        }
        return (clone.textContent || '').trim();
      }
      return readCell(cell);
    };
    const matchGrid = (grid) => {
      const allHeaders = [...grid.querySelectorAll('[role="columnheader"]')].filter(el =>
        !el.closest('.fixed-column-clone, [data-fixed-clone="true"]'));
      const hdrs = allHeaders
        .filter(el => visible(el) && !el.closest('[aria-hidden="true"], .fixed-column-clone, [data-fixed-clone="true"]'))
        .map(el => el.innerText.trim());
      if (!hdrs.length || hdrs.length > 40 || hdrs.some(h => !h || h.length > 120) || new Set(hdrs).size !== hdrs.length) {
        return null;
      }
      if (expectedHeaders.length && !expectedHeaders.every(h => hdrs.includes(h))) return null;
      const rows = [...grid.querySelectorAll('[role="row"]')].filter(
        el => visible(el) && !el.closest('[aria-hidden="true"], .fixed-column-clone, [data-fixed-clone="true"]'),
      );
      const validColumn = (cell, i) => validIndex(cell, 'aria-colindex', i + 1) &&
        validIndex(cell, 'aria-rowspan', 1) && validIndex(cell, 'aria-colspan', 1) &&
        validIndex(cell, 'rowspan', 1) && validIndex(cell, 'colspan', 1);
      const headerRows = rows.filter(row => row.querySelector('[role="columnheader"]'));
      if (headerRows.length !== 1 || rows[0] !== headerRows[0] || !validIndex(rows[0], 'aria-rowindex', 1) ||
          !validIndex(grid, 'aria-colcount', hdrs.length) || allHeaders.length !== hdrs.length ||
          !allHeaders.every(validColumn) || grid.querySelector('[role="grid"],[role="table"],table')) {
        return { error: 'TABLE_HEADERS_UNSUPPORTED' };
      }
      if (totalOnly) {
        const pagination = detectPagination(grid);
        if (pagination?.declared === 0 && rows.length > 1) return { error: 'FULL_SCOPE_UNVERIFIED' };
        return { columns: hdrs, records: [], pagination };
      }
      const rawRowCount = grid.getAttribute('aria-rowcount');
      const rowCount = rawRowCount !== null && rawRowCount !== '' ? Number(rawRowCount) : NaN;
      const indices = rows.map(row => Number(row.getAttribute('aria-rowindex'))).filter(n => Number.isInteger(n) && n > 0);
      if (rawRowCount !== null && (!Number.isSafeInteger(rowCount) || (rowCount !== -1 && rowCount < rows.length))) {
        return { error: 'TABLE_ROWS_UNSUPPORTED' };
      }
      const virtual = (!Number.isFinite(rowCount) && grid.scrollHeight > grid.clientHeight) || rowCount === -1 || rowCount > rows.length || (indices.length > 0 &&
        (indices[0] > 2 || indices.some((index, i) => i > 0 && index !== indices[i - 1] + 1)));
      const recs = [];
      const positions = [];
      const seenRowIndex = new Map();
      let size = 0;
      let missingIndex = false;
      for (const r of rows) {
        if (r.querySelector('[role="columnheader"]')) continue;
        const cells = [...r.querySelectorAll('[role="gridcell"], [role="cell"]')].filter(visible);
        if (cells.length !== hdrs.length || !cells.every(validColumn) || !validIndex(r, 'aria-colindex', 1) ||
            r.querySelector('[role="rowheader"],[role="row"]') ||
            r.querySelectorAll('[role="gridcell"], [role="cell"]').length !== cells.length) {
          return { error: 'TABLE_ROWS_UNSUPPORTED' };
        }
        const vals = cells.map(readGridCell);
        if (vals.includes(null)) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        size += vals.reduce((acc, v) => acc + v.length + 8, 0);
        if (recs.length >= 2000 || size > 256 * 1024) return { error: 'TABLE_READ_LIMIT' };
        const rawIdx = r.getAttribute('aria-rowindex');
        if (rawIdx !== null && (!/^[1-9]\d*$/.test(rawIdx) || !Number.isSafeInteger(Number(rawIdx)) ||
            Number(rawIdx) < 2 || (rowCount > 0 && Number(rawIdx) > rowCount))) {
          return { error: 'TABLE_ROWS_UNSUPPORTED' };
        }
        const idxNum = rawIdx !== null && rawIdx !== '' ? Number(rawIdx) : NaN;
        const recObj = Object.fromEntries(hdrs.map((h, i) => [h, vals[i]]));
        if (!Number.isInteger(idxNum) || idxNum < 2) {
          missingIndex = true;
          positions.push(NaN);
          recs.push(recObj);
        } else if (seenRowIndex.has(idxNum)) {
          return { error: 'COLLECTION_DATA_CHANGED' };
        } else {
          seenRowIndex.set(idxNum, recObj);
          positions.push(idxNum - 1);
          recs.push(recObj);
        }
      }
      if (!recs.length || grid.closest?.('[aria-busy="true"]')) return {error:'FULL_SCOPE_UNVERIFIED'};
      const indexUnverified = virtual && (missingIndex || !Number.isSafeInteger(rowCount) || rowCount <= 1);
      return { columns: hdrs, records: recs, pagination: detectPagination(grid), tableKind: 'aria_grid', virtual,
        ...(virtual ? {
          grid_indices: positions,
          grid_total: Number.isSafeInteger(rowCount) ? rowCount - 1 : null,
          ...(indexUnverified ? { grid_index_unverified: true } : {}),
        } : {}) };
    };
    const parsed = (requireUniqueTable ? grids : grids.slice(index - 1,index)).map(matchGrid).filter(Boolean);
    if (!parsed.length) return null;
    if (requireUniqueTable && parsed.length > 1) return { error: 'AMBIGUOUS_TABLE' };
    return parsed[0];
  };

  const dataTables = tables.filter(candidate => !isLayoutWrapperTable(candidate));
  const matchingTables = expectedHeaders.length ? dataTables.filter(candidate => {
    const resolved = resolveHeaderGrid(headerRows(candidate));
    if (resolved.error) return false;
    return expectedHeaders.every(header => resolved.columns.includes(header));
  }) : [];
  if (requireUniqueTable && matchingTables.length > 1) return { error: 'AMBIGUOUS_TABLE' };
  const candidates = requireUniqueTable
    ? dataTables.filter(candidate => candidate.tHead?.rows.length || firstHeaderRow(candidate))
    : dataTables;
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
  const resolvedHeaders = resolveHeaderGrid(headers);
  if (resolvedHeaders.error) return { error: resolvedHeaders.error };
  const { columns, totalCols, selectionColumns } = resolvedHeaders;
  if (!validIndex(table, 'aria-colcount', totalCols)) return { error: 'TABLE_HEADERS_UNSUPPORTED' };
  const rowOverhead = columns.reduce((size, column) => size + column.length + 6, 0);
  const records = [];
  const shared = new Set();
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
  if (totalOnly) {
    const pagination = detectPagination(table);
    if (pagination?.declared === 0 && (pagination.hasNext || pagination.declaredPages > 1 ||
        bodies.some(body => [...body.rows].some(row => row !== implicitHeader)) ||
        table.closest?.('.el-table,.ant-table,.layui-table-box,.vxe-table') ||
        table.querySelector?.('.el-loading-mask,.ant-spin-spinning,[aria-busy="true"]'))) {
      return { error: 'FULL_SCOPE_UNVERIFIED' };
    }
    return { columns, records, pagination };
  }
  // Preserve the source column of every vertical span until the host checks the requested mode.
  for (const body of bodies) {
    const activeSpans = [];
    for (const row of body.rows) {
      if (row === implicitHeader) continue;
      const spanning = activeSpans.some(span => span?.remaining);
      if (!visible(row)) return { error: 'TABLE_ROWS_UNSUPPORTED' };
      if (recognizeClassicHeaders && typeof row.matches === 'function' && row.matches('[aria-hidden="true"], .ant-table-measure-row, .ant-table-placeholder, .el-table__empty-block, tr.summary-row, tr[data-row-type="summary"], tr.el-table__row--summary, tr.ant-table-summary')) {
        if (spanning || [...row.cells].some(cell => cell.rowSpan !== 1)) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        continue;
      }
      const rowCells = [...row.cells];
      if (rowCells.some(cell => !visible(cell) || !validSpan(cell, 'rowspan', cell.rowSpan) ||
          !validSpan(cell, 'colspan', cell.colSpan))) return { error: 'TABLE_ROWS_UNSUPPORTED' };
      if (rowCells.length === 1 && rowCells[0].colSpan === totalCols && !rowCells[0].innerText.trim() &&
          !rowCells[0].querySelector('input, select, textarea, button, a, [role="button"]')) {
        if (spanning || rowCells[0].rowSpan !== 1) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        continue;
      }
      const expanded = new Array(totalCols);
      let colCursor = 0;
      let cellIdx = 0;
      let invalid = false;
      while (colCursor < totalCols) {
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
        const cs = cell.colSpan;
        const rs = cell.rowSpan;
        if (cs !== 1 || rs > body.rows.length || (rs > 1 && selectionColumns.has(colCursor)) ||
            !validIndex(cell, 'aria-colindex', colCursor + 1)) {
          invalid = true;
          break;
        }
        const textVal = selectionColumns.has(colCursor) ? cell.innerText.trim() : readCell(cell);
        if (textVal === null) return { error: 'TABLE_ROWS_UNSUPPORTED' };
        expanded[colCursor] = textVal;
        if (rs > 1) {
          shared.add(colCursor);
          activeSpans[colCursor] = { remaining: rs - 1, text: textVal };
        }
        colCursor += 1;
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
  const sharedColumns = [...shared].map(index => columns[index - [...selectionColumns].filter(pos => pos < index).length]);
  return { columns, records, ...(sharedColumns.length && { sharedColumns }), ...(pagination && { pagination }) };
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
      action: 'resolve', spec: pager.nextTarget, pager: true,
    });
    try {
      const snapshot = await targetFrame.evaluateHandle(extractVisibleTable, { ...input, nominated, pin: true });
      try {
        result = await snapshot.evaluate(value => {
          if (!value.pagination?.nodes) return value;
          const { nodes, ...pagination } = value.pagination;
          return { ...value, pagination };
        });
        const hasPinnedNodes = await snapshot.evaluate(value => Boolean(value.pagination?.nodes));
        if (hasPinnedNodes && (result.pagination?.href || (pager.allowInteractive && result.pagination?.hasNext && !result.pagination?.invalid))) {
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
  const sharedColumns = Object.hasOwn(result, 'sharedColumns') ? result.sharedColumns : [];
  delete result.sharedColumns;
  if (!Array.isArray(sharedColumns) || new Set(sharedColumns).size !== sharedColumns.length ||
      sharedColumns.some(name => typeof name !== 'string' || !result.columns?.includes(name))) {
    return { error: 'TABLE_ROWS_UNSUPPORTED' };
  }
  const sharedPositions = sharedColumns.map(name => result.columns.indexOf(name)).sort((a, b) => a - b);
  if (result.columns) {
    const secret = /(?:^|[^a-z0-9])(?:password|passwd|pwd|secret|token|api[_ -]?key|access[_ -]?key|private[_ -]?key|authorization|cookies?|credentials?|pin|cvv|passcode)(?:$|[^a-z0-9])|密码|口令/i;
    const originalCount = result.columns.length;
    result.columns = result.columns.filter(label => !secret.test(label.replace(/([a-z0-9])([A-Z])/g, '$1_$2')));
    if (layout && originalCount !== result.columns.length) return {error:'TABLE_HEADERS_UNSUPPORTED'};
    result.records = result.records.map(record => Object.fromEntries(result.columns.map(label => [label, record[label]])));
  }
  if (result.error) return result;
  if (sharedColumns.length) {
    const mode = pager?.mode ?? 'detail';
    const needed = [...keys, ...requiredHeaders, ...(pager?.columns || [])];
    if ((mode !== 'project' && mode !== 'count') || !keys.length ||
        needed.some(name => sharedColumns.includes(name))) return { error: 'TABLE_ROWS_UNSUPPORTED' };
  }
  if (result.pagination && !pager?.totalOnly && !result.virtual &&
      (result.pagination.declared < result.records.length ||
       (result.pagination.declared === result.records.length && result.pagination.hasNext) ||
       (result.pagination.numbered && result.pagination.page === result.pagination.declaredPages && result.pagination.hasNext))) {
    result.pagination = { ambiguous: true, totalConflict: true, table: result.pagination.table,
      queryGen: result.pagination.queryGen, page: result.pagination.page };
  }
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
  const binding = ['dom-table-evidence-v2', resolved.frameId, tableIndex, result.pagination?.table, layout, keys, sharedPositions];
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
    const customPageKey = pager?.contract?.key ? String(pager.contract.key).toLowerCase() : '';
    const isPageParam = (key) => {
      const lower = key.toLowerCase();
      return ALLOWED_PAGE_PARAM_KEYS.has(lower) || (customPageKey && lower === customPageKey);
    };
    const pageParams = [...start.searchParams].filter(([key]) => isPageParam(key));
    const scopeParams = [...start.searchParams]
      .filter(([key, val]) => !isPageParam(key) && !isIdentityPlaceholderParam(key, [val]))
      .sort(([a, x], [b, y]) => (a < b ? -1 : a > b ? 1 : x < y ? -1 : x > y ? 1 : 0));
    const scopePath = pager?.contract?.kind?.startsWith('path_')
      ? canonicalResourcePath(start.href, pager.contract)
      : null;
    const scope = createHash('sha256').update(JSON.stringify(
      scopePath
        ? [scopePath, binding, scopeParams, table.columns]
        : [start.origin, start.pathname, binding, scopeParams, table.columns],
    )).digest('hex');
    if (pager) {
      // Persist only a digest of the non-page query, frame, table and filter state.
      const filters = Object.entries(pagination.queryFormValues || {}).filter(([key]) => !isPageParam(key)).sort();
      // URL transitions validate the canonical resource separately. The first JSP page
      // can acquire parameters already proven by sibling links and form values.
      const evidence = [binding, table.columns, filters, pagination.queryGen, pagination.numbered,
        pagination.declaredPages, pagination.declared];
      pager.evidenceDigest = createHash('sha256').update(JSON.stringify(evidence)).digest('hex');
      pager.scopeDigest = createHash('sha256').update(JSON.stringify([scope, pager.evidenceDigest])).digest('hex');
    }
    // The transition probe runs before the pager contract is committed. A disappearing
    // next button must not erase independent totals for a numbered final page.
    const terminalWithoutNext = pager?.nextTarget && pagination.diagnostic === 'NEXT_TARGET_NOT_FOUND' &&
      !pagination.hasNext && pagination.numbered && pagination.page > 1 && pagination.page === pagination.declaredPages;
    if (pagination.totals && !pagination.ambiguous && (!pagination.invalid || terminalWithoutNext) &&
        !pager?.totalOnly && !result.virtual) {
      const [totalPages, totalRows] = pagination.totals.split(':').map(Number);
      const urlMatches = pageParams.length <= 1 && (pageParams.length
        ? /^\d+$/.test(pageParams[0][1]) && (
          Number(pageParams[0][1]) === pagination.page ||
          Number(pageParams[0][1]) === pagination.page - 1 ||
          (table.records.length > 0 && Number(pageParams[0][1]) === (pagination.page - 1) * table.records.length)
        )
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
      const curHref = (typeof window !== 'undefined' && window && window.location && window.location.href) || '';
      const routeKeyOf = (rawUrl) => {
        if (!rawUrl || typeof rawUrl !== 'string') return '';
        try {
          const u = curHref ? new URL(rawUrl, curHref) : new URL(rawUrl);
          const p = '/' + String(u.pathname || '').replace(/^\/+|\/+$/g, '');
          const h = String(u.hash || '');
          if (h.startsWith('#/') || h.startsWith('#!/')) {
            const hRoute = h.replace(/^#!?/, '').split('?')[0].replace(/^\/+|\/+$/g, '');
            return u.origin + p + '#/' + hRoute;
          }
          return u.origin + p;
        } catch {
          return '';
        }
      };
      const curRouteKey = routeKeyOf(curHref);
      return ring
        .filter(r => {
          if (r && r.documentUrl && curRouteKey) {
            const recRouteKey = routeKeyOf(r.documentUrl);
            if (recRouteKey && recRouteKey !== curRouteKey) return false;
          }
          return !needle || String(r.urlPath || '').toLowerCase().includes(needle)
            || (Array.isArray(r.sampleKeys) && r.sampleKeys.some(k => String(k).toLowerCase().includes(needle)));
        })
        .slice(-20)
        .reverse()
        .map(r => ({
          reqId: r.reqId,
          method: r.method,
          url: r.url,
          urlPath: r.urlPath,
          documentUrl: r.documentUrl || '',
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
          ...(r.documentUrl ? { documentUrl: r.documentUrl } : {}),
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
  if (minSeq > 0) {
    // Strictly honor post-navigation since_seq: never fall back to unfiltered page_tap
    // (window.__genesisApiRing retains pre-navigation home-page APIs across SPA routes).
    return cdpApis.filter((api) => api.currentQuery !== false).slice(0, 20);
  }
  const pageApis = await readPreCapturedPageApis(page, allowedOrigins, keyword);
  const seen = new Set(cdpApis.map(a => `${a.method}:${a.urlPath}`));
  const merged = cdpApis.filter((api) => api.currentQuery !== false);
  for (const item of pageApis) {
    const key = `${item.method}:${item.urlPath}`;
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  return merged.slice(0, 20);
}

async function inspectPageProfile(page, networkRing, targetKey, allowedOrigins, keyword = '', sinceSeq = 0, observed = null) {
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
        // Profile hints have no verified table binding. Leave counts to the table reader.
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
          pagination: pagKind !== 'none' ? {
            kind: pagKind,
            current_page: activeEl && Number.isSafeInteger(Number(activeEl.textContent.trim()))
              ? Number(activeEl.textContent.trim()) || null : null,
            total_pages: null,
            total_rows: null,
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

  const rawApis = observed || await listMergedApis(page, networkRing, targetKey, keyword, allowedOrigins, sinceSeq);
  const ringRecords = [];
  const apis = rawApis.map(api => {
    const rec = networkRing ? networkRing.getApiRecord(targetKey, api.reqId) : null;
    if (rec && rec.data) ringRecords.push(rec);
    if (!domTablesForAlign.length || !api.itemsPath || !rec || !rec.data) return api;
    const apiItems = extractItemsByPath(rec.data, api.itemsPath);
    const alignment = alignDomTablesWithApi(domTablesForAlign, apiItems, api.sampleKeys);
    return alignment ? { ...api, tableAlignment: alignment } : api;
  });
  const allRingRecords = !observed && networkRing && typeof networkRing.getAllRecords === 'function'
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
  const mainFrame = page.mainFrame();
  if (frame === mainFrame) return { error: 'WORKBENCH_TARGET_UNVERIFIED' };
  // B10: Verify hop-by-hop same-origin ancestor chain up to mainFrame (max depth 4);
  // refuse any cross-origin intermediate frame or detached hierarchy.
  const mainOrigin = new URL(parent).origin;
  const chain = [];
  let cur = frame;
  for (let depth = 0; cur && cur !== mainFrame && depth < 4; depth++) {
    const curUrl = String(cur.url?.() || '');
    if (!isWorkbenchUrlAllowed(curUrl, allowedOrigins) || new URL(curUrl).origin !== mainOrigin) {
      return { error: 'WORKBENCH_FRAME_OUTSIDE_SCOPE' };
    }
    chain.push(cur);
    cur = typeof cur.parentFrame === 'function' ? cur.parentFrame() : null;
  }
  if (cur !== mainFrame || !chain.length) return { error: 'WORKBENCH_FRAME_OUTSIDE_SCOPE' };

  const stopped = () => {
    if (page.isClosed() || page.url() !== parent) return 'WORKBENCH_PAGE_CHANGED';
    if (resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== frame) return 'WORKBENCH_PAGE_CHANGED';
    let check = frame;
    for (const expectedFrame of chain) {
      if (check !== expectedFrame) return 'WORKBENCH_PAGE_CHANGED';
      check = typeof check.parentFrame === 'function' ? check.parentFrame() : null;
    }
    return check === mainFrame ? '' : 'WORKBENCH_PAGE_CHANGED';
  };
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
      let x = rect.x + rect.width / 2;
      let y = rect.y + rect.height / 2;
      if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          !el.contains(document.elementFromPoint(x, y))) return null;
      // Walk up same-origin enclosing frames/framesets verifying visibility and hit-test at each hop.
      let win = window;
      for (let hop = 0; hop < 4 && win && win !== win.top; hop++) {
        let host;
        try { host = win.frameElement; } catch { return null; }
        if (!host || !host.checkVisibility({opacityProperty:true,visibilityProperty:true})) return null;
        const bounds = host.getBoundingClientRect();
        const px = bounds.x + host.clientLeft + x;
        const py = bounds.y + host.clientTop + y;
        let parentDoc;
        try { parentDoc = win.parent.document; } catch { return null; }
        if (parentDoc.elementFromPoint(px, py) !== host) return null;
        x = px;
        y = py;
        win = win.parent;
      }
      if (win !== window.top) return null;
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

const ALLOWED_RESPONSE_CHARSETS = new Map([
  ['utf-8', 'utf-8'],
  ['utf8', 'utf-8'],
  ['gbk', 'gbk'],
  ['gb2312', 'gbk'],
  ['gb18030', 'gb18030'],
]);

function extractDeclaredCharset(contentType) {
  const raw = String(contentType || '');
  const matches = [...raw.matchAll(/;\s*charset\s*=\s*"?([A-Za-z0-9._-]+)"?/gi)].map((m) => m[1].toLowerCase());
  if (!matches.length) return 'utf-8';
  const normalized = new Set(matches.map((c) => ALLOWED_RESPONSE_CHARSETS.get(c) || `unsupported:${c}`));
  if (normalized.size > 1) throw new SyntaxError('Conflicting charset declaration');
  const only = [...normalized][0];
  if (only.startsWith('unsupported:')) throw new SyntaxError(`Unsupported charset: ${only}`);
  return only;
}

function parseSnapshotJson(body, options = {}) {
  const encoding = extractDeclaredCharset(options?.contentType);
  let text;
  if (typeof body === 'string') {
    // B12: Pre-decoded string cannot recover non-UTF-8 bytes or U+FFFD corruption.
    if (encoding !== 'utf-8' || body.includes('\uFFFD')) {
      throw new SyntaxError('Raw bytes required for non-UTF-8 or corrupted response');
    }
    text = body;
  } else {
    text = new TextDecoder(encoding, { fatal: true }).decode(body);
    if (text.includes('\uFFFD')) {
      throw new SyntaxError('Replacement character detected in decoded response');
    }
  }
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

async function* captureSnapshotPages(page, rec, args, itemsPath, pageParam, maxPages, maxRecords, checkpoint) {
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
  if (isCursor && start === '') setPosition(originUrl, pageParam, null);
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
      if (position !== null && position !== '') setPosition(url, pageParam, position);
      if (snapshot) setPosition(url, 'workpal_snapshot', snapshot);
      if (checkpoint) await checkpoint();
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
        payload = parseSnapshotJson(body, { contentType: response.headers()['content-type'] });
      } catch {
        cut('COLLECTION_RESPONSE_INVALID');
        break;
      } finally {
        await response?.dispose().catch(() => {});
        if (checkpoint) await checkpoint();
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
      return inspectPage(parseSnapshotJson(body, { contentType: response.headers()['content-type'] }), itemsPath) || { reason: 'COLLECTION_RESPONSE_INVALID' };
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
    if (position !== null) {
      if (plan.checkpoint) setPosition(url, pageParam, position);
      else url.searchParams.set(pageParam, position);
    }
    if (seen.has(position)) return finish('CURSOR_LOOP');
    seen.add(position);
    let batch = null;
    for (let attempt = 0; attempt <= retryBackoffMs.length; attempt++) {
      if (changed()) return finish('WORKBENCH_PAGE_CHANGED');
      if (plan.checkpoint) await plan.checkpoint();
      const timeout = Math.min(pageTimeoutMs, deadline - Date.now());
      if (timeout <= 0) return finish('COLLECTION_TIMEOUT');
      batch = await readOrdinaryPage(page, url, plan.headers, timeout, plan.itemsPath);
      if (plan.checkpoint) await plan.checkpoint();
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

async function* captureOrdinaryPages(page, rec, args, itemsPath, pageParam, maxPages, maxRecords, checkpoint) {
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
  const fixed = args.observation_version === 1
    ? start.search.slice(1).split('&').filter(segment => segment.split('=')[0] !== pageParam)
    : scope;
  const digest = createHash('sha256').update(JSON.stringify([start.origin, start.pathname, itemsPath, fixed, args.record_key, pageParam])).digest('hex');
  if (args.expected_scope_digest && args.expected_scope_digest !== digest) return { error: 'COLLECTION_SCOPE_MISMATCH' };
  let moved = false;
  const navigate = frame => { if (frame === page.mainFrame()) moved = true; };
  const changed = () => moved || page.isClosed() || page.url() !== documentUrl;
  const plan = { start, pageParam, cursor, offset, base: position === '0' ? 0 : 1, checkpoint,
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
  if ((args.fetch_all_pages !== undefined && args.fetch_all_pages !== false) ||
      args.stream || args.continuation || !Array.isArray(ids) || !ids.length || ids.length > 29 ||
      ids.some(id => typeof id !== 'string' || !id || id.length > 120) ||
      new Set([first.reqId, ...ids]).size !== ids.length + 1 || first.method !== 'POST') {
    return { error: 'POST_PAGINATION_BLOCKED' };
  }
  const pages = [first, ...ids.map(id => ring.getApiRecord(targetKey, id))];
  const url = new URL(first.url);
  const param = args.page_param || first.post?.param || detectApiPaginationParams(first.url, first.reqBodyJson, first.reqBodyForm).pageParam;
  if (typeof param !== 'string' || !ALLOWED_PAGE_PARAM_KEYS.has(param.toLowerCase())) return { error: 'INVALID_PAGE_PARAM' };
  if (args.observation_version !== undefined || ring.observationFor?.(targetKey)) {
    const error = observedPost.verify(pages, record => ring.isCurrentQuery(targetKey, record));
    if (error) return { error };
    if (first.post.param !== param || first.itemsPath !== itemsPath ||
        !args.scope_filters || typeof args.scope_filters !== 'object' || Array.isArray(args.scope_filters)) {
      return { error: 'COLLECTION_SCOPE_MISMATCH' };
    }
  }
  const cursor = /^(cursor|after)$/i.test(param);
  const offset = OFFSET_PARAM_KEYS.has(param.toLowerCase());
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
// Changing URL.searchParams also normalizes unrelated query bytes. Keep the original filters intact.
function setPosition(url, param, position) {
  const parts = url.search ? url.search.slice(1).split('&') : [];
  const index = parts.findIndex(part => part.split('=')[0] === param);
  if (index >= 0) parts.splice(index, 1);
  if (position != null) parts.splice(index < 0 ? parts.length : index, 0, param + '=' + encodeURIComponent(position));
  url.search = parts.join('&');
}

function matchesGetScope(rec, args) {
  const url = new URL(rec.url);
  const param = args.page_param || detectApiPaginationParams(rec.url).pageParam || 'pageNum';
  const position = url.searchParams.get(param);
  if (!ALLOWED_PAGE_PARAM_KEYS.has(param.toLowerCase()) || url.searchParams.getAll(param).length > 1 ||
      (position !== null && !url.search.slice(1).split('&').some(p => p.split('=')[0] === param)) ||
      [...url.searchParams.keys()].some(k => k !== param && ALLOWED_PAGE_PARAM_KEYS.has(k.toLowerCase()))) return false;
  if (args.fetch_all_pages && position !== null && (/^(cursor|after)$/i.test(param) ? !!position :
      position !== '0' && (position !== '1' || OFFSET_PARAM_KEYS.has(param.toLowerCase())))) return false;
  if (args.scope_filters === undefined) return true;
  const scope = [...url.searchParams].filter(([key]) => key !== param && !PAGE_SIZE_PARAM_KEYS.has(key.toLowerCase()));
  return args.scope_filters && typeof args.scope_filters === 'object' && !Array.isArray(args.scope_filters) &&
    !scope.some(([key]) => SECRET_JSON_KEY_RE.test(key)) &&
    JSON.stringify(sortedScopeFilters(scope)) === JSON.stringify(sortedScopeFilters(Object.entries(args.scope_filters)));
}

async function executeBoundSource(name, args, { page, ring, target, current, identity, origins, policy }) {
  const failure = error => ({ ok: false, error });
  if (!page || !isWorkbenchUrlAllowed(page.url(), origins)) return failure('WORKBENCH_PAGE_OUTSIDE_SCOPE');
  const capture = name === 'workbench_capture_api';
  const streaming = capture && args.stream_pages === true;
  try {
    if (args.release_stream === true && capture && args.observation_version === 1 &&
        args.bindingId === ring.observationFor(target)?.bindingId && /^[0-9a-f]{32}$/.test(args.stream_id)) {
      await releaseStream(page, args.stream_id);
      return { ok: true, observation_version: 1, released: true };
    }
    const bound = sourceBinding.bind(page, ring, target, args, current, identity);
    await bound.checkpoint();
    if (!bound.valid() || (args.expected_url !== undefined && args.expected_url !== page.url()) ||
        (capture && (args.observed_page_ids || args.fetch_all_pages) && policy !== 'guided_auto') ||
        (capture && bound.rec.method === 'GET' && (args.fetch_all_pages || args.scope_filters !== undefined) &&
          !matchesGetScope(bound.rec, args))) throw new Error();
    let data;
    if (!capture) {
      data = inspectApiSchema(ring, target, args.req_id, args.keyword || '', 400, origins);
    } else if (args.verify_only === true) {
      data = {};
    } else {
      data = await captureApiDataset(page, ring, target, args, origins, policy, bound.checkpoint);
    }
    await bound.checkpoint();
    if (!bound.valid() || !data || data.error || (capture && !args.verify_only && data.ok !== true)) {
      if (streaming && data?.continuation) await releaseStream(page, args.stream_id);
      return failure(data?.error || 'WORKBENCH_QUERY_SCOPE_CHANGED');
    }
    return { ...data, ...bound.receipt, ok: true };
  } catch {
    if (streaming) await releaseStream(page, args.stream_id).catch(() => {});
    return failure('WORKBENCH_QUERY_SCOPE_CHANGED');
  }
}

function retireBoundStream(page, bindingId) {
  const state = pageStreams.get(page);
  if (state?.bindingId === bindingId) releaseStream(page, state.id).catch(() => {});
}

async function releaseStream(page, id) {
  const state = pageStreams.get(page);
  if (!state || !id || state.id !== id) return;
  state.cancelled = true;
  clearTimeout(state.timer);
  if (state.busy) return;
  pageStreams.delete(page);
  await state.iterator.return();
}

async function pullPage(page, target, args, create, checkpoint) {
  const { continuation, ...plan } = args;
  const binding = JSON.stringify([target, page.url(), plan]);
  let state = pageStreams.get(page);
  if (continuation) {
    if (!state || state.busy || state.cancelled || state.binding !== binding || state.token !== continuation) {
      return { error: 'COLLECTION_SCOPE_MISMATCH' };
    }
    clearTimeout(state.timer);
  } else {
    if (state?.busy || state?.id) return { error: 'DATASET_BUSY' };
    if (state) {
      state.busy = true;
      clearTimeout(state.timer);
      await state.iterator.return();
    }
    state = { binding, bindingId: args.bindingId, id: args.stream_id, busy: false, sequence: 0 };
    state.iterator = create(checkpoint && (async () => {
      await state.checkpoint();
      if (state.cancelled) throw new Error('COLLECTION_INTERRUPTED');
    }));
    pageStreams.set(page, state);
  }
  state.checkpoint = checkpoint;
  state.busy = true;
  try {
    const { done, value } = await state.iterator.next();
    if (state.cancelled) throw new Error('COLLECTION_INTERRUPTED');
    if (done) {
      if (pageStreams.get(page) === state) pageStreams.delete(page);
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
    if (pageStreams.get(page) === state) pageStreams.delete(page);
    await state.iterator.return().catch(() => {});
    throw error;
  } finally {
    state.busy = false;
  }
}

async function captureApiDataset(page, networkRing, targetKey, args, allowedOrigins, policy, checkpoint) {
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
    if (args.observation_version !== undefined || reqId.startsWith('cdp-api-')) return { error: 'API_RECORD_NOT_FOUND' };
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
  const stillCurrent = () => page.url?.() === sourcePage &&
    (fromPageTap || !networkRing?.isCurrentQuery || networkRing.isCurrentQuery(targetKey, rec));
  // A POST chain proves currentness through its last start, never by promoting the first to a current single page.
  if (args.observed_page_ids === undefined && !stillCurrent()) return { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
  // G4-08 / G4-12: Re-verify bound document/query generation & initiation evidence right before reading (fail-closed)!
  if (args.expected_document_generation !== undefined &&
      (rec.documentGeneration === undefined ||
        Number(rec.documentGeneration) !== Number(args.expected_document_generation))) {
    return { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
  }
  if (args.expected_query_generation !== undefined &&
      (rec.queryGeneration === undefined ||
        Number(rec.queryGeneration) !== Number(args.expected_query_generation))) {
    return { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
  }
  if (args.expected_query_scope_digest !== undefined &&
      (rec.queryScopeDigest === undefined ||
        String(rec.queryScopeDigest) !== String(args.expected_query_scope_digest))) {
    return { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
  }
  if ((args.expected_query_generation !== undefined || args.expected_document_generation !== undefined) &&
      rec.initiationVerified !== true) {
    return { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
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
  const create = guard => (rec.snapshotProtocol ? captureSnapshotPages : captureOrdinaryPages)(
    page, rec, args, itemsPath, pageParam, maxPages, maxRecords, guard);
  const result = stream ? await pullPage(page, targetKey, args, create, checkpoint) : (await create(checkpoint).next()).value;
  return stillCurrent() ? result : { error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
}

async function collectVirtualGrid(page, args, origins, initial, maxPages, maxRecords, signal, budget) {
  if (initial.grid_index_unverified) {
    return { error: 'VIRTUAL_INDEX_UNVERIFIED' };
  }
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
    let lastAnchorTop = 0;
    let backtracks = 0;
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
      for (let attempt = 0; attempt < 10; attempt++) {
        await page.waitForTimeout(25);
        const view = await readVisibleTable(page, args.table_index, origins, args.required_headers || [], initial.frame_id, url);
        if (changed() || view.error) return finish(view.error || 'WORKBENCH_PAGE_CHANGED');
        if (view.grid_index_unverified) return finish('VIRTUAL_INDEX_UNVERIFIED');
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
      if (!window) return finish('COLLECTION_PAGE_GAP');
      if (pages && window.grid_indices[0] > records.length) {
        // C16: Bounded anchor backtrack within the same verified snapshot when variable row heights jump past the overlap.
        if (backtracks < 3 && position.top - lastAnchorTop > 1) {
          backtracks++;
          top = lastAnchorTop + Math.floor((position.top - lastAnchorTop) / 2);
          continue;
        }
        return finish('COLLECTION_PAGE_GAP');
      }
      backtracks = 0;
      lastAnchorTop = position.top;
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

// Universal pagination parameter whitelist (Layer 2 fallback when no sibling pager links exist).
const PAGE_NUMBER_KEYS = new Set([
  'p', 'pn', 'pg', 'cp', 'pno',
  'page', 'pagenum', 'page_num', 'pageno', 'page_no', 'pagenumber', 'page_number',
  'current', 'currentpage', 'current_page', 'curpage', 'cur_page', 'currpage', 'curr_page',
  'nowpage', 'now_page', 'gotopage', 'goto_page', 'topage', 'to_page',
  'pageindex', 'page_index', 'pageidx', 'page_idx', 'page[number]',
]);

function isIdentityPlaceholderParam(key, values) {
  return Array.isArray(values) && values.length === 1 && /^\d{1,6}$/.test(key) && values[0] === key;
}

function isSafePaginationParamName(key) {
  if (typeof key !== 'string' || !key || key.length > 64) return false;
  if (!/^[A-Za-z0-9_.\[\]-]+$/.test(key)) return false;
  if (HIGH_RISK_QUERY_KEY_RE.test(key) || SECRET_JSON_KEY_RE.test(key)) return false;
  return true;
}

// Preserve raw percent-encoded values so GBK/non-UTF-8 JSP query parameters compare byte-accurately,
// while normalizing hex escape case (%e5 -> %E5) and '+' vs '%20' spaces.
function parseRawQueryMap(urlObj) {
  const map = new Map();
  const rawSearch = (urlObj.search || '').replace(/^\?/, '');
  if (!rawSearch) return map;
  for (const part of rawSearch.split('&')) {
    if (!part) continue;
    const eq = part.indexOf('=');
    const rawKey = eq >= 0 ? part.slice(0, eq) : part;
    const rawVal = eq >= 0 ? part.slice(eq + 1) : '';
    let key = rawKey;
    try { key = decodeURIComponent(rawKey.replace(/\+/g, ' ')); } catch { /* keep raw */ }
    let decodedVal = null;
    try { decodedVal = decodeURIComponent(rawVal.replace(/\+/g, ' ')); } catch { /* non-UTF8 (e.g. GBK) */ }
    const normRaw = rawVal
      .replace(/\+/g, '%20')
      .replace(/%[0-9a-f]{2}/gi, (m) => m.toUpperCase());
    const list = map.get(key) || [];
    list.push({ raw: normRaw, decoded: decodedVal });
    map.set(key, list);
  }
  return map;
}

function canonicalScopeSnapshot(urlObj, excludeKey = null) {
  const map = parseRawQueryMap(urlObj);
  const out = {};
  for (const key of [...map.keys()].sort()) {
    if (excludeKey !== null && key === excludeKey) continue;
    out[key] = map.get(key).map(v => v.raw);
  }
  return out;
}

function decodeValueList(entries) {
  return entries.map(e => e.decoded);
}

function expectedPageParamValue(contract, pageNum) {
  if (contract.kind === 'query_1based' || contract.kind === 'path_1based') return String(pageNum);
  if (contract.kind === 'query_0based' || contract.kind === 'path_0based') return String(pageNum - 1);
  if (contract.kind === 'query_offset' || contract.kind === 'path_offset') return String((pageNum - 1) * contract.step);
  return null;
}

function canonicalResourcePath(urlStr, contract) {
  let u;
  try { u = new URL(urlStr); } catch { return ''; }
  if (!contract || !contract.kind.startsWith('path_')) return `${u.origin}${u.pathname}`;
  const segs = u.pathname.split('/');
  const { segIdx, prefix, suffix, baseSegments } = contract;
  if (segs.length === baseSegments.length) {
    const sameStatic = baseSegments.every((s, idx) => idx === segIdx || segs[idx] === s);
    const curSeg = segs[segIdx] || '';
    if (sameStatic && curSeg.startsWith(prefix) && curSeg.endsWith(suffix)) {
      const mid = curSeg.slice(prefix.length, suffix.length ? curSeg.length - suffix.length : curSeg.length);
      if (/^\d+$/.test(mid)) return `${u.origin}${baseSegments.join('/')}`;
    }
  }
  // Allow page 1 without the trailing page segment (e.g. /list -> /list/2, /list/ -> /list/2, or /list -> /list/page/2).
  const trimmedSegs = u.pathname.length > 1 && u.pathname.endsWith('/') ? segs.slice(0, -1) : segs;
  if (trimmedSegs.length === segIdx && trimmedSegs.every((s, idx) => s === baseSegments[idx])) {
    return `${u.origin}${baseSegments.join('/')}`;
  }
  if (trimmedSegs.length === segIdx - 1 && /^(?:page|p)$/i.test(baseSegments[segIdx - 1] || '') &&
      trimmedSegs.every((s, idx) => s === baseSegments[idx])) {
    return `${u.origin}${baseSegments.join('/')}`;
  }
  return `${u.origin}${u.pathname}`;
}

function matchUrlAgainstContract(urlStr, expectedPage, contract, lockedScope) {
  let u;
  try { u = new URL(urlStr); } catch { return false; }
  if (u.origin !== contract.origin || u.hash !== contract.hash) return false;
  const expectedVal = expectedPageParamValue(contract, expectedPage);
  if (expectedVal === null) return false;

  if (contract.kind.startsWith('query_')) {
    if (u.pathname !== contract.pathname) return false;
    const rawMap = parseRawQueryMap(u);
    const targetEntries = rawMap.get(contract.key) || [];
    if (targetEntries.length !== 1 || targetEntries[0].raw !== expectedVal) return false;
    if (lockedScope) {
      const curScope = canonicalScopeSnapshot(u, contract.key);
      if (JSON.stringify(curScope) !== JSON.stringify(lockedScope)) return false;
    }
    return true;
  }

  if (contract.kind.startsWith('path_')) {
    const segs = u.pathname.split('/');
    if (segs.length !== contract.baseSegments.length) return false;
    const expectedSeg = `${contract.prefix}${expectedVal}${contract.suffix}`;
    for (let i = 0; i < segs.length; i++) {
      if (i === contract.segIdx ? segs[i] !== expectedSeg : segs[i] !== contract.baseSegments[i]) return false;
    }
    if (lockedScope) {
      const curScope = canonicalScopeSnapshot(u, null);
      if (JSON.stringify(curScope) !== JSON.stringify(lockedScope)) return false;
    }
    return true;
  }
  return false;
}

function inferNumericProgression(valA, pageA, valB, pageB, pageSize) {
  if (!/^\d+$/.test(valA) || !/^\d+$/.test(valB)) return null;
  const nA = Number(valA);
  const nB = Number(valB);
  if (!Number.isSafeInteger(nA) || !Number.isSafeInteger(nB) || nA === nB) return null;
  if (nA === pageA && nB === pageB) return { mode: '1based', step: 1 };
  if (nA === pageA - 1 && nB === pageB - 1) return { mode: '0based', step: 1 };
  if (pageSize > 0 && nA === (pageA - 1) * pageSize && nB === (pageB - 1) * pageSize) {
    return { mode: 'offset', step: pageSize };
  }
  return null;
}

function diffSiblingUrlPair(urlStrA, pageA, urlStrB, pageB, pageSize) {
  if (pageA === pageB || pageA < 1 || pageB < 1) return null;
  let a, b;
  try { a = new URL(urlStrA); b = new URL(urlStrB); } catch { return null; }
  if (a.origin !== b.origin || a.hash !== b.hash) return null;

  // Mode 1: Query-parameter progression (supports ANY safe param name, 1-based / 0-based / offset).
  if (a.pathname === b.pathname) {
    const mapA = parseRawQueryMap(a);
    const mapB = parseRawQueryMap(b);
    const allKeys = new Set([...mapA.keys(), ...mapB.keys()]);
    const changed = [...allKeys].filter(k =>
      JSON.stringify((mapA.get(k) || []).map(v => v.raw)) !== JSON.stringify((mapB.get(k) || []).map(v => v.raw)));
    if (changed.length !== 1) return null;
    const [key] = changed;
    if (!isSafePaginationParamName(key)) return null;
    const valsA = mapA.get(key) || [];
    const valsB = mapB.get(key) || [];
    if (valsA.length !== 1 || valsB.length !== 1) return null;
    const prog = inferNumericProgression(valsA[0].raw, pageA, valsB[0].raw, pageB, pageSize);
    if (!prog) return null;
    const scope = canonicalScopeSnapshot(a, key);
    return {
      contract: {
        kind: `query_${prog.mode}`,
        key,
        step: prog.step,
        origin: a.origin,
        pathname: a.pathname,
        hash: a.hash,
      },
      scope,
    };
  }

  // Mode 2: Path-segment progression (e.g. /list/2 -> /list/3, /list_2.html -> /list_3.html).
  if (JSON.stringify(canonicalScopeSnapshot(a, null)) !== JSON.stringify(canonicalScopeSnapshot(b, null))) return null;
  if (HIGH_RISK_ACTION_RE.test(a.pathname) || HIGH_RISK_ACTION_RE.test(b.pathname)) return null;
  const segA = a.pathname.split('/');
  const segB = b.pathname.split('/');
  if (segA.length !== segB.length) return null;
  const diffIdx = [];
  for (let i = 0; i < segA.length; i++) {
    if (segA[i] !== segB[i]) diffIdx.push(i);
  }
  if (diffIdx.length !== 1) return null;
  const [segIdx] = diffIdx;
  const sA = segA[segIdx];
  const sB = segB[segIdx];
  let pLen = 0;
  while (pLen < sA.length && pLen < sB.length && sA[pLen] === sB[pLen]) pLen++;
  // Backtrack prefix if it stopped mid-number.
  while (pLen > 0 && /\d/.test(sA[pLen - 1])) pLen--;
  let sLen = 0;
  while (sLen < (sA.length - pLen) && sLen < (sB.length - pLen) && sA[sA.length - 1 - sLen] === sB[sB.length - 1 - sLen]) sLen++;
  while (sLen > 0 && /\d/.test(sA[sA.length - sLen])) sLen--;
  const prefix = sA.slice(0, pLen);
  const suffix = sLen ? sA.slice(sA.length - sLen) : '';
  const numA = sA.slice(pLen, sA.length - sLen);
  const numB = sB.slice(pLen, sB.length - sLen);
  const prog = inferNumericProgression(numA, pageA, numB, pageB, pageSize);
  if (!prog) return null;
  const baseSegments = segA.map((s, idx) => (idx === segIdx ? `${prefix}{page}${suffix}` : s));
  return {
    contract: {
      kind: `path_${prog.mode}`,
      segIdx,
      prefix,
      suffix,
      step: prog.step,
      baseSegments,
      origin: a.origin,
      pathname: a.pathname,
      hash: a.hash,
    },
    scope: canonicalScopeSnapshot(a, null),
  };
}

// Layer 1: Infer pagination contract and canonical scope purely from sibling links in the same pager container.
function inferPagerContract(siblingLinks, nextHref, currentPage, pageSize, allowedOrigins) {
  const byPage = new Map();
  const candidates = Array.isArray(siblingLinks) ? [...siblingLinks] : [];
  if (nextHref && Number.isSafeInteger(currentPage) && currentPage >= 1) {
    candidates.push({ page: currentPage + 1, href: nextHref });
  }
  for (const item of candidates) {
    if (!item || !Number.isSafeInteger(item.page) || item.page < 1 || typeof item.href !== 'string') continue;
    if (allowedOrigins && !isWorkbenchUrlAllowed(item.href, allowedOrigins)) continue;
    if (byPage.has(item.page)) {
      if (byPage.get(item.page) !== item.href) return null;
    } else {
      byPage.set(item.page, item.href);
    }
  }
  const entries = [...byPage.entries()].sort((x, y) => x[0] - y[0]);
  if (entries.length < 2) return null;
  const nextPage = currentPage + 1;
  const anchorIdx = entries.findIndex(([p]) => p === nextPage);
  const firstIdx = anchorIdx >= 0 ? anchorIdx : 0;
  const otherIdx = firstIdx === 0 ? 1 : 0;
  const inferred = diffSiblingUrlPair(
    entries[firstIdx][1], entries[firstIdx][0],
    entries[otherIdx][1], entries[otherIdx][0],
    pageSize,
  );
  if (!inferred) return null;
  // Every sibling link in the pager must agree with the inferred contract & canonical scope.
  for (const [pg, href] of entries) {
    if (!matchUrlAgainstContract(href, pg, inferred.contract, inferred.scope)) return null;
  }
  return { tier: 'sibling_inferred', ...inferred };
}

function formValuesMatchQuery(formVals, queryEntries) {
  if (!Array.isArray(formVals) || !formVals.length) return false;
  const decoded = decodeValueList(queryEntries);
  if (decoded.some(v => v === null || v.includes('\uFFFD'))) return false;
  if (formVals.length !== decoded.length) return false;
  const a = [...formVals].map(v => String(v).trim()).sort();
  const b = [...decoded].map(v => String(v).trim()).sort();
  return a.every((v, i) => v === b[i]);
}

function formConflictsWithQuery(queryFormValues, key, queryEntries) {
  if (!queryFormValues || !Object.hasOwn(queryFormValues, key)) return false;
  const decoded = decodeValueList(queryEntries);
  // Non-UTF-8 (e.g. GBK) encoded query bytes cannot be safely compared as UTF-8 strings against DOM values;
  // sibling consistency + totalRows/columns checks still guard against drift.
  if (decoded.some(v => v === null || v.includes('\uFFFD'))) return false;
  return !formValuesMatchQuery(queryFormValues[key], queryEntries);
}

// Validate adopting initial page-1 -> page-2 query scope without permitting filter drift or high-risk params.
function validateInitialScopeAdoption(beforeUrlObj, afterUrlObj, excludeKey, options = {}) {
  const { siblingProven = false, queryFormValues = null, page1Count = 0 } = options;
  const beforeMap = parseRawQueryMap(beforeUrlObj);
  const afterMap = parseRawQueryMap(afterUrlObj);
  const addedKeys = [];

  // 1. Every existing non-pagination param already in Page 1's URL MUST be preserved identically.
  for (const [key, bEntries] of beforeMap.entries()) {
    if (excludeKey !== null && key === excludeKey) continue;
    const bRaws = bEntries.map(e => e.raw);
    const aEntries = afterMap.get(key) || [];
    const aRaws = aEntries.map(e => e.raw);
    if (JSON.stringify(bRaws) === JSON.stringify(aRaws)) continue;
    // Dropping an empty param (k="") or identity placeholder is harmless; altering any non-empty filter is forbidden.
    if (!aRaws.length && (bRaws.every(v => v === '') || isIdentityPlaceholderParam(key, bRaws))) continue;
    return { ok: false, changedKeys: [key] };
  }

  // 2. Every NEW non-pagination param appearing on Page 2 must pass strict safety & scope-drift checks.
  for (const [key, aEntries] of afterMap.entries()) {
    if (excludeKey !== null && key === excludeKey) continue;
    if (beforeMap.has(key)) continue;
    addedKeys.push(key);
    if (HIGH_RISK_QUERY_KEY_RE.test(key) || SECRET_JSON_KEY_RE.test(key)) {
      return { ok: false, changedKeys: addedKeys };
    }
    const aRaws = aEntries.map(e => e.raw);
    const aDecoded = decodeValueList(aEntries);
    const isHarmless =
      isIdentityPlaceholderParam(key, aRaws) ||
      aRaws.every(v => v === '') ||
      (PAGE_SIZE_PARAM_KEYS.has(key.toLowerCase()) && aRaws.length === 1 && /^\d+$/.test(aRaws[0]) &&
        Number(aRaws[0]) >= Math.max(1, page1Count));
    if (isHarmless) continue;
    if (siblingProven) {
      // Sibling links proved this exact filter set is the pager's canonical scope (e.g. POST-filtered JSP list);
      // reject only if a visible search form control on the page explicitly contradicts the value.
      if (formConflictsWithQuery(queryFormValues, key, aEntries)) {
        return { ok: false, changedKeys: addedKeys };
      }
      continue;
    }
    // Layer 2 (single link, no siblings): non-harmless new filter MUST be explicitly corroborated by the page form.
    if (queryFormValues && Object.hasOwn(queryFormValues, key) && formValuesMatchQuery(queryFormValues[key], aEntries)) {
      continue;
    }
    if (aDecoded.some(v => v === null)) {
      return { ok: false, changedKeys: addedKeys };
    }
    return { ok: false, changedKeys: addedKeys };
  }

  return { ok: true, changedKeys: addedKeys };
}

// Unified Layer 1 + Layer 2 page transition matcher.
// Returns { contract, scope, tier, key } or null on scope mismatch.
function matchPageTransition(before, after, current, state = {}, context = {}) {
  if (!before || !after || before === after) return null;
  let a, b;
  try { a = new URL(before); b = new URL(after); } catch { return null; }
  if (a.origin !== b.origin || a.hash !== b.hash) return null;
  if (HIGH_RISK_ACTION_RE.test(b.pathname)) return null;

  const { siblingLinks = null, queryFormValues = null, pageSize = 0, allowedOrigins = null } = context;

  // Fast path: contract already locked from Page 1 -> Page 2. Zero scope drift allowed!
  if (state.contract) {
    if (!matchUrlAgainstContract(after, current + 1, state.contract, state.scope)) return null;
    return {
      contract: state.contract,
      scope: state.scope,
      tier: state.tier || 'locked',
      key: state.contract.key || `${state.contract.kind}:${state.contract.segIdx}`,
    };
  }

  // Layer 1: Self-proving sibling pager contract (supports ANY safe param name, 1-based / 0-based / offset / path).
  const siblingInferred = inferPagerContract(siblingLinks, after, current, pageSize, allowedOrigins);
  if (siblingInferred && matchUrlAgainstContract(after, current + 1, siblingInferred.contract, siblingInferred.scope)) {
    const { contract, scope } = siblingInferred;
    if (contract.kind.startsWith('query_')) {
      if (a.pathname !== contract.pathname) return null;
      if (current === 1) {
        const adopted = validateInitialScopeAdoption(a, b, contract.key, {
          siblingProven: true, queryFormValues, page1Count: pageSize,
        });
        if (!adopted.ok) return null;
      } else {
        if (JSON.stringify(canonicalScopeSnapshot(a, contract.key)) !== JSON.stringify(scope)) return null;
      }
      const fromEntries = parseRawQueryMap(a).get(contract.key) || [];
      const expectedFrom = expectedPageParamValue(contract, current);
      if (fromEntries.length > 1) return null;
      if (fromEntries.length === 1 && fromEntries[0].raw !== expectedFrom) return null;
      if (!fromEntries.length && current !== 1) return null;
      return { contract, scope, tier: 'sibling_inferred', key: contract.key };
    }
    // Path-based sibling contract: verify before URL is same canonical resource and query scope adopts safely.
    if (canonicalResourcePath(before, contract) !== canonicalResourcePath(after, contract)) return null;
    if (current === 1) {
      const adopted = validateInitialScopeAdoption(a, b, null, {
        siblingProven: true, queryFormValues, page1Count: pageSize,
      });
      if (!adopted.ok) return null;
    } else {
      if (JSON.stringify(canonicalScopeSnapshot(a, null)) !== JSON.stringify(scope)) return null;
    }
    return { contract, scope, tier: 'sibling_inferred', key: `${contract.kind}:${contract.segIdx}` };
  }

  // Layer 2: Single-link fallback (expanded standard page/offset parameter keys + safe initial scope adoption).
  if (a.pathname === b.pathname) {
    const mapA = parseRawQueryMap(a);
    const mapB = parseRawQueryMap(b);
    const allKeys = new Set([...mapA.keys(), ...mapB.keys()]);
    const changed = [...allKeys].filter(k =>
      JSON.stringify((mapA.get(k) || []).map(v => v.raw)) !== JSON.stringify((mapB.get(k) || []).map(v => v.raw)));
    const pageCandidates = [];
    for (const key of changed) {
      const lower = key.toLowerCase();
      if (!PAGE_NUMBER_KEYS.has(lower) && !OFFSET_PARAM_KEYS.has(lower)) continue;
      const fromEntries = mapA.get(key) || [];
      const toEntries = mapB.get(key) || [];
      if (fromEntries.length > 1 || toEntries.length !== 1 || !/^\d+$/.test(toEntries[0].raw)) continue;
      const toVal = Number(toEntries[0].raw);
      const hasFrom = fromEntries.length === 1;
      if (hasFrom && !/^\d+$/.test(fromEntries[0].raw)) continue;
      const fromVal = hasFrom ? Number(fromEntries[0].raw) : null;

      if (PAGE_NUMBER_KEYS.has(lower)) {
        if (toVal === current + 1 && (!hasFrom ? current === 1 : fromVal === current)) {
          pageCandidates.push({ key, kind: 'query_1based', step: 1 });
        } else if (toVal === current && hasFrom && fromVal === current - 1) {
          pageCandidates.push({ key, kind: 'query_0based', step: 1 });
        }
      } else if (OFFSET_PARAM_KEYS.has(lower) && pageSize > 0) {
        if (toVal === current * pageSize && (!hasFrom ? current === 1 : fromVal === (current - 1) * pageSize)) {
          pageCandidates.push({ key, kind: 'query_offset', step: pageSize });
        }
      }
    }
    if (pageCandidates.length !== 1) return null;
    const picked = pageCandidates[0];
    // Reject conflicting duplicate page parameters (e.g. both page=2 and pageNo=1 present simultaneously).
    if ([...allKeys].some(k => k !== picked.key && (PAGE_NUMBER_KEYS.has(k.toLowerCase()) || OFFSET_PARAM_KEYS.has(k.toLowerCase())))) {
      return null;
    }
    if (current === 1) {
      const adopted = validateInitialScopeAdoption(a, b, picked.key, {
        siblingProven: false, queryFormValues, page1Count: pageSize,
      });
      if (!adopted.ok) return null;
    } else if (changed.length !== 1) {
      return null;
    }
    const contract = {
      kind: picked.kind,
      key: picked.key,
      step: picked.step,
      origin: a.origin,
      pathname: a.pathname,
      hash: a.hash,
    };
    const scope = canonicalScopeSnapshot(b, picked.key);
    return { contract, scope, tier: 'single_link', key: picked.key };
  }

  // Layer 2 path fallback: /list/1 -> /list/2, /list -> /list/2, /list/ -> /list/2, or /list -> /list/page/2.
  const segA = a.pathname.split('/');
  const cleanSegA = a.pathname.length > 1 && a.pathname.endsWith('/') ? segA.slice(0, -1) : segA;
  const segB = b.pathname.split('/');
  let pathContract = null;
  if (segA.length === segB.length) {
    const inferred = diffSiblingUrlPair(before, current, after, current + 1, pageSize);
    if (inferred && inferred.contract.kind.startsWith('path_')) pathContract = inferred.contract;
  }
  if (!pathContract && current === 1 && segB.length === cleanSegA.length + 1 &&
      cleanSegA.every((s, idx) => s === segB[idx]) && segB[segB.length - 1] === '2') {
    pathContract = {
      kind: 'path_1based', segIdx: segB.length - 1, prefix: '', suffix: '', step: 1,
      baseSegments: [...cleanSegA, '{page}'], origin: a.origin, pathname: b.pathname, hash: a.hash,
    };
  } else if (!pathContract && current === 1 && segB.length === cleanSegA.length + 2 &&
      cleanSegA.every((s, idx) => s === segB[idx]) && /^(?:page|p)$/i.test(segB[cleanSegA.length]) && segB[segB.length + 1] === '2') {
    pathContract = {
      kind: 'path_1based', segIdx: segB.length - 1, prefix: '', suffix: '', step: 1,
      baseSegments: [...cleanSegA, segB[cleanSegA.length], '{page}'], origin: a.origin, pathname: b.pathname, hash: a.hash,
    };
  }
  if (pathContract) {
    if (current === 1) {
      const adopted = validateInitialScopeAdoption(a, b, null, {
        siblingProven: false, queryFormValues, page1Count: pageSize,
      });
      if (!adopted.ok) return null;
    } else if (JSON.stringify(canonicalScopeSnapshot(a, null)) !== JSON.stringify(canonicalScopeSnapshot(b, null))) {
      return null;
    }
    return {
      contract: pathContract,
      scope: canonicalScopeSnapshot(b, null),
      tier: 'single_link_path',
      key: `${pathContract.kind}:${pathContract.segIdx}`,
    };
  }
  return null;
}

function classifyPageTransition(before, observation, state = {}) {
  const obsPage = observation?.page ?? null;
  const obsKeys = Array.isArray(observation?.keys) ? observation.keys : [];
  const obsQuery = observation?.query ?? null;
  const obsQgen = observation?.queryGen ?? null;
  const busy = Boolean(observation?.busy);

  if (!before) {
    if (obsPage !== null && obsPage !== 1) {
      return { decision: 'blocked', reason: 'COLLECTION_START_REQUIRED' };
    }
    if (busy) {
      state.lastSig = null;
      state.stableHits = 0;
      return { decision: 'wait', reason: null };
    }
    return { decision: 'advanced', reason: null };
  }

  const prevQgen = before.queryGen ?? null;
  if (Number.isInteger(prevQgen) && Number.isInteger(obsQgen) && obsQgen < prevQgen) {
    return { decision: 'blocked', reason: 'STALE_QUERY_RESPONSE' };
  }
  if (before.query != null && obsQuery != null && obsQuery !== before.query) {
    return { decision: 'blocked', reason: 'COLLECTION_SCOPE_MISMATCH' };
  }

  const prevPage = before.page ?? null;
  const prevKeys = Array.isArray(before.keys) ? before.keys : [];
  const seenPages = new Set(Array.isArray(before.seenPages) ? before.seenPages : (prevPage !== null ? [prevPage] : []));
  const seenKeys = new Set(Array.isArray(before.seenKeys) ? before.seenKeys : prevKeys);

  const pageChanged = prevPage !== null && obsPage !== null && obsPage !== prevPage;
  const keysChanged = JSON.stringify(obsKeys) !== JSON.stringify(prevKeys);

  if (busy || (!pageChanged && !keysChanged) || (pageChanged && !keysChanged && prevKeys.length > 0)) {
    state.lastSig = null;
    state.stableHits = 0;
    return { decision: 'wait', reason: null };
  }

  if (prevPage !== null && obsPage !== null && (obsPage !== prevPage + 1 || seenPages.has(obsPage))) {
    return { decision: 'blocked', reason: 'COLLECTION_PAGE_GAP' };
  }

  if (new Set(obsKeys).size !== obsKeys.length || obsKeys.some((k) => seenKeys.has(k))) {
    return { decision: 'blocked', reason: 'COLLECTION_DUPLICATE_KEY' };
  }

  const sig = JSON.stringify([obsPage, obsKeys]);
  if (state.lastSig === sig) {
    state.stableHits = (state.stableHits || 0) + 1;
  } else {
    state.lastSig = sig;
    state.stableHits = 1;
  }
  if (state.stableHits >= 2) {
    return { decision: 'advanced', reason: null };
  }
  return { decision: 'wait', reason: null };
}

function pageTransition(before, after, current, parameter) {
  const matched = matchPageTransition(before, after, current, {}, {});
  if (!matched) return null;
  if (parameter && matched.key !== parameter) return null;
  return matched.key;
}

// L1 deterministic pagination target preparation (runs inside target document).
// Centers the pager target within both viewport and scrollable ancestors, and performs
// one bounded avoidance scroll if a non-modal fixed/sticky top or bottom chrome bar covers it.
function preparePagerTargetDom({ target }) {
  if (!target || !target.isConnected) return { scrollAction: 'none' };
  const vw = window.innerWidth || document.documentElement?.clientWidth || 1024;
  const vh = window.innerHeight || document.documentElement?.clientHeight || 768;
  const MODAL_SEL = [
    '[role="dialog"]', '[role="alertdialog"]', '[aria-modal="true"]', 'dialog[open]',
    '.el-dialog__wrapper', '.el-overlay', '.el-message-box__wrapper',
    '.ant-modal-wrap', '.ant-modal-mask', '.v-modal', '.modal.show', '.modal.in',
    '.layui-layer-shade', '.layui-layer-dialog',
    '.el-loading-mask', '.ant-spin-spinning', '.ivu-spin-show-text', '[aria-busy="true"]',
  ].join(',');
  const INTERACTIVE_SEL = 'a[href],button,input,select,textarea,[role="button"],[role="link"],[onclick],[tabindex]:not([tabindex="-1"])';
  const trustedMask = globalThis.__workpalTrustedMask;
  const activeGen = globalThis.__workpalAutomationGuard?.generation
    ? String(globalThis.__workpalAutomationGuard.generation) : '';
  const isTrustedMask = (hit) => {
    if (!hit || !trustedMask || hit !== trustedMask.node) return false;
    if (activeGen && trustedMask.generation && trustedMask.generation !== activeGen) return false;
    return true;
  };
  const reaches = (hit) => Boolean(hit && (hit === target || target.contains(hit)));
  const getClippedFragments = (el) => {
    const bounds = el.getBoundingClientRect();
    if (!(bounds.width > 0 && bounds.height > 0)) return [];
    let clipLeft = 0, clipTop = 0, clipRight = vw, clipBottom = vh;
    let anc = el.parentElement;
    for (let d = 0; anc && anc !== document.documentElement && d < 16; d++, anc = anc.parentElement) {
      try {
        const st = getComputedStyle(anc);
        if (/(?:auto|scroll|hidden|clip)/.test(`${st.overflowX} ${st.overflowY}`)) {
          const ar = anc.getBoundingClientRect();
          clipLeft = Math.max(clipLeft, ar.left);
          clipTop = Math.max(clipTop, ar.top);
          clipRight = Math.min(clipRight, ar.right);
          clipBottom = Math.min(clipBottom, ar.bottom);
        }
      } catch { /* ignore */ }
    }
    const raw = typeof el.getClientRects === 'function' ? Array.from(el.getClientRects()) : [bounds];
    const frags = raw.filter(r => r && r.width > 0 && r.height > 0);
    const list = frags.length ? frags : [bounds];
    const out = [];
    for (const f of list) {
      const l = Math.max(f.left, clipLeft);
      const t = Math.max(f.top, clipTop);
      const r = Math.min(f.right, clipRight);
      const b = Math.min(f.bottom, clipBottom);
      if (r - l >= 1 && b - t >= 1) out.push({ left: l, top: t, width: r - l, height: b - t });
    }
    return out;
  };
  const hitStackAt = (x, y) => {
    if (typeof document.elementsFromPoint === 'function') {
      return (document.elementsFromPoint(x, y) || []).filter(el => !isTrustedMask(el));
    }
    const single = document.elementFromPoint(x, y);
    return single && !isTrustedMask(single) ? [single] : [];
  };
  const offsets = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75], [0.25, 0.25], [0.75, 0.25]];
  const probe = () => {
    const frags = getClippedFragments(target);
    let blocker = null;
    for (const frag of frags) {
      for (const [fx, fy] of offsets) {
        const stack = hitStackAt(frag.left + frag.width * fx, frag.top + frag.height * fy);
        const topEl = stack[0] || null;
        if (reaches(topEl)) return { reachable: true, blocker: null };
        if (!blocker && topEl) blocker = topEl;
      }
    }
    return { reachable: false, blocker };
  };
  const findFixedEdgeChrome = (el) => {
    if (!el || el.closest?.(INTERACTIVE_SEL)) return null;
    let cur = el;
    for (let d = 0; cur && cur !== document.body && cur !== document.documentElement && d < 8; d++, cur = cur.parentElement) {
      if (cur.matches?.(MODAL_SEL)) return null;
      let st;
      try { st = getComputedStyle(cur); } catch { return null; }
      if (st.position === 'fixed' || st.position === 'sticky') {
        const r = cur.getBoundingClientRect();
        if (!(r.height > 0 && r.height <= 140 && r.height <= vh * 0.25)) return null;
        if (cur.querySelector?.(MODAL_SEL)) return null;
        if (r.top <= 8 && r.bottom <= vh * 0.28) return { edge: 'top', rect: r };
        if (r.bottom >= vh - 8 && r.top >= vh * 0.72) return { edge: 'bottom', rect: r };
        return null;
      }
    }
    return null;
  };

  if (probe().reachable) return { scrollAction: 'none' };

  try {
    target.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  } catch {
    try { target.scrollIntoView(true); } catch { /* ignore */ }
  }
  let anc = target.parentElement;
  for (let d = 0; anc && anc !== document.documentElement && d < 12; d++, anc = anc.parentElement) {
    try {
      const st = getComputedStyle(anc);
      const ar = anc.getBoundingClientRect();
      const tr = target.getBoundingClientRect();
      if (/(?:auto|scroll)/.test(st.overflowY) && anc.scrollHeight > anc.clientHeight) {
        if (tr.top < ar.top + 4 || tr.bottom > ar.bottom - 4) {
          anc.scrollTop += (tr.top + tr.height / 2) - (ar.top + ar.height / 2);
        }
      }
      if (/(?:auto|scroll)/.test(st.overflowX) && anc.scrollWidth > anc.clientWidth) {
        if (tr.left < ar.left + 4 || tr.right > ar.right - 4) {
          anc.scrollLeft += (tr.left + tr.width / 2) - (ar.left + ar.width / 2);
        }
      }
    } catch { /* ignore */ }
  }

  const afterCenter = probe();
  if (afterCenter.reachable) return { scrollAction: 'center_scroll' };

  const chrome = findFixedEdgeChrome(afterCenter.blocker);
  if (chrome) {
    const tr = target.getBoundingClientRect();
    const delta = chrome.edge === 'bottom'
      ? Math.ceil(tr.bottom - chrome.rect.top + 16)
      : -Math.ceil(chrome.rect.bottom - tr.top + 16);
    if (delta !== 0) {
      let scrolled = false;
      let scroller = target.parentElement;
      for (let d = 0; scroller && scroller !== document.documentElement && d < 12; d++, scroller = scroller.parentElement) {
        try {
          const st = getComputedStyle(scroller);
          if (/(?:auto|scroll)/.test(st.overflowY) && scroller.scrollHeight > scroller.clientHeight) {
            const before = scroller.scrollTop;
            scroller.scrollTop += delta;
            if (scroller.scrollTop !== before) {
              scrolled = true;
              break;
            }
          }
        } catch { /* ignore */ }
      }
      if (!scrolled && typeof window.scrollBy === 'function') {
        window.scrollBy(0, delta);
      }
      return { scrollAction: 'avoid_fixed_bar' };
    }
  }
  return { scrollAction: 'center_scroll' };
}

// L1 deterministic pagination target liveness & occlusion verification (runs inside target document).
// Strictly blocks real modals, overlays, loading masks, interactive occluders, offscreen/clip traps,
// and detached/replaced targets, while avoiding false positives from fixed top/bottom chrome bars
// or narrow-viewport layout clipping (e.g. side-by-side AI drawer) when no modal blocks the page.
function verifyPagerTargetDom({ target, table, scoped }, { other, formSelector = '', checkDisabled = false, requireScopedContains = false } = {}) {
  if (!other || target !== other.target || table !== other.table || scoped !== other.scoped) {
    return { ok: false, subReason: 'node_replaced' };
  }
  if (!target.isConnected || !table?.isConnected) {
    return { ok: false, subReason: 'node_detached' };
  }
  if (requireScopedContains && !scoped?.contains(target)) {
    return { ok: false, subReason: 'outside_scope' };
  }
  const rowEl = target.closest('tr, [role="row"]');
  if (rowEl) {
    const isAriaRow = rowEl.getAttribute?.('role') === 'row';
    const rowTable = rowEl.closest?.('table');
    const inOuterLayoutTable = !isAriaRow && Boolean(rowTable && rowTable !== table && rowTable.contains(table));
    const inTableFooter = !isAriaRow && Boolean(target.closest('tfoot'));
    if (!inOuterLayoutTable && !inTableFooter) {
      return { ok: false, subReason: 'inside_row' };
    }
  }
  if (checkDisabled && (target.disabled ||
      target.closest('[aria-disabled="true"], .disabled, .is-disabled, .ant-pagination-disabled, .layui-disabled'))) {
    return { ok: false, subReason: 'target_disabled' };
  }
  if (!target.checkVisibility({ opacityProperty: true, visibilityProperty: true })) {
    return { ok: false, subReason: 'not_visible' };
  }
  if (formSelector) {
    const forms = [...document.querySelectorAll(formSelector)];
    if (forms.length !== 1 || !forms[0].contains(target)) {
      return { ok: false, subReason: 'form_mismatch' };
    }
  }
  const rect = target.getBoundingClientRect();
  if (!(rect.width > 0 && rect.height > 0)) {
    return { ok: false, subReason: 'zero_bounds' };
  }

  const vw = window.innerWidth || document.documentElement?.clientWidth || 1024;
  const vh = window.innerHeight || document.documentElement?.clientHeight || 768;
  const baseMeta = {
    rect: { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) },
    viewport: { w: Math.round(vw), h: Math.round(vh) },
  };
  const MODAL_SEL = [
    '[role="dialog"]', '[role="alertdialog"]', '[aria-modal="true"]', 'dialog[open]',
    '.el-dialog__wrapper', '.el-overlay', '.el-message-box__wrapper',
    '.ant-modal-wrap', '.ant-modal-mask', '.v-modal', '.modal.show', '.modal.in',
    '.layui-layer-shade', '.layui-layer-dialog',
    '.el-loading-mask', '.ant-spin-spinning', '.ivu-spin-show-text', '[aria-busy="true"]',
  ].join(',');
  const INTERACTIVE_SEL = 'a[href],button,input,select,textarea,[role="button"],[role="link"],[onclick],[tabindex]:not([tabindex="-1"])';
  const trustedMask = globalThis.__workpalTrustedMask;
  const activeGen = globalThis.__workpalAutomationGuard?.generation
    ? String(globalThis.__workpalAutomationGuard.generation) : '';
  const isTrustedMask = (hit) => {
    if (!hit || !trustedMask || hit !== trustedMask.node) return false;
    if (activeGen && trustedMask.generation && trustedMask.generation !== activeGen) return false;
    return true;
  };
  const reaches = (hit) => Boolean(hit && (hit === target || target.contains(hit)));
  const blockerMeta = (el) => {
    if (!el) return {};
    let pos = '';
    try { pos = getComputedStyle(el).position || ''; } catch { /* ignore */ }
    return {
      hitTag: String(el.tagName || '').toLowerCase(),
      ...(el.getAttribute?.('role') ? { hitRole: String(el.getAttribute('role')).slice(0, 32) } : {}),
      ...(pos ? { hitPos: pos } : {}),
    };
  };
  const hitStackAt = (x, y) => {
    if (typeof document.elementsFromPoint === 'function') {
      return (document.elementsFromPoint(x, y) || []).filter(el => !isTrustedMask(el));
    }
    const single = document.elementFromPoint(x, y);
    return single && !isTrustedMask(single) ? [single] : [];
  };
  const isNonInteractiveEdgeChrome = (el) => {
    if (!el || el.closest?.(INTERACTIVE_SEL)) return false;
    let cur = el;
    for (let d = 0; cur && cur !== document.body && cur !== document.documentElement && d < 8; d++, cur = cur.parentElement) {
      if (cur.matches?.(MODAL_SEL)) return false;
      let st;
      try { st = getComputedStyle(cur); } catch { return false; }
      if (st.position === 'fixed' || st.position === 'sticky') {
        const r = cur.getBoundingClientRect();
        if (!(r.height > 0 && r.height <= 140 && r.height <= vh * 0.25)) return false;
        if (cur.querySelector?.(MODAL_SEL)) return false;
        const hugsTop = r.top <= 8 && r.bottom <= vh * 0.28;
        const hugsBottom = r.bottom >= vh - 8 && r.top >= vh * 0.72;
        return hugsTop || hugsBottom;
      }
    }
    return false;
  };

  let clipLeft = 0, clipTop = 0, clipRight = vw, clipBottom = vh;
  let smallClipTrap = false;
  let clippedByWideShell = false;
  let anc = target.parentElement;
  for (let d = 0; anc && anc !== document.documentElement && d < 16; d++, anc = anc.parentElement) {
    try {
      const st = getComputedStyle(anc);
      if (/(?:auto|scroll|hidden|clip)/.test(`${st.overflowX} ${st.overflowY}`)) {
        const ar = anc.getBoundingClientRect();
        const clipsX = /(?:hidden|clip)/.test(st.overflowX) && (rect.right > ar.right + 1 || rect.left < ar.left - 1);
        const clipsY = /(?:hidden|clip)/.test(st.overflowY) && (rect.bottom > ar.bottom + 1 || rect.top < ar.top - 1);
        if (clipsX || clipsY) {
          if (ar.width < Math.min(240, vw * 0.5) || ar.height < 60) smallClipTrap = true;
          else clippedByWideShell = true;
        }
        clipLeft = Math.max(clipLeft, ar.left);
        clipTop = Math.max(clipTop, ar.top);
        clipRight = Math.min(clipRight, ar.right);
        clipBottom = Math.min(clipBottom, ar.bottom);
      }
    } catch { /* ignore */ }
  }

  const rawRects = typeof target.getClientRects === 'function' ? Array.from(target.getClientRects()) : [rect];
  const validFragments = rawRects.filter(r => r && r.width > 0 && r.height > 0);
  const fragments = validFragments.length ? validFragments : [rect];
  const clippedFragments = [];
  for (const f of fragments) {
    const l = Math.max(f.left, clipLeft);
    const t = Math.max(f.top, clipTop);
    const r = Math.min(f.right, clipRight);
    const b = Math.min(f.bottom, clipBottom);
    if (r - l >= 1 && b - t >= 1) {
      clippedFragments.push({ left: l, top: t, width: r - l, height: b - t });
    }
  }

  const offsets = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75], [0.25, 0.25], [0.75, 0.25]];
  let firstBlocker = null;
  let interactiveBlocker = null;
  let sawEdgeChromeBypass = false;
  for (const frag of clippedFragments) {
    for (const [fx, fy] of offsets) {
      const stack = hitStackAt(frag.left + frag.width * fx, frag.top + frag.height * fy);
      const topEl = stack[0] || null;
      if (reaches(topEl)) return { ok: true, subReason: 'reachable' };
      if (!firstBlocker && topEl) firstBlocker = topEl;
      if (topEl && !topEl.contains(target) && topEl.closest?.(INTERACTIVE_SEL)) {
        interactiveBlocker ||= topEl;
      }
      const targetIdx = stack.findIndex(el => reaches(el));
      if (targetIdx > 0) {
        const above = stack.slice(0, targetIdx);
        if (above.every(el => isNonInteractiveEdgeChrome(el))) {
          sawEdgeChromeBypass = true;
        }
      }
    }
  }

  const hasBlockingModalOverlay = () => {
    try {
      for (const el of document.querySelectorAll(MODAL_SEL)) {
        if (isTrustedMask(el) || el.contains(target)) continue;
        const st = getComputedStyle(el);
        if (st.pointerEvents === 'none') continue;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
        return el;
      }
    } catch { /* ignore */ }
    const grid = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75]];
    for (const [gx, gy] of grid) {
      const stack = hitStackAt(vw * gx, vh * gy);
      const topEl = stack[0];
      if (!topEl || topEl === document.body || topEl === document.documentElement) continue;
      let cur = topEl;
      for (let d = 0; cur && cur !== document.body && cur !== document.documentElement && d < 6; d++, cur = cur.parentElement) {
        if (isTrustedMask(cur) || cur.contains(target)) break;
        let st;
        try { st = getComputedStyle(cur); } catch { break; }
        if (st.pointerEvents === 'none') continue;
        if (st.position === 'fixed' || st.position === 'sticky') {
          const r = cur.getBoundingClientRect();
          if (r.width * r.height >= 0.45 * vw * vh) return cur;
        }
      }
    }
    const tr = table.getBoundingClientRect();
    const tl = Math.max(tr.left, 0), tt = Math.max(tr.top, 0);
    const tri = Math.min(tr.right, vw), tb = Math.min(tr.bottom, vh);
    if (tri - tl >= 4 && tb - tt >= 4) {
      const tHit = hitStackAt((tl + tri) / 2, (tt + tb) / 2)[0] || null;
      const tableWrap = table.closest?.('.el-table, .ant-table, .vxe-table') || null;
      const sameTableWrap = Boolean(tableWrap && tHit && tHit.closest?.('.el-table, .ant-table, .vxe-table') === tableWrap);
      if (tHit && tHit !== table && !table.contains(tHit) && !tHit.contains(table) && !sameTableWrap && !isNonInteractiveEdgeChrome(tHit)) {
        let cur = tHit;
        for (let d = 0; cur && cur !== document.body && cur !== document.documentElement && d < 6; d++, cur = cur.parentElement) {
          let st;
          try { st = getComputedStyle(cur); } catch { break; }
          if (cur.matches?.(MODAL_SEL) || st.position === 'fixed' || st.position === 'absolute') {
            return cur;
          }
        }
      }
    }
    return null;
  };

  const modalBlocker = hasBlockingModalOverlay();
  if (modalBlocker) {
    return { ok: false, subReason: 'modal_occluded', meta: { ...baseMeta, ...blockerMeta(modalBlocker) } };
  }

  if (clippedFragments.length > 0) {
    if (interactiveBlocker) {
      return { ok: false, subReason: 'interactive_occluded', meta: { ...baseMeta, ...blockerMeta(interactiveBlocker) } };
    }
    if (sawEdgeChromeBypass) {
      return { ok: true, subReason: 'fixed_bar_bypass', meta: { ...baseMeta, ...blockerMeta(firstBlocker) } };
    }
    return { ok: false, subReason: 'occluded', meta: { ...baseMeta, ...blockerMeta(firstBlocker) } };
  }

  const tableRect = table.getBoundingClientRect();
  const inNormalLayout = rect.left >= -200 && rect.top >= -200 &&
    rect.left <= Math.max(vw, tableRect.right) + 400 &&
    rect.top <= Math.max(vh, tableRect.bottom) + 400;
  const clippedByViewportOrShell = !smallClipTrap &&
    (rect.right > vw || rect.left < 0 || rect.bottom > vh || rect.top < 0 || clippedByWideShell);
  if (inNormalLayout && clippedByViewportOrShell) {
    return { ok: true, subReason: 'viewport_clip_bypass', meta: baseMeta };
  }
  return { ok: false, subReason: 'clipped_or_offscreen', meta: baseMeta };
}

// L2 high-risk / auth / business-action modal text guard (shared by DOM notice dismissal & native dialog guard).
const HIGH_RISK_DIALOG_TEXT_RE = /(登录已过期|登录超时|会话过期|重新登录|请先登录|身份验证|安全验证|验证码|图形码|滑块验证|短信验证|密码|二次确认|确认删除|彻底删除|不可恢复|确认提交|确认审批|审批通过|确认驳回|确认作废|确认注销|确认支付|立即支付|确认付款|打款|转账|提现|退款|扣款|归档并关闭|session\s*expired|sign\s*in|log\s*in|log\s*out|password|captcha|otp|verify\s*code|confirm\s*delete|permanently\s*delete|confirm\s*payment|confirm\s*submit|approve|reject)/i;

// L2 safe notice-dialog dismissal (runs inside target document).
// Strictly limited to non-interactive, non-auth, non-form, low-risk announcement/notice modals.
// Never clicks buttons inside POST/submit forms or dialogs containing inputs, passwords, or high-risk text.
function dismissSafeNoticeDialogDom({ highRiskTextSource, highRiskActionSource }) {
  const highRiskTextRe = new RegExp(highRiskTextSource, 'i');
  const highRiskActionRe = new RegExp(highRiskActionSource, 'i');
  const SAFE_DISMISS_LABEL_RE = /^(?:确定|确认|好的|知道了|我知道了|关闭|关掉|取消|暂不提醒|不再提示|稍后再说|跳过|ok|confirm|got\s*it|close|dismiss|cancel|×|✕|✖|x)$/i;
  const NOTICE_MODAL_SEL = [
    '[role="dialog"]', '[role="alertdialog"]', '[aria-modal="true"]', 'dialog[open]',
    '.el-dialog__wrapper', '.el-overlay', '.el-message-box__wrapper',
    '.ant-modal-wrap', '.modal.show', '.modal.in', '.layui-layer-dialog', '.layui-layer',
  ].join(',');
  const LOADING_SEL = '.el-loading-mask,.ant-spin-spinning,.ivu-spin-show-text,[aria-busy="true"]';
  const trustedMask = globalThis.__workpalTrustedMask;
  const activeGen = globalThis.__workpalAutomationGuard?.generation
    ? String(globalThis.__workpalAutomationGuard.generation) : '';
  const isTrustedMask = (el) => {
    if (!el || !trustedMask || el !== trustedMask.node) return false;
    if (activeGen && trustedMask.generation && trustedMask.generation !== activeGen) return false;
    return true;
  };
  const isVisibleEl = (el) => {
    if (!el || !el.isConnected) return false;
    let st;
    try { st = getComputedStyle(el); } catch { return false; }
    if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0 || st.pointerEvents === 'none') return false;
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    if (typeof el.checkVisibility === 'function' && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    return true;
  };

  if ([...document.querySelectorAll(LOADING_SEL)].some(el => !isTrustedMask(el) && isVisibleEl(el))) {
    return { dismissed: false, refuseReason: 'loading_active' };
  }

  const modals = [...document.querySelectorAll(NOTICE_MODAL_SEL)]
    .map((el, idx) => ({ el, idx }))
    .filter(({ el }) => !isTrustedMask(el) && isVisibleEl(el))
    .sort((a, b) => {
      const za = Number.parseInt(getComputedStyle(a.el).zIndex, 10) || 0;
      const zb = Number.parseInt(getComputedStyle(b.el).zIndex, 10) || 0;
      if (zb !== za) return zb - za;
      return b.idx - a.idx;
    })
    .map(({ el }) => el);
  // Prefer the innermost dialog container if a wrapper contains a nested dialog.
  const modal = modals.find(m => !modals.some(other => other !== m && m.contains(other))) || modals[0] || null;
  if (!modal) return { dismissed: false, refuseReason: 'no_notice_modal' };

  if (modal.querySelector('input[type="password"], input[type="file"]')) {
    return { dismissed: false, refuseReason: 'dialog_auth_or_input' };
  }
  const editableInputs = [...modal.querySelectorAll('input, textarea, select')].filter((el) => {
    const t = String(el.getAttribute('type') || 'text').toLowerCase();
    return !['hidden', 'button', 'submit', 'reset'].includes(t) && isVisibleEl(el);
  });
  if (editableInputs.length > 0) {
    return { dismissed: false, refuseReason: 'dialog_has_form_inputs' };
  }

  const modalText = String(modal.innerText || modal.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 800);
  if (highRiskTextRe.test(modalText)) {
    return { dismissed: false, refuseReason: 'dialog_high_risk_text' };
  }

  const btnSel = 'button, a, [role="button"], input[type="button"], .el-dialog__headerbtn, .ant-modal-close, .layui-layer-close, .close';
  const rawButtons = [...modal.querySelectorAll(btnSel)].filter((btn) => {
    if (!isVisibleEl(btn) || btn.disabled || btn.closest('[aria-disabled="true"], .disabled, .is-disabled')) return false;
    const form = btn.closest('form');
    if (form) {
      const method = String(form.getAttribute('method') || 'GET').toUpperCase();
      const bType = String(btn.getAttribute('type') || (btn.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase();
      if (method === 'POST' || bType === 'submit') return false;
    }
    return true;
  });

  const scored = [];
  for (const btn of rawButtons) {
    const rawLabel = [
      btn.innerText, btn.value, btn.getAttribute('aria-label'), btn.getAttribute('title'),
    ].map(v => String(v || '').replace(/\s+/g, ' ').trim()).find(Boolean) || '';
    const isCloseIconClass = btn.matches('.el-dialog__headerbtn, .ant-modal-close, .layui-layer-close, .close');
    const label = rawLabel || (isCloseIconClass ? 'close' : '');
    if (!label || highRiskActionRe.test(label) || !SAFE_DISMISS_LABEL_RE.test(label)) continue;
    let priority = 3;
    let buttonKind = 'confirm';
    if (/^(?:我知道了|知道了|好的|暂不提醒|不再提示|稍后再说|跳过|got\s*it|dismiss)$/i.test(label)) {
      priority = 1;
      buttonKind = 'acknowledge';
    } else if (/^(?:关闭|关掉|close|×|✕|✖|x)$/i.test(label) || isCloseIconClass) {
      priority = 2;
      buttonKind = 'close';
    } else if (/^(?:确定|确认|ok|confirm)$/i.test(label)) {
      priority = 2;
      buttonKind = 'confirm';
    } else if (/^(?:取消|cancel)$/i.test(label)) {
      priority = 4;
      buttonKind = 'cancel';
    }
    scored.push({ btn, priority, buttonKind });
  }

  if (!scored.length) return { dismissed: false, refuseReason: 'no_safe_dismiss_button' };
  scored.sort((a, b) => a.priority - b.priority);
  const chosen = scored[0];
  chosen.btn.click();
  return { dismissed: true, buttonKind: chosen.buttonKind };
}

async function tryDismissNoticeDialogForPager(page, frame, currentUrl, allowedOrigins, stopped, options = {}) {
  const { allowNoticeDialogDismiss = false, dialogBudget = null, existingGuard = null, phase = 'pager' } = options;
  if (!allowNoticeDialogDismiss) return { dismissed: false, blockedReason: '' };
  if (dialogBudget && dialogBudget.count >= 3) {
    writeDiagnostic('pager_notice_dialog_refused', { phase, refuseReason: 'budget_exhausted' });
    return { dismissed: false, blockedReason: '' };
  }
  const guard = existingGuard || await attachAutoSafeRequestGuard(page, currentUrl, allowedOrigins).catch(() => null);
  try {
    const outcome = await frame.evaluate(dismissSafeNoticeDialogDom, {
      highRiskTextSource: HIGH_RISK_DIALOG_TEXT_RE.source,
      highRiskActionSource: HIGH_RISK_ACTION_RE.source,
    });
    if (!outcome?.dismissed) {
      writeDiagnostic('pager_notice_dialog_refused', {
        phase,
        refuseReason: outcome?.refuseReason || 'refused',
      });
      return { dismissed: false, blockedReason: guard?.blockedReason || '' };
    }
    if (dialogBudget) dialogBudget.count += 1;
    // Poll briefly until modal closes or CDP guard triggers (fast-exit once modal is gone).
    const settleUntil = Date.now() + 450;
    while (Date.now() < settleUntil) {
      if (guard?.blockedReason || stopped()) break;
      await page.waitForTimeout(50);
      const stillOpen = await frame.evaluate(() => {
        const sel = '[role="dialog"],[role="alertdialog"],[aria-modal="true"],dialog[open],.el-dialog__wrapper,.el-overlay,.el-message-box__wrapper,.ant-modal-wrap,.modal.show,.modal.in,.layui-layer-dialog,.layui-layer';
        return [...document.querySelectorAll(sel)].some((el) => {
          const st = getComputedStyle(el);
          if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0 || st.pointerEvents === 'none') return false;
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        });
      }).catch(() => false);
      if (!stillOpen) {
        await page.waitForTimeout(40);
        break;
      }
    }
    if (guard?.blockedReason) {
      writeDiagnostic('pager_notice_dialog_refused', {
        phase,
        refuseReason: 'network_guard_blocked',
        blockedReason: guard.blockedReason,
      });
      return { dismissed: false, blockedReason: guard.blockedReason };
    }
    writeDiagnostic('pager_notice_dialog_dismissed', {
      phase,
      buttonKind: outcome.buttonKind || 'confirm',
    });
    return { dismissed: true, blockedReason: '' };
  } catch {
    return { dismissed: false, blockedReason: guard?.blockedReason || '' };
  } finally {
    if (!existingGuard) await guard?.detach?.();
  }
}

// A locator is only a hint. The built-in adapter can follow one numbered, same-resource
// document link. No control events, script buttons, form submissions or redirects.
async function advanceDocument(page, current, stopped, read, options = {}) {
  const { allowNoticeDialogDismiss = false, dialogBudget = null, allowedOrigins = null } = options;
  const { view, pager } = current;
  const nav = pager.next;
  if (nav.manual || !nav.numbered || view.frame_id !== 'main' ||
      HIGH_RISK_ACTION_RE.test(nav.label + ' ' + new URL(nav.href).pathname)) return 'REQUIRES_HUMAN_CONFIRMATION';
  if (!pager.nodes) {
    writeDiagnostic('pager_target_unverified', { phase: 'advance_document', subReason: 'missing_nodes' });
    return 'WORKBENCH_TARGET_UNVERIFIED';
  }
  return navigateBoundDocument(page, page.mainFrame(), pager.url, nav.href, stopped, async () => {
    let attemptedDismiss = false;
    while (true) {
      const prep = await pager.nodes.evaluate(preparePagerTargetDom);
      const check = await read();
      if (check.view.page_fingerprint !== view.page_fingerprint || check.pager.url !== pager.url ||
          JSON.stringify(check.pager.next) !== JSON.stringify(nav) || !check.pager.nodes) {
        const subReason = check.view.page_fingerprint !== view.page_fingerprint ? 'fingerprint_changed'
          : check.pager.url !== pager.url ? 'url_changed'
            : !check.pager.nodes ? 'missing_nodes' : 'nav_changed';
        writeDiagnostic('pager_target_unverified', { phase: 'advance_document', subReason });
        return 'WORKBENCH_TARGET_UNVERIFIED';
      }
      const verify = await pager.nodes.evaluate(verifyPagerTargetDom, {
        other: check.pager.nodes,
        checkDisabled: false,
        requireScopedContains: false,
      });
      if (!verify?.ok) {
        if (verify?.subReason === 'modal_occluded' && allowNoticeDialogDismiss && !attemptedDismiss) {
          attemptedDismiss = true;
          const dismissed = await tryDismissNoticeDialogForPager(
            page, page.mainFrame(), pager.url, allowedOrigins, stopped,
            { allowNoticeDialogDismiss, dialogBudget, phase: 'advance_document' },
          );
          if (dismissed.blockedReason) return dismissed.blockedReason;
          if (dismissed.dismissed && !stopped()) continue;
        }
        writeDiagnostic('pager_target_unverified', {
          phase: 'advance_document',
          subReason: verify?.subReason || 'unverified',
          ...(verify?.subReason?.includes('occluded') && { category: 'NEXT_TARGET_OCCLUDED' }),
          ...(verify?.meta || {}),
        });
        return 'WORKBENCH_TARGET_UNVERIFIED';
      }
      if (prep?.scrollAction && prep.scrollAction !== 'none' || verify.subReason !== 'reachable') {
        writeDiagnostic('pager_target_l1_recovered', {
          phase: 'advance_document',
          scrollAction: prep?.scrollAction || 'none',
          verifyReason: verify.subReason,
        });
      }
      return '';
    }
  });
}

// Layer 3 runtime network guard for auto_safe interactive pagination:
// intercepts out-of-scope origins, write HTTP methods (DELETE/PUT/PATCH), cross-path Document POSTs,
// high-risk action paths, and file attachment downloads BEFORE they leave the browser.
async function attachAutoSafeRequestGuard(page, currentUrl, allowedOrigins) {
  if (typeof page?.context !== 'function') return null;
  const ctx = page.context();
  if (typeof ctx?.newCDPSession !== 'function') return null;
  let curParsed;
  try { curParsed = new URL(currentUrl); } catch { return null; }
  const session = await ctx.newCDPSession(page);
  const state = {
    blockedReason: '',
    async detach() {
      await session.detach().catch(() => {});
    },
  };
  session.on('Fetch.requestPaused', ({ requestId, request, resourceType, responseHeaders, responseStatusCode }) => {
    let denyReason = '';
    const isResponse = responseStatusCode !== undefined;
    if (isResponse) {
      const download = responseHeaders?.some(
        h => h.name.toLowerCase() === 'content-disposition' && /attachment/i.test(h.value),
      );
      if (download) denyReason = 'REQUIRES_HUMAN_CONFIRMATION';
    } else {
      const method = String(request?.method || 'GET').toUpperCase();
      const reqUrl = String(request?.url || '');
      if (allowedOrigins && !isWorkbenchUrlAllowed(reqUrl, allowedOrigins)) {
        denyReason = 'COLLECTION_SCOPE_MISMATCH';
      } else if (NAV_WRITE_HTTP_METHODS.has(method)) {
        denyReason = 'REQUIRES_HUMAN_CONFIRMATION';
      } else {
        try {
          const parsed = new URL(reqUrl);
          if (HIGH_RISK_ACTION_RE.test(parsed.pathname)) {
            denyReason = 'REQUIRES_HUMAN_CONFIRMATION';
          } else if (resourceType === 'Document' && method === 'POST' &&
              (parsed.origin !== curParsed.origin || parsed.pathname !== curParsed.pathname)) {
            denyReason = 'REQUIRES_HUMAN_CONFIRMATION';
          }
        } catch {
          denyReason = 'COLLECTION_SCOPE_MISMATCH';
        }
      }
    }
    if (denyReason) {
      state.blockedReason ||= denyReason;
      void session.send('Fetch.failRequest', { requestId, errorReason: 'BlockedByClient' }).catch(() => {});
    } else {
      void session.send('Fetch.continueRequest', { requestId }).catch(() => {});
    }
  });
  await session.send('Fetch.enable', {
    patterns: [
      { resourceType: 'Document', requestStage: 'Request' },
      { resourceType: 'Document', requestStage: 'Response' },
      { resourceType: 'XHR', requestStage: 'Request' },
      { resourceType: 'Fetch', requestStage: 'Request' },
    ],
  });
  return state;
}

// C-2 & Layer 3: Explicitly authorized interactive pagination boundary
// (SPA icon/text buttons, contract-bound JSP, or host-authorized auto_safe read-only JSP/SPA pagers).
// Default remains closed (REQUIRES_HUMAN_CONFIRMATION). Dispatches at most ONCE; never retries on unknown outcome.
async function advanceInteractivePager(page, current, stopped, read, options = {}) {
  const {
    allowInteractive, policy, jspContract, allowedOrigins,
    expectedRows = null, capturedRows = 0,
    allowNoticeDialogDismiss = false, dialogBudget = null, existingGuard = null, targetFrame = null,
  } = options;
  if (allowInteractive !== true || !['spa_icon_pager', 'jsp_bound_pager', 'auto_safe'].includes(policy)) {
    return 'REQUIRES_HUMAN_CONFIRMATION';
  }
  const { view, pager } = current;
  const nav = pager.next;
  if (!nav || !nav.hasNext || nav.invalid || !pager.nodes) {
    const subReason = !nav || !nav.hasNext ? 'no_next' : nav.invalid ? 'nav_invalid' : 'missing_nodes';
    writeDiagnostic('pager_target_unverified', { phase: 'advance_interactive', subReason });
    return 'WORKBENCH_TARGET_UNVERIFIED';
  }
  if (HIGH_RISK_ACTION_RE.test(nav.label || '')) {
    return 'REQUIRES_HUMAN_CONFIRMATION';
  }
  if (nav.href && !isWorkbenchUrlAllowed(nav.href, allowedOrigins)) {
    return 'COLLECTION_SCOPE_MISMATCH';
  }
  if (policy === 'spa_icon_pager') {
    if (nav.inForm && (nav.hasSubmitType || nav.formMethod === 'POST')) {
      return 'REQUIRES_HUMAN_CONFIRMATION';
    }
  } else if (policy === 'jsp_bound_pager') {
    if (!jspContract || typeof jspContract !== 'object' ||
        !nav.inForm || !jspContract.allowed_action || nav.formAction !== jspContract.allowed_action) {
      return 'REQUIRES_HUMAN_CONFIRMATION';
    }
  } else if (policy === 'auto_safe') {
    // Layer 3: Host-authorized safe interactive pagination for JS/SPA & same-path read-only JSP query forms.
    const hasProgressEvidence = Boolean(
      nav.numbered && (
        (Number.isSafeInteger(nav.declaredPages) && nav.page < nav.declaredPages) ||
        (expectedRows != null && capturedRows < expectedRows) ||
        (Number.isSafeInteger(nav.visibleMaxPage) && nav.page < nav.visibleMaxPage && !nav.inForm)
      ),
    );
    if (!hasProgressEvidence) {
      return 'REQUIRES_HUMAN_CONFIRMATION';
    }
    const scriptText = `${nav.jsHrefText || ''} ${nav.onclickText || ''}`.trim();
    if (scriptText && HIGH_RISK_SCRIPT_RE.test(scriptText)) {
      return 'REQUIRES_HUMAN_CONFIRMATION';
    }
    if (nav.inForm && !nav.formIsSafeQuery) {
      return 'REQUIRES_HUMAN_CONFIRMATION';
    }
  }
  if (stopped()) return stopped();
  try {
    let attemptedDismiss = false;
    while (true) {
      const prep = await pager.nodes.evaluate(preparePagerTargetDom);
      const check = await read();
      if (stopped()) return stopped();
      if (check.pager.scopeDigest && check.pager.scopeDigest !== pager.scopeDigest) return 'COLLECTION_SCOPE_MISMATCH';
      if (check.view.page_fingerprint !== view.page_fingerprint || check.pager.url !== pager.url ||
          !check.pager.nodes || check.pager.next?.page !== nav.page) {
        const subReason = check.view.page_fingerprint !== view.page_fingerprint ? 'fingerprint_changed'
          : check.pager.url !== pager.url ? 'url_changed'
            : !check.pager.nodes ? 'missing_nodes' : 'page_changed';
        writeDiagnostic('pager_target_unverified', { phase: 'advance_interactive', subReason });
        return 'WORKBENCH_TARGET_UNVERIFIED';
      }
      const verify = await pager.nodes.evaluate(verifyPagerTargetDom, {
        other: check.pager.nodes,
        formSelector: policy === 'jsp_bound_pager' ? String(jspContract?.form_selector || '') : '',
        checkDisabled: true,
        requireScopedContains: true,
      });
      if (!verify?.ok) {
        if (verify?.subReason === 'modal_occluded' && allowNoticeDialogDismiss && !attemptedDismiss) {
          attemptedDismiss = true;
          const dismissed = await tryDismissNoticeDialogForPager(
            page, targetFrame || page.mainFrame(), pager.url, allowedOrigins, stopped,
            { allowNoticeDialogDismiss, dialogBudget, existingGuard, phase: 'advance_interactive' },
          );
          if (dismissed.blockedReason) return dismissed.blockedReason;
          if (dismissed.dismissed && !stopped()) continue;
        }
        writeDiagnostic('pager_target_unverified', {
          phase: 'advance_interactive',
          subReason: verify?.subReason || 'unverified',
          ...(verify?.subReason?.includes('occluded') && { category: 'NEXT_TARGET_OCCLUDED' }),
          ...(verify?.meta || {}),
        });
        return 'WORKBENCH_TARGET_UNVERIFIED';
      }
      if (prep?.scrollAction && prep.scrollAction !== 'none' || verify.subReason !== 'reachable') {
        writeDiagnostic('pager_target_l1_recovered', {
          phase: 'advance_interactive',
          scrollAction: prep?.scrollAction || 'none',
          verifyReason: verify.subReason,
        });
      }
      break;
    }
    if (stopped()) return stopped();

    let dialogBlocked = false;
    const onDialog = (dialog) => {
      const dType = typeof dialog?.type === 'function' ? String(dialog.type() || '') : 'unknown';
      const dMsg = typeof dialog?.message === 'function' ? String(dialog.message() || '') : '';
      if (allowNoticeDialogDismiss && dType === 'alert' && !HIGH_RISK_DIALOG_TEXT_RE.test(dMsg)) {
        writeDiagnostic('pager_native_alert_accepted', { phase: 'advance_interactive' });
        if (typeof dialog?.accept === 'function') {
          void dialog.accept().catch(() => {});
        }
        return;
      }
      dialogBlocked = true;
      writeDiagnostic('pager_native_dialog_blocked', { phase: 'advance_interactive', dialogType: dType });
      if (typeof dialog?.dismiss === 'function') {
        void dialog.dismiss().catch(() => {});
      }
    };
    page.on?.('dialog', onDialog);
    try {
      await pager.nodes.evaluate(({ target }) => { target.click(); });
    } finally {
      page.off?.('dialog', onDialog);
    }
    if (dialogBlocked) return 'REQUIRES_HUMAN_CONFIRMATION';
    return stopped() || '';
  } catch {
    return stopped() || 'NEXT_CLICK_FAILED';
  }
}

// C-3: Independent incremental collection branch (load_more / infinite_scroll).
// Strictly gated by allow_incremental_collect === true. Never publishes full scope without termination proof.
async function collectIncrementalList(page, args, allowedOrigins, signal) {
  if (args.allow_incremental_collect !== true) {
    return { error: 'REQUIRES_HUMAN_CONFIRMATION' };
  }
  const incMode = String(args.incremental_mode || '').trim();
  if (!['load_more', 'infinite_scroll'].includes(incMode)) {
    return { error: 'REQUIRES_HUMAN_CONFIRMATION' };
  }
  const frameId = String(args.frame_id || '').trim();
  const keyColumns = args.record_key ? [].concat(args.record_key) : [];
  if (!keyColumns.length) return { error: 'COLLECTION_KEY_MISSING' };
  const requiredHeaders = Array.isArray(args.required_headers) ? args.required_headers : [];
  const budget = domBudget(args);
  const { maxPages, maxRecords } = budget;
  if (!maxPages || !maxRecords || !budget.bytes) return { error: 'DOM_LIMIT_PREDICTED' };
  const target = resolveAuthorizedFrame(page, frameId, allowedOrigins);
  if (!target) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  const mainUrl = page.url();
  let frameReplaced = false;
  const onFrameNav = (fr) => {
    if (fr === target.frame) frameReplaced = true;
  };
  page.on?.('framenavigated', onFrameNav);
  const stopped = () => signal?.aborted ? 'COLLECTION_INTERRUPTED' :
    budget.expired() ? 'COLLECTION_TIMEOUT' :
    frameReplaced || page.isClosed?.() || resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== target.frame ||
    page.url() !== mainUrl ? 'WORKBENCH_PAGE_CHANGED' : '';

  try {
    const readOnce = async () => {
      const pager = {};
      const result = await readVisibleTable(page, args.table_index, allowedOrigins, requiredHeaders, frameId,
        undefined, undefined, pager, undefined, args.record_key);
      if (pager.next?.totalConflict) return { error: 'COLLECTION_TOTAL_CONFLICT' };
      if (pager.next?.declared !== undefined) result.declaredRows = pager.next.declared;
      return result;
    };
    let view = await readOnce();
    if (stopped()) return { error: stopped() };
    if (view.error) return { error: view.error };
    const extractKeys = (rows) => rows.map((r) => domKey(r, keyColumns));
    let prevKeys = extractKeys(view.records);
    if (prevKeys.some((k) => !k)) return { error: 'COLLECTION_KEY_MISSING' };
    if (new Set(prevKeys).size !== prevKeys.length) return { error: 'COLLECTION_DUPLICATE_KEY' };
    let records = [...view.records];
    let steps = 1;
    let reason = '';
    let status = 'partial';
    let traversal = 'interrupted';

    if (incMode === 'load_more') {
      while (steps < maxPages) {
        if (stopped()) { reason = stopped(); break; }
        const clickOutcome = await target.frame.evaluate((riskPatternSrc) => {
          const riskRe = new RegExp(riskPatternSrc, 'i');
          const candidates = [...document.querySelectorAll('button, a, [data-load-more="true"]')].filter((el) => {
            if (el.closest('table, [role="row"]')) return false;
            const style = getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden') return false;
            if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
            const txt = (el.innerText || el.getAttribute('aria-label') || '').trim();
            return el.getAttribute('data-load-more') === 'true' || /^(加载更多|查看更多|load\s*more)$/i.test(txt);
          });
          const hasMoreEl = document.querySelector('[data-has-more]');
          const hasMore = hasMoreEl ? hasMoreEl.getAttribute('data-has-more') : null;
          if (candidates.length > 1) return { status: 'ambiguous', hasMore };
          if (!candidates.length) return { status: 'missing', hasMore };
          const btn = candidates[0];
          const label = (btn.innerText || btn.getAttribute('aria-label') || '').trim();
          const inPostForm = Boolean(btn.closest('form') && ((btn.getAttribute('type') || 'submit').toLowerCase() === 'submit'));
          if (inPostForm || riskRe.test(label)) return { status: 'risk_blocked', hasMore };
          let rect = btn.getBoundingClientRect();
          if (rect.width <= 0 || rect.height <= 0) return { status: 'unverified', hasMore };
          let hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
          if (!hit || (hit !== btn && !btn.contains(hit))) {
            try { btn.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch {}
            rect = btn.getBoundingClientRect();
            hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
          }
          if (!hit || (hit !== btn && !btn.contains(hit))) return { status: 'unverified', hasMore };
          btn.click();
          return { status: 'clicked', hasMore };
        }, HIGH_RISK_ACTION_RE.source);
        if (clickOutcome.status === 'ambiguous') { reason = 'COLLECTION_NEXT_AMBIGUOUS'; break; }
        if (clickOutcome.status === 'risk_blocked') { reason = 'REQUIRES_HUMAN_CONFIRMATION'; break; }
        if (clickOutcome.status === 'unverified') { reason = 'WORKBENCH_TARGET_UNVERIFIED'; break; }
        if (clickOutcome.status === 'missing') {
          if (view.declaredRows != null && records.length !== view.declaredRows) {
            reason = records.length < view.declaredRows ? 'PAGES_MISSING' : 'COLLECTION_TOTAL_CONFLICT';
          } else if (clickOutcome.hasMore === 'false' || records.length === view.declaredRows) {
            traversal = 'exhausted';
            status = 'unknown';
            reason = 'FULL_SCOPE_UNVERIFIED';
          } else {
            traversal = 'interrupted';
            status = 'unknown';
            reason = 'FULL_SCOPE_UNVERIFIED';
          }
          break;
        }
        let nextView = null;
        let lastSig = '';
        let stable = 0;
        const waitUntil = Date.now() + Math.min(budget.remaining(), 4000);
        while (Date.now() < waitUntil) {
          if (stopped()) { reason = stopped(); break; }
          await page.waitForTimeout(40);
          const probe = await readOnce();
          if (probe.error) {
            if (['TABLE_ROWS_UNSUPPORTED', 'TABLE_HEADERS_UNSUPPORTED', 'COLLECTION_TOTAL_CONFLICT'].includes(probe.error)) {
              reason = probe.error;
              break;
            }
            stable = 0;
            continue;
          }
          if (probe.declaredRows !== view.declaredRows) { reason = 'COLLECTION_SNAPSHOT_CHANGED'; break; }
          const sig = JSON.stringify(probe.records);
          if (sig === JSON.stringify(records)) continue;
          if (sig === lastSig) stable++;
          else { lastSig = sig; stable = 1; }
          if (stable >= 2) { nextView = probe; break; }
        }
        if (reason) break;
        if (!nextView) { reason = 'NO_PAGE_PROGRESS'; break; }
        const nextKeys = extractKeys(nextView.records);
        if (nextKeys.some((k) => !k)) { reason = 'COLLECTION_KEY_MISSING'; break; }
        if (new Set(nextKeys).size !== nextKeys.length) { reason = 'COLLECTION_DUPLICATE_KEY'; break; }
        // C07: Strict prefix invariance — full-table replacement MUST be rejected, never treated as append!
        if (nextKeys.length < prevKeys.length || prevKeys.some((k, idx) => nextKeys[idx] !== k)) {
          reason = 'INCREMENTAL_PREFIX_REPLACED';
          break;
        }
        if (nextKeys.length === prevKeys.length) { reason = 'NO_PAGE_PROGRESS'; break; }
        if (nextView.records.length > maxRecords) { reason = 'ROW_LIMIT_REACHED'; break; }
        view = nextView;
        records = [...nextView.records];
        prevKeys = nextKeys;
        steps++;
      }
    } else {
      // infinite_scroll: scroll unique container, verify prefix/overlap, NEVER certify complete without explicit end proof!
      let noGrowthAtBottom = 0;
      while (steps < maxPages) {
        if (stopped()) { reason = stopped(); break; }
        const scrollInfo = await target.frame.evaluate(() => {
          const box = document.querySelector('[data-infinite-scroll="true"]') ||
            [...document.querySelectorAll('div, section, main')].find((el) => el.scrollHeight > el.clientHeight && el.querySelector('table'));
          if (!box) return { found: false };
          const endConfirmed = Boolean(box.getAttribute('data-list-end') === 'true' ||
            document.querySelector('[data-list-end="true"], [data-has-more="false"]'));
          const atBottomBefore = box.scrollTop + box.clientHeight >= box.scrollHeight - 2;
          box.scrollTop = Math.min(box.scrollHeight - box.clientHeight, box.scrollTop + Math.max(1, Math.floor(box.clientHeight * 0.75)));
          const atBottomAfter = box.scrollTop + box.clientHeight >= box.scrollHeight - 2;
          return { found: true, atBottomBefore, atBottomAfter, endConfirmed };
        });
        if (!scrollInfo.found) { reason = 'WORKBENCH_TARGET_UNVERIFIED'; break; }
        await page.waitForTimeout(80);
        const probe = await readOnce();
        if (stopped()) { reason = stopped(); break; }
        if (probe.error) { reason = probe.error; break; }
        if (probe.declaredRows !== view.declaredRows) { reason = 'COLLECTION_SNAPSHOT_CHANGED'; break; }
        const nextKeys = extractKeys(probe.records);
        if (nextKeys.some((k) => !k)) { reason = 'COLLECTION_KEY_MISSING'; break; }
        if (new Set(nextKeys).size !== nextKeys.length) { reason = 'COLLECTION_DUPLICATE_KEY'; break; }
        // Require overlap with previous window so no silent gap can slip through
        const overlap = prevKeys.some((k) => nextKeys.includes(k));
        if (!overlap) { reason = 'COLLECTION_PAGE_GAP'; break; }
        const added = probe.records.filter((_, idx) => !prevKeys.includes(nextKeys[idx]));
        if (added.length) {
          if (records.length + added.length > maxRecords) { reason = 'ROW_LIMIT_REACHED'; break; }
          if (view.declaredRows != null && records.length + added.length > view.declaredRows) {
            reason = 'COLLECTION_TOTAL_CONFLICT';
            break;
          }
          records = [...records, ...added];
          prevKeys = [...prevKeys, ...nextKeys.filter((k) => !prevKeys.includes(k))];
          noGrowthAtBottom = 0;
          steps++;
        } else if (scrollInfo.atBottomAfter) {
          noGrowthAtBottom++;
          if (noGrowthAtBottom >= 2) {
            if (scrollInfo.endConfirmed && (view.declaredRows == null || records.length === view.declaredRows)) {
              traversal = 'exhausted';
              status = 'unknown';
              reason = 'FULL_SCOPE_UNVERIFIED';
            } else {
              traversal = 'interrupted';
              status = 'unknown';
              reason = 'INFINITE_SCROLL_END_UNVERIFIED';
            }
            break;
          }
        } else {
          steps++;
        }
      }
    }

    return {
      ok: true,
      records,
      pages_fetched: steps,
      columns: view.columns,
      source_url: view.source_url,
      frame_id: view.frame_id,
      coverage: {
        status,
        traversal,
        ...(reason ? { reason } : {}),
        channel: incMode,
        captured_pages: steps,
        captured_rows: records.length,
        distinct_keys: prevKeys.length,
      },
    };
  } finally {
    page.off?.('framenavigated', onFrameNav);
  }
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

// A v1 request must survive validation intact. Never downgrade a malformed checkpoint to a fresh read.
function validResumeV1(state, mode, keyColumns) {
  const { captured_pages: pages, captured_rows: rows, expected_rows: total, seen_fingerprints: fps,
    seen_keys: keys, last_page_fingerprint: last, columns } = state;
  const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  const unique = (values, count) => Array.isArray(values) && values.length === count &&
    values.every(digest) && new Set(values).size === count;
  return state.version === 1 && Number.isSafeInteger(pages) && pages > 0 && pages < 200 &&
    Number.isSafeInteger(rows) && rows >= pages && rows < 10000 &&
    (total === undefined || (Number.isSafeInteger(total) && total >= rows)) &&
    typeof state.canonical_url === 'string' && state.canonical_url.length > 0 && state.canonical_url.length < 240 &&
    digest(state.scope_digest) && digest(last) && unique(fps, pages) && fps.at(-1) === last &&
    unique(keys, keyColumns.length ? rows : 0) && (mode === 'project' ? columns === undefined :
      Array.isArray(columns) && columns.length > 0 && columns.length <= 40 && new Set(columns).size === columns.length &&
      columns.every(c => typeof c === 'string' && c.trim() && c.length <= 120));
}

async function collectObservedPages(page, args, allowedOrigins, signal, handles) {
  const frameId = String(args.frame_id || '').trim();
  const tableIndex = args.table_index;
  const requiredHeaders = Array.isArray(args.required_headers)
    ? args.required_headers.slice(0, 40).filter(h => typeof h === 'string' && h.length <= 120)
    : [];
  let nextTarget = args.next_target;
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
  const allowInteractive = args.allow_interactive_pager === true &&
    ['spa_icon_pager', 'jsp_bound_pager', 'auto_safe'].includes(String(args.interactive_pager_policy || ''));
  const allowNoticeDialogDismiss = args.allow_notice_dialog_dismiss === true;
  const dialogBudget = { count: 0 };
  const rawResume = args.resume_state && typeof args.resume_state === 'object' &&
    !args.record_layout && mode !== 'page_total' && mode !== 'count' ? args.resume_state : null;
  const versioned = args.resume_state != null && Object.hasOwn(args.resume_state, 'version');
  if (args.resume_state != null && !rawResume) return { error: 'COLLECTION_SCOPE_MISMATCH' };
  if (versioned && !validResumeV1(rawResume, mode, keyColumns)) {
    return { error: 'COLLECTION_SCOPE_MISMATCH' };
  }
  const resumeState = (() => {
    if (!rawResume) return null;
    const cp = Number(rawResume.captured_pages);
    const cr = Number(rawResume.captured_rows);
    if (!Number.isSafeInteger(cp) || cp < 1 || cp >= maxPages || !Number.isSafeInteger(cr) || cr < 1 || cr >= maxRecords) {
      return null;
    }
    const er = rawResume.expected_rows != null && Number.isSafeInteger(Number(rawResume.expected_rows)) && Number(rawResume.expected_rows) >= cr
      ? Number(rawResume.expected_rows) : null;
    if (rawResume.expected_rows != null && er === null) return null;
    const cols = Array.isArray(rawResume.columns)
      ? rawResume.columns.slice(0, 40).filter(c => typeof c === 'string' && c.length <= 120) : [];
    const hexRe = /^[0-9a-f]{64}$/;
    const lastFp = typeof rawResume.last_page_fingerprint === 'string' && hexRe.test(rawResume.last_page_fingerprint)
      ? rawResume.last_page_fingerprint : '';
    if (!lastFp || !hexRe.test(rawResume.scope_digest)) return null;
    const seenFps = Array.isArray(rawResume.seen_fingerprints)
      ? rawResume.seen_fingerprints.slice(0, 200).filter(fp => typeof fp === 'string' && hexRe.test(fp)) : [];
    const seenKs = Array.isArray(rawResume.seen_keys)
      ? rawResume.seen_keys.slice(0, 10000).filter(k => typeof k === 'string' && k.length > 0 && k.length <= 512) : [];
    const canonicalUrl = typeof rawResume.canonical_url === 'string' && rawResume.canonical_url.length <= 512
      ? rawResume.canonical_url : '';
    return {
      capturedPages: cp, capturedRows: cr, expectedRows: er, columns: cols,
      canonicalUrl, lastPageFingerprint: lastFp, seenFingerprints: seenFps, seenKeys: seenKs,
      scopeDigest: rawResume.scope_digest,
    };
  })();
  if (rawResume && !resumeState) return { error: 'COLLECTION_SCOPE_MISMATCH' };
  let subframeReplaced = false;
  const onSubframeNav = (fr) => {
    if (target.frameId !== 'main' && fr === target.frame) subframeReplaced = true;
  };
  page.on?.('framenavigated', onSubframeNav);
  const stopped = () => signal?.aborted ? 'COLLECTION_INTERRUPTED' :
    budget.expired() ? 'COLLECTION_TIMEOUT' :
    subframeReplaced || page.isClosed?.() || resolveAuthorizedFrame(page, frameId, allowedOrigins)?.frame !== target.frame ||
    target.frameId !== 'main' && page.url() !== mainUrl ? 'WORKBENCH_PAGE_CHANGED' : '';
  const pagerContractState = { contract: null, scope: null, tier: null };
  const read = async () => {
    const pager = {
      nextTarget, handles, rule, mode, columns: requested, totalOnly: mode === 'page_total', allowInteractive,
      contract: pagerContractState.contract,
    };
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
  let resumedFromPages = 0;
  let resumeReceipt;
  let resumeHandled = false;
  let lastPageFingerprint = '';
  let lastScopeDigest = '';
  let refreshedPager = false;

  let reason = '';
  try {
  while (pages < maxPages) {
    reason = stopped();
    if (reason) break;
    current ||= await read();
    // Drop a missing semantic hint once, never a scoped selector or a conflicting match.
    // Re-read before the first click and retain all normal guards and pinned-node checks.
    const hint = nextTarget?.locator;
    const observed = current.pager.next;
    const missedHint = observed?.canRefresh && !nextTarget?.within && hint?.by === 'role' &&
      ['button', 'link', 'listitem'].includes(hint.role) && /^(下一页|下一頁|下页|next(?:\s*page)?)$/iu.test(hint.name);
    const missingNext = !nextTarget && observed?.numbered && !observed.hasNext && !observed.diagnostic &&
      (observed.visibleMaxPage > observed.page || observed.declaredPages > observed.page ||
       observed.declared > captured + (current.view.records?.length || 0));
    if (!refreshedPager && (missedHint || missingNext) && allowInteractive &&
        args.interactive_pager_policy === 'auto_safe' && !stopped()) {
      refreshedPager = true;
      const before = current;
      nextTarget = undefined;
      current = await read();
      if (stopped() || current.view.error || current.pager.url !== before.pager.url ||
          current.view.page_fingerprint !== before.view.page_fingerprint ||
          current.pager.scopeDigest !== before.pager.scopeDigest ||
          current.pager.next?.page !== before.pager.next.page || !current.pager.next?.hasNext ||
          !current.pager.nodes || current.pager.next?.invalid || current.pager.next?.ambiguous) {
        current = before;
      } else {
        writeDiagnostic('pager_target_recovered', {
          page: observed.page, subReason: observed.diagnostic || 'NEXT_TARGET_NOT_FOUND',
        });
      }
    }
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
    if (nav?.totalConflict) { reason = 'COLLECTION_TOTAL_CONFLICT'; break; }
    // Never infer a page count from the first page size. The final page can
    // be short and some systems change page sizes as the query progresses.
    const declaredRows = evidence?.total_rows ?? nav?.declared ?? view.grid_total;
    if (!pages && (declaredRows >= maxRecords || nav?.declaredPages >= maxPages)) {
      return { error: 'DOM_LIMIT_PREDICTED', expected_pages: nav?.declaredPages, expected_rows: declaredRows };
    }
    if (versioned && view.virtual) return { error: 'COLLECTION_SCOPE_MISMATCH' };
    if (!pages && view.virtual && args.record_key) {
      const grid = await collectVirtualGrid(page, args, allowedOrigins, view, maxPages, maxRecords, signal, budget);
      if (stopped()) return {error:stopped()};
      if (grid?.error) return grid;
      if (grid) return { ...grid, mode, frame_id:view.frame_id, records: project(grid.records), columns: mode === 'project' ? projected : grid.columns };
    }
    const curFingerprint = createHash('sha256').update(JSON.stringify(view.records)).digest('hex');
    let skipIngestCurrentPage = false;
    if (!resumeHandled && resumeState) {
      resumeHandled = true;
      const curCanonical0 = canonicalResourcePath(pager.url || view.source_url, pagerContractState.contract);
      const sameResource = !resumeState.canonicalUrl || curCanonical0 === resumeState.canonicalUrl;
      const sameColumns = !resumeState.columns.length || JSON.stringify(view.columns) === JSON.stringify(resumeState.columns);
      const curExpected0 = evidence?.total_rows ?? nav?.declared ?? null;
      const sameExpected = resumeState.expectedRows === curExpected0;
      const onLastCapturedPage = (nav?.numbered && nav.page === resumeState.capturedPages) ||
        (!nav?.numbered && resumeState.lastPageFingerprint && curFingerprint === resumeState.lastPageFingerprint);
      const onNextExpectedPage = Boolean(nav?.numbered && nav.page === resumeState.capturedPages + 1);
      if (!sameExpected) { reason = 'COLLECTION_SNAPSHOT_CHANGED'; break; }
      if (!sameResource || (resumeState.scopeDigest && resumeState.scopeDigest !== pager.scopeDigest)) {
        reason = 'COLLECTION_SCOPE_MISMATCH';
        break;
      }
      if (onLastCapturedPage) {
        if (!sameColumns) { reason = 'COLUMNS_CHANGED'; break; }
        if (resumeState.lastPageFingerprint && curFingerprint !== resumeState.lastPageFingerprint) {
          reason = 'COLLECTION_SNAPSHOT_CHANGED';
          break;
        } else {
          first = current;
          pages = resumeState.capturedPages;
          captured = resumeState.capturedRows;
          resumedFromPages = resumeState.capturedPages;
          lastPageFingerprint = curFingerprint;
          for (const fp of resumeState.seenFingerprints) fingerprints.add(fp);
          fingerprints.add(curFingerprint);
          for (const k of resumeState.seenKeys) keys.add(k);
          skipIngestCurrentPage = true;
        }
      } else if (onNextExpectedPage) {
        if (!sameColumns) { reason = 'COLUMNS_CHANGED'; break; }
        pages = resumeState.capturedPages;
        captured = resumeState.capturedRows;
        resumedFromPages = resumeState.capturedPages;
        lastPageFingerprint = resumeState.lastPageFingerprint;
        for (const fp of resumeState.seenFingerprints) fingerprints.add(fp);
        for (const k of resumeState.seenKeys) keys.add(k);
      }
      if (!onLastCapturedPage && !onNextExpectedPage) {
        reason = nav?.numbered ? (versioned ? 'COLLECTION_PAGE_GAP' : 'COLLECTION_START_REQUIRED') : 'COLLECTION_SCOPE_MISMATCH';
        break;
      }
      if (versioned) {
        if (!resumedFromPages) {
          return { error: 'COLLECTION_SCOPE_MISMATCH' };
        }
        resumeReceipt = {
          resume_mode: onNextExpectedPage ? 'next_page' : 'same_page',
          resumed_from_pages: resumedFromPages,
          resume_scope_digest: pager.scopeDigest,
        };
      }
    }
    first ||= current;
    const initial = first.view.page_evidence;
    const expectedRows = initial?.total_rows ?? first.pager.next?.declared;
    let selected = view.records;
    if (!skipIngestCurrentPage) {
      if (nav?.numbered && nav.page !== pages + 1) {
        reason = pages === 0 && nav.page !== 1 ? 'COLLECTION_START_REQUIRED' : 'COLLECTION_PAGE_GAP';
        break;
      }
      const firstCanonical = canonicalResourcePath(first.pager.url || first.view.source_url, pagerContractState.contract);
      const curCanonical = canonicalResourcePath(pager.url || view.source_url, pagerContractState.contract);
      if (curCanonical !== firstCanonical || nav?.table !== first.pager.next?.table) {
        reason = 'COLLECTION_SCOPE_MISMATCH';
        break;
      }
      if (JSON.stringify(first.view.columns) !== JSON.stringify(view.columns)) {
        reason = 'COLUMNS_CHANGED';
        break;
      }
      if ((initial && !evidence) || (first.pager.next?.numbered && !nav?.numbered) ||
          (expectedRows != null && nav?.declared == null) ||
          (first.pager.next?.declaredPages != null && nav?.declaredPages == null)) {
        reason = 'COLLECTION_PAGE_EVIDENCE_LOST';
        break;
      }
      if (Boolean(initial) !== Boolean(evidence) || expectedRows !== (evidence?.total_rows ?? nav?.declared) ||
          nav?.declaredPages !== first.pager.next?.declaredPages) {
        reason = 'COLLECTION_SNAPSHOT_CHANGED';
        break;
      }
      if (pager.evidenceDigest !== first.pager.evidenceDigest ||
          ((versioned || pager.url === first.pager.url) && pager.scopeDigest !== first.pager.scopeDigest)) {
        reason = 'COLLECTION_SCOPE_MISMATCH';
        break;
      }
      if (fingerprints.has(curFingerprint)) {
        reason = keyColumns.length ? 'COLLECTION_DUPLICATE_KEY' : 'REPEATED_PAGE';
        break;
      }
      const afterPage = captured + view.records.length;
      if ((expectedRows != null && (afterPage > expectedRows || (afterPage === expectedRows && nav?.hasNext))) ||
          (nav?.declaredPages != null && (pages + 1 > nav.declaredPages ||
            (pages + 1 === nav.declaredPages && nav.hasNext)))) {
        reason = 'COLLECTION_TOTAL_CONFLICT';
        break;
      }
      selected = view.records.slice(0, maxRecords - captured);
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
      fingerprints.add(curFingerprint);
      lastPageFingerprint = curFingerprint;
      for (const key of pageKeys) keys.add(key);
      records.push(...output);
      pages++;
      captured += selected.length;
      if (args.record_layout) {
        for (const name of Object.keys(tally)) tally[name] += view.record_evidence[name];
      }
    }
    lastScopeDigest = pager.scopeDigest;
    if (view.virtual) { reason = 'VIRTUAL_VIEWPORT_ONLY'; break; }
    if (selected.length < view.records.length) { reason = 'ROW_LIMIT_REACHED'; break; }
    if (nav?.ambiguous) {
      writeDiagnostic('pager_target_unverified', { phase: 'resolve', page: pages, subReason: 'NEXT_TARGET_CONFLICT' });
      reason = 'COLLECTION_NEXT_AMBIGUOUS';
      break;
    }
    if (captured >= maxRecords) { reason = 'ROW_LIMIT_REACHED'; break; }
    if (pages >= maxPages) { reason = 'PAGE_LIMIT_REACHED'; break; }
    const declaredPages = first.pager.next?.declaredPages;
    if ((expectedRows != null && captured >= expectedRows) || (declaredPages != null && pages >= declaredPages)) {
      reason = nav?.hasNext || nav?.visibleMaxPage > pages || expectedRows != null && captured !== expectedRows ||
        declaredPages !== undefined && pages !== declaredPages
        ? 'COLLECTION_TOTAL_CONFLICT' : '';
      if (!reason) writeDiagnostic('pager_end', { page: pages, subReason: 'PAGINATION_END_CONFIRMED' });
      break;
    }
    if (nav?.invalid) {
      writeDiagnostic('pager_target_unverified', {
        phase: 'resolve', page: pages, subReason: nav.diagnostic || 'NEXT_TARGET_NOT_FOUND',
      });
      reason = 'WORKBENCH_TARGET_UNVERIFIED';
      break;
    }
    if (!nav?.hasNext) {
      const disabledEnd = nav?.diagnostic === 'PAGINATION_END_CONFIRMED';
      if (expectedRows != null || declaredPages != null || (first.pager.next?.numbered && !disabledEnd)) {
        reason = 'PAGES_MISSING';
        writeDiagnostic('pager_target_unverified', {
          phase: 'resolve', page: pages, subReason: disabledEnd ? 'NEXT_TARGET_DISABLED' : 'NEXT_TARGET_NOT_FOUND',
        });
      } else if (disabledEnd) {
        writeDiagnostic('pager_end', { page: pages, subReason: nav.diagnostic });
      }
      break;
    }
    if (!selected.length) { reason = 'NO_PAGE_PROGRESS'; break; }
    if (!nav.href || nav.manual) {
      if (!allowInteractive) { reason = 'REQUIRES_HUMAN_CONFIRMATION'; break; }
      const prevQueryGen = nav.queryGen ?? null;
      const prevPageKeys = keyColumns.length
        ? view.records.map((row) => domKey(row, keyColumns)).filter(Boolean)
        : view.records.map((row) => JSON.stringify(row));
      const interactivePolicy = String(args.interactive_pager_policy || '');
      const autoSafeGuard = interactivePolicy === 'auto_safe'
        ? await attachAutoSafeRequestGuard(page, pager.url, allowedOrigins).catch(() => null)
        : null;
      try {
      reason = await advanceInteractivePager(page, current, stopped, read, {
        allowInteractive,
        policy: interactivePolicy,
        jspContract: args.jsp_pager_contract || null,
        allowedOrigins,
        expectedRows,
        capturedRows: captured,
        allowNoticeDialogDismiss,
        dialogBudget,
        existingGuard: autoSafeGuard,
        targetFrame: target.frame,
      });
      if (!reason && autoSafeGuard?.blockedReason) reason = autoSafeGuard.blockedReason;
      if (reason) break;
      for (const handle of handles) await handle.dispose().catch(() => {});
      handles.clear();

      const waitLimit = Math.min(budget.remaining(), Math.max(200, Number(args.interactive_wait_ms) || 8000));
      const until = Date.now() + waitLimit;
      const transBefore = {
        page: nav.page,
        keys: prevPageKeys,
        seenPages: Array.from({ length: pages }, (_, i) => i + 1),
        seenKeys: [...keys],
        queryGen: prevQueryGen,
      };
      const transState = {};
      current = null;
      while (Date.now() < until) {
        if (autoSafeGuard?.blockedReason) {
          reason = autoSafeGuard.blockedReason;
          break;
        }
        reason = stopped();
        if (reason) break;
        try {
          if (await target.frame.evaluate(() => [...document.querySelectorAll(
            '.el-loading-mask,.ant-spin-spinning,.ivu-spin-show-text,[aria-busy="true"]',
          )].some(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'))) {
            await page.waitForTimeout(80);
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
            await page.waitForTimeout(80);
            continue;
          }
          const probeKeys = keyColumns.length
            ? probe.view.records.map((row) => domKey(row, keyColumns))
            : probe.view.records.map((row) => JSON.stringify(row));
          if (keyColumns.length && probeKeys.some((k) => !k)) {
            reason = 'COLLECTION_KEY_MISSING';
            break;
          }
          const trans = classifyPageTransition(transBefore, {
            page: probe.pager.next?.page ?? null,
            keys: probeKeys,
            queryGen: probe.pager.next?.queryGen ?? null,
            busy: false,
          }, transState);
          if (trans.decision === 'blocked') {
            reason = trans.reason || 'COLLECTION_PAGE_GAP';
            break;
          }
          if (trans.decision === 'advanced') {
            if (probe.pager.url !== pager.url) {
              const matchedInteractive = matchPageTransition(pager.url, probe.pager.url, pages, pagerContractState, {
                siblingLinks: nav.siblingLinks || probe.pager.next?.siblingLinks,
                queryFormValues: nav.queryFormValues || probe.pager.next?.queryFormValues,
                pageSize: first.view.records.length,
                allowedOrigins,
              });
              if (!matchedInteractive) {
                writeDiagnostic('pagination_scope_mismatch', {
                  phase: 'interactive_after_click',
                  page: pages + 1,
                  hasSiblings: Boolean(nav.siblingLinks?.length),
                });
                reason = 'COLLECTION_SCOPE_MISMATCH';
                break;
              }
              pagerContractState.contract = matchedInteractive.contract;
              pagerContractState.scope = matchedInteractive.scope;
              pagerContractState.tier = matchedInteractive.tier;
              parameter = matchedInteractive.key;
            }
            current = probe;
            break;
          }
          if (probe.pager.nodes) {
            handles.delete(probe.pager.nodes);
            await probe.pager.nodes.dispose().catch(() => {});
          }
        } catch { /* Frame may still be updating. */ }
        await page.waitForTimeout(60);
      }
      if (!reason && autoSafeGuard?.blockedReason) reason = autoSafeGuard.blockedReason;
      } finally {
        await autoSafeGuard?.detach?.();
      }
      if (reason) break;
      if (!current) { reason = stopped() || 'NO_PAGE_PROGRESS'; break; }
      continue;
    }
    const matchedNext = isWorkbenchUrlAllowed(nav.href, allowedOrigins)
      ? matchPageTransition(pager.url, nav.href, pages, pagerContractState, {
        siblingLinks: nav.siblingLinks,
        queryFormValues: nav.queryFormValues,
        pageSize: first.view.records.length,
        allowedOrigins,
      })
      : null;
    if (!matchedNext) {
      let changedKeys = [];
      try {
        const aKeys = new Set(parseRawQueryMap(new URL(pager.url)).keys());
        const bKeys = new Set(parseRawQueryMap(new URL(nav.href)).keys());
        changedKeys = [...new Set([...aKeys, ...bKeys])].slice(0, 12);
      } catch { /* ignore malformed URL */ }
      writeDiagnostic('pagination_scope_mismatch', {
        phase: 'url_before_nav',
        page: pages + 1,
        hasSiblings: Boolean(nav.siblingLinks?.length),
        queryKeys: changedKeys,
      });
      reason = 'COLLECTION_SCOPE_MISMATCH';
      break;
    }
    reason = await advanceDocument(page, current, stopped, read, {
      allowNoticeDialogDismiss,
      dialogBudget,
      allowedOrigins,
    });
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
    const confirmedNext = matchPageTransition(pager.url, current.pager.url, pages, pagerContractState, {
      siblingLinks: nav.siblingLinks,
      queryFormValues: nav.queryFormValues,
      pageSize: first.view.records.length,
      allowedOrigins,
    });
    if (!confirmedNext || (current.pager.url !== pager.url && !nav.numbered && current.pager.url !== nav.href)) {
      reason = 'COLLECTION_SCOPE_MISMATCH';
      break;
    }
    pagerContractState.contract = confirmedNext.contract;
    pagerContractState.scope = confirmedNext.scope;
    pagerContractState.tier = confirmedNext.tier;
    parameter = confirmedNext.key;
  }
  } finally {
    page.off?.('framenavigated', onSubframeNav);
  }

  reason ||= stopped();
  if (!pages) return { error: reason || 'COLLECTION_PAGE_EVIDENCE_LOST', ...(issue && {issue}) };
  const expected = first.view.page_evidence?.total_rows ?? first.pager.next?.declared;
  const canonicalUrl = canonicalResourcePath(first.pager.url || first.view.source_url, pagerContractState.contract);
  const canResume = ['WORKBENCH_TARGET_UNVERIFIED', 'COLLECTION_NEXT_AMBIGUOUS', 'PAGES_MISSING',
    'REQUIRES_HUMAN_CONFIRMATION', 'COLLECTION_TIMEOUT', 'COLLECTION_INTERRUPTED',
    'NO_PAGE_PROGRESS', 'NEXT_CLICK_FAILED'].includes(reason);
  const resumeCheckpoint = canResume && !args.record_layout && mode !== 'count' && lastScopeDigest ? {
    captured_pages: pages,
    captured_rows: captured,
    ...(expected != null ? { expected_rows: expected } : {}),
    ...(canonicalUrl ? { canonical_url: canonicalUrl } : {}),
    ...(lastPageFingerprint ? { last_page_fingerprint: lastPageFingerprint } : {}),
    ...(lastScopeDigest ? { scope_digest: lastScopeDigest } : {}),
    seen_fingerprints: [...fingerprints].slice(0, 200),
  } : null;
  return {
    ok: true, mode, records, columns: mode === 'project' ? projected : first.view.columns,
    source_url: first.view.source_url, frame_id:first.view.frame_id, pages_fetched: pages,
    ...(resumeReceipt || (resumedFromPages > 0 ? { resumed_from_pages: resumedFromPages } : {})),
    ...(resumeCheckpoint ? { resume_checkpoint: resumeCheckpoint } : {}),
    ...(args.record_layout ? {record_evidence:tally} : {}),
    ...(issue && {issue}),
    coverage: {
      ...(reason ? {status:'partial', reason} : classifyObservedCoverage(captured, expected, reason)),
      channel: parameter ? 'url_pagination' : 'ui_pagination',
      // A sample-derived layout cannot establish that every matching card was identified.
      traversal: reason ? 'interrupted' : args.record_layout ? 'unknown' : 'exhausted',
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

async function reloadCurrentPage(page, networkRing, targetKey, allowedOrigins, args = {}, signal) {
  const beforeUrl = String(page.url?.() || '');
  if (!isWorkbenchUrlAllowed(beforeUrl, allowedOrigins)) {
    return { ok: false, error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE', unsafe_effect: false, url: beforeUrl };
  }
  const interrupted = () => signal?.aborted || page.isClosed?.();
  if (interrupted()) return { ok: false, error: 'RELOAD_CANCELLED', unsafe_effect: false };

  // Response and write sequences advance independently, even on the same target.
  const unavailable = { ok: false, error: 'RELOAD_OBSERVATION_UNAVAILABLE', unsafe_effect: false };
  let navStartSeq;
  let writeStartSeq;
  const readWrites = () => networkRing.listWriteRequestsSince(targetKey, writeStartSeq);
  try {
    navStartSeq = networkRing?.getSeq?.();
    writeStartSeq = networkRing?.getWriteSeq?.();
    if (!targetKey || !Number.isSafeInteger(navStartSeq) || navStartSeq < 1 ||
        !Number.isSafeInteger(writeStartSeq) || writeStartSeq < 1 ||
        typeof networkRing.listWriteRequestsSince !== 'function' ||
        typeof networkRing.listNewListApisSince !== 'function' ||
        !Array.isArray(readWrites())) return unavailable;
  } catch {
    return unavailable;
  }

  let failure;
  let newListApis = [];
  try {
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 20000 });
    const deadline = Date.now() + Math.max(800, Math.min(8000, Number(args.wait_ms) || 4500));
    while (!interrupted() && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 250));
      if (interrupted()) break;
      const writes = readWrites();
      if (!Array.isArray(writes)) {
        failure = 'RELOAD_OBSERVATION_UNAVAILABLE';
        break;
      }
      if (writes.length) break;
      newListApis = networkRing.listNewListApisSince(targetKey, navStartSeq);
      if (newListApis.length) {
        await new Promise(resolve => setTimeout(resolve, 400));
        break;
      }
    }
  } catch (error) {
    failure = error?.name === 'TimeoutError' ? 'RELOAD_TIMEOUT' : 'RELOAD_FAILED';
  }

  // Never return from the dispatch block. A late write outweighs a timeout or cancellation.
  const unknown = { ok: false, unsafe_effect: true, nav_start_seq: navStartSeq };
  try {
    const writes = readWrites();
    if (!Array.isArray(writes)) return { ...unknown, error: 'RELOAD_OBSERVATION_UNAVAILABLE' };
    if (writes.length) {
      return { ...unknown, error: 'UNSAFE_WRITE_REQUEST_DETECTED', methods: [...new Set(writes.map(w => w.method))] };
    }
    if (interrupted()) return { ...unknown, error: 'RELOAD_CANCELLED' };
    const url = String(page.url?.() || '');
    if (!isWorkbenchUrlAllowed(url, allowedOrigins)) return { ...unknown, error: 'OUT_OF_SCOPE_NAVIGATION', url };
    if (failure) return { ...unknown, error: failure, url };
    return {
      ok: true, reloaded: true, unsafe_effect: false, url,
      nav_start_seq: navStartSeq, new_list_apis: newListApis.length,
    };
  } catch {
    return { ...unknown, error: 'RELOAD_OBSERVATION_UNAVAILABLE' };
  }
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

function normalizeTargetArgs(toolName, args) {
  if (!args || typeof args !== 'object') return args;
  if (['browser_click', 'browser_type', 'browser_select_option', 'browser_hover', 'browser_snapshot', 'browser_take_screenshot'].includes(toolName)) {
    if ((!args.target || typeof args.target !== 'string' || !args.target.trim()) && typeof args.ref === 'string' && args.ref.trim()) {
      args.target = args.ref.trim();
      delete args.ref;
    }
  } else if (toolName === 'browser_fill_form' && Array.isArray(args.fields)) {
    for (const field of args.fields) {
      if (field && typeof field === 'object' && (!field.target || typeof field.target !== 'string' || !field.target.trim()) && typeof field.ref === 'string' && field.ref.trim()) {
        field.target = field.ref.trim();
        delete field.ref;
      }
    }
  } else if (toolName === 'browser_drag') {
    if ((!args.startTarget || typeof args.startTarget !== 'string' || !args.startTarget.trim()) && typeof args.startRef === 'string' && args.startRef.trim()) {
      args.startTarget = args.startRef.trim();
      delete args.startRef;
    }
    if ((!args.endTarget || typeof args.endTarget !== 'string' || !args.endTarget.trim()) && typeof args.endRef === 'string' && args.endRef.trim()) {
      args.endTarget = args.endRef.trim();
      delete args.endRef;
    }
  }
  return args;
}

async function verifyLiveDomHighRisk(page, toolName, args, options = {}) {
  const temporarySandbox = Boolean(options?.temporarySandbox);
  const key = String(args?.key || '').toLowerCase();
  const keyboardActivation = toolName === 'browser_press_key' && ['enter', 'numpadenter', 'space', ' '].includes(key);
  const fieldTool = ['browser_type', 'browser_select_option', 'browser_fill_form'].includes(toolName);
  const primaryTarget = args?.target || args?.ref;
  const scopedTarget = primaryTarget && ['browser_snapshot', 'browser_hover', 'browser_take_screenshot'].includes(toolName);
  const dragging = toolName === 'browser_drag';
  if (!keyboardActivation && toolName !== 'browser_click' && !fieldTool && !scopedTarget && !dragging) return null;
  const targets = toolName === 'browser_fill_form'
    ? (Array.isArray(args?.fields) ? args.fields.map(field => field?.target || field?.ref) : [])
    : dragging ? [args?.startTarget || args?.startRef, args?.endTarget || args?.endRef] : [keyboardActivation ? ':focus' : primaryTarget];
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
      if (
        (keyboardActivation || toolName === 'browser_click' || dragging)
        && ((!temporarySandbox && meta.implicitSubmit) || isHighRiskElementMetadata(meta, { temporarySandbox }))
      ) {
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

function isHighRiskElementMetadata(meta, options = {}) {
  if (!meta || typeof meta !== 'object') return false;
  if (meta.hasSubmitGuard === true) return true;
  const combined = [meta.innerText, meta.text, meta.value, meta.ariaLabel, meta.title]
    .filter(v => typeof v === 'string' && v.trim())
    .join(' ');
  if (HIGH_RISK_ACTION_RE.test(combined)) return true;
  if (options?.temporarySandbox === true) return false;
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

function isTemporarySandboxSession(env = process.env) {
  const sid = String(env?.PLAYWRIGHT_MCP_SESSION_ID || '').trim();
  return (
    sid.startsWith('workbench:')
    && Object.hasOwn(env || {}, 'WORKBENCH_EXPECTED_APP_ID')
    && String(env.WORKBENCH_EXPECTED_APP_ID || '').trim() === ''
  );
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

function isHighRiskActionArgs(toolName, args, options = {}) {
  if (toolName === 'browser_handle_dialog') return true;
  if (!args || typeof args !== 'object') return false;
  if (toolName === 'browser_type') {
    if (args.submit !== true) return false;
    if (options?.temporarySandbox === true) {
      const haystack = [args.element, args.target, args.text, args.label]
        .filter(v => typeof v === 'string' && v.trim())
        .join(' ');
      return HIGH_RISK_ACTION_RE.test(haystack);
    }
    return true;
  }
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
    if (DISABLED_RELOAD_TOOLS.has(name)) return false;
    if (BLOCKED_TOOLS.has(name) || (name === 'browser_handle_dialog' && isWorkbenchSession())) return false;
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

function blockedToolResponse(message, policy = resolveWorkbenchActionPolicy(), options = {}) {
  const temporarySandbox = options?.temporarySandbox ?? isTemporarySandboxSession();
  const toolName = message?.params?.name;
  if (message?.method !== 'tools/call') return null;
  if (DISABLED_RELOAD_TOOLS.has(toolName)) {
    const refusal = { ok: false, error: 'READ_ONLY_POLICY_BLOCKED', unsafe_effect: false, dispatch: 'not_dispatched' };
    return {
      jsonrpc: '2.0', id: message.id,
      result: { content: [{ type: 'text', text: JSON.stringify(refusal) }], isError: true },
    };
  }
  if (BLOCKED_TOOLS.has(toolName) || (toolName === 'browser_handle_dialog' && isWorkbenchSession())) {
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
  if (policy === 'guided_auto' && isHighRiskActionArgs(toolName, message?.params?.arguments, { temporarySandbox })) {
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
const SESSION_IDENTITY_KEY_RE = /(?:token|auth|jwt|ticket|session[_-]?id|jsessionid|\bsid\b|satoken|sa[-_]?token|sso|oidc|oauth|user(?:info|name|id|data|profile|code|no)?|account|acct|tenant|org(?:[_-]?id|[_-]?code|[_-]?info|[_-]?name)?|dept(?:[_-]?id|[_-]?code)?|corp(?:[_-]?id)?|role(?:s|[_-]?id)?|perm(?:ission)?s?|login|identity|principal|credential|csrf|xsrf|access[_-]?key|refresh|current(?:[_-]?(?:user|account|org|tenant))?|^current$)/i;
const VOLATILE_STORAGE_KEY_RE = /^(?:sessionObj|sidebarStatus|sidebar_status|visitedViews|cachedViews|tagsView|tags_view|activeMenu|active_menu|defaultOpeneds|openKeys|selectedKeys|topNav|lastRoute|last_route|currentRoute|routeHistory|routerHistory|tabList|tabs|navState|menuState|menuCollapsed|collapsed|collapse|firstLogin|first_login|lastLogin|last_login|loginTime|login_time|loginHistory|login_history|theme|layout|layoutSetting|layout-setting|settings|size|lang|language|locale|i18n|i18next|tableColumns|table_columns|pageSize|page_size|pagination|scrollPos|scroll_pos|searchParams|filterState|recent|history|lastVisit|lastActive|heartbeat|loglevel|debug|__.*__|hm_.*|_ga.*)$/i;
const VOLATILE_STORAGE_FRAGMENT_RE = /(?:sidebar|visited[_-]?views|cached[_-]?views|tags[_-]?view|active[_-]?menu|open[_-]?keys|selected[_-]?keys|layout[_-]?setting|scroll[_-]?pos|page[_-]?size|table[_-]?columns|loglevel)/i;
const VOLATILE_LOGIN_META_RE = /(?:(?:first|last)[_-]?login|login[_-]?(?:time|at|date|count|history|tip|modal|guide|banner|notice))/i;
const JWT_LIKE_VALUE_RE = /^(?:bearer\s+)?eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*$/i;

function compareCodePoints(left, right) {
  return left < right ? -1 : (left > right ? 1 : 0);
}

function isIdentityCookie(cookie) {
  const name = String(cookie?.name || '').trim();
  if (!name) return false;
  return !VOLATILE_COOKIE_NAME_RE.test(name);
}

function isJwtLikeStorageValue(rawValue) {
  if (typeof rawValue !== 'string') return false;
  const trimmed = rawValue.trim();
  if (trimmed.length < 24 || trimmed.length > 8192) return false;
  const unquoted = (trimmed.startsWith('"') && trimmed.endsWith('"'))
    ? trimmed.slice(1, -1).trim()
    : trimmed;
  return JWT_LIKE_VALUE_RE.test(unquoted);
}

function isIdentityStorageEntry(key, isLocalStorage, value = '') {
  void isLocalStorage;
  const name = String(key || '').trim();
  if (!name) return false;
  if (VOLATILE_STORAGE_KEY_RE.test(name) || VOLATILE_LOGIN_META_RE.test(name)) return false;
  if (VOLATILE_STORAGE_FRAGMENT_RE.test(name) && !SESSION_IDENTITY_KEY_RE.test(name)) {
    return false;
  }
  if (SESSION_IDENTITY_KEY_RE.test(name)) return true;
  if (isJwtLikeStorageValue(value)) return true;
  return false;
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
            .filter(entry => Array.isArray(entry) && isIdentityStorageEntry(entry[0], isLocalStorage, entry[1]))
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

function identityError(id, failure = null, { beforeNavigation = false } = {}) {
  const payload = { error: 'WORKBENCH_IDENTITY_CHANGED' };
  // A failed post-action check can replace a successful receipt. Only preflight proves no input.
  if (beforeNavigation) payload.dispatched = false;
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
    this._navigationCalls = new Map();
  }

  async _handleMessage(message) {
    if (message.method === 'notifications/cancelled') {
      const reqId = message.params?.requestId;
      const controller = this._paginationCalls.get(reqId) || this._navigationCalls.get(reqId);
      if (controller) {
        controller.abort();
        return;
      }
    }
    if (message.method === 'tools/call' && ['workbench_nav_act', 'workbench_nav_verify'].includes(message.params?.name)) {
      const controller = new AbortController();
      this._navigationCalls.set(message.id, controller);
      try {
        return await this._dispatch(message, controller.signal);
      } finally {
        this._navigationCalls.delete(message.id);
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
    if (message.method === 'tools/call' && message.params?.arguments && typeof message.params.arguments === 'object') {
      normalizeTargetArgs(message.params.name, message.params.arguments);
    }
    if (message.method === 'tools/call' && this._hooks?.controlHandoff) {
      const name = message.params?.name;
      const respond = data => this.send({
        jsonrpc: '2.0', id: message.id, result: { content: [{ type: 'text', text: JSON.stringify(data) }] },
      });
      if (name === 'workbench_auth_handoff') {
        try {
          return await respond(await this._hooks.controlHandoff(message.params.arguments?.action));
        } catch {
          return respond({ state: 'unavailable' });
        }
      }
      if (this._hooks.isPaused()) return respond({ error: 'HANDOFF_PENDING' });
      if (this._hooks.needsInspection() && name !== 'browser_snapshot') {
        return respond({ error: 'FRESH_SNAPSHOT_REQUIRED' });
      }
      const active = this._hooks.getActivePage();
      if (this._hooks.canReadPage()) {
        const state = await active.evaluate(inspectAuthentication, false).catch(() => ({ state: 'unknown' }));
        if (state.state === 'unknown') return respond({ error: 'PAGE_NOT_READY' });
        if (state.state === 'sensitive') return respond({ error: 'SECRET_FIELD_BLOCKED' });
        if (['sign_in', 'verification'].includes(state.state)) {
          return respond({ error: 'AUTHENTICATION_REQUIRED', state: state.state });
        }
      }
    }
    const blockedResponse = blockedToolResponse(
      message,
      resolveWorkbenchActionPolicy(),
      { temporarySandbox: this._hooks?.temporarySandbox },
    );
    if (blockedResponse) {
      await this.send(blockedResponse);
      return;
    }
    if (message.method === 'tools/call' && this._hooks) {
      if (message.params?.name !== 'workbench_nav_verify') this._hooks.invalidateNavigation?.();
      if (this._hooks.checkIdentity) {
        if (!await this._hooks.checkIdentity()) {
          return this.send(identityError(message.id, this._hooks.checkIdentity.getLastFailure?.(), {
            beforeNavigation: message.params?.name === 'workbench_nav_act',
          }));
        }
        this._identityChecks.add(message.id);
      }
      const toolName = message.params?.name;
      const args = message.params?.arguments || {};
      const canUsePage = toolName === 'workbench_switch_target'
        ? true
        : toolName === 'browser_navigate' && this._hooks.canNavigateTo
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
        const temporarySandbox = this._hooks?.temporarySandbox ?? isTemporarySandboxSession();
        const highRiskMeta = await verifyLiveDomHighRisk(activePage, toolName, args, { temporarySandbox });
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
      if (this._hooks.needsInspection?.() && toolName === 'browser_snapshot' && !args.target && message.id != null) {
        this._hooks.trackSnapshot(message.id);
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
    if (this._scopeCheckedCalls.has(message.id) && this._hooks?.controlHandoff && this._hooks.canReadPage()) {
      const page = this._hooks.getActivePage();
      const proof = await page.evaluate(inspectAuthentication, false).catch(() => null);
      // Discard post-navigation snapshots before any action diagnostics can consume them.
      if (!proof || proof.state !== 'clear' || this._hooks.isPaused()) {
        this._actionBeforeState.delete(message.id);
        const challenge = proof?.state === 'sign_in' || proof?.state === 'verification';
        const reason = challenge ? { error: 'AUTHENTICATION_REQUIRED', state: proof.state } : { error: 'PAGE_NOT_READY' };
        message = {
          jsonrpc: '2.0', id: message.id,
          result: { content: [{ type: 'text', text: JSON.stringify(reason) }] },
        };
      }
    }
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
    if (this._hooks?.consumeFreshSnapshot?.(message.id) && !message?.result?.isError &&
        message?.result?.content?.some(item => typeof item.text === 'string' && item.text.includes('### Snapshot'))) {
      this._hooks.markInspected();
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
    for (const controller of this._navigationCalls.values()) controller.abort();
    this._hooks?.invalidateNavigation?.();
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
  let response;
  try {
    response = await fetch(url, { method: 'POST', headers, signal: AbortSignal.timeout(15_000) });
  } catch (error) {
    const cause = error?.cause;
    const causeCode = cause?.code ? String(cause.code) : '';
    const causeMessage = cause?.message ? String(cause.message) : '';
    const detail = [causeCode, causeMessage].filter(Boolean).join(': ');
    const wrapped = new Error(
      `Electron target resolver unreachable (${url.origin})${detail ? `: ${detail}` : ''}`,
      { cause: error },
    );
    wrapped.resolverOrigin = url.origin;
    if (causeCode) wrapped.causeCode = causeCode;
    throw wrapped;
  }
  if (!response.ok) throw new Error(`Electron target acquisition failed: HTTP ${response.status}`);
  const payload = await response.json();
  if (!payload.targetId) throw new Error('Electron resolver returned no TargetID');
  return {
    targetId: payload.targetId,
    handoff: async action => {
      const response = await fetch(new URL('/automation/handoff', url), {
        method: 'POST', headers, signal: AbortSignal.timeout(4000),
        body: JSON.stringify({ action, tabId: sid.slice('workbench:'.length),
          leaseId: params.get('lease'), targetId: payload.targetId }),
      });
      if (!response.ok) throw Error('Handoff unavailable');
      return response.json();
    },
    release: async () => {
      await fetch(url, { method: 'DELETE', headers, signal: AbortSignal.timeout(3_000) }).catch(() => {});
    },
  };
}

async function main() {
  const endpoint = String(process.env.PLAYWRIGHT_MCP_CDP_ENDPOINT || '').trim();
  if (!endpoint) throw new Error('PLAYWRIGHT_MCP_CDP_ENDPOINT is required');
  const { targetId, release, handoff } = await acquireTarget();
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
    writeDiagnostic('target-resolved', { targetId });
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
    const temporarySandbox = isTemporarySandboxSession(process.env);
    const checkIdentity = scopedWorkbench && !temporarySandbox && createIdentityGuard(
      [...allowedPagesById.values()], process.env.WORKBENCH_IDENTITY_DIR, process.env.PLAYWRIGHT_MCP_SESSION_ID,
    );
    if (checkIdentity) await checkIdentity();
    let paused = false;
    let needsInspection = false;
    const snapshots = new Set();
    const controlHandoff = async action => {
      const unavailable = { state: 'unavailable' };
      if (!handoff || !checkIdentity || activeTargetId !== targetId || extraPages.length ||
          !isWorkbenchUrlAllowed(page.url(), allowedOrigins)) return unavailable;
      if (action === 'begin') {
        if (paused) return unavailable;
        paused = true;
        networkRing.suspend();
      } else if (!paused || !['verify', 'finish'].includes(action)) return unavailable;
      if (action === 'finish') {
        if (!await checkIdentity() || (await handoff(action)).state !== 'closed') return unavailable;
        networkRing.resume(page, targetId);
        snapshots.clear();
        needsInspection = true;
        paused = false;
        return { state: 'closed' };
      }
      const result = await handoff(action);
      if (result.state !== 'ready') return result;
      if (action !== 'verify' || !await checkIdentity() || !isWorkbenchUrlAllowed(page.url(), allowedOrigins)) {
        return unavailable;
      }
      return result;
    };
    const transportHooks = workbenchMode
      ? {
          ...(scopedWorkbench && {
            checkIdentity,
            temporarySandbox,
            canReadPage: () => isWorkbenchUrlAllowed((allowedPagesById.get(activeTargetId) || page).url(), allowedOrigins),
            canNavigateTo: url => isWorkbenchUrlAllowed(url, allowedOrigins),
          }),
          includeWorkbenchTools: true,
          ...(scopedWorkbench && {
            controlHandoff,
            isPaused: () => paused,
            needsInspection: () => needsInspection,
            trackSnapshot: id => snapshots.add(id),
            consumeFreshSnapshot: id => snapshots.delete(id),
            markInspected: () => { needsInspection = false; },
          }),
          invalidateNavigation: () => {
            for (const bound of allowedPagesById.values()) workbenchNav.invalidate(bound);
          },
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
            if (scopedWorkbench && sourceBinding.requested(toolName, args)) {
              const target = activeTargetId;
              const bound = allowedPagesById.get(target);
              const data = await executeBoundSource(toolName, args, {
                page: bound, ring: networkRing, target, identity: checkIdentity,
                origins: allowedOrigins, policy: resolveWorkbenchActionPolicy(),
                current: () => activeTargetId === target && allowedPagesById.get(target) === bound && !signal?.aborted,
              });
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: !data.ok },
              };
            }
            if (scopedWorkbench && observation.requested(toolName, args)) {
              const target = activeTargetId;
              const bound = allowedPagesById.get(target);
              const state = networkRing.observationFor(target);
              let data;
              try {
                if (!bound || state?.page !== bound || !isWorkbenchUrlAllowed(bound.url(), allowedOrigins)) {
                  throw new Error('WORKBENCH_PAGE_OUTSIDE_SCOPE');
                }
                data = await state.read(toolName, args, {
                  target, ring: networkRing,
                  current: () => activeTargetId === target && allowedPagesById.get(target) === bound &&
                    networkRing.observationFor(target) === state && !signal?.aborted,
                  profile: apis => inspectPageProfile(bound, networkRing, target, allowedOrigins, '', 0, apis),
                  taps: () => readPreCapturedPageApis(bound, allowedOrigins, ''),
                });
              } catch {
                data = { ok: false, error: 'WORKBENCH_QUERY_SCOPE_CHANGED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: { content: [{ type: 'text', text: JSON.stringify(data) }], isError: !data.ok },
              };
            }
            const selectedPage = allowedPagesById.get(activeTargetId) || page;
            const currentPolicy = resolveWorkbenchActionPolicy();
            if (scopedWorkbench && toolName === 'workbench_page_profile') {
              let data;
              try {
                const profileSinceSeq = Number.isInteger(args.since_seq) && args.since_seq > 0 ? args.since_seq : 0;
                data = await inspectPageProfile(selectedPage, networkRing, activeTargetId, allowedOrigins, args.keyword || '', profileSinceSeq);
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
                // Strip privileged interactive/incremental flags from untrusted MCP tool arguments so callers/models
                // can never self-authorize page clicks without explicit host policy authorization (§7.4).
                const {
                  allow_interactive_pager: _stripInteractive,
                  interactive_pager_policy: _stripPolicy,
                  jsp_pager_contract: _stripJsp,
                  allow_incremental_collect: _stripInc,
                  incremental_mode: _stripIncMode,
                  allow_notice_dialog_dismiss: rawNoticeDismiss,
                  ...sanitizedArgs
                } = args || {};
                // Layer 3: Only the trusted host subprocess environment (guided_auto + WORKBENCH_SAFE_INTERACTIVE_PAGER=1)
                // can authorize read-only auto_safe interactive pagination for JS/SPA & same-path JSP query forms.
                if (currentPolicy === 'guided_auto' && String(process.env.WORKBENCH_SAFE_INTERACTIVE_PAGER || '').trim() === '1') {
                  sanitizedArgs.allow_interactive_pager = true;
                  sanitizedArgs.interactive_pager_policy = 'auto_safe';
                  if (rawNoticeDismiss === true) {
                    sanitizedArgs.allow_notice_dialog_dismiss = true;
                  }
                }
                data = await collectPaginatedTable(selectedPage, sanitizedArgs, allowedOrigins, {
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
            if (scopedWorkbench && ['workbench_nav_scan', 'workbench_nav_act', 'workbench_nav_verify', 'workbench_nav_shot'].includes(toolName)) {
              let data;
              try {
                const navCtx = { allowedOrigins, networkRing, targetKey: activeTargetId, signal, connection, requireBinding: true };
                data = toolName === 'workbench_nav_scan'
                  ? await workbenchNav.scan(selectedPage, args, navCtx)
                  : toolName === 'workbench_nav_act'
                    ? await workbenchNav.act(selectedPage, args, navCtx)
                    : toolName === 'workbench_nav_shot'
                      ? await workbenchNav.shot(selectedPage, args, navCtx)
                      : await workbenchNav.verify(selectedPage, args, navCtx);
              } catch (err) {
                writeDiagnostic('workbench_nav_error', {
                  toolName,
                  error: String(err?.message || err || 'unknown').slice(0, 240),
                });
                data = toolName === 'workbench_nav_act'
                  ? { ok: false, error: 'NAV_ACT_FAILED' }
                  : toolName === 'workbench_nav_shot'
                    ? { ok: false, error: 'NAV_SHOT_FAILED' }
                    : { error: 'NAV_FAILED' };
              }
              return {
                jsonrpc: '2.0', id: message.id,
                result: {
                  content: [{ type: 'text', text: JSON.stringify(data) }],
                  isError: ['workbench_nav_act', 'workbench_nav_shot'].includes(toolName)
                    ? data.ok !== true
                    : Boolean(data.error),
                },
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
    const causeCode = String(error?.causeCode || error?.cause?.code || '').trim();
    const resolverOrigin = String(error?.resolverOrigin || '').trim();
    writeDiagnostic('fatal', {
      message: String(error?.message || error),
      stack: String(error?.stack || error),
      ...(causeCode ? { causeCode } : {}),
      ...(resolverOrigin ? { resolverOrigin } : {}),
    });
    process.stderr.write(`[playwright-target-mcp] ${error?.stack || error}\n`);
    process.exit(1);
  });
}

module.exports = {
  createIdentityGuard,
  captureApiDataset,
  executeBoundSource,
  readOrdinaryPage,
  scanOrdinary,
  captureScopedScreenshotData,
  collectPaginatedTable,
  domBudget,
  clickInSameOriginFrame,
  followVisibleLink,
  readVisibleTable,
  extractVisibleTable,
  parseSnapshotJson,
  classifyPageTransition,
  pageTransition,
  matchPageTransition,
  inferPagerContract,
  canonicalResourcePath,
  isIdentityPlaceholderParam,
  advanceInteractivePager,
  collectVirtualGrid,
  collectIncrementalList,
  captureOrdinaryPages,
  blockedToolResponse,
  filterServerMessage,
  findTargetPage,
  guardedContext,
  JsonLineStdioTransport,
  resolveDiagnosticPath,
  writeDiagnostic,
  acquireTarget,
  isWorkbenchSession,
  isTemporarySandboxSession,
  resolveWorkbenchActionPolicy,
  resolveAllowedTargetIds,
  isWorkbenchUrlAllowed,
  isHighRiskActionArgs,
  isHighRiskElementMetadata,
  isSecretFieldActionArgs,
  normalizeTargetArgs,
  verifyLiveDomHighRisk,
  listSameOriginFrames,
  listMergedApis,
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
