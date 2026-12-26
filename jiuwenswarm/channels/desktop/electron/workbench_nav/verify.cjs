'use strict';

const { listFrames } = require('./scan.cjs');
const { isUrlAllowed, normalizeLabel, normalizeRoutePath } = require('./safety.cjs');

// ---- in-page helper (serialized) ----
function readLandingState({ leaf }) {
  const stripPua = v => String(v || '').replace(/[\uE000-\uF8FF]+/g, '').trim();
  const norm = v => stripPua(v).replace(/\s+/g, ' ').trim().toLowerCase();
  const activeRe = /(?:^|[-_ ])(?:active|current|selected|checked|cur|nav-on|menu-on|tab-on)(?:$|[-_ ])|(?:^|\s)on(?:\s|$)/i;
  const isVis = el => {
    if (!el || !el.isConnected) return false;
    try {
      const r = el.getBoundingClientRect();
      if (!r || r.width < 4 || r.height < 4) return false;
      const st = getComputedStyle(el);
      return st.display !== 'none' && st.visibility !== 'hidden' && Number(st.opacity) !== 0;
    } catch { return false; }
  };
  const out = { activeLeaf: false, heading: '', title: String(document.title || '').slice(0, 200) };
  // Collect all visible heading/breadcrumb elements so a static top-bar logo <h1>
  // never hides the real page <h2> or breadcrumb trail.
  const headingParts = [];
  for (const el of document.querySelectorAll('h1, h2, .breadcrumb, .el-breadcrumb, .ant-breadcrumb, [class*="crumb"]')) {
    if (!isVis(el)) continue;
    const t = stripPua(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (t) headingParts.push(t);
    if (headingParts.length >= 8) break;
  }
  out.heading = headingParts.join(' | ').slice(0, 500);
  if (leaf) {
    for (const el of document.querySelectorAll('a, li, div, span, button, [role="menuitem"], [role="treeitem"], [role="tab"]')) {
      if (!isVis(el)) continue;
      const lines = stripPua(el.innerText || el.textContent || '').split('\n').map(s => s.trim()).filter(Boolean);
      const text = lines.find(line => !/^\d+\+?$/.test(line)) || lines[0] || '';
      if (norm(text) !== leaf) continue;
      let cursor = el;
      for (let i = 0; i < 3 && cursor && cursor !== document.body; i += 1, cursor = cursor.parentElement) {
        const container = /^(UL|OL|NAV|ASIDE|BODY)$/i.test(cursor.tagName);
        if (!container && (activeRe.test(String(cursor.getAttribute('class') || ''))
            || cursor.getAttribute('aria-current') === 'page' || cursor.getAttribute('aria-selected') === 'true')) {
          out.activeLeaf = true;
          break;
        }
      }
      if (out.activeLeaf) break;
    }
  }
  return out;
}

function pathOf(url, keepSearch) {
  return normalizeRoutePath(url, keepSearch);
}

function normalizeExpectedPath(rawPath) {
  const s = String(rawPath || '').trim();
  if (!s) return '';
  try {
    return normalizeRoutePath(new URL(s, 'https://example.invalid').href, s.includes('?'));
  } catch {
    return s.length > 1 ? s.replace(/\/+$/, '') : s;
  }
}

/**
 * Report landing evidence. Never decides: the caller grades the signals (D-04).
 * Strong: a frame URL equals the expected href. Medium: the leaf is rendered as the
 * active menu item. Weak: heading/title mentions the leaf. Contradiction: the page
 * sits on a *different* known menu target, or outside the Workbench scope.
 */
async function verify(page, args, ctx) {
  const allowedOrigins = ctx.allowedOrigins;
  const expected = args?.expected || {};
  const labels = Array.isArray(expected.labels) ? expected.labels.map(normalizeLabel).filter(Boolean) : [];
  const leaf = labels[labels.length - 1] || '';
  const expectedPath = typeof expected.href_path === 'string' ? expected.href_path : '';
  const known = Array.isArray(expected.known_href_paths) ? expected.known_href_paths.filter(p => typeof p === 'string') : [];

  const signals = [];
  const contradictions = [];
  const urls = [];
  const frames = (ctx.listFrames || listFrames)(page, allowedOrigins);
  for (const { frameId, url } of frames) urls.push({ frame: frameId, path: pathOf(url, false) });

  let outside = null;
  for (const frame of (typeof page.frames === 'function' ? page.frames() : [])) {
    const url = String(frame.url?.() || '');
    if (url && url !== 'about:blank' && url !== 'about:srcdoc' && !isUrlAllowed(url, allowedOrigins)) outside = url;
  }
  if (outside) contradictions.push({ name: 'out_of_scope' });

  if (expectedPath) {
    const normExpected = normalizeExpectedPath(expectedPath);
    const wantQuery = expectedPath.includes('?');
    const expectedPlain = normalizeExpectedPath(expectedPath.split('?')[0]);
    const hit = frames.find(({ url }) => {
      if (!url || url === 'about:srcdoc') return false;
      return wantQuery
        ? pathOf(url, true) === normExpected
        : pathOf(url, false) === expectedPlain;
    });
    if (hit) signals.push({ name: 'url_match', strength: 'strong', frame: hit.frameId });
    else {
      const normKnown = known.map(p => ({ raw: p, norm: normalizeExpectedPath(p), hasQuery: p.includes('?') }));
      const checkFrames = frames.length > 1
        ? frames.filter(f => f.frameId === 'main' || (f.url && f.url !== 'about:srcdoc'))
        : frames;
      const other = normKnown.find(item => item.norm && item.norm !== normExpected
        && checkFrames.some(({ url }) => url && url !== 'about:srcdoc' && pathOf(url, item.hasQuery) === item.norm));
      if (other) contradictions.push({ name: 'landed_on_other_menu', path: other.raw });
    }
  }

  for (const { frameId, frame } of frames) {
    let state;
    try { state = await frame.evaluate(readLandingState, { leaf }); } catch { continue; }
    if (state.activeLeaf) signals.push({ name: 'active_menu', strength: 'medium', frame: frameId });
    if (leaf && (normalizeLabel(state.heading).includes(leaf) || normalizeLabel(state.title).includes(leaf))) {
      signals.push({ name: 'heading_match', strength: 'weak', frame: frameId });
    }
  }
  return { signals, contradictions, urls, url: String(page.url?.() || '') };
}

module.exports = { verify };
