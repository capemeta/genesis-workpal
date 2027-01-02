'use strict';

const observedPost = require('./workbench_observed_post.cjs');

// This contract is private to a scoped WorkPal connection. No request or response bodies in receipts.
const fields = {
  observation_version: { type: 'integer', enum: [1] },
  bindingId: { type: 'string', pattern: '^[0-9a-f]{32}$' },
  routeKey: { type: 'string', pattern: '^[0-9a-f]{32}$' },
  expected_document_generation: { type: 'integer', minimum: 0 },
  expected_query_generation: { type: 'integer', minimum: 0 },
  expected_query_scope_digest: { type: 'string', pattern: '^[0-9a-f]{32}$' },
  expected_start_seq: { type: 'integer', minimum: 1 },
  expected_method: { type: 'string', enum: ['GET', 'POST'] },
  expected_path: { type: 'string', maxLength: 240 },
};
const captureFields = {
  ...fields,
  verify_only: { type: 'boolean' },
  stream_id: { type: 'string', pattern: '^[0-9a-f]{32}$' },
  release_stream: { type: 'boolean' },
};

function requested(name, args) {
  return ['workbench_capture_api', 'workbench_inspect_api_schema'].includes(name) &&
    ['observation_version', 'bindingId', 'routeKey', 'expected_start_seq', 'expected_method',
      'expected_path', 'verify_only', 'stream_id', 'release_stream'].some(k => Object.hasOwn(args, k));
}

const changed = () => new Error('WORKBENCH_QUERY_SCOPE_CHANGED');

function bind(page, ring, target, args, current, identity) {
  const state = ring?.observationFor(target);
  const url = page.url();
  const frame = page.mainFrame();
  const rec = ring.getApiRecord(target, args.req_id);
  const ids = args.observed_page_ids;
  if (!state || state.page !== page || args.observation_version !== 1 ||
      args.bindingId !== state.bindingId || args.routeKey !== state.routeKey ||
      !rec || rec.documentGeneration !== args.expected_document_generation ||
      rec.queryGeneration !== args.expected_query_generation || rec.queryScopeDigest !== args.expected_query_scope_digest ||
      !/^[0-9a-f]{32}$/.test(rec.queryScopeDigest) || rec.startSeq !== args.expected_start_seq ||
      rec.method !== args.expected_method || new URL(rec.url).pathname !== args.expected_path ||
      (args.items_path !== undefined && args.items_path !== rec.itemsPath) ||
      (ids !== undefined && (rec.method !== 'POST' || !Array.isArray(ids) || !ids.length || ids.length > 29 ||
        new Set([rec.reqId, ...ids]).size !== ids.length + 1)) ||
      ['fetch_all_pages', 'stream_pages', 'verify_only', 'release_stream'].some(
        key => Object.hasOwn(args, key) && typeof args[key] !== 'boolean') ||
      (args.fetch_all_pages && rec.method !== 'GET') ||
      (args.stream_id !== undefined && !args.stream_pages) ||
      (args.stream_pages && (!args.fetch_all_pages || !/^[a-f0-9]{32}$/.test(args.stream_id))) ||
      (args.continuation !== undefined && (!args.stream_pages || typeof args.continuation !== 'string' || !args.continuation))) {
    throw changed();
  }
  const records = [rec, ...(ids || []).map(id => ring.getApiRecord(target, id))];
  const valid = () => current() && !page.isClosed() && page.url() === url && frame === page.mainFrame() &&
    state === ring.observationFor(target) && args.routeKey === state.routeKey &&
    records.every(r => r && r === ring.getApiRecord(target, r.reqId) && r.observedRoot === true &&
      r.rootRequest && r.initiationVerified && r.status === 200 && !r.truncated && !r.totalConflict &&
      r.documentUrl === url && new URL(r.url).origin === new URL(url).origin &&
      r.documentGeneration === rec.documentGeneration && r.itemsPath === rec.itemsPath &&
      r.queryGeneration === rec.queryGeneration && r.method === rec.method && r.itemsPath) &&
    (!ids || !observedPost.verify(records, () => true)) && ring.isCurrentQuery(target, records.at(-1));
  if (!valid()) throw changed();
  const checkpoint = async () => {
    if (!valid() || (identity && !(await identity())) || !valid()) throw changed();
  };
  return {
    checkpoint, valid, rec,
    receipt: {
      observation_version: 1, bindingId: args.bindingId, routeKey: args.routeKey,
      reqId: rec.reqId, documentGeneration: rec.documentGeneration,
      queryGeneration: rec.queryGeneration, startSeq: rec.startSeq,
    },
  };
}

module.exports = { bind, fields, captureFields, requested };
