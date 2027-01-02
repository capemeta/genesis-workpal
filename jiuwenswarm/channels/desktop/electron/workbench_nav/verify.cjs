'use strict';

const { listFrames, consumeReceipt } = require('./scan.cjs');
const { isUrlAllowed, normalizeLabel, normalizeRoutePath } = require('./safety.cjs');

// ---- in-page helper (serialized) ----
function readLandingState({ leaf, candidateId }) {
  const stripPua = v => String(v || '').replace(/[\uE000-\uF8FF]+/g, '').trim();
  const norm = v => stripPua(v).replace(/\s+/g, ' ').trim().toLowerCase();
  const activeRe = /(?:^|[-_ ])(?:active|current|selected|checked|cur|nav-on|menu-on|tab-on)(?:$|[-_ ])|(?:^|\s)on(?:\s|$)/i;
  const isVis = el => {
    if (!el || !el.isConnected) return false;
    try {
      const r = el.getBoundingClientRect();
      if (!r || r.width < 4 || r.height < 4) return false;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
      for (let parent = el; parent; parent = parent.parentElement) {
        if (parent.matches('[hidden],[inert],[aria-hidden="true"],[role="tabpanel"][aria-selected="false"]')) return false;
        const style = getComputedStyle(parent);
        if (Number(style.opacity) === 0 || style.display === 'none') return false;
      }
      return true;
    } catch { return false; }
  };
  const out = { activeLeaf: false, heading: '', title: String(document.title || '').slice(0, 200) };
  const candidate = window[Symbol.for('workpal.nav.registry')]?.items.get(candidateId)?.el;
  const region = document.querySelector('main,[role="main"]') || document.body;
  const content = [];
  for (const el of region?.querySelectorAll('h1,h2,article,table,[role="grid"],[role="tabpanel"],p') || []) {
    if (!isVis(el) || el.closest('nav,aside,[role="navigation"],[role="menu"],[role="menubar"]')) continue;
    content.push(stripPua(el.innerText).slice(0, 240));
    if (content.length === 8) break;
  }
  out.content = content.join('|');
  out.document = performance.timeOrigin;
  const route = location.pathname + '/' + location.hash.split('?')[0].replace(/^#/, '');
  out.errorPage = /(?:^|\/)(?:login|log-in|sign-in|signin|error|forbidden|unauthorized|404|403|500)(?:\/|$)/i.test(route)
    || [...document.querySelectorAll('input[type="password"]')].some(isVis);
  // Collect all visible heading/breadcrumb elements so a static top-bar logo <h1>
  // never hides the real page <h2> or breadcrumb trail.
  const headingParts = [];
  for (const el of document.querySelectorAll('h1, h2, .breadcrumb, .el-breadcrumb, .ant-breadcrumb, [class*="crumb"]')) {
    if (!isVis(el) || el.closest('nav,aside,[role="navigation"],[role="menu"],[role="menubar"]')) continue;
    const t = stripPua(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (t) headingParts.push(t);
    if (headingParts.length >= 8) break;
  }
  out.heading = headingParts.join(' | ').slice(0, 500);
  if (leaf) {
    const controls = candidateId ? (candidate ? [candidate] : []) :
      document.querySelectorAll('a, li, div, span, button, [role="menuitem"], [role="treeitem"], [role="tab"]');
    for (const el of controls) {
      if (!isVis(el)) continue;
      const lines = stripPua(el.innerText || el.textContent || '').split('\n').map(s => s.trim()).filter(Boolean);
      const text = lines.find(line => !/^\d+\+?$/.test(line)) || lines[0] || '';
      if (!candidateId && norm(text) !== leaf) continue;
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

function expectedFrom(raw) {
  if (!raw || typeof raw !== 'object' || typeof raw.href_path !== 'string' || !Array.isArray(raw.labels) ||
      !raw.labels.length || raw.labels.length > 8 || !raw.labels.every(s => typeof s === 'string' && s.trim()) ||
      !Array.isArray(raw.known_href_paths) || raw.known_href_paths.length > 200 ||
      !raw.known_href_paths.every(p => typeof p === 'string')) return null;
  if (Object.keys(raw).some(key => !['labels', 'href_path', 'known_href_paths'].includes(key))) return null;
  return { href_path: raw.href_path, labels: [...raw.labels], known_href_paths: [...raw.known_href_paths] };
}

async function frameVisible(frame) {
  for (let current = frame; current.parentFrame(); current = current.parentFrame()) {
    const element = await current.frameElement();
    try {
      const visible = await element.evaluate(el => {
        for (let node = el; node; node = node.parentElement) {
          const style = getComputedStyle(node);
          if (node.matches('[hidden],[inert],[aria-hidden="true"],[aria-selected="false"]') ||
              style.visibility !== 'visible' || style.display === 'none' || Number(style.opacity) === 0) return false;
          const box = node.getBoundingClientRect();
          if (node === el && (box.width < 4 || box.height < 4)) return false;
          if (style.overflow === 'hidden' && (!box.width || !box.height)) return false;
        }
        return true;
      });
      if (!visible) return false;
    } finally {
      await element.dispose().catch(() => {});
    }
  }
  return true;
}

async function captureLanding(page, ctx, source, candidateId, expected) {
  const frames = (ctx.listFrames || listFrames)(page, ctx.allowedOrigins);
  const leaf = normalizeLabel(expected.labels.at(-1));
  const regions = new Map();
  for (const entry of frames) {
    const { frame, frameId, url } = entry;
    const visible = await frameVisible(frame);
    const state = visible ? await frame.evaluate(readLandingState, {
      leaf, candidateId: frame === source ? candidateId : '',
    }) : null;
    regions.set(frame, { frameId, url, name: frame.name(), visible, state });
  }
  return regions;
}

function regionChanged(before, after) {
  return Boolean(after?.visible) && (!before?.visible || before.url !== after.url || before.state.document !== after.state.document ||
    before.state.content !== after.state.content);
}

function gradeRegion(page, ctx, evidence, current) {
  const { expected, before, after, source, target, explicit, href } = evidence;
  const reject = name => ({ signals: [], contradictions: [{ name }] });
  if (ctx.networkRing?.listWriteRequestsSince(ctx.targetKey, evidence.writeSeq).length) return reject('unsafe_effect');
  if (page.frames().some(frame => !['about:blank', 'about:srcdoc'].includes(frame.url()) &&
      !isUrlAllowed(frame.url(), ctx.allowedOrigins))) return reject('out_of_scope');
  if (current.size !== after.size) return reject('landing_changed');
  for (const [frame, region] of current) {
    const previous = after.get(frame);
    if (!previous || previous.name !== region.name || previous.url !== region.url ||
        previous.visible !== region.visible || previous.state?.document !== region.state?.document ||
        previous.state?.activeLeaf !== region.state?.activeLeaf) return reject('landing_changed');
  }
  const changes = [...current].filter(([frame, item]) => item.visible && regionChanged(before.get(frame), item));
  let selected = target;
  if (!explicit && !expected.href_path && changes.length === 1) selected = changes[0][0];
  if (!explicit && changes.length > 1) {
    const main = page.mainFrame();
    const oldMain = before.get(main);
    const newMain = current.get(main);
    if (oldMain?.url === newMain?.url && oldMain?.state?.document === newMain?.state?.document) {
      return reject('ambiguous_landing');
    }
    selected = main;
  }
  const area = current.get(selected);
  if (!area?.visible || (current.has(source) && !current.get(source).visible)) return reject('landing_hidden');
  if (area.state.errorPage) return reject('landing_error_page');
  const active = current.get(source)?.state?.activeLeaf === true;
  const changed = regionChanged(before.get(selected), area);
  const already = !changed && active && before.get(source)?.state?.activeLeaf === true;
  const signals = [];
  const path = pathOf(area.url, true);
  const otherMenu = expected.known_href_paths.some(item => normalizeExpectedPath(item) === path);
  if (expected.href_path) {
    const want = normalizeExpectedPath(expected.href_path);
    if (!href || new URL(area.url).origin !== new URL(href).origin || path !== want) {
      if (otherMenu) {
        return reject('landed_on_other_menu');
      }
      return reject('landing_url_mismatch');
    }
    const old = before.get(selected);
    const navigated = !old?.visible || old.url !== area.url || old.state.document !== area.state.document;
    if (navigated || already || (changed && active)) signals.push({ name: 'url_match', strength: 'strong', frame: area.frameId });
  } else if (otherMenu && before.get(selected)?.url !== area.url) {
    return reject('landed_on_other_menu');
  } else if (active && (already || changed && area.state.content !== before.get(selected)?.state?.content)) {
    signals.push({ name: 'active_menu', strength: 'medium', frame: area.frameId });
  }
  if (normalizeLabel(area.state.heading).includes(normalizeLabel(expected.labels.at(-1)))) {
    signals.push({ name: 'heading_match', strength: 'weak', frame: area.frameId });
  }
  return {
    signals, contradictions: [], url: page.url(), already_on_target: already,
    region: { frame: area.frameId, changed, active },
  };
}

async function verify(page, args, ctx) {
  return consumeReceipt(page, ctx, args.action_id, async evidence => {
    if (JSON.stringify(expectedFrom(args.expected)) !== JSON.stringify(evidence.expected)) {
      return { error: 'NAVIGATION_EXPECTED_MISMATCH' };
    }
    try {
      const current = await captureLanding(page, ctx, evidence.source, evidence.candidateId, evidence.expected);
      return gradeRegion(page, ctx, evidence, current);
    } catch {
      return { error: 'NAVIGATION_RECEIPT_INVALID' };
    }
  });
}

module.exports = { verify, captureLanding, expectedFrom, readLandingState };
