'use strict';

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

const generationByPage = new WeakMap();
function nextGeneration(page) {
  const next = (generationByPage.get(page) || 0) + 1;
  generationByPage.set(page, next);
  return next;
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
  const generation = nextGeneration(page);
  const frames = (ctx.listFrames || listFrames)(page, allowedOrigins);
  const candidates = [];
  const stats = {
    generation, frames: frames.length, nodes: 0, clickable: 0, filtered: 0, truncated: false,
    clusters: 0, candidates: 0, visible: 0, collapsed: 0, by_region: { sidebar: 0, top: 0, other: 0 },
  };
  const rawPoint = args?.point && typeof args.point === 'object'
    && Number.isFinite(Number(args.point.x)) && Number.isFinite(Number(args.point.y))
    ? { x: Number(args.point.x), y: Number(args.point.y) }
    : null;
  for (const { frameId, frame } of frames) {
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
    candidates.push(...part.candidates);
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
  if (page.url?.() !== mainUrl) return { error: 'WORKBENCH_PAGE_CHANGED' };
  return { generation, candidates, stats };
}

module.exports = { listFrames, normalizeLabel, scan };
