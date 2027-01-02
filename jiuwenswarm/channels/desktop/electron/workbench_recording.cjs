'use strict';

const { randomUUID } = require('node:crypto');
const { testAttributes } = require('./workbench_element_evidence.cjs');
const LIMIT = 240;
const ACTIONS = new Set(['click', 'input', 'select', 'select_popup', 'check', 'uncheck', 'clear', 'enter', 'manual']);
const ISSUES = new Set(['sensitive', 'unsupported', 'limit']);

// Runs inside a single document. Only nominal actions, local control numbers and sanitized static hints leave it.
function collect(recording, command, ack, limit, testAttributes) {
  const key = '__workpalTeachingV3';
  let session = window[key];
  if (session?.recording !== recording) {
    if (command === 'stop' || command === 'pause') return null;
    session?.dispose?.();
    const documentId = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
    const controls = new WeakMap();
    const controlHints = new Map();
    const queue = [];
    let index = 0, seq = 0, pending, disposed = false;
    const cleanText = (raw, maxLen) => {
      const s = String(raw || '').replace(/\s+/g, ' ').trim();
      if (!s || s.length > maxLen) return s.slice(0, maxLen).trim();
      return s;
    };
    const safeStaticText = (raw, maxLen) => {
      const s = cleanText(raw, maxLen);
      if (!s || /[\x00-\x1f\u202a-\u202e\u2066-\u2069]|:\/\/|@|\d{7,}|[a-f0-9]{20}/i.test(s)) return '';
      return s;
    };
    const inferRole = el => String(el.getAttribute('role') || ({
      NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox',
      INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button' :
        ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
    })[el.tagName] || '').trim().toLowerCase().split(/\s+/)[0] || '';
    const inferLabel = el => {
      try {
        if (el.labels?.length === 1) {
          const t = safeStaticText(el.labels[0].innerText, 64);
          if (t) return t;
        }
        const formItem = el.closest('.el-form-item,.ant-form-item,[role="group"]');
        if (formItem) {
          const lbl = formItem.querySelector('label,.el-form-item__label,.ant-form-item-label');
          if (lbl && !lbl.contains(el)) {
            const t = safeStaticText((lbl.innerText || '').replace(/[*：:]\s*$/, ''), 64);
            if (t) return t;
          }
        }
        const ph = safeStaticText(el.getAttribute('placeholder'), 64);
        if (ph) return ph;
      } catch {}
      return '';
    };
    const isStableClass = cls => !!cls && cls.length <= 48 && /^[A-Za-z_-][A-Za-z0-9_-]*$/.test(cls) &&
      !/^(css|sc|jsx|svelte|ng-tns|el-id|ant-css)-/i.test(cls) &&
      !/[a-f0-9]{8,}/i.test(cls) && !/\d{5,}/.test(cls);
    const stableClassesOf = el => {
      const list = [];
      for (const cls of (el.classList ? [...el.classList] : [])) {
        if (isStableClass(cls)) {
          list.push(cls);
          if (list.length >= 4) break;
        }
      }
      return list;
    };
    const safeIdOf = el => {
      const id = String(el.id || '').trim();
      if (!id || id.length > 80 || !/^[A-Za-z_][A-Za-z0-9_.:-]*$/.test(id)) return '';
      if (/\d{6,}|[a-f0-9]{16,}/i.test(id)) return '';
      return id;
    };
    const extractHint = el => {
      if (!(el instanceof Element)) return null;
      const tag = String(el.tagName || '').toLowerCase().slice(0, 24);
      const role = inferRole(el).slice(0, 32);
      const isCombo = el.matches('[role=combobox],[aria-haspopup=listbox]');
      const isInputLike = isCombo || el.matches('input:not([type=button],[type=submit]),textarea,select,[contenteditable]');
      const labelText = isCombo || el.matches('select') && el.labels?.[0]?.contains(el) ? '' : inferLabel(el);
      const ariaLabel = isCombo ? '' : safeStaticText(el.getAttribute('aria-label'), 64);
      const fullInner = isInputLike ? '' : String(el.innerText || '').replace(/\s+/g, ' ').trim();
      const isCompactContainer = fullInner.length > 0 && fullInner.length <= 80 && (el.children?.length || 0) <= 6;
      const rawText = isInputLike
        ? ''
        : safeStaticText((isCompactContainer ? fullInner : '') || el.value || el.getAttribute('title'), 64);
      const accessibleName = isCombo ? '' : ariaLabel || labelText || rawText || safeStaticText(el.getAttribute('alt'), 64);
      const identity = testAttributes(el);
      if (!identity) return null;
      const { testId, dataTest } = identity;
      const idAttr = safeIdOf(el);
      const stableClasses = stableClassesOf(el);
      const dataAttrs = dataTest ? { 'data-test': dataTest } : {};
      for (const attrName of ['name', 'type', 'placeholder', 'data-action', 'data-field']) {
        const val = safeStaticText(el.getAttribute(attrName), 64);
        if (val) dataAttrs[attrName] = val;
      }
      let tableContext = null;
      const cell = el.closest('td,th,[role="cell"],[role="gridcell"]');
      const row = cell ? cell.closest('tr,[role="row"]') : null;
      const tbl = row ? row.closest('table,[role="table"],[role="grid"],.el-table,.ant-table') : null;
      if (tbl && row) {
        let columnHeader = '';
        try {
          const cells = [...row.children];
          const colIdx = cells.indexOf(cell);
          if (colIdx >= 0) {
            const headerRow = tbl.querySelector('thead tr,[role="row"]:has([role="columnheader"])') ||
              tbl.closest('.el-table,.ant-table')?.querySelector('thead tr');
            const th = headerRow?.children?.[colIdx];
            if (th) columnHeader = safeStaticText(th.innerText, 48);
          }
        } catch {}
        tableContext = {
          inTable: true,
          ...(columnHeader ? { columnHeader } : {}),
          rowTag: String(row.tagName || '').toLowerCase().slice(0, 16),
        };
      }
      const pathDirs = [];
      let cur = el;
      for (let depth = 0; depth < 6 && cur && cur !== document.body && cur !== document.documentElement; depth++) {
        const curTag = String(cur.tagName || '').toLowerCase().slice(0, 24);
        let nth = 1;
        let sib = cur.previousElementSibling;
        while (sib) { if (sib.tagName === cur.tagName) nth++; sib = sib.previousElementSibling; }
        pathDirs.unshift({ tag: curTag, classes: stableClassesOf(cur).slice(0, 2), nth: Math.min(nth, 999) });
        if (depth > 0 && (safeIdOf(cur) || /^(table|form|dialog|main)$/.test(curTag))) break;
        cur = cur.parentElement;
      }
      return {
        tag,
        ...(role ? { role } : {}),
        ...(accessibleName ? { accessibleName } : {}),
        ...(labelText ? { labelText } : {}),
        ...(idAttr ? { idAttr } : {}),
        ...(testId ? { testId } : {}),
        ...(stableClasses.length ? { stableClasses } : {}),
        ...(Object.keys(dataAttrs).length ? { dataAttrs } : {}),
        ...(rawText ? { textExact: rawText } : {}),
        ...(tableContext ? { tableContext } : {}),
        ...(pathDirs.length ? { pathDirs } : {}),
      };
    };
    const send = (kind, el, reason) => {
      if (disposed || seq > limit) return;
      if (seq === limit) reason = 'limit';
      let cid;
      if (!reason) {
        if (!controls.has(el)) {
          cid = ++index;
          controls.set(el, cid);
          if (cid <= 120) {
            const hint = extractHint(el);
            if (hint) controlHints.set(cid, hint);
          }
        } else {
          cid = controls.get(el);
        }
      }
      if (!reason) {
        const hint = controlHints.get(cid);
        if (!hint || hint.testId !== (el.getAttribute('data-testid') ?? undefined) ||
            hint.dataAttrs?.['data-test'] !== (el.getAttribute('data-test') ?? undefined)) reason = 'unsupported';
      }
      queue.push({ seq: ++seq, time: performance.timeOrigin + performance.now(),
        ...(reason ? { reason } : { kind, control: cid }) });
    };
    const sensitive = el => el.matches('input[type=password],input[type=file],[autocomplete*="one-time-code"],[autocomplete^="cc-"]') ||
      /password|passcode|secret|credential|captcha|token|otp|验证码|密码|口令|密钥/i.test(
        [el.type, el.name, el.id, el.autocomplete, el.placeholder, el.getAttribute('aria-label')].join(' '));
    const flush = () => {
      if (!pending) return;
      const el = pending;
      pending = null;
      if (!el.isConnected) send(null, null, 'unsupported');
      else if (sensitive(el)) send(null, null, 'sensitive');
      else send(el.value === '' ? 'clear' : 'input', el);
    };
    // Keep live DOM references and option values inside this document only.
    const popupSelector = '[role=combobox],[aria-haspopup=listbox],.el-select,.ant-select,.el-cascader,.ant-cascader';
    const optionSelector = '[role=option],.el-select-dropdown__item,.ant-select-item-option,.el-cascader-node,.ant-cascader-menu-item';
    const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
    const display = el => clean(el.tagName === 'INPUT' ? el.value : el.innerText);
    const uniqueId = id => {
      if (!id || /\s/.test(id) || id.length > 128) return null;
      const nodes = document.querySelectorAll('#' + CSS.escape(id));
      return nodes.length === 1 ? nodes[0] : null;
    };
    const ownerId = el => {
      const controls = el.getAttribute('aria-controls');
      const owns = el.getAttribute('aria-owns');
      return controls && owns && controls !== owns ? null : controls || owns;
    };
    let popup;
    const closePopup = () => {
      if (!popup) return;
      const { owner, id, chosen, code, text } = popup;
      popup = null;
      if (chosen && owner.isConnected && !owner.matches(':disabled,[aria-disabled=true],[aria-busy=true]') && ownerId(owner) === id && owner.getAttribute('aria-expanded') === 'false' &&
          owner.getAttribute('data-value') === code && display(owner) === text && !sensitive(owner)) {
        send('select_popup', owner);
      } else send(null, null, 'unsupported');
    };
    const choose = option => {
      const list = popup && uniqueId(popup.id);
      const owner = popup?.owner;
      const value = option.getAttribute('data-value');
      const label = clean(option.innerText);
      if (!list || !owner.isConnected || ownerId(owner) !== popup.id || owner.getAttribute('aria-expanded') !== 'true' ||
          !list.contains(option) || !list.matches('[role=listbox]') || !option.matches('[role=option]') ||
          list.matches('[aria-multiselectable=true],[aria-busy=true]') || list.querySelector('[aria-busy=true]') ||
          option.closest('[aria-disabled=true],:disabled,.is-disabled,.ant-select-item-option-disabled') ||
          !value || !label || sensitive(owner)) return false;
      const entries = [...list.querySelectorAll(optionSelector)];
      if (entries.length > 5000 || entries.some(item => {
        const size = item.getAttribute('aria-setsize');
        return size !== null && Number(size) !== entries.length;
      }) || entries.filter(item => item.getAttribute('data-value') === value).length !== 1) return false;
      Object.assign(popup, { chosen: true, code: value, text: label });
      return true;
    };
    // The label's forwarded click belongs to the same native change. Do not infer its outcome from a click.
    const nativeToggle = node => node?.matches('input[type=checkbox],input[type=radio]');
    let toggling;
    const finishToggle = () => {
      if (!toggling) return;
      const { node, checked } = toggling;
      toggling = null;
      if (typeof checked !== 'boolean' || !node.isConnected || node.indeterminate || node.checked !== checked ||
          node.matches(':disabled,[aria-disabled=true]') || (node.type === 'radio' && !checked)) {
        send(null, null, 'unsupported');
      } else if (sensitive(node)) send(null, null, 'sensitive');
      else send(checked ? 'check' : 'uncheck', node);
    };
    const finish = () => { flush(); finishToggle(); closePopup(); };
    const handle = event => {
      if (!event.isTrusted || disposed) return;
      const el = event.composedPath()[0];
      if (!(el instanceof Element)) return;
      if (event.type === 'blur') return flush();
      if (event.type === 'keydown' && event.key === ' ' && nativeToggle(el)) {
        finish();
        toggling = { node: el, keyboard: true };
        return;
      }
      if (event.type === 'click') {
        const owner = el.closest(popupSelector);
        const option = el.closest(optionSelector);
        const label = el.closest('label');
        const toggle = nativeToggle(el) ? el : nativeToggle(label?.control) && !el.closest('a,button,input') ? label.control : null;
        flush();
        if (toggling && toggle === toggling.node && (toggling.label || toggling.keyboard) &&
            el === toggle && !toggling.forwarded) {
          toggling.forwarded = true;
          return;
        }
        finishToggle();
        if (popup?.chosen) closePopup();
        if (option) {
          if (!choose(option)) { popup = null; send(null, null, 'unsupported'); }
          return;
        }
        if (popup) closePopup();
        if (toggle) {
          toggling = { node: toggle, label: el !== toggle };
          return;
        }
        if (el.closest('select,option')) return;
        if (el.closest('.el-radio,.el-checkbox,.ant-radio-wrapper,.ant-checkbox-wrapper,[role=checkbox],[role=switch]')) {
          return send(null, null, 'unsupported');
        }
        if (owner) {
          const id = ownerId(owner);
          if (!id || /\s/.test(id) || sensitive(owner) || !owner.hasAttribute('data-value') ||
              owner.matches(':disabled,[aria-disabled=true],[aria-busy=true]') ||
              !owner.matches('[role=combobox]') || owner.getAttribute('aria-expanded') !== 'false') {
            return send(null, null, 'unsupported');
          }
          popup = { owner, id };
          return;
        }
      } else if (event.type === 'change' && nativeToggle(el)) {
        flush();
        if (toggling?.node !== el) { finishToggle(); toggling = { node: el }; }
        toggling.checked = el.checked;
        return;
      } else if (event.type !== 'input' || !nativeToggle(el)) {
        finishToggle();
        if (popup) {
          const search = !popup.chosen && popup.owner === el && el.matches('input') && !event.isComposing &&
            (event.type === 'input' || (event.type === 'keydown' &&
              (event.key.length === 1 || ['Backspace', 'Delete'].includes(event.key))));
          if (search) return;
          closePopup();
        }
      }
      if (event.type === 'dragstart') { flush(); return send(null, null, 'unsupported'); }
      if (event.type === 'keydown') {
        if (event.key !== 'Enter') return;
        flush();
        if (event.isComposing || event.repeat) send(null, null, 'unsupported');
        else if (sensitive(el)) send(null, null, 'sensitive');
        else send('enter', el);
        return;
      }
      if (event.type === 'click') {
        // Keyboard activation may also emit a trusted click, including implicit form submission.
        if (event.detail === 0) { flush(); send(null, null, 'unsupported'); return; }
        const submenuTitle = el.closest('.el-submenu__title,.ant-menu-submenu-title');
        if (submenuTitle) { flush(); send('click', submenuTitle); return; }
        const nativeTarget = el.closest(
          'button,a,[role=button],[role=tab],[role=menuitem],[role=option],[role=treeitem],[role=switch],input[type=submit],input[type=button],summary',
        );
        if (nativeTarget) { flush(); send('click', nativeTarget); return; }
        const frameworkTarget = el.closest(
          '.el-select-dropdown__item,.ant-select-item-option,.el-menu-item,.el-submenu__title,.ant-menu-item,.ant-menu-submenu-title,' +
          '.el-tabs__item,.ant-tabs-tab,.el-tree-node__content,.ant-tree-treenode,.el-cascader-node,.ant-cascader-menu-item,' +
          '.el-date-table td.available,.ant-picker-cell-in-view,.el-time-spinner__item,.el-picker-panel__icon-btn,' +
          '.el-radio,.el-checkbox,.ant-radio-wrapper,.ant-checkbox-wrapper,' +
          '.el-dropdown-menu__item,.ant-dropdown-menu-item,.el-pagination button,.el-pager li,.ant-pagination-item,[data-action]',
        );
        if (frameworkTarget) { flush(); send('click', frameworkTarget); return; }
        const customTrigger = el.closest(
          '.el-select,.ant-select,.el-cascader,.ant-cascader,.el-date-editor,.ant-picker,[role="combobox"],[aria-haspopup="listbox"],[aria-haspopup="menu"]',
        );
        const readonlyInput = el.matches('input[readonly],input[aria-readonly="true"]') ? el : null;
        if (customTrigger || readonlyInput) {
          const triggerEl = readonlyInput
            || (typeof customTrigger?.querySelector === 'function'
              ? customTrigger.querySelector('input,button,[role="combobox"]')
              : null)
            || customTrigger;
          flush();
          if (sensitive(triggerEl)) send(null, null, 'sensitive');
          else send('click', triggerEl);
          return;
        }
        if (!el.closest('label,input,textarea,select,option,[contenteditable]')) {
          let pointerTarget = null;
          let cur = el;
          for (let d = 0; d < 4 && cur && cur !== document.body && cur !== document.documentElement; d++) {
            try {
              const st = typeof getComputedStyle === 'function' ? getComputedStyle(cur) : null;
              const isPtr = st && st.cursor === 'pointer';
              const hasTabIdx = cur.hasAttribute('tabindex') && cur.getAttribute('tabindex') !== '-1';
              if (isPtr || hasTabIdx) {
                const rawInner = String(cur.innerText || '').replace(/\s+/g, ' ').trim();
                if (rawInner.length > 80) break;
                const hintTxt = safeStaticText(cur.getAttribute('aria-label') || rawInner || cur.getAttribute('title'), 64);
                if (hintTxt || safeIdOf(cur) || cur.getAttribute('data-testid') || cur.getAttribute('data-test')) {
                  pointerTarget = cur;
                  break;
                }
              }
            } catch {}
            cur = cur.parentElement;
          }
          flush();
          if (pointerTarget) {
            send('click', pointerTarget);
          } else {
            send('manual', el);
          }
        }
        return;
      }
      if (event.type === 'input' && !el.matches('select,input[type=checkbox],input[type=radio]')) {
        if (pending !== el) flush();
        if (!el.matches('input,textarea')) send(null, null, 'unsupported');
        else pending = el;
      }
      if (event.type === 'change') {
        flush();
        if (el.matches('select')) {
          if (sensitive(el)) send(null, null, 'sensitive');
          else if (el.multiple || el.selectedIndex < 0 || el.selectedOptions?.[0]?.matches(':disabled')) {
            send(null, null, 'unsupported');
          } else send('select', el);
        }
      }
    };
    const events = ['click', 'input', 'change', 'blur', 'keydown', 'dragstart'];
    for (const type of events) document.addEventListener(type, handle, true);
    session = window[key] = {
      recording, documentId,
      dispose() {
        disposed = true;
        for (const type of events) document.removeEventListener(type, handle, true);
        if (window[key] === session) delete window[key];
      },
      read(ack) {
        if (ack?.documentId === documentId) while (queue.length && queue[0].seq <= ack.seq) queue.shift();
        const hints = {};
        for (const [cid, hint] of controlHints.entries()) {
          hints[String(cid)] = hint;
        }
        const safePath = String(location.pathname || '/').replace(/[\x00-\x1f]/g, '').slice(0, 160);
        return { recording, documentId, seq, events: queue.slice(), hints, pagePath: safePath };
      },
      flush: finish,
    };
    if (document.querySelector('input[type=password],input[autocomplete="one-time-code"]')) send(null, null, 'sensitive');
  }
  if (command === 'pause' || command === 'stop') session.flush();
  const result = session.read(ack);
  if (command === 'pause' || command === 'stop') session.dispose();
  return result;
}

function createRecorder(contents, listFrames, maxFrames) {
  const recordingId = randomUUID();
  const steps = [], gaps = [];
  const controls = {};
  let pagePath = '';
  let frames = new Map();
  let nextFrame = 0, paused = false, closed = false, busy = false, pending = Promise.resolve();
  let last, transition = false;
  function gap(reason, after = steps.length) {
    if (closed || gaps.some(item => item.after === after && item.reason === reason)) return;
    if (gaps.length >= 64) gaps[63] = { after, reason: 'limit' };
    else gaps.push({ after, reason });
  }
  const limited = () => gaps.some(item => item.reason === 'limit');
  function status() {
    const latestHint = last?.controlRef ? controls[last.controlRef] : undefined;
    const latestLabel = latestHint?.accessibleName || latestHint?.labelText || latestHint?.textExact;
    return { version: 3, recordingId, recording: !closed, paused, limitReached: limited(),
      latest: last ? { kind: last.kind, frame: last.frame, control: last.control,
        ...(last.controlRef ? { controlRef: last.controlRef } : {}),
        ...(latestLabel ? { hintLabel: latestLabel } : {}) } : undefined,
      stepCount: steps.length, steps: closed ? steps : undefined,
      ...(closed && Object.keys(controls).length ? { controls } : {}),
      ...(closed && pagePath ? { pagePath } : {}),
      gaps: gaps.slice() };
  }
  async function read(frame, state, command, main) {
    const args = JSON.stringify([recordingId, command, state.ack, LIMIT]);
    const code = '(' + collect.toString() + ')(...' + args + ', ' + testAttributes.toString() + ')';
    let timer;
    try {
      const payload = await Promise.race([
        frame.executeJavaScript(code, false),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), 1500); }),
      ]);
      if (closed) return [];
      if (payload?.recording !== recordingId || !/^[a-f0-9]{32}$/.test(payload.documentId) ||
          !Number.isSafeInteger(payload.seq) || payload.seq < 0 || payload.seq > LIMIT + 1 ||
          !Array.isArray(payload.events) || payload.events.length > LIMIT + 1) {
        gap('frame');
        return [];
      }
      const { documentId, events, hints, pagePath: framePath } = payload;
      if (state.ack?.documentId !== documentId) {
        if (state.ack) gap('navigation');
        state.ack = { documentId, seq: 0 };
        state.frame = ++nextFrame;
      }
      const proven = frame === main && main === contents.mainFrame && !contents.isDestroyed() && !frame.detached;
      if (!proven) {
        if (payload.seq !== state.ack.seq) gap('frame');
        state.ack.seq = payload.seq;
        return [];
      }
      if (!pagePath && typeof framePath === 'string' && framePath.startsWith('/')) {
        pagePath = framePath.slice(0, 160);
      }
      if (hints && typeof hints === 'object') {
        for (const [cid, hint] of Object.entries(hints)) {
          if (!/^[1-9]\d{0,2}$/.test(cid) || !hint || typeof hint !== 'object') continue;
          const refKey = `c_${state.frame}_${cid}`;
          if (!controls[refKey] && Object.keys(controls).length < 120) {
            controls[refKey] = hint;
          }
        }
      }
      const accepted = [];
      for (const event of events) {
        if (!Number.isSafeInteger(event?.seq) || event.seq < 1 || event.seq > payload.seq ||
            !Number.isFinite(event.time)) { gap('sequence'); continue; }
        if (event.seq <= state.ack.seq) continue;
        if (event.seq !== state.ack.seq + 1) gap('sequence');
        state.ack.seq = event.seq;
        const reason = ISSUES.has(event.reason) ? event.reason : null;
        if (!reason && (!ACTIONS.has(event.kind) || !Number.isSafeInteger(event.control) ||
            event.control < 1 || event.control > LIMIT)) { gap('frame'); continue; }
        const refKey = !reason ? `c_${state.frame}_${event.control}` : undefined;
        if (refKey && !controls[refKey]) { gap('unsupported'); continue; }
        accepted.push({ time: event.time, reason, kind: event.kind, control: event.control,
          ...(refKey && controls[refKey] ? { controlRef: refKey } : {}),
          frame: state.frame, eventId: [recordingId, state.frame, documentId, event.seq].join(':') });
      }
      if (state.ack.seq !== payload.seq) gap('sequence');
      return accepted;
    } catch (error) {
      gap(error?.message === 'timeout' ? 'timeout' : 'frame');
      return [];
    } finally { clearTimeout(timer); }
  }
  async function poll(command) {
    if (closed || paused && command !== 'resume') return;
    if (contents.isDestroyed()) { gap('closed'); return; }
    const main = contents.mainFrame;
    const current = listFrames(contents);
    if (!main || !current.includes(main)) gap('frame');
    if (!current.length || (contents.mainFrame?.framesInSubtree?.length || 0) > maxFrames) gap('frame');
    for (const frame of frames.keys()) {
      if (!current.includes(frame)) { gap('frame'); frames.delete(frame); }
    }
    const chunks = await Promise.all(current.map(frame => {
      if (!frames.has(frame)) frames.set(frame, {});
      return read(frame, frames.get(frame), command, main);
    }));
    if (closed) return;
    for (const item of chunks.flat().sort((a,b) => a.time - b.time)) {
      if (item.reason) { gap(item.reason); continue; }
      if (steps.length >= LIMIT) { gap('limit'); break; }
      if (last && (last.time > item.time || last.frame !== item.frame && last.time === item.time)) gap('order');
      const { eventId, frame, kind, control, controlRef } = item;
      steps.push({ eventId, frame, frame_origin: 'main', kind, control, ...(controlRef ? { controlRef } : {}) });
      if (steps.length === LIMIT) gap('limit');
      last = item;
    }
  }
  function enqueue(command) {
    pending = pending.then(() => poll(command)).catch(() => gap('frame'));
    return pending;
  }
  const tick = async () => {
    if (!closed && !paused && !busy && !transition && !limited()) {
      busy = true;
      try { await enqueue('read'); } finally { busy = false; }
    }
  };
  const timer = setInterval(tick, 450);
  timer.unref?.();
  return {
    recordingId, gap, tick, status,
    async pause(value) {
      if (typeof value !== 'boolean' || closed) throw Error('RECORDING_CHANGED');
      if (value !== paused) {
        transition = true;
        if (value) {
          await enqueue('pause');
          frames.clear();
        } else await enqueue('resume');
        paused = value;
        transition = false;
      }
      return status();
    },
    async stop() {
      transition = true;
      clearInterval(timer);
      await enqueue('stop');
      closed = true;
      return status();
    },
  };
}

module.exports = { createRecorder };
