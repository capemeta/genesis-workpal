'use strict';

// In-page collector. This function is serialized by Playwright and executed inside
// each same-origin frame, so it must stay self-contained: no closures over module
// scope, no requires. Inputs/outputs are plain JSON.
//
// Design D-01: perception is anchored on labels and generic "clickable root"
// detection (tag/role/onclick/cursor), never on framework container class names.

function collectNavCandidates(args) {
  const REGISTRY = Symbol.for('workpal.nav.registry');
  const stripPua = value => String(value || '').replace(/[\uE000-\uF8FF]+/g, '').replace(/[\u0085\u2028\u2029]+/g, ' ').trim();
  const norm = value => stripPua(value).replace(/\s+/g, ' ').trim().toLowerCase();
  const secretRe = new RegExp(args.secretSource, 'i');
  const piiRe = new RegExp(args.piiSource, 'i');
  const hardOperationRe = new RegExp(args.hardOperationSource || args.operationSource, 'i');
  const operationRe = new RegExp(args.operationSource, 'i');
  const readOnlyMenuRe = args.readOnlyMenuSource ? new RegExp(args.readOnlyMenuSource) : null;
  const ambiguousExact = new Set(args.ambiguousExact || []);
  const isUnsafeText = value => {
    const t = stripPua(value);
    if (!t) return false;
    if (hardOperationRe.test(t) || ambiguousExact.has(norm(t))) return true;
    if (operationRe.test(t)) return !(readOnlyMenuRe && readOnlyMenuRe.test(t));
    return false;
  };
  const query = norm(args.query || '');
  const caps = args.caps || { nodes: 3000, candidates: 200, ms: 1500 };
  const started = performance.now();
  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 800;
  const stats = {
    nodes: 0, clickable: 0, filtered: 0, truncated: false, clusters: 0, frame: args.frameKey,
    viewport: { width: vw, height: vh },
  };

  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'SVG', 'PATH', 'CANVAS']);
  const CLICK_ROLES = new Set(['menuitem', 'menuitemradio', 'menuitemcheckbox', 'treeitem', 'tab', 'link', 'button', 'option']);
  const NOOP_HREF = /^\s*(?:javascript:\s*(?:void\s*\(?\s*0\s*\)?)?\s*;?\s*|#)\s*$/i;
  const FORBIDDEN = 'dialog,[role="dialog"],[role="alertdialog"],.modal,.el-dialog,.ant-modal,.layui-layer';
  const bodyCursor = (() => { try { return getComputedStyle(document.body).cursor; } catch { return ''; } })();
  const cursorSignal = bodyCursor !== 'pointer';

  const formCache = new WeakMap();
  const styleCache = new WeakMap();
  const styleOf = el => {
    let style = styleCache.get(el);
    if (!style) { style = getComputedStyle(el); styleCache.set(el, style); }
    return style;
  };
  const textOf = el => {
    const aria = stripPua(el.getAttribute('aria-label') || '');
    if (aria) return aria;
    const raw = stripPua(el.innerText || el.textContent || '');
    if (raw) return raw;
    return stripPua(el.getAttribute('title') || '');
  };
  const firstLine = el => {
    const lines = textOf(el)
      .split(/[\r\n\u0085\u2028\u2029]+/)
      .map(s => stripPua(s).replace(/(?:^|\s)ref\s*=\s*\S+/gi, '').trim())
      .filter(Boolean);
    if (!lines.length) return '';
    const nonNumeric = lines.find(line => !/^\d+\+?$/.test(line));
    return nonNumeric || lines[0];
  };
  const isDataTable = table => {
    if (!table) return false;
    try {
      return Boolean(table.querySelector(':scope > thead, :scope > tbody > tr > th, :scope > tr > th'));
    } catch {
      return Boolean(table.querySelector('thead') || table.querySelector('th'));
    }
  };

  const clickableCache = new WeakMap();
  const isClickable = el => {
    if (clickableCache.has(el)) return clickableCache.get(el);
    let result = false;
    const tag = el.tagName;
    if (tag === 'BODY' || tag === 'HTML' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'OPTION') {
      result = false;
    } else if (tag === 'A') {
      result = el.hasAttribute('href') || el.hasAttribute('onclick') || el.hasAttribute('role')
        || (cursorSignal && styleOf(el).cursor === 'pointer');
    } else if (tag === 'BUTTON') {
      const type = String(el.getAttribute('type') || '').toLowerCase();
      const inForm = Boolean(el.closest('form'));
      result = type !== 'submit' && type !== 'reset' && (!inForm || type === 'button');
    } else {
      const role = String(el.getAttribute('role') || '').toLowerCase();
      if (CLICK_ROLES.has(role) || el.hasAttribute('onclick') || el.hasAttribute('data-toggle')
          || el.hasAttribute('data-bs-toggle') || el.hasAttribute('aria-expanded') || el.hasAttribute('aria-haspopup')) {
        result = true;
      } else if (cursorSignal && el.tagName !== 'LI' && styleOf(el).cursor === 'pointer') {
        result = true;
      } else if (cursorSignal && el.tagName === 'LI' && styleOf(el).cursor === 'pointer'
                 && !el.querySelector('a[href],button')) {
        result = true;
      }
    }
    clickableCache.set(el, result);
    return result;
  };

  // 1. Enumerate elements (open shadow roots included), prioritizing body-teleported
  //    popups/menus and skipping data-table <tbody> rows so large tables never truncate
  //    ElementUI/AntD/Vue teleported submenus.
  const all = [];
  const visited = new Set();
  const stack = [document.documentElement];
  if (document.body) {
    const priorityMenus = [];
    for (const child of document.body.children || []) {
      const cls = String(child.getAttribute?.('class') || '');
      const role = String(child.getAttribute?.('role') || '').toLowerCase();
      if (/(?:popup|dropdown|menu|drawer|popover|sidebar)/i.test(cls)
          || ['menu', 'menubar', 'navigation', 'tree'].includes(role)
          || child.tagName === 'NAV' || child.tagName === 'ASIDE') {
        priorityMenus.push(child);
      }
    }
    for (let i = priorityMenus.length - 1; i >= 0; i -= 1) stack.push(priorityMenus[i]);
  }
  while (stack.length) {
    const el = stack.pop();
    if (!el || SKIP_TAGS.has(el.tagName) || visited.has(el)) continue;
    visited.add(el);
    if (el.tagName === 'TBODY' && isDataTable(el.parentElement)) continue;
    if (++stats.nodes > caps.nodes || performance.now() - started > caps.ms) { stats.truncated = true; break; }
    all.push(el);
    const kids = [...(el.children || [])];
    if (el.shadowRoot) kids.push(...el.shadowRoot.children);
    for (let i = kids.length - 1; i >= 0; i -= 1) stack.push(kids[i]);
  }

  // 2. Clickable roots: a clickable element is absorbed by a clickable ancestor (up to 2 levels)
  //    that renders the same text (e.g. <a> wrapping a styled <div>, or <li role="menuitem"><div><a>).
  const sameText = (a, b) => norm(textOf(a)) === norm(textOf(b));
  const roots = [];
  const rootSet = new Set();
  for (const el of all) {
    if (!isClickable(el)) continue;
    stats.clickable += 1;
    const p1 = el.parentElement;
    const p2 = p1 ? p1.parentElement : null;
    if ((p1 && isClickable(p1) && sameText(p1, el))
        || (p2 && isClickable(p2) && sameText(p2, el) && !p2.querySelector('ul, [role="menu"], [role="menubar"], [role="tree"]'))) {
      continue;
    }
    const label = firstLine(el);
    if (!label) continue;
    if (label.length > 40 || /^\d+$/.test(label)) { stats.filtered += 1; continue; }
    if (secretRe.test(label) || piiRe.test(label)) { stats.filtered += 1; continue; }
    // A wrapper that owns a nested menu (e.g. ElementUI li.el-submenu) is not the
    // click target when a clickable title descendant carries the same label.
    if (el.querySelector('ul, [role="menu"], [role="menubar"], [role="tree"]')) {
      const innerTarget = [...el.querySelectorAll('*')].find(child => isClickable(child) && firstLine(child) === label);
      if (innerTarget) { stats.filtered += 1; continue; }
    }
    if (el.closest(FORBIDDEN)) { stats.filtered += 1; continue; }
    const cell = el.closest('td,th');
    if (cell) {
      const table = cell.closest('table');
      if (isDataTable(table)) { stats.filtered += 1; continue; }
    }
    const form = el.closest('form');
    if (form) {
      // ASP.NET WebForms wraps the whole page (menus included) in one <form>; only
      // small data-entry forms are excluded.
      let wrapper = formCache.get(form);
      if (wrapper === undefined) {
        const rect = form.getBoundingClientRect();
        const big = rect.width * rect.height > 0.6 * vw * vh;
        wrapper = big && form.querySelectorAll('a,button,[onclick]').length > 12;
        formCache.set(form, wrapper);
      }
      if (!wrapper) { stats.filtered += 1; continue; }
    }
    if (el.closest('.pagination,[class*="pagination"],[class*="pager"],.layui-laypage')) { stats.filtered += 1; continue; }
    roots.push(el);
    rootSet.add(el);
  }

  // 3. Hierarchy: the toggle that owns a (possibly collapsed) group of items.
  const isToggleish = el => {
    if (el.hasAttribute('aria-expanded') || el.hasAttribute('aria-haspopup')
        || el.hasAttribute('data-toggle') || el.hasAttribute('data-bs-toggle')) return true;
    const anchor = el.tagName === 'A' ? el : el.querySelector('a');
    if (anchor) {
      const href = anchor.getAttribute('href');
      return href === null || NOOP_HREF.test(href);
    }
    return true;
  };
  const ownerRootOf = owner => {
    if (rootSet.has(owner)) return owner;
    const inside = [...rootSet].filter(r => owner.contains(r));
    return inside.length === 1 ? inside[0] : null;
  };
  const PEER_ITEM_TAGS = new Set(['LI', 'DD', 'DT', 'TR']);
  const parentToggleOf = child => {
    let anc = child.parentElement;
    for (let depth = 0; anc && depth < 10 && anc !== document.body; depth += 1, anc = anc.parentElement) {
      if (rootSet.has(anc)) return null;
      // Never treat a peer list item's previous sibling <li>/<dd> as its parent toggle
      // (fixes flat <ul><li><a href="javascript:void(0)">A</a></li><li><a ...>B</a></li></ul>).
      if (PEER_ITEM_TAGS.has(anc.tagName)) continue;
      const prev = anc.previousElementSibling;
      if (!prev || prev.contains(child)) continue;
      const owner = ownerRootOf(prev);
      if (owner && owner !== child && !owner.contains(child) && isToggleish(owner)) return owner;
    }
    return null;
  };

  const ids = new Map();
  roots.forEach((el, index) => ids.set(el, `${args.frameKey}:${index + 1}`));
  const parentOf = new Map();
  const childCount = new Map();
  for (const el of roots) {
    const parent = parentToggleOf(el);
    if (parent) {
      parentOf.set(el, parent);
      childCount.set(parent, (childCount.get(parent) || 0) + 1);
    }
  }

  const rectOf = el => { try { return el.getBoundingClientRect(); } catch { return { width: 0, height: 0, left: 0, top: 0, right: 0, bottom: 0 }; } };
  const isVisible = el => {
    const rect = rectOf(el);
    if (!rect || rect.width < 8 || rect.height < 8) return false;
    if (rect.right <= 0) return false;
    const style = styleOf(el);
    if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) return false;
    // Detect CSS max-height:0 / width:0 overflow:hidden accordions and opacity:0 ancestors.
    let anc = el.parentElement;
    for (let d = 0; anc && d < 6 && anc !== document.body; d += 1, anc = anc.parentElement) {
      const aStyle = styleOf(anc);
      if (aStyle.display === 'none' || aStyle.visibility === 'hidden' || Number(aStyle.opacity) === 0) return false;
      const ov = `${aStyle.overflow || ''} ${aStyle.overflowY || ''} ${aStyle.overflowX || ''}`;
      if (/(?:hidden|clip)/i.test(ov)) {
        const aRect = rectOf(anc);
        if (aRect.height < 8 || aRect.width < 8) return false;
      }
    }
    return true;
  };
  const activeRe = /(?:^|[-_ ])(?:active|current|selected|checked|cur|nav-on|menu-on|tab-on)(?:$|[-_ ])|(?:^|\s)on(?:\s|$)/i;
  // Only meaningful open-state tokens on the toggle or its direct menu item wrapper.
  // Wrapper classes such as metismenu's "mm-show" describe the whole sidebar, not a submenu.
  const openRe = /(?:^|[-_ ])(?:open|opened|expanded|show|is-opened|menu-open)(?:$|[-_ ])/i;
  const stateOf = el => {
    let active = el.getAttribute('aria-current') === 'page' || el.getAttribute('aria-current') === 'true'
      || el.getAttribute('aria-selected') === 'true';
    let open = el.getAttribute('aria-expanded') === 'true';
    const parent = el.parentElement;
    const scope = [el];
    if (parent && parent.tagName === 'LI') scope.push(parent);
    for (const node of scope) {
      const cls = String(node.getAttribute('class') || '');
      if (activeRe.test(cls)) active = true;
      if (openRe.test(cls) || node.getAttribute('aria-expanded') === 'true') open = true;
    }
    return { active, open };
  };
  const regionOf = el => {
    const rect = rectOf(el);
    if (rect.width < 8 || rect.height < 8) return '';
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    if (cx < 0.28 * vw) return 'sidebar';
    if (cy < 0.22 * vh) return 'top';
    return 'other';
  };

  // 4. Build candidate records.
  const registry = { generation: args.generation, items: new Map() };
  const records = [];
  for (const el of roots) {
    const id = ids.get(el);
    const label = firstLine(el);
    let anchor = el.tagName === 'A' ? el : null;
    if (!anchor && el.tagName === 'LI') {
      const anchors = el.querySelectorAll('a[href]');
      if (anchors.length === 1 && !el.querySelector('li, [role="menuitem"], [role="treeitem"], [role="tab"]')) {
        anchor = anchors[0];
      }
    }
    const rawHref = anchor ? anchor.getAttribute('href') : null;
    let hrefPath = null;
    let kind = 'unknown';
    if (anchor && rawHref && !NOOP_HREF.test(rawHref) && !/^\s*(?:javascript:|mailto:|tel:)/i.test(rawHref)) {
      try {
        const url = new URL(anchor.href);
        if (url.origin === location.origin) {
          const safeSearch = [...url.searchParams.keys()].some(k => secretRe.test(k)) ? '' : url.search;
          let hashPart = '';
          const rawHash = String(url.hash || '');
          if (/^#(?:\/|!)/.test(rawHash)) {
            const qIdx = rawHash.indexOf('?');
            if (qIdx >= 0) {
              const hp = rawHash.slice(0, qIdx).replace(/\/+$/, '') || '#/';
              const hq = rawHash.slice(qIdx + 1);
              const hKeys = [...new URLSearchParams(hq).keys()];
              hashPart = hKeys.some(k => secretRe.test(k)) ? hp : `${hp}?${hq}`;
            } else {
              hashPart = rawHash.replace(/\/+$/, '') || '#/';
            }
          }
          const basePath = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, '') : url.pathname;
          hrefPath = (basePath + safeSearch + hashPart).slice(0, 300);
          kind = 'link';
        }
      } catch { /* malformed href stays unknown */ }
    }
    if (kind !== 'link' && (childCount.get(el) || isToggleish(el) && (el.hasAttribute('aria-expanded')
        || (anchor && NOOP_HREF.test(rawHref || ''))))) kind = 'toggle';
    const visible = isVisible(el);
    const state = stateOf(el);
    const chain = [];
    for (let p = parentOf.get(el), n = 0; p && n < 4; p = parentOf.get(p), n += 1) chain.unshift(firstLine(p));
    const parent = parentOf.get(el);
    const visibleOwnedChild = roots.some(r => parentOf.get(r) === el && isVisible(r));
    const hasOwnedChildren = (childCount.get(el) || 0) > 0;
    const targetAttr = anchor ? String(anchor.getAttribute('target') || '') : '';
    const box = visible ? rectOf(el) : null;
    const rect = box && box.width >= 8 && box.height >= 8
      ? { x: Math.round(box.left), y: Math.round(box.top), w: Math.round(box.width), h: Math.round(box.height) }
      : null;
    records.push({
      id,
      label,
      kind,
      path: chain,
      visible,
      parent_id: parent ? ids.get(parent) : null,
      collapsed_by: !visible && parent ? ids.get(parent) : null,
      active: state.active,
      // Actual child visibility wins over class-name guesses (e.g. metismenu mm-show wrappers).
      expanded: hasOwnedChildren ? visibleOwnedChild : state.open,
      href_path: hrefPath,
      frame: args.frameKey,
      region: visible ? regionOf(el) : '',
      ...(rect ? { rect } : {}),
      unsafe: isUnsafeText(label)
        || isUnsafeText(el.getAttribute('title') || '')
        || isUnsafeText(el.getAttribute('aria-label') || ''),
      target: targetAttr,
      tag: el.tagName.toLowerCase(),
      _el: el,
      _parent: parent || null,
    });
    registry.items.set(id, { el, label, parentId: parent ? ids.get(parent) : null, anchor });
  }
  // Hidden items inherit the region of their parent chain.
  const byId = new Map(records.map(r => [r.id, r]));
  for (const rec of records) {
    let cursor = rec;
    for (let n = 0; n < 5 && !cursor.region && cursor.parent_id; n += 1) cursor = byId.get(cursor.parent_id) || cursor;
    if (!rec.region) rec.region = cursor.region || 'other';
  }

  // 5. Clusters: groups of >=3 visible peers. Used to tell "no such menu" apart from
  //    "could not recognise any menu structure".
  const groups = new Map();
  for (const rec of records) {
    if (!rec.visible) continue;
    const el = rec._el;
    const group = el.closest('ul,ol,dl,[role="menu"],[role="menubar"],[role="tree"],[role="tablist"],[role="group"]') || el.parentElement;
    if (group) groups.set(group, (groups.get(group) || 0) + 1);
  }
  stats.clusters = [...groups.values()].filter(n => n >= 3).length;

  // 6. Optional viewport point -> safe candidate mapping (for visual fallback S4).
  const must = new Set();
  if (args.point && Number.isFinite(args.point.x) && Number.isFinite(args.point.y)
      && args.point.x >= 0 && args.point.y >= 0) {
    let hit = null;
    try {
      hit = document.elementFromPoint(args.point.x, args.point.y);
      for (let sd = 0; hit && hit.shadowRoot && sd < 4; sd += 1) {
        const inner = hit.shadowRoot.elementFromPoint(args.point.x, args.point.y);
        if (!inner || inner === hit) break;
        hit = inner;
      }
    } catch { hit = null; }
    const nextParent = node => node.parentElement || (node.parentNode && node.parentNode.nodeType === 1 ? node.parentNode : null);
    let matchedId = null;
    for (let cur = hit, d = 0; cur && d < 8 && cur !== document.body && cur !== document.documentElement; d += 1, cur = nextParent(cur)) {
      if (ids.has(cur)) { matchedId = ids.get(cur); break; }
    }
    if (!matchedId && hit) {
      // Unlabeled icon-only toggle (e.g. collapsed hamburger menu): resolve to clickable root
      // only if it passes every exclusion and safety check.
      let candidateEl = null;
      for (let cur = hit, d = 0; cur && d < 6 && cur !== document.body && cur !== document.documentElement; d += 1, cur = nextParent(cur)) {
        if (isClickable(cur)) { candidateEl = cur; break; }
      }
      if (candidateEl && isVisible(candidateEl) && !candidateEl.closest(FORBIDDEN)
          && !candidateEl.closest('.pagination,[class*="pagination"],[class*="pager"],.layui-laypage')) {
        const cell = candidateEl.closest('td,th');
        const inDataTable = Boolean(cell && isDataTable(cell.closest('table')));
        const form = candidateEl.closest('form');
        let inSmallForm = false;
        if (form) {
          const fr = rectOf(form);
          inSmallForm = !(fr.width * fr.height > 0.6 * vw * vh && form.querySelectorAll('a,button,[onclick]').length > 12);
        }
        const rawTitle = stripPua(candidateEl.getAttribute('title') || '');
        const rawAria = stripPua(candidateEl.getAttribute('aria-label') || '');
        const rawLabel = (firstLine(candidateEl) || rawTitle || rawAria).trim().slice(0, 40);
        const unsafeLabel = Boolean(
          (rawLabel && (secretRe.test(rawLabel) || piiRe.test(rawLabel) || isUnsafeText(rawLabel)))
          || (rawTitle && isUnsafeText(rawTitle))
          || (rawAria && isUnsafeText(rawAria)),
        );
        if (!inDataTable && !inSmallForm && !unsafeLabel) {
          const ptId = `${args.frameKey}:pt1`;
          const box = rectOf(candidateEl);
          const ptLabel = rawLabel || '导航菜单';
          const ptRec = {
            id: ptId,
            label: ptLabel,
            kind: 'toggle',
            path: [],
            visible: true,
            parent_id: null,
            collapsed_by: null,
            active: false,
            expanded: false,
            href_path: null,
            frame: args.frameKey,
            region: regionOf(candidateEl) || 'other',
            rect: { x: Math.round(box.left), y: Math.round(box.top), w: Math.round(box.width), h: Math.round(box.height) },
            unsafe: false,
            target: '',
            tag: candidateEl.tagName.toLowerCase(),
            _el: candidateEl,
            _parent: null,
          };
          records.push(ptRec);
          byId.set(ptId, ptRec);
          registry.items.set(ptId, { el: candidateEl, label: ptLabel, parentId: null, anchor: null });
          matchedId = ptId;
        }
      }
    }
    if (matchedId && !byId.get(matchedId)?.unsafe) {
      stats.point_candidate_id = matchedId;
      for (let cur = byId.get(matchedId); cur; cur = cur.parent_id ? byId.get(cur.parent_id) : null) must.add(cur.id);
    }
  }

  // 7. Rank and cap. Query matches and their ancestor chains are never dropped.
  if (query) {
    for (const rec of records) {
      if (norm(rec.label).includes(query) || query.includes(norm(rec.label))) {
        for (let cur = rec; cur; cur = cur.parent_id ? byId.get(cur.parent_id) : null) must.add(cur.id);
      }
    }
  }
  const score = rec => (must.has(rec.id) ? 100 : 0) + (rec.visible ? 10 : 0)
    + (rec.region === 'sidebar' ? 5 : rec.region === 'top' ? 3 : 0) + (rec.kind !== 'unknown' ? 2 : 0);
  let kept = records;
  if (records.length > caps.candidates) {
    kept = [...records].sort((a, b) => score(b) - score(a)).slice(0, caps.candidates);
    stats.truncated = true;
  }
  const keptIds = new Set(kept.map(r => r.id));
  for (const [id] of registry.items) if (!keptIds.has(id)) registry.items.delete(id);

  window[REGISTRY] = registry;
  stats.candidates = kept.length;
  stats.visible = kept.filter(r => r.visible).length;
  stats.collapsed = kept.filter(r => !r.visible).length;
  const out = kept
    .sort((a, b) => (Number(a.id.split(':')[1]) || 999999) - (Number(b.id.split(':')[1]) || 999999))
    .map(({ _el, _parent, ...plain }) => plain);
  return { candidates: out, stats };
}

module.exports = { collectNavCandidates };
