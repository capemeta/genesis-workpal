'use strict';

// POST is never replayed. Only the predecessor's start number is retained: a
// dropped, failed or still pending member therefore leaves an unbridgeable gap.
const { createHash } = require('node:crypto');

const fingerprint = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const numeric = value => (typeof value === 'number' || typeof value === 'string') &&
  /^(0|[1-9]\d*)$/.test(String(value)) && Number.isSafeInteger(Number(value));

function formEntries(text) {
  const seen = new Set();
  const entries = [];
  if (!text) return entries;
  for (const part of text.split('&')) {
    const eq = part.indexOf('=');
    if (eq <= 0) throw new Error('Invalid field');
    const decode = value => decodeURIComponent(value.replace(/\+/g, ' '));
    const key = decode(part.slice(0, eq));
    if (seen.has(key) || key === '__proto__') throw new Error('Ambiguous field');
    seen.add(key);
    entries.push([key, decode(part.slice(eq + 1))]);
  }
  return entries;
}

function createObservedPostTracker({ parseJson, canonical, positions, offsets, sizes, secret }) {
  function begin(request, url, start, previous) {
    try {
      const raw = request.postData?.();
      if (!raw || raw.length > 16384 || raw.includes('\uFFFD')) return null;
      const type = String(request.headers?.()['content-type'] || '').toLowerCase().split(';')[0].trim();
      let body;
      if (type === 'application/x-www-form-urlencoded') {
        body = Object.fromEntries(formEntries(raw));
      } else if (type === 'application/json' || type.endsWith('+json')) {
        // The snapshot decoder rejects duplicate keys. Decline values that it
        // would convert to strings rather than silently equating different types.
        body = parseJson(raw);
        if (!object(body) || JSON.stringify(body) !== JSON.stringify(JSON.parse(raw))) return null;
      } else {
        return null;
      }
      const variables = Object.hasOwn(body, 'variables');
      const params = variables ? body.variables : body;
      if (!object(params)) return null;
      const query = formEntries(new URL(url).search.slice(1));
      const positional = key => positions.has(key.toLowerCase());
      if (query.some(([key]) => positional(key)) || (variables && Object.keys(body).some(positional))) return null;
      const keys = Object.keys(params).filter(positional);
      if (keys.length !== 1) return null;
      const param = keys[0];
      const { [param]: value, ...filters } = params;
      const cursor = /^(cursor|after)$/i.test(param);
      const offset = offsets.has(param.toLowerCase());
      if (cursor ? value !== null && (typeof value !== 'string' || value.length > 2048) : !numeric(value)) return null;
      const criteria = [...query, ...Object.entries(filters)];
      if (new Set(criteria.map(([key]) => key)).size !== criteria.length ||
          criteria.some(([key, v]) => secret.test(key) || !['string', 'number', 'boolean'].includes(typeof v))) return null;
      const pageSizes = criteria.filter(([key]) => sizes.has(key.toLowerCase()));
      if (pageSizes.length > 1 || pageSizes.some(([, v]) => !numeric(v) || Number(v) <= 0)) return null;
      const fixed = variables ? { ...body, variables: filters } : filters;
      const scope = fingerprint([url, type, param, cursor ? 'cursor' : typeof value, canonical(fixed)]);
      const position = String(value ?? '');
      // A zero-based chain is only identified by an observed zero, never guessed
      // from the last page. A repeated first position always opens a new chain.
      const same = previous?.scope === scope;
      const first = cursor ? !position : position === '0' ||
        (!offset && position === '1' && !(same && previous.position === '0'));
      return {
        scope, start, position, param, cursor, offset,
        previous: !first && same ? previous.start : null, first,
        size: pageSizes.length ? Number(pageSizes[0][1]) : null,
        rawDigest: fingerprint(raw),
      };
    } catch {
      return null;
    }
  }

  return { begin };
}

// Only common Relay envelopes with one unambiguous row array are inferred.
function graphItems(data) {
  if (!object(data?.data)) return null;
  const matches = [];
  for (const [key, value] of Object.entries(data.data)) {
    if (!/^[_A-Za-z][_0-9A-Za-z]*$/.test(key) || !object(value)) continue;
    for (const field of ['nodes', 'edges']) {
      if (Array.isArray(value[field])) matches.push({ itemsPath: 'data.' + key + '.' + field, rows: value[field] });
    }
  }
  return matches.length === 1 ? matches[0] : null;
}

function complete(request, raw, envelope) {
  if (!request || !raw || raw.length > 16384 || request.rawDigest !== fingerprint(raw) ||
      !envelope || envelope.reason || !envelope.rows) return null;
  const { total, next, more, cursorPresent } = envelope;
  return { ...request, total, next, more, cursorPresent, count: envelope.rows.length };
}

// Runs on at most the retained metadata, never traverses response rows.
function verify(pages, current) {
  const first = pages[0];
  const tail = pages.at(-1);
  if (!first?.post?.first || !tail || !current(tail)) return 'WORKBENCH_QUERY_SCOPE_CHANGED';
  const seen = new Set();
  let rows = 0;
  let expected;
  for (const [i, rec] of pages.entries()) {
    const post = rec?.post;
    if (!post || rec.method !== 'POST' || !rec.observedRoot || !rec.rootRequest ||
        !rec.initiationVerified || rec.status !== 200 || rec.truncated || rec.totalConflict ||
        rec.documentGeneration !== first.documentGeneration || rec.queryGeneration !== first.queryGeneration ||
        rec.documentUrl !== first.documentUrl || rec.url !== first.url || rec.itemsPath !== first.itemsPath ||
        post.scope !== first.post.scope || rec.startSeq !== post.start ||
        rec.reqId !== 'cdp-api-' + rec.seq) return 'COLLECTION_SCOPE_MISMATCH';
    if ((i && (post.first || post.previous !== pages[i - 1].startSeq || post.position !== expected)) ||
        seen.has(post.position)) return 'COLLECTION_PAGE_GAP';
    seen.add(post.position);
    rows += post.count;
    const ended = post.more === false || rows === post.total || (post.cursor && post.cursorPresent && !post.next);
    if (post.total !== first.post.total || (post.size && post.count > post.size) ||
        (ended && post.more === true) || (post.total != null && (rows > post.total || ended && rows !== post.total))) {
      return 'COLLECTION_TOTAL_CONFLICT';
    }
    if ((ended && i < pages.length - 1) || (!ended && (!post.count || (post.cursor && !post.next))) ||
        (post.cursor && !ended && seen.has(post.next))) return 'COLLECTION_PAGE_GAP';
    expected = post.cursor ? post.next : String(post.offset ? rows : Number(post.position) + 1);
  }
  return null;
}

function discover(candidates, get, current) {
  const retained = new Map(candidates.filter(c => c.method === 'POST').map(c => [c.startSeq, get(c.reqId)]));
  for (const c of candidates) {
    if (c.method !== 'POST' || !c.currentQuery) continue;
    const pages = [];
    let record = retained.get(c.startSeq);
    while (record?.post && pages.length < retained.size) {
      pages.push(record);
      if (record.post.first) break;
      record = retained.get(record.post.previous);
    }
    if (pages.length >= 2 && !verify(pages.reverse(), current)) {
      c.observed_ids = pages.map(r => r.reqId);
    }
  }
}

module.exports = { createObservedPostTracker, graphItems, complete, verify, discover };
