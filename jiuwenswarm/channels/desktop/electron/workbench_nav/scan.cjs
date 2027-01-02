'use strict';

const { randomUUID } = require('node:crypto');
const { collectNavCandidates } = require('./scan_dom.cjs');
const {
  AMBIGUOUS_ACTION_WORDS,
  HARD_OPERATION_LABEL_RE,
  OPERATION_LABEL_RE,
  PII_LABEL_RE,
  READ_ONLY_MENU_NOUN_RE,
  SECRET_LABEL_RE,
  isUrlAllowed,
  normalizeLabel,
} = require('./safety.cjs');

const SCAN_CAPS = { nodes: 3000, candidates: 200, ms: 1500 };

/**
 * Same-origin frame list. Frame ids intentionally replicate `listSameOriginFrames`
 * in target_mcp_wrapper.cjs (`main`, `frame_<n>` where main counts as index 0) so a
 * candidate's `frame` aligns with `workbench_frame_snapshot` (I-00 spike).
 */
function listFrames(page, allowedOrigins) {
  const frames = typeof page.frames === 'function' ? page.frames() : [];
  const mainFrame = typeof page.mainFrame === 'function' ? page.mainFrame() : null;
  const result = [];
  let idx = 0;
  for (const frame of frames) {
    const isMain = mainFrame ? frame === mainFrame : idx === 0;
    const rawUrl = String(frame.url?.() || '');
    if (isMain) {
      result.push({ frameId: 'main', frame, url: rawUrl });
      idx += 1;
      continue;
    }
    if (!rawUrl || rawUrl === 'about:blank') continue;
    if (rawUrl === 'about:srcdoc' || isUrlAllowed(rawUrl, allowedOrigins)) {
      result.push({ frameId: `frame_${idx}`, frame, url: rawUrl });
      idx += 1;
    }
  }
  return result;
}

// A generation is unique within this host, even when different tabs have the same candidate IDs.
let sequence = 0;
const scans = new WeakMap();
const acting = new WeakSet();
const receipts = new WeakMap();
const RECEIPT_TTL_MS = 10000;

function invalidate(page) {
  const receipt = receipts.get(page);
  if (!receipt) return;
  receipts.delete(page);
  clearTimeout(receipt.timer);
  page.off('close', receipt.expire);
  page.off('framenavigated', receipt.expire);
  page.off('framedetached', receipt.expire);
  page.off('frameattached', receipt.expire);
  receipt.browser?.off('disconnected', receipt.expire);
  receipt.signal?.removeEventListener('abort', receipt.expire);
}

function issueReceipt(page, ctx, evidence) {
  invalidate(page);
  if (ctx.signal?.aborted || page.isClosed()) return null;
  const id = randomUUID();
  const expire = () => invalidate(page);
  const browser = page.context().browser();
  const timer = setTimeout(expire, RECEIPT_TTL_MS);
  timer.unref();
  receipts.set(page, {
    id, expire, browser, timer, signal: ctx.signal, target: ctx.targetKey, connection: ctx.connection,
    deadline: performance.now() + RECEIPT_TTL_MS, evidence,
  });
  for (const event of ['close', 'framenavigated', 'framedetached', 'frameattached']) page.on(event, expire);
  browser?.once('disconnected', expire);
  ctx.signal?.addEventListener('abort', expire, { once: true });
  return id;
}

async function consumeReceipt(page, ctx, id, check) {
  const receipt = receipts.get(page);
  if (!receipt || acting.has(page)) return { error: 'NAVIGATION_RECEIPT_INVALID' };
  if (receipt.id !== id || receipt.target !== ctx.targetKey || receipt.connection !== ctx.connection ||
      receipt.browser !== page.context().browser() || receipt.browser?.isConnected() === false ||
      ctx.signal?.aborted || page.isClosed() || performance.now() > receipt.deadline) {
    invalidate(page);
    return { error: 'NAVIGATION_RECEIPT_INVALID' };
  }
  acting.add(page);
  try {
    const result = await check(receipt.evidence);
    if (receipts.get(page) !== receipt || ctx.signal?.aborted || page.isClosed() || performance.now() > receipt.deadline) {
      return { error: 'NAVIGATION_RECEIPT_INVALID' };
    }
    return { ...result, action_id: id };
  } finally {
    invalidate(page);
    acting.delete(page);
  }
}
const frameScopes = new WeakMap();

// Frame ordinals are presentation only. Never expose URLs, names or target IDs as scope keys.
function frameScope(page, entry, targetKey) {
  const { frame, url } = entry;
  const name = frame.name?.() || '';
  const previous = frameScopes.get(frame);
  if (previous && previous.page === page && previous.targetKey === targetKey &&
      previous.url === url && previous.name === name) return previous.key;
  const key = randomUUID();
  frameScopes.set(frame, { key, page, targetKey, url, name });
  return key;
}

function currentScan(page, ctx, generation, id) {
  const saved = scans.get(page);
  if (!saved || saved.generation !== generation || saved.targetKey !== ctx.targetKey || !saved.candidates.has(id)) return null;
  const frames = (ctx.listFrames || listFrames)(page, ctx.allowedOrigins);
  if (frames.length !== saved.frames.length || frames.some((entry, i) => {
    const old = saved.frames[i];
    return entry.frame !== old.frame || entry.frameId !== old.frameId || entry.url !== old.url ||
      (entry.frame.name?.() || '') !== old.name;
  })) return null;
  return frames;
}

async function withAction(page, args, ctx, execute) {
  if (acting.has(page)) return { ok: false, error: 'NAVIGATION_BUSY', dispatched: false };
  invalidate(page);
  const frames = currentScan(page, ctx, args.generation, args.candidate_id);
  if (!frames) return { ok: false, error: 'STALE_SCAN', dispatched: false };
  acting.add(page);
  try {
    return await execute(frames, scans.get(page).candidates.get(args.candidate_id));
  } finally {
    // One action consumes the scan, even when transport or outcome is uncertain.
    scans.delete(page);
    acting.delete(page);
  }
}

/**
 * Read-only perception. Returns the candidate tree of every same-origin frame.
 * `query` only influences ranking: matching candidates and their ancestor chains
 * are never dropped by the candidate cap.
 */
async function scan(page, args, ctx) {
  const allowedOrigins = ctx.allowedOrigins;
  const mainUrl = String(page.url?.() || '');
  if (!isUrlAllowed(mainUrl, allowedOrigins)) return { error: 'WORKBENCH_PAGE_OUTSIDE_SCOPE' };
  if (acting.has(page)) return { error: 'NAVIGATION_BUSY' };
  invalidate(page);
  const generation = ++sequence;
  const saved = { generation, targetKey: ctx.targetKey, candidates: new Map(), frames: [] };
  scans.set(page, saved);
  const frames = (ctx.listFrames || listFrames)(page, allowedOrigins);
  saved.frames = frames.map(entry => ({ ...entry, name: entry.frame.name?.() || '' }));
  const candidates = [];
  const stats = {
    generation, nav_binding_version: 1, frames: frames.length, nodes: 0, clickable: 0, filtered: 0, truncated: false,
    clusters: 0, candidates: 0, visible: 0, collapsed: 0, by_region: { sidebar: 0, top: 0, other: 0 },
  };
  const rawPoint = args?.point && typeof args.point === 'object'
    && Number.isFinite(Number(args.point.x)) && Number.isFinite(Number(args.point.y))
    ? { x: Number(args.point.x), y: Number(args.point.y) }
    : null;
  for (const entry of frames) {
    const { frameId, frame } = entry;
    const scope = frameScope(page, entry, ctx.targetKey);
    let framePoint = null;
    if (rawPoint && !stats.point_candidate_id) {
      if (frameId === 'main') {
        framePoint = rawPoint;
      } else if (typeof frame.frameElement === 'function') {
        try {
          const el = await frame.frameElement();
          const box = el ? await el.boundingBox() : null;
          if (box && rawPoint.x >= box.x && rawPoint.x <= box.x + box.width
              && rawPoint.y >= box.y && rawPoint.y <= box.y + box.height) {
            framePoint = { x: rawPoint.x - box.x, y: rawPoint.y - box.y };
          }
        } catch { /* cross-frame box unavailable */ }
      }
    }
    let part;
    try {
      part = await frame.evaluate(collectNavCandidates, {
        frameKey: frameId,
        generation,
        query: typeof args?.query === 'string' ? args.query.slice(0, 120) : '',
        ...(framePoint ? { point: framePoint } : {}),
        caps: SCAN_CAPS,
        secretSource: SECRET_LABEL_RE.source,
        piiSource: PII_LABEL_RE.source,
        hardOperationSource: HARD_OPERATION_LABEL_RE.source,
        operationSource: OPERATION_LABEL_RE.source,
        readOnlyMenuSource: READ_ONLY_MENU_NOUN_RE.source,
        ambiguousExact: [...AMBIGUOUS_ACTION_WORDS],
      });
    } catch {
      stats.frame_errors = (stats.frame_errors || 0) + 1;
      continue;
    }
    for (const candidate of part.candidates) candidates.push({ ...candidate, frame_scope: scope });
    for (const key of ['nodes', 'clickable', 'filtered', 'clusters']) stats[key] += part.stats[key] || 0;
    stats.truncated = stats.truncated || Boolean(part.stats.truncated);
    if (frameId === 'main' && part.stats.viewport) stats.viewport = part.stats.viewport;
    if (!stats.point_candidate_id && part.stats.point_candidate_id) {
      stats.point_candidate_id = part.stats.point_candidate_id;
    }
  }
  if (args?.include_collapsed === false) {
    for (let i = candidates.length - 1; i >= 0; i -= 1) if (!candidates[i].visible) candidates.splice(i, 1);
  }
  for (const item of candidates) {
    stats.candidates += 1;
    if (item.visible) stats.visible += 1; else stats.collapsed += 1;
    stats.by_region[item.region] = (stats.by_region[item.region] || 0) + 1;
  }
  if (page.url?.() !== mainUrl || scans.get(page) !== saved) return { error: 'WORKBENCH_PAGE_CHANGED' };
  saved.candidates = new Map(candidates.map(item => [item.id, { ...item }]));
  return { generation, candidates, stats };
}

module.exports = { listFrames, normalizeLabel, scan, currentScan, withAction, issueReceipt, consumeReceipt, invalidate };
