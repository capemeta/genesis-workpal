'use strict';

const { randomBytes } = require('node:crypto');
const token = () => randomBytes(16).toString('hex');
const positive = n => Number.isSafeInteger(n) && n > 0;
const fields = {
  observation_version: { type: 'integer', enum: [1] },
  bindingId: { type: 'string' },
  since_start_seq: { type: 'integer', minimum: 1 },
  preferred_get_path: { type: 'string', maxLength: 240 },
};
const listFields = { ...fields, baseline_only: { type: 'boolean' }, observation_id: { type: 'string' } };

function requested(name, args) {
  return (name === 'workbench_list_apis' || name === 'workbench_page_profile') &&
    Object.keys(listFields).some(key => Object.hasOwn(args, key));
}

function check(condition) {
  if (!condition) throw new Error('WORKBENCH_QUERY_SCOPE_CHANGED');
}

// Per attachment. Never keep a request, a response body or a DOM snapshot in a pairing ticket.
class PageObservation {
  constructor(page) {
    this.page = page;
    this.bindingId = token();
    this.revision = 0;
    this.reset();
  }

  reset() {
    clearTimeout(this.ticket?.expiry);
    this.revision++;
    this.routeKey = token();
    this.pending = new Set();
    this.gap = 0;
    this.ticket = null;
  }

  lost(start) {
    this.revision++;
    this.gap = Math.max(this.gap, positive(start) ? start : Infinity);
  }

  begin(start) {
    this.revision++;
    if (this.pending.size >= 256) this.lost(start);
    else this.pending.add(start);
  }

  finish(start, accepted) {
    this.revision++;
    this.pending.delete(start);
    if (!accepted) this.lost(start);
  }

  async read(name, args, context) {
    const { ring, target, current, profile, taps } = context;
    const listing = name === 'workbench_list_apis';
    const ticket = this.ticket;
    clearTimeout(ticket?.expiry);
    this.ticket = null;
    const time = performance.now();
    const url = this.page.url();
    const frame = this.page.mainFrame();
    const revision = this.revision;
    const valid = () => current() && !this.page.isClosed() && this.page.url() === url &&
      this.page.mainFrame() === frame && this.revision === revision;
    const { seq, startSeq } = ring.cursors();
    check(valid() && positive(seq) && positive(startSeq) && args.observation_version === 1);
    const result = { ok: true, observation_version: 1 };
    if (listing && args.baseline_only === true) {
      check(Object.keys(args).length === 2);
      return { ...result, bindingId: this.bindingId, seq, startSeq };
    }
    const since = Object.hasOwn(args, 'since_seq') ? args.since_seq : 0;
    const start = since === 0 ? 0 : args.since_start_seq;
    const preferred = args.preferred_get_path;
    if (preferred !== undefined) {
      check(typeof preferred === 'string' && preferred.startsWith('/') && preferred.length <= 240 &&
        !/[?#\x00-\x1f]/.test(preferred));
    }
    const keys = ['observation_version', 'since_seq', 'preferred_get_path'];
    if (listing) keys.push('observation_id');
    if (since !== 0) {
      keys.push('since_start_seq', 'bindingId');
      check(positive(since) && since <= seq && positive(start) && start <= startSeq &&
        args.bindingId === this.bindingId);
    }
    check(Object.keys(args).every(key => keys.includes(key)));
    if (listing) {
      check(ticket?.ready && ticket.id === args.observation_id && ticket.valid() && time >= ticket.time &&
        time - ticket.time <= 12000 && ticket.since === since && ticket.start === start &&
        ticket.preferred === preferred);
    }
    const candidates = [];
    const apis = [];
    const ids = new Set();
    let incomplete = this.gap !== 0 && this.gap >= start;
    for (const api of ring.listApis(target, '', since, true)) {
      const rec = ring.getApiRecord(target, api.reqId);
      check(rec && !ids.has(api.reqId));
      ids.add(api.reqId);
      if (!rec.initiationVerified || !positive(rec.startSeq)) {
        incomplete = true;
        continue;
      }
      if (rec.startSeq < start || !rec.rootRequest || rec.documentUrl !== url ||
          rec.documentGeneration !== ring.getCurrentDocumentGeneration(target) ||
          new URL(rec.url).origin !== new URL(url).origin || !['GET', 'POST'].includes(rec.method)) continue;
      const urlPath = new URL(rec.url).pathname;
      if (rec.reqId !== `cdp-api-${rec.seq}` || rec.status !== 200 || urlPath.length > 240 ||
          !rec.observedRoot || !positive(rec.queryGeneration)) {
        incomplete = true;
        continue;
      }
      const paginatable = api.paginatable && !!rec.itemsPath && !rec.truncated && !rec.totalConflict;
      if (api.currentQuery && !rec.totalConflict && !rec.truncated) {
        apis.push({ ...api, source: 'cdp', paginatable, observationOnly: !paginatable });
      }
      if (rec.truncated) incomplete = true;
      if (!rec.itemsPath) continue;
      candidates.push({
        reqId: rec.reqId, method: rec.method, urlPath, status: rec.status, itemsPath: rec.itemsPath,
        documentGeneration: rec.documentGeneration, queryGeneration: rec.queryGeneration,
        startSeq: rec.startSeq, seq: rec.seq, rootRequest: true, initiationVerified: true,
        queryScopeDigest: rec.queryScopeDigest, fixedFiltersDigest: rec.fixedFiltersDigest,
        currentQuery: api.currentQuery, truncated: rec.truncated, totalConflict: rec.totalConflict,
        ...(rec.post ? { detectedPageParam: rec.post.param } : {}),
        itemCount: rec.itemCount, ...(rec.totalCount != null ? { totalCount: rec.totalCount } : {}),
        verifiedEmpty: rec.verifiedEmpty && !rec.totalConflict, paginatable,
      });
    }
    // A known GET contract may be outside the projected catalog. Do not change candidate order or eligibility.
    const pending = [...this.pending].some(n => n >= start);
    if (preferred && !pending && !incomplete) {
      const matches = candidates.filter(c => c.method === 'GET' && c.urlPath === preferred && c.currentQuery);
      if (matches.length === 1) {
        const index = apis.findIndex(api => api.reqId === matches[0].reqId);
        if (index > 0) apis.unshift(...apis.splice(index, 1));
      }
    }
    const observation = {
      version: 1, bindingId: this.bindingId, routeKey: this.routeKey, revision,
      observation_id: listing ? ticket.id : token(), since_seq: since, since_start_seq: start,
      documentGeneration: ring.getCurrentDocumentGeneration(target),
      queryGeneration: ring.getCurrentQueryGeneration(target),
      pending, incomplete, truncated: apis.length > 20,
    };
    check(Object.values(observation).every(v => typeof v !== 'number' || positive(v) || v === 0));
    if (listing) {
      ring.discoverObservedChains(target, candidates);
      check(valid());
      return { ...result, observation, candidates, apis: [...apis, ...ticket.taps].slice(0, 20) };
    }
    const next = { id: observation.observation_id, valid, time, since, start, preferred, taps: [], ready: false };
    this.ticket = next;
    try {
      if (!since && apis.length < 20) {
        const seen = new Set(apis.map(api => `${api.method}:${api.urlPath}`));
        for (const tap of await taps()) {
          const key = `${tap.method}:${tap.urlPath}`;
          if (typeof tap.reqId !== 'string' || !tap.reqId || tap.reqId.length > 120 || tap.reqId.startsWith('cdp-api-') ||
              ids.has(tap.reqId) || seen.has(key)) continue;
          ids.add(tap.reqId);
          seen.add(key);
          next.taps.push({ ...tap, source: 'page_tap', paginatable: false, observationOnly: true });
          if (next.taps.length + apis.length >= 20) break;
        }
      }
      check(valid() && this.ticket === next);
      const data = await profile([...apis, ...next.taps].slice(0, 20));
      check(valid() && this.ticket === next && !data.error && performance.now() - time <= 12000);
      next.ready = true;
      const expiry = setTimeout(() => {
        if (this.ticket === next) this.ticket = null;
      }, Math.max(0, time + 12000 - performance.now()));
      expiry.unref();
      next.expiry = expiry;
      return { ...data, ...result, observation };
    } catch (err) {
      if (this.ticket === next) this.ticket = null;
      throw err;
    }
  }
}

module.exports = { PageObservation, fields, listFields, requested };
