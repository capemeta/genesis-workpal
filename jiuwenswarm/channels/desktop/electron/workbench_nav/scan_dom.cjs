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
    const refs = (el.getAttribute('aria-labelledby') || '').trim();
    if (refs) {
      const names = refs.split(/\s+/).map(id => document.getElementById(id)?.textContent || '');
      const referenced = stripPua(names.join(' '));
      if (referenced) return referenced;
    }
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

  const controlSelector = [
    'button', 'a[href]', '[role="button"]', '[role="link"]', '[role="tab"]', '[role="option"]',
    '[role="menuitemcheckbox"]', '[role="menuitemradio"]', '[onclick]', '[aria-expanded]',
    '[aria-controls]', '[aria-owns]', '[aria-selected]', '[aria-checked]', '[aria-pressed]', '[data-toggle]', '[data-bs-toggle]',
  ].join(',');
  const editSelector = 'input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="textbox"],[role="combobox"]';
  const nestedSelector = controlSelector + ',' + editSelector;
  const independent = el => el.matches(controlSelector) || typeof el.onclick === 'function';
  const clickableCache = new WeakMap();
  const isClickable = el => {
    if (clickableCache.has(el)) return clickableCache.get(el);
    let result = false;
    const tag = el.tagName;
    if (tag === 'BODY' || tag === 'HTML' || tag === 'OPTION' || el.closest(editSelector)) {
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
      if (CLICK_ROLES.has(role) || independent(el) || el.hasAttribute('aria-haspopup')) {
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

  // 2. A wrapper may provide region and label context, but never stands in for a native control.
  const sameText = (a, b) => norm(textOf(a)) === norm(textOf(b));
  const roots = [];
  const rootSet = new Set();
  for (const el of all) {
    if (!isClickable(el)) continue;
    stats.clickable += 1;
    const p1 = el.parentElement;
    const p2 = p1 ? p1.parentElement : null;
    if (!independent(el)) {
      if (p1 && isClickable(p1) && sameText(p1, el)) continue;
      if (p2 && isClickable(p2) && sameText(p2, el) && !p2.querySelector('ul,[role="menu"],[role="menubar"],[role="tree"]')) continue;
      if (el.querySelector(nestedSelector)) continue;
    }
    const label = firstLine(el);
    if (!label) continue;
    if (label.length > 40 || /^\d+$/.test(label)) { stats.filtered += 1; continue; }
    if (secretRe.test(label) || piiRe.test(label)) { stats.filtered += 1; continue; }
    // A wrapper that owns a nested menu (e.g. ElementUI li.el-submenu) is not the
    // click target when a clickable title descendant carries the same label.
    if (!independent(el) && el.querySelector('ul, [role="menu"], [role="menubar"], [role="tree"]')) {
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
        || el.hasAttribute('aria-controls') || el.hasAttribute('aria-owns')
        || el.hasAttribute('data-toggle') || el.hasAttribute('data-bs-toggle')) return true;
    const anchor = el.tagName === 'A' ? el : null;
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
  const controlled = new Map();
  const ambiguous = new Set();
  for (const owner of roots) {
    const refs = [owner.getAttribute('aria-controls'), owner.getAttribute('aria-owns')].filter(Boolean);
    for (const id of new Set(refs.join(' ').split(/\s+/).filter(Boolean))) {
      const panel = document.getElementById(id);
      if (!panel || panel.contains(owner)) continue;
      controlled.set(panel, controlled.has(panel) ? null : owner);
    }
  }
  const parentToggleOf = child => {
    let anc = child.parentElement;
    for (let depth = 0; anc && depth < 10 && anc !== document.body; depth += 1, anc = anc.parentElement) {
      if (rootSet.has(anc)) return independent(anc) && isToggleish(anc) ? anc : null;
      if (controlled.has(anc)) {
        if (!controlled.get(anc)) ambiguous.add(child);
        return controlled.get(anc);
      }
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
      // Cyclic aria-owns declarations must not create an unbounded parent chain.
      let cursor = parent;
      while (cursor && cursor !== el) cursor = parentOf.get(cursor);
      if (cursor === el) {
        ambiguous.add(el);
        continue;
      }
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
  // Keep raw attributes and node references private to this document. Changes in unrelated branches
  // (e.g. clocks and counters) must not invalidate the entire navigation tree.
  const identityAttributes = new Set([
    'id', 'role', 'name', 'type', 'href', 'target', 'download', 'form', 'formaction', 'formtarget',
    'onclick', 'onmousedown', 'onpointerdown', 'disabled', 'hidden', 'inert',
    'aria-label', 'aria-labelledby', 'aria-controls', 'aria-owns', 'aria-expanded', 'aria-haspopup',
    'aria-disabled', 'aria-hidden', 'aria-selected', 'aria-checked', 'aria-pressed',
  ]);
  const businessAttribute = /^data-(?:(?:[\w-]+-)?(?:id|key)|value|action|target|toggle|bs-toggle|bs-target|url|href|route|testid|danger|risk)$/i;
  const riskClass = /(?:^|[-_])(?:danger|delete|remove|warning|disabled|hidden)(?:$|[-_])/i;
  const identity = (item) => {
    const { el, anchor } = item;
    const nodes = [];
    const facts = [location.href, document.baseURI, document.querySelector('base[target]')?.target || ''];
    const capture = (node, action) => {
      nodes.push(node);
      const attrs = [...node.attributes].filter(({ name }) =>
        identityAttributes.has(name) || businessAttribute.test(name)
      ).map(({ name, value }) => [name, value]);
      facts.push([node.tagName, attrs, [...node.classList].filter(token => riskClass.test(token))]);
      if (action) facts.push([textOf(node), node.getAttribute('title'), node.innerText, node.href]);
      if (action) nodes.push(node.onclick, node.onmousedown, node.onpointerdown);
      for (const name of ['aria-controls', 'aria-owns', 'aria-labelledby']) {
        const value = node.getAttribute(name);
        if (!value) continue;
        for (const id of value.trim().split(/\s+/)) {
          const ref = document.getElementById(id);
          nodes.push(ref);
          if (ref && name === 'aria-labelledby') facts.push(textOf(ref));
        }
      }
    };
    for (let node = el; node; node = node.parentElement || node.getRootNode()?.host) {
      capture(node, node === el || node.tagName === 'A');
      if (node.matches('tr,[role="row"],[role="listitem"]')) facts.push(node.innerText);
      if (node.matches('ul,ol,dl,[role="menu"],[role="group"],[role="tree"],[role="tablist"]')) {
        nodes.push(node.previousElementSibling);
      }
    }
    if (anchor && anchor !== el) capture(anchor, true);
    // A submenu owner can be a sibling of the list, rather than an ancestor of its leaf.
    for (const owner of item.owners) {
      capture(owner, true);
      if (!owner.isConnected) return null;
      nodes.push(owner.parentElement, owner.nextElementSibling);
    }
    const controls = el.querySelectorAll(nestedSelector);
    if (controls.length > 32) return null;
    for (const node of controls) capture(node, true);
    return { nodes, facts: JSON.stringify(facts) };
  };
  if (args.check) {
    const { id, generation, element, hit } = args.check;
    const registry = window[REGISTRY];
    const item = registry?.generation === generation && registry.items.get(id);
    const stale = { status: 'stale' };
    if (!item?.binding || !item.el.isConnected || (element && element !== item.el)) return stale;
    const { el, anchor, binding } = item;
    const current = identity(item);
    if (!current || current.facts !== binding.facts || current.nodes.length !== binding.nodes.length ||
        current.nodes.some((node, index) => node !== binding.nodes[index])) return stale;
    if (item.unsafe || el.closest(FORBIDDEN) || el.closest('[inert],[aria-disabled="true"],:disabled') ||
        anchor?.hasAttribute('download') || el.closest('form') && el.matches('button:not([type="button"])')) {
      return { status: 'unsafe' };
    }
    if (item.visible !== isVisible(el)) return stale;
    if (hit && item.visible) {
      if (el.closest('[hidden],[aria-hidden="true"]')) return stale;
      const rect = el.getBoundingClientRect();
      const x = rect.left + rect.width / 2;
      const y = rect.top + rect.height / 2;
      const root = el.getRootNode();
      const node = root.elementFromPoint(x, y);
      if (root.host && document.elementFromPoint(x, y) !== root.host) return stale;
      if (!node || !el.contains(node)) return { status: 'covered' };
      const child = node.closest(nestedSelector);
      if (child && child !== el && child !== anchor && el.contains(child)) return stale;
    }
    return {
      status: 'ok', label: item.label, href: anchor?.href || '',
      target: anchor?.getAttribute('target') || '', kind: item.kind, visible: item.visible,
      baseTarget: document.querySelector('base[target]')?.target || '',
    };
  }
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
    if (parent && parent.tagName === 'LI' && !independent(parent)) scope.push(parent);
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
    const anchor = el.tagName === 'A' ? el : null;
    const rawHref = anchor ? anchor.getAttribute('href') : null;
    let complete = true;
    let hrefPath = null;
    let kind = 'unknown';
    if (anchor && rawHref && !NOOP_HREF.test(rawHref) && !/^\s*(?:javascript:|mailto:|tel:)/i.test(rawHref)) {
      try {
        const url = new URL(anchor.href);
        if (url.origin === location.origin) {
          const safeSearch = [...url.searchParams.keys()].some(k => secretRe.test(k)) ? '' : url.search;
          if (safeSearch !== url.search) complete = false;
          let hashPart = '';
          const rawHash = String(url.hash || '');
          if (/^#(?:\/|!)/.test(rawHash)) {
            const qIdx = rawHash.indexOf('?');
            if (qIdx >= 0) {
              const hp = rawHash.slice(0, qIdx).replace(/\/+$/, '') || '#/';
              const hq = rawHash.slice(qIdx + 1);
              const hKeys = [...new URLSearchParams(hq).keys()];
              if (hKeys.some(k => secretRe.test(k))) {
                complete = false;
                hashPart = hp;
              } else {
                hashPart = `${hp}?${hq}`;
              }
            } else {
              hashPart = rawHash.replace(/\/+$/, '') || '#/';
            }
          }
          const basePath = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, '') : url.pathname;
          const route = basePath + safeSearch + hashPart;
          if (route.length > 300) complete = false;
          hrefPath = route.slice(0, 300);
          kind = 'link';
        }
      } catch { /* malformed href stays unknown */ }
    }
    if (kind !== 'link' && (childCount.get(el) || isToggleish(el) && (el.hasAttribute('aria-expanded')
        || el.hasAttribute('aria-controls') || el.hasAttribute('aria-owns')
        || (anchor && NOOP_HREF.test(rawHref || ''))))) kind = 'toggle';
    const visible = isVisible(el);
    const state = stateOf(el);
    const chain = [];
    let ancestor = parentOf.get(el);
    while (ancestor && chain.length < 4) {
      chain.unshift(firstLine(ancestor));
      ancestor = parentOf.get(ancestor);
    }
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
      attempt_eligible: complete && !ancestor,
      frame: args.frameKey,
      region: visible ? regionOf(el) : '',
      ...(rect ? { rect } : {}),
      unsafe: ambiguous.has(el) || isUnsafeText(label) || isUnsafeText(textOf(el))
        || Boolean(el.closest('[inert],[aria-disabled="true"],:disabled'))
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
      if (independent(cur) || cur.matches(editSelector)) break;
    }
    if (!matchedId && hit) {
      // Unlabeled icon-only toggle (e.g. collapsed hamburger menu): resolve to clickable root
      // only if it passes every exclusion and safety check.
      let candidateEl = null;
      for (let cur = hit, d = 0; cur && d < 6 && cur !== document.body && cur !== document.documentElement; d += 1, cur = nextParent(cur)) {
        if (cur.matches(editSelector)) break;
        if (isClickable(cur)) { candidateEl = cur; break; }
      }
      if (candidateEl && !candidateEl.querySelector(nestedSelector) && !candidateEl.matches('a[href]')
          && isVisible(candidateEl) && !candidateEl.closest(FORBIDDEN)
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

  for (const rec of kept) {
    const item = registry.items.get(rec.id);
    item.kind = rec.kind;
    item.visible = rec.visible;
    item.owners = [];
    for (let owner = rec._parent; owner; owner = parentOf.get(owner)) {
      item.owners.push(owner);
      if (byId.get(ids.get(owner))?.unsafe) rec.unsafe = true;
    }
    item.unsafe = rec.unsafe;
    item.binding = identity(item);
  }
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
