'use strict';

// Serialized into the renderer. No values, selectors, HTML or URLs leave the picker.
function inspectTargets(request) {
  const control = 'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"],img[onclick]';
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const role = el => el.getAttribute('role') || ({
    NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox',
    UL: 'list', OL: 'list', LI: 'listitem',
    INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button' :
      ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
  })[el.tagName];
  const label = el => {
    const direct = clean(el.labels?.length === 1 ? el.labels[0].innerText : '');
    if (direct) return direct;
    try {
      const formItem = el.closest?.('.el-form-item,.ant-form-item,[role="group"]');
      if (formItem) {
        const lbl = formItem.querySelector?.('label,.el-form-item__label,.ant-form-item-label');
        if (lbl && !lbl.contains(el)) {
          const txt = clean((lbl.innerText || lbl.textContent || '').replace(/[*：:]\s*$/, ''));
          if (txt) return txt;
        }
      }
      const ph = clean(el.getAttribute?.('placeholder') || '');
      if (ph) return ph;
    } catch {}
    return '';
  };
  const alt = el => clean(el.getAttribute('alt') ||
    (el.querySelectorAll('img[alt]').length === 1 && el.querySelector('img[alt]').alt));
  const name = el => {
    const ids = el.getAttribute('aria-labelledby');
    if (ids) {
      const refs = ids.trim().split(/\s+/).map(id => document.querySelectorAll('#' + CSS.escape(id)));
      if (refs.some(nodes => nodes.length !== 1)) return '';
      return clean(refs.map(nodes => nodes[0].innerText).join(' '));
    }
    return clean(el.getAttribute('aria-label')) || label(el) || clean(el.innerText) || alt(el) || clean(el.title);
  };
  const sensitive = el => el.matches('input[type=password],input[type=file],[autocomplete*="one-time-code"],[autocomplete^="cc-"]') ||
    !!el.querySelector('input,textarea,[contenteditable]') ||
    /password|passcode|secret|credential|captcha|token|otp|验证码|密码|口令|密钥/i.test(
      [el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label'), el.getAttribute('data-testid')].join(' '));
  const usable = el => {
    if (!el?.isConnected || el.ownerDocument !== document || el.matches(':disabled') ||
        el.closest('[aria-disabled="true"],[inert],[hidden],[aria-hidden="true"]') || sensitive(el)) return false;
    const rect = el.getBoundingClientRect();
    const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
    return !!hit && el.contains(hit) && el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  };
  const safeCss = sel => {
    if (typeof sel !== 'string') return false;
    const s = sel.trim();
    if (!s || s.length > 200) return false;
    if (/[\x00-\x1f;{}<@\\]|\/\*|\*\/|javascript:|expression\(|url\(/i.test(s)) return false;
    return /^[A-Za-z0-9_.\-#\s>+~[\]="'|:()-]+$/.test(s);
  };
  const safeAttrNames = new Set(['name', 'type', 'title', 'aria-label', 'placeholder']);
  const locate = (root, spec) => {
    if (!spec || typeof spec !== 'object') return [];
    if (spec.by === 'id' || spec.by === 'test_id') {
      const attr = spec.by === 'id' ? 'id' : 'data-testid';
      return [...root.querySelectorAll('[' + attr + '="' + CSS.escape(spec.value) + '"]')];
    }
    if (spec.by === 'attr') {
      const attrName = String(spec.name || '').trim();
      if (!safeAttrNames.has(attrName) && !/^data-[a-z0-9_-]{1,40}$/.test(attrName)) return [];
      return [...root.querySelectorAll('[' + attrName + '="' + CSS.escape(String(spec.value || '')) + '"]')];
    }
    if (spec.by === 'class_tokens') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : '*';
      const tokens = Array.isArray(spec.tokens) ? spec.tokens.filter(t => /^[A-Za-z_-][A-Za-z0-9_-]{0,47}$/.test(t)) : [];
      if (!tokens.length) return [];
      const sel = tag + tokens.map(t => '.' + CSS.escape(t)).join('');
      return [...root.querySelectorAll(sel)].slice(0, 3001);
    }
    if (spec.by === 'css_safe') {
      if (!safeCss(spec.selector)) return [];
      try {
        return [...root.querySelectorAll(spec.selector)].slice(0, 3001);
      } catch {
        return [];
      }
    }
    if (spec.by === 'text') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : control;
      const targetVal = clean(spec.value);
      if (!targetVal) return [];
      const nodes = root.querySelectorAll(tag);
      if (nodes.length > 3000) return [null, null];
      return [...nodes].filter(el => {
        const txt = clean(el.innerText || el.textContent || '');
        return spec.match === 'contains' ? txt.includes(targetVal) : txt === targetVal;
      });
    }
    const roleSelector = request.action === 'resolve' && spec.role === 'listitem'
      ? 'li,[role="listitem"]'
      : request.action === 'resolve' && spec.role === 'list'
        ? 'ul,ol,[role="list"]'
        : control + ',[role],nav,form,table';
    const nodes = root.querySelectorAll(spec.by === 'role' ? roleSelector : control);
    if (nodes.length > 3000) return [null, null];
    return [...nodes].filter(el => {
      if (spec.by === 'role') {
        if (role(el) !== spec.role) return false;
        const actual = name(el);
        return spec.exact === false ? actual.includes(spec.name) : actual === spec.name;
      }
      if (spec.by === 'label') return label(el) === spec.value || clean(el.getAttribute('placeholder')) === spec.value;
      return spec.by === 'alt' && alt(el) === spec.value;
    });
  };
  if (request.action === 'highlight_verify') {
    const clearKey = '__workpalHighlightVerifyCleanup';
    try { globalThis[clearKey]?.(); } catch {}
    const strategies = Array.isArray(request.strategies) ? request.strategies.slice(0, 5) : [];
    const roots = request.within ? locate(document, request.within) : [document];
    if (roots.length !== 1) {
      return { ok: true, matchCount: 0, status: roots.length > 1 ? 'ambiguous' : 'none', strategyUsed: null, sampleTexts: [] };
    }
    const effectiveZIndex = el => {
      let cur = el;
      let best = 0;
      for (let d = 0; cur && cur !== document.documentElement && d < 8; d++, cur = cur.parentElement) {
        try {
          if (typeof getComputedStyle === 'function') {
            const z = parseInt(getComputedStyle(cur).zIndex, 10);
            if (Number.isFinite(z) && z > best) best = z;
          }
        } catch {}
      }
      return best;
    };
    let activeModal = null;
    try {
      const modalNodes = [...document.querySelectorAll('.el-dialog__wrapper,.ant-modal-wrap,.el-drawer__wrapper,.ant-drawer-open,dialog[open],[role="dialog"][aria-modal="true"],[aria-modal="true"]')];
      let bestZ = -1;
      for (const m of modalNodes) {
        if (!(m instanceof Element) || !m.isConnected) continue;
        if (m.id === '__workpalExecutionMaskRoot' || m.id === '__workpalHealOverlay') continue;
        if (typeof getComputedStyle === 'function') {
          const st = getComputedStyle(m);
          if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
        }
        const inner = m.querySelector?.('.el-dialog,.ant-modal,.el-drawer,.ant-drawer-content');
        if (inner && typeof getComputedStyle === 'function') {
          const ist = getComputedStyle(inner);
          if (ist.display === 'none' || ist.visibility === 'hidden' || ist.opacity === '0') continue;
        }
        const z = effectiveZIndex(m);
        if (z >= bestZ) {
          bestZ = z;
          activeModal = { root: inner || m, wrapper: m, zIndex: z };
        }
      }
    } catch {}
    const isAllowedUnderModal = el => {
      if (!activeModal) return true;
      if (activeModal.wrapper.contains?.(el) || activeModal.root.contains?.(el)) return true;
      const popper = el.closest?.('.el-select-dropdown,.ant-select-dropdown,.el-picker-panel,.ant-picker-dropdown,.el-cascader__dropdown,.el-popover,.el-dropdown-menu,[role="listbox"],[role="menu"]');
      if (popper) {
        const popZ = effectiveZIndex(popper);
        if (popZ === 0 || popZ >= activeModal.zIndex) return true;
      }
      return false;
    };
    const isHiddenOrLeavingTree = el => {
      let cur = el;
      for (let d = 0; cur && cur !== document.documentElement && d < 14; d++, cur = cur.parentElement) {
        if (cur.hidden === true) return true;
        if (cur.style?.display === 'none' || cur.style?.visibility === 'hidden' || cur.style?.opacity === '0') return true;
        try {
          const cls = cur.classList;
          if (cls && typeof cls[Symbol.iterator] === 'function') {
            for (const token of cls) {
              if (/(?:^|-)leave-(?:active|to)$/i.test(String(token))) return true;
            }
          }
          if (typeof getComputedStyle === 'function') {
            const st = getComputedStyle(cur);
            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return true;
          }
        } catch {}
      }
      return false;
    };
    const isVisibleNode = el => {
      if (!(el instanceof Element) || !el.isConnected) return false;
      if (!isAllowedUnderModal(el)) return false;
      if (isHiddenOrLeavingTree(el)) return false;
      try {
        const r = el.getBoundingClientRect();
        return r.width > 0 || r.height > 0;
      } catch {
        return true;
      }
    };
    const matched = selectStrategyMatches(strategies, spec => locate(roots[0], spec).filter(isVisibleNode),
      request.cardinality === 'many');
    const strategyUsed = matched.length ? strategies.find(spec => locate(roots[0], spec).includes(matched[0])) : null;
    const count = matched.length;
    const status = count === 0 ? 'none' : count === 1 ? 'unique' : (request.cardinality === 'many' ? 'multiple' : 'ambiguous');
    const boxes = [];
    if (count > 0) {
      try { matched[0].scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' }); } catch {}
      const color = status === 'unique' ? '#16a34a' : status === 'multiple' ? '#2563eb' : '#d97706';
      const fill = status === 'unique' ? 'rgba(22,163,74,0.14)' : status === 'multiple' ? 'rgba(37,99,235,0.12)' : 'rgba(217,119,6,0.14)';
      for (const el of matched.slice(0, 20)) {
        const rect = el.getBoundingClientRect();
        if (!rect.width && !rect.height) continue;
        const box = document.createElement('div');
        box.setAttribute('data-workpal-highlight-verify', '1');
        box.style.cssText = `position:fixed;left:${Math.max(0, rect.left - 2)}px;top:${Math.max(0, rect.top - 2)}px;` +
          `width:${rect.width + 4}px;height:${rect.height + 4}px;border:2px solid ${color};background:${fill};` +
          'border-radius:4px;pointer-events:none;z-index:2147483646;box-sizing:border-box;transition:opacity 0.25s;';
        document.documentElement.appendChild(box);
        boxes.push(box);
      }
      const cleanup = () => {
        for (const b of boxes) { try { b.remove(); } catch {} }
        if (globalThis[clearKey] === cleanup) delete globalThis[clearKey];
      };
      globalThis[clearKey] = cleanup;
      setTimeout(cleanup, 3500);
    }
    const maskText = raw => {
      const s = clean(raw).slice(0, 40);
      if (!s) return '';
      return s.replace(/\d{7,}/g, m => m.slice(0, 2) + '***' + m.slice(-2));
    };
    const sampleTexts = matched.slice(0, 3).map(el => maskText(name(el) || el.innerText || el.tagName)).filter(Boolean);
    return { ok: true, matchCount: count, status, strategyUsed, sampleTexts };
  }
  if (request.action === 'pager') {
    const roots = locate(document, request.within);
    return roots.length === 1 && usable(roots[0]) ? roots[0] : null;
  }
  if (request.action === 'resolve' || request.action === 'visible') {
    const { within, locator } = request.spec;
    const roots = within ? locate(document, within) : [document];
    if (roots.length !== 1) return { ambiguous: roots.length > 1 };
    const found = locate(roots[0], locator);
    if (found.length !== 1) return { ambiguous: found.length > 1, missing: found.length === 0 };
    // Only the pager resolver may accept a script-driven anchor without href.
    const inPager = request.pager && found[0].closest(
      '.pagination,.pager,.el-pagination,.ant-pagination,.layui-laypage,.ivu-page,nav,[role="navigation"]',
    );
    const controls = inPager ? control + ',a:not([href])' : control;
    let target = found[0].closest(controls);
    if (request.action === 'resolve' && !target && typeof found[0].querySelectorAll === 'function') {
      const innerControls = [...found[0].querySelectorAll(controls)];
      if (innerControls.length === 1) target = innerControls[0];
      else if (innerControls.length > 1) return { ambiguous: true, target: null };
    }
    if (request.action === 'visible') return !!target && roots[0].contains(target) && usable(target);
    return { target: target && roots[0].contains(target) && !sensitive(target) ? target : null, root: roots[0],
      ...(request.pager && !target ? { noControl: true } : {}) };
  }

  // Only used in a dedicated Electron isolated world, never in the page's main world.
  const key = '__workpalReadOnlySelection';
  const session = globalThis[key];
  if (request.action !== 'open') {
    if (session?.token !== request.token) return false;
    const changed = session.dirty || session.observer.takeRecords().length > 0;
    session.observer.disconnect();
    delete globalThis[key];
    if (request.action === 'close' || changed ||
        session.document !== document || session.url !== location.href) return false;
    const item = session.items[request.index];
    if (!item || !usable(item.node) || item.bounds !== JSON.stringify(item.node.getBoundingClientRect())) return false;
    const found = item.strategies
      ? selectStrategyMatches(item.strategies, spec => locate(document, spec))
      : locate(document, item.locator);
    return found.length === 1 && found[0] === item.node;
  }
  session?.observer.disconnect();
  const items = [];
  const valid = s => !!s && s === s.trim() && s.length <= 100 && !/[\x00-\x1f\u202a-\u202e\u2066-\u2069]|:\/\/|@|[?&]=?|\d{7,}|[a-f0-9]{20}/i.test(s);
  const all = document.querySelectorAll(request.anchor ? '[id],[data-testid]' :
    request.automation ? control + ',[role=combobox],[data-testid],[data-test]' : control);
  if (all.length > 3000) return { reason: 'PICKER_LIMIT' };
  let conflicts = 0;
  for (const node of all) {
    if (!usable(node)) continue;
    const fieldKind = !request.automation ? undefined
      : node.matches('select:not([multiple])') ? 'native'
        : node.matches('[role=combobox][data-value]') ? 'custom'
          : node.matches('input[type=checkbox]') ? 'checkbox'
            : node.matches('input:not([type]),input[type=text],input[type=search],input[type=email],input[type=tel],input[type=number],textarea')
              ? 'text' : undefined;
    const text = request.anchor || fieldKind === 'custom' ? ''
      : node.matches('select,textarea') ? label(node) : name(node);
    const identity = request.automation ? testAttributes(node) : { testId: node.getAttribute('data-testid') };
    if (!identity) continue;
    const { testId, dataTest } = identity;
    const ph = clean(node.getAttribute('placeholder') || '');
    const candidateLocators = [];
    if (valid(testId)) candidateLocators.push({ by: 'test_id', value: testId });
    if (valid(dataTest)) candidateLocators.push({ by: 'attr', name: 'data-test', value: dataTest });
    if (valid(node.id)) candidateLocators.push({ by: 'id', value: node.id });
    if (!request.anchor) {
      const lblVal = label(node);
      if (valid(lblVal)) candidateLocators.push({ by: 'label', value: lblVal });
      if (valid(ph) && ph !== lblVal) candidateLocators.push({ by: 'attr', name: 'placeholder', value: ph });
      const altVal = alt(node);
      if (valid(altVal)) candidateLocators.push({ by: 'alt', value: altVal });
      if (/^[a-z][a-z0-9_]{0,62}$/.test(role(node) || '') && valid(text)) {
        candidateLocators.push({ by: 'role', role: role(node), name: text });
      }
    }
    const identityStrategies = request.automation && (testId || dataTest)
      ? candidateLocators.filter(loc => loc.by === 'test_id' || loc.name === 'data-test')
      : [];
    if (identityStrategies.length) {
      const matched = selectStrategyMatches(identityStrategies, spec => locate(document, spec));
      if (matched.length !== 1 || matched[0] !== node) { conflicts++; continue; }
    }
    const locator = identityStrategies[0] || candidateLocators.find(loc => locate(document, loc).length === 1);
    if (!locator) {
      if (candidateLocators.length) conflicts++;
      continue;
    }
    items.push({
      node, locator, fieldKind, label: valid(text) ? text : (locator.value || locator.name),
      ...(request.automation ? { strategies: identityStrategies.length ? identityStrategies : [locator] } : {}),
      bounds: JSON.stringify(node.getBoundingClientRect()),
    });
    if (items.length > 80) return { reason: 'PICKER_LIMIT' };
  }
  if (!items.length) return { reason: conflicts ? 'PICKER_AMBIGUOUS' : 'PICKER_NO_TARGET' };
  const state = {items, token:request.token, document, url:location.href};
  state.observer = new MutationObserver(() => { state.dirty = true; });
  state.observer.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
  globalThis[key] = state;
  return { candidates: items.map(({ label, locator, strategies, fieldKind }) => ({ label, locator, strategies, fieldKind })) };
}

// Isolated world only. A short-lived observation is consumed before returning a locator.
// No screenshot, text, URL or locator belongs in the provider projection.
function inspectPager(request, inspect, extract) {
  const { within, layout, ticket, index, documentKey, expectedUrl } = request;
  const key = '__workpalPagerObservation';
  const prior = globalThis[key];
  const confirm = request.kind === 'confirm';
  const reviewing = request.kind === 'review' || confirm;
  const signature = JSON.stringify([documentKey, expectedUrl, within, layout]);
  if (reviewing && (!prior || prior.ticket !== ticket ||
      (confirm ? prior.index !== index : prior.index !== undefined))) return null;
  if (prior) {
    if (!reviewing || confirm) prior.close();
    if (reviewing && (prior.signature !== signature || prior.changed || prior.expires <= performance.now())) return null;
  }
  const root = inspect({action:'pager', within});
  if (!root || root.closest('form,[contenteditable]')) return null;
  const active = root.querySelectorAll('[aria-current="page"],.active,.current');
  if (active.length !== 1 || !/^[1-9]\d{0,6}$/.test(active[0].innerText.trim())) return null;
  const current = Number(active[0].innerText.trim());
  // Hit testing skips visually opaque overlays with pointer-events:none. Reject
  // possible intersections conservatively. Never sample pixels or mutate page styles.
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
  const overlays = [];
  for (let count = 0; walker.nextNode(); count++) {
    if (count >= 8000) return null;
    const el = walker.currentNode;
    const style = getComputedStyle(el);
    if (style.pointerEvents !== 'none' || style.visibility !== 'visible' || style.opacity === '0') continue;
    const box = el.getBoundingClientRect();
    if (box.width && box.height) overlays.push({el,box});
  }
  const links = root.querySelectorAll('a[href],button,[role="button"]');
  if (!links.length || links.length > 40) return null;
  const items = [];
  for (const node of links) {
    if (node === active[0] || node.closest('form,[onclick],[onmousedown],[onpointerdown]') ||
        node.matches('[form],[download],[ping],[target],button:not([type="button"])')) continue;
    const number = node.innerText.trim() === String(current + 1);
    const explicit = node.matches('a[rel~="next"]');
    if (!explicit && !number) continue;
    if (node.tagName === 'A') {
      const url = new URL(node.href);
      if (url.origin !== location.origin || url.username || url.password || !/^https?:$/.test(url.protocol)) return null;
    }
    const testId = node.getAttribute('data-testid');
    const value = testId || node.id;
    if (!/^[A-Za-z_][A-Za-z0-9_-]{0,79}$/.test(value) || /\d{7}|[a-f0-9]{20}/i.test(value)) return null;
    const locator = {by:testId ? 'test_id' : 'id', value};
    const spec = {within,locator};
    if (inspect({action:'visible', spec}) !== true) return null;
    // Reject overlays that obscure only a part of the control, not just its center.
    const rect = node.getBoundingClientRect();
    if (overlays.some(({el,box}) => !node.contains(el) && !el.contains(node) &&
        box.left < rect.right && box.top < rect.bottom && box.right > rect.left && box.bottom > rect.top)) return null;
    for (const x of [0.2, 0.5, 0.8]) {
      for (const y of [0.2, 0.5, 0.8]) {
        if (!node.contains(document.elementFromPoint(rect.x + x * rect.width, rect.y + y * rect.height))) return null;
      }
    }
    const profile = {relation:explicit ? 'next' : 'number', symbol:node.querySelector('img,svg') ? 'image' : 'none'};
    if (items.some(item => item.profile.relation === profile.relation)) return null;
    items.push({node,locator,profile,bounds:JSON.stringify(rect)});
  }
  if (!items.length) return null;
  if (!reviewing) {
    const state = {ticket,signature,items,expires:performance.now() + 30000};
    const observer = new MutationObserver(() => { state.changed = true; });
    observer.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
    const timer = setTimeout(() => state.close(), 30000);
    state.close = () => {
      clearTimeout(timer);
      if (observer.takeRecords().length) state.changed = true;
      observer.disconnect();
      if (globalThis[key] === state) delete globalThis[key];
    };
    globalThis[key] = state;
    return {ticket,candidates:items.map(item => item.profile)};
  }
  const selected = items[index];
  if (!selected || selected.node !== prior.items[index]?.node || selected.bounds !== prior.items[index].bounds) return null;
  const nominated = {target:selected.node,root};
  const data = extract({layout,keys:['key'],expectedHeaders:['key'],expectedUrl,nominated});
  const pager = data.pagination;
  if (data.error || !(data.record_evidence?.matched >= 2) || !pager?.numbered || !pager.hasNext ||
      pager.invalid || pager.ambiguous || (pager.page && pager.page !== current)) return null;
  if (!confirm) prior.index = index;
  return {locator:selected.locator, documentKey};
}

const textSchema = { type: 'string', minLength: 1, maxLength: 120 };
const locatorSchema = {
  oneOf: [
    { type:'object', required:['by','value'], additionalProperties:false,
      properties:{by:{enum:['id','test_id','label','alt']}, value:textSchema} },
    { type:'object', required:['by','role','name'], additionalProperties:false,
      properties:{by:{const:'role'}, role:{type:'string',pattern:'^[a-z][a-z0-9_]{0,62}$'}, name:textSchema} },
  ],
};
const nextTargetSchema = { type:'object', required:['locator'], additionalProperties:false,
  properties:{locator:locatorSchema, within:locatorSchema} };

function validTarget(spec) {
  const object = x => x && typeof x === 'object' && !Array.isArray(x);
  const valid = loc => object(loc) && locatorSchema.oneOf.some(branch =>
    Object.keys(loc).length === branch.required.length &&
    (branch.properties.by.enum?.includes(loc.by) || loc.by === 'role' && branch.properties.by.const === 'role' && /^[a-z][a-z0-9_]{0,62}$/.test(loc.role)) &&
    branch.required.every(k => typeof loc[k] === 'string' && loc[k] && loc[k] === loc[k].trim() &&
      loc[k].length <= 120 && !/[\x00-\x1f]/.test(loc[k])));
  return object(spec) && Object.keys(spec).every(k => k === 'locator' || k === 'within') &&
    valid(spec.locator) && (!Object.hasOwn(spec, 'within') || valid(spec.within));
}


// Sample identities only select rows during the initial read. Reuse the structural rule, never row positions.
const attributeKinds = ['class', 'itemprop', 'data_field', 'test_id', 'tag', 'role'];
const objectSchema = (properties, required = Object.keys(properties)) => ({
  type:'object', properties, required, additionalProperties:false,
});
const anchor = objectSchema({by:{enum:['id','test_id']}, value:textSchema});
const attribute = {by:{enum:attributeKinds}, value:textSchema};
const recordLayoutSchema = {
  ...objectSchema({
    region:anchor,
    row:objectSchema(attribute),
    samples:{type:'array',items:anchor,minItems:2,maxItems:2,uniqueItems:true},
    exclude:{type:'array',items:anchor,maxItems:8,uniqueItems:true},
    fields:{type:'array',minItems:1,maxItems:40,items:objectSchema({
      ...attribute, name:textSchema, cardinality:{enum:['one','optional','many']},
    })},
  }, ['region','fields']),
  oneOf:[{required:['row']},{required:['samples']}],
};

function validLayout(layout, keys) {
  const exact = (item, names) => item && typeof item === 'object' && !Array.isArray(item) &&
    Object.keys(item).length === names.length && names.every(name => typeof item[name] === 'string' &&
      item[name] && item[name].length <= 120 && item[name] === item[name].trim() && !/[\x00-\x1f]/.test(item[name]));
  const ref = value => exact(value, ['by','value']) && ['id','test_id'].includes(value.by);
  const signal = item => attributeKinds.includes(item.by) && (item.by !== 'class' || !/\s/.test(item.value));
  if (!layout || typeof layout !== 'object' || Object.keys(layout).some(k => !Object.hasOwn(recordLayoutSchema.properties,k)) ||
      !ref(layout.region) || !Array.isArray(layout.fields) || !layout.fields.length || layout.fields.length > 40 ||
      !keys.length || keys.length > 8 || new Set(keys).size !== keys.length ||
      Object.hasOwn(layout,'samples') === Object.hasOwn(layout,'row')) return false;
  if (Object.hasOwn(layout,'row') ? !exact(layout.row,['by','value']) || !signal(layout.row) :
      !Array.isArray(layout.samples) || layout.samples.length !== 2 || !layout.samples.every(ref)) return false;
  if (Object.hasOwn(layout,'exclude') && (!Array.isArray(layout.exclude) || layout.exclude.length > 8 ||
      !layout.exclude.every(ref))) return false;
  const names = new Set(), slots = new Set();
  for (const field of layout.fields) {
    if (!exact(field,['name','by','value','cardinality']) || !signal(field) ||
        !['one','optional','many'].includes(field.cardinality) ||
        ['__proto__','constructor','prototype'].includes(field.name) ||
        names.has(field.name) || slots.has(field.by + ':' + field.value) ||
        (keys.includes(field.name) && field.cardinality !== 'one')) return false;
    names.add(field.name);
    slots.add(field.by + ':' + field.value);
  }
  return keys.every(key => names.has(key));
}

module.exports = { inspectPager, inspectTargets, nextTargetSchema, validTarget, recordLayoutSchema, validLayout };
