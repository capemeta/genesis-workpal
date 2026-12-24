'use strict';

/**
 * Isolated-world DOM helpers for WorkPal M2/M3 automation:
 * - Astron-inspired 2-sample similar-element induction (`induceSimilarLocator`)
 * - Page-level table scanner with column extraction, duplicate-key detection, and Dry-Run highlights (`scanTablePageDom`)
 * - Whitelisted controlled step executor (`execAutomationStepDom`) with React/Vue controlled-input dispatch
 *
 * All functions are self-contained so they can be serialized into Electron isolated world 1007.
 */

function induceSimilarLocator(sampleA, sampleB) {
  const safeClass = cls => !!cls && cls.length <= 48 && /^[A-Za-z_-][A-Za-z0-9_-]*$/.test(cls) &&
    !/^(css|sc|jsx|svelte|ng-tns|el-id|ant-css)-/i.test(cls) &&
    !/[a-f0-9]{8,}/i.test(cls) && !/\d{5,}/.test(cls);
  const safeTag = tag => typeof tag === 'string' && /^[a-z][a-z0-9_-]{0,23}$/i.test(tag);
  const dirsA = Array.isArray(sampleA?.pathDirs) ? sampleA.pathDirs : [];
  const dirsB = Array.isArray(sampleB?.pathDirs) ? sampleB.pathDirs : [];
  if (!dirsA.length || !dirsB.length) return null;

  // Align from leaf upward so differing outer wrappers do not prevent induction.
  const revA = dirsA.slice().reverse();
  const revB = dirsB.slice().reverse();
  const commonLen = Math.min(revA.length, revB.length);
  const mergedRev = [];
  for (let i = 0; i < commonLen; i++) {
    const a = revA[i];
    const b = revB[i];
    if (!a || !b || !safeTag(a.tag) || a.tag.toLowerCase() !== b.tag.toLowerCase()) break;
    const tag = a.tag.toLowerCase();
    const clsA = new Set((Array.isArray(a.classes) ? a.classes : []).filter(safeClass));
    const commonClasses = (Array.isArray(b.classes) ? b.classes : []).filter(c => safeClass(c) && clsA.has(c)).slice(0, 3);
    const sameId = a.id && a.id === b.id && /^[A-Za-z_][A-Za-z0-9_.:-]{0,79}$/.test(a.id) && !/\d{6,}|[a-f0-9]{16,}/i.test(a.id) ? a.id : '';
    // Keep :nth-of-type only when BOTH samples share the exact same position (e.g. same column <td>),
    // and strip diverging row indices (Astron RPA similar.ts core principle).
    const sameNth = Number.isInteger(a.nth) && a.nth === b.nth && a.nth >= 1 && a.nth <= 99 ? a.nth : null;
    mergedRev.push({ tag, id: sameId, classes: commonClasses, nth: sameNth });
    if (sameId && i > 0) break;
  }
  if (!mergedRev.length) return null;
  const merged = mergedRev.reverse();

  const buildSeg = (node, includeNth) => {
    let seg = node.tag;
    if (node.id) {
      seg += '#' + node.id;
    } else if (node.classes.length) {
      seg += node.classes.map(c => '.' + c).join('');
    }
    if (includeNth && node.nth && node.nth > 1 && !node.id && !node.classes.length) {
      seg += ':nth-of-type(' + node.nth + ')';
    }
    return seg;
  };

  const fullCss = merged.map((n, idx) => buildSeg(n, idx > 0)).join(' > ');
  const leaf = merged[merged.length - 1];
  const strategies = [];
  const rowRelativeStrategies = [];

  // Shared static text / role (e.g. every row has a button named "提交")
  if (sampleA.role && sampleA.role === sampleB.role && /^[a-z][a-z0-9_]{0,62}$/.test(sampleA.role) &&
      sampleA.text && sampleA.text === sampleB.text && sampleA.text.length <= 60) {
    strategies.push({ by: 'role', role: sampleA.role, name: sampleA.text, exact: true });
    rowRelativeStrategies.push({ by: 'role', role: sampleA.role, name: sampleA.text, exact: true });
  }
  if (sampleA.text && sampleA.text === sampleB.text && sampleA.text.length <= 60) {
    strategies.push({ by: 'text', tag: leaf.tag, value: sampleA.text, match: 'exact' });
    rowRelativeStrategies.push({ by: 'text', tag: leaf.tag, value: sampleA.text, match: 'exact' });
  }
  if (leaf.classes.length) {
    strategies.push({ by: 'class_tokens', tag: leaf.tag, tokens: leaf.classes });
    rowRelativeStrategies.push({ by: 'class_tokens', tag: leaf.tag, tokens: leaf.classes });
  }
  if (fullCss && fullCss.length <= 200) {
    strategies.push({ by: 'css_safe', selector: fullCss });
  }

  // Extract relative path inside table row if present
  const rowIdx = merged.findIndex(n => n.tag === 'tr');
  let rowSelector = null;
  if (rowIdx >= 0) {
    rowSelector = merged.slice(0, rowIdx + 1).map(n => buildSeg(n, false)).join(' > ');
    if (rowIdx < merged.length - 1) {
      const innerCss = merged.slice(rowIdx + 1).map(n => buildSeg(n, true)).join(' > ');
      if (innerCss && innerCss.length <= 200) {
        rowRelativeStrategies.push({ by: 'css_safe', selector: innerCss });
      }
    }
  }

  return {
    strategies: strategies.slice(0, 5),
    rowRelativeStrategies: rowRelativeStrategies.slice(0, 5),
    rowSelector: rowSelector && rowSelector.length <= 200 ? rowSelector : null,
    cssSelector: fullCss,
    inTable: rowIdx >= 0,
  };
}

function collectSimilarCandidatesDom(request) {
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const safeText = (raw, maxLen) => {
    const s = clean(raw).slice(0, maxLen).trim();
    if (!s || /[\x00-\x1f\u202a-\u202e\u2066-\u2069]|:\/\/|@|\d{7,}|[a-f0-9]{20}/i.test(s)) return '';
    return s;
  };
  const safeClass = cls => !!cls && cls.length <= 48 && /^[A-Za-z_-][A-Za-z0-9_-]*$/.test(cls) &&
    !/^(css|sc|jsx|svelte|ng-tns|el-id|ant-css)-/i.test(cls) &&
    !/[a-f0-9]{8,}/i.test(cls) && !/\d{5,}/.test(cls);
  const inferRole = el => String(el.getAttribute('role') || ({
    A: 'link', BUTTON: 'button', TR: 'row', TD: 'cell', INPUT: ['submit', 'button'].includes(el.type) ? 'button' : 'textbox',
  })[el.tagName] || '').trim().toLowerCase().split(/\s+/)[0] || '';
  const pathDirsOf = el => {
    const dirs = [];
    let cur = el;
    for (let d = 0; d < 7 && cur && cur !== document.body && cur !== document.documentElement; d++) {
      let nth = 1;
      let sib = cur.previousElementSibling;
      while (sib) { if (sib.tagName === cur.tagName) nth++; sib = sib.previousElementSibling; }
      const id = /^[A-Za-z_][A-Za-z0-9_.:-]{0,79}$/.test(cur.id || '') && !/\d{6,}|[a-f0-9]{16,}/i.test(cur.id || '') ? cur.id : '';
      const classes = cur.classList ? [...cur.classList].filter(safeClass).slice(0, 3) : [];
      dirs.unshift({ tag: String(cur.tagName || '').toLowerCase(), id, classes, nth: Math.min(nth, 999) });
      if (d > 0 && (id || /^(table|form|dialog|main)$/.test(cur.tagName.toLowerCase()))) break;
      cur = cur.parentElement;
    }
    return dirs;
  };
  const isVisible = el => {
    if (!(el instanceof Element) || !el.isConnected) return false;
    try {
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    } catch { return false; }
  };

  const sel = request?.mode === 'rows'
    ? 'tbody > tr,[role="row"],li,.el-table__row,.ant-table-row'
    : 'button,a[href],[role="button"],[role="link"],tbody > tr,td button,td a';
  const nodes = [...document.querySelectorAll(sel)].filter(isVisible).slice(0, 120);
  const items = [];
  for (let i = 0; i < nodes.length; i++) {
    const el = nodes[i];
    const text = safeText(el.getAttribute('aria-label') || el.innerText || el.title || '', 48);
    const tag = String(el.tagName || '').toLowerCase();
    const role = inferRole(el);
    const row = el.closest('tr,[role="row"]');
    let rowHint = '';
    if (row && row !== el) {
      const idx = row.parentElement ? [...row.parentElement.children].indexOf(row) + 1 : 0;
      rowHint = idx > 0 ? `第${idx}行 · ` : '';
    }
    const label = rowHint + (text || `${tag}#${i + 1}`);
    items.push({ index: i, label: label.slice(0, 64), tag, role, text, pathDirs: pathDirsOf(el) });
    if (items.length >= 60) break;
  }
  return { ok: true, candidates: items };
}

function scanTablePageDom(request) {
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const safeCss = sel => {
    if (typeof sel !== 'string') return false;
    const s = sel.trim();
    if (!s || s.length > 200) return false;
    if (/[\x00-\x1f;{}<@\\]|\/\*|\*\/|javascript:|expression\(|url\(/i.test(s)) return false;
    return /^[A-Za-z0-9_.\-#\s>+~[\]="'|:()-]+$/.test(s);
  };
  const safeAttrNames = new Set(['name', 'type', 'title', 'aria-label', 'placeholder']);
  const inferRole = el => String(el.getAttribute('role') || ({
    NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox',
    INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button' :
      ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
  })[el.tagName] || '').trim().toLowerCase().split(/\s+/)[0] || '';
  const isVisible = el => {
    if (!(el instanceof Element) || !el.isConnected) return false;
    try {
      if (typeof getComputedStyle === 'function') {
        const st = getComputedStyle(el);
        if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
      }
      const r = el.getBoundingClientRect();
      return r.width > 0 || r.height > 0;
    } catch { return true; }
  };
  const locateOneStrategy = (root, spec) => {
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
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))].slice(0, 3001);
    }
    if (spec.by === 'css_safe') {
      if (!safeCss(spec.selector)) return [];
      try { return [...root.querySelectorAll(spec.selector)].slice(0, 3001); } catch { return []; }
    }
    if (spec.by === 'text') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : 'a,button,[role="button"],span,div,td,th';
      const val = clean(spec.value);
      if (!val) return [];
      return [...root.querySelectorAll(tag)].slice(0, 3000).filter(el => {
        const txt = clean(el.innerText || el.textContent || '');
        return spec.match === 'contains' ? txt.includes(val) : txt === val;
      });
    }
    if (spec.by === 'role') {
      const nodes = [...root.querySelectorAll('a,button,input,textarea,select,[role],table,form,nav')].slice(0, 3000);
      return nodes.filter(el => {
        if (inferRole(el) !== spec.role) return false;
        const actual = clean(el.getAttribute('aria-label') || el.innerText || el.title || '');
        return spec.exact === false ? actual.includes(spec.name) : actual === spec.name;
      });
    }
    return [];
  };
  const locateByStrategies = (root, strategies, cardinality) => {
    for (const s of (Array.isArray(strategies) ? strategies.slice(0, 5) : [])) {
      const found = locateOneStrategy(root, s).filter(isVisible);
      if (found.length > 0) {
        if (cardinality === 'many' || found.length === 1) return found;
        return found;
      }
    }
    return [];
  };

  // Skip fixed-column duplicate clones in ElementUI / AntDesign tables
  const skipFixedClone = el => {
    try {
      return Boolean(el.closest && el.closest('.el-table__fixed,.el-table__fixed-right,.ant-table-fixed-left,.ant-table-fixed-right'));
    } catch { return false; }
  };

  const tableStrategies = request?.tableStrategies || [];
  const tableCandidates = tableStrategies.length
    ? locateByStrategies(document, tableStrategies, 'one').filter(el => !skipFixedClone(el))
    : [document];
  const tableRoot = tableCandidates.length >= 1 ? tableCandidates[0] : document;

  // Build header -> column index map (supports ElementUI split header/body tables)
  const headerMap = new Map();
  const findHeaders = () => {
    const scope = (tableRoot !== document && tableRoot.closest && tableRoot.closest('.el-table,.ant-table,[role="table"],[role="grid"]')) || tableRoot;
    const headerRow = scope.querySelector('thead tr,[role="row"]:has([role="columnheader"]),tr:has(th)');
    if (!headerRow) return;
    const ths = [...headerRow.children].filter(el => el.tagName === 'TH' || el.tagName === 'TD' || el.getAttribute('role') === 'columnheader');
    ths.forEach((th, idx) => {
      const label = clean(th.innerText || th.textContent || '');
      if (label && !headerMap.has(label)) headerMap.set(label, idx);
    });
  };
  try { findHeaders(); } catch {}

  const rowStrategies = request?.rowStrategies || [{ by: 'css_safe', selector: 'tbody > tr' }];
  const rowNodes = locateByStrategies(tableRoot, rowStrategies, 'many').filter(el => !skipFixedClone(el));
  const columns = request?.columns || {};
  const keyColumnRefs = Array.isArray(request?.keyColumnRefs) ? request.keyColumnRefs : [];

  const rows = [];
  const seenKeys = new Set();
  let duplicateKeysDetected = false;

  for (let i = 0; i < rowNodes.length; i++) {
    const rowEl = rowNodes[i];
    const cellNodes = [...rowEl.children].filter(el => el.tagName === 'TD' || el.tagName === 'TH' || el.getAttribute('role') === 'cell' || el.getAttribute('role') === 'gridcell');
    const cells = {};
    const cellMissing = [];
    for (const [colRef, spec] of Object.entries(columns)) {
      let cellEl = null;
      if (spec.by === 'header_match') {
        const idx = headerMap.get(clean(spec.header));
        if (idx !== undefined && idx < cellNodes.length) cellEl = cellNodes[idx];
      } else if (spec.by === 'col_index' && Number.isInteger(spec.index) && spec.index >= 0 && spec.index < cellNodes.length) {
        cellEl = cellNodes[spec.index];
      } else if (Array.isArray(spec.strategies)) {
        const found = locateByStrategies(rowEl, spec.strategies, 'one');
        if (found.length === 1) cellEl = found[0];
      }
      if (!cellEl) {
        cellMissing.push(colRef);
      } else {
        cells[colRef] = clean(cellEl.innerText || cellEl.textContent || '');
      }
    }

    // Compute raw row key string (hashed via HMAC on backend before persistence)
    let rawKey = '';
    const domRowKey = rowEl.getAttribute('data-row-key') || rowEl.getAttribute('data-id') || '';
    if (keyColumnRefs.length > 0) {
      const parts = keyColumnRefs.map(k => cells[k] ?? '');
      if (parts.some(Boolean)) rawKey = parts.join('|');
    }
    if (!rawKey && domRowKey) {
      rawKey = 'dom:' + domRowKey;
    }
    if (!rawKey) {
      const nonEmptyTexts = cellNodes.map(c => clean(c.innerText || c.textContent || '')).filter(Boolean);
      rawKey = nonEmptyTexts.join('|');
    }
    if (seenKeys.has(rawKey)) duplicateKeysDetected = true;
    seenKeys.add(rawKey);

    rows.push({
      domIndex: i,
      rawKey,
      cells,
      cellMissing,
    });
  }

  // Optional Dry-Run visual highlight overlay on matched / skipped / uncertain rows
  const hl = request?.highlightPlan;
  if (hl && typeof hl === 'object') {
    const clearKey = '__workpalBatchDryRunHighlightCleanup';
    try { globalThis[clearKey]?.(); } catch {}
    const boxes = [];
    const matchedSet = new Set(Array.isArray(hl.matchedDomIndices) ? hl.matchedDomIndices : []);
    const uncertainSet = new Set(Array.isArray(hl.uncertainDomIndices) ? hl.uncertainDomIndices : []);
    for (let i = 0; i < rowNodes.length && i < 60; i++) {
      const isMatch = matchedSet.has(i);
      const isUncertain = uncertainSet.has(i);
      if (!isMatch && !isUncertain) continue;
      const r = rowNodes[i].getBoundingClientRect();
      if (!r.width && !r.height) continue;
      const box = document.createElement('div');
      box.setAttribute('data-workpal-dryrun-row', '1');
      const border = isUncertain ? '#d97706' : '#16a34a';
      const bg = isUncertain ? 'rgba(217,119,6,0.12)' : 'rgba(22,163,74,0.12)';
      box.style.cssText = `position:fixed;left:${Math.max(0, r.left)}px;top:${Math.max(0, r.top)}px;` +
        `width:${r.width}px;height:${r.height}px;border:2px solid ${border};background:${bg};` +
        'border-radius:3px;pointer-events:none;z-index:2147483645;box-sizing:border-box;';
      document.documentElement.appendChild(box);
      boxes.push(box);
    }
    const cleanup = () => {
      for (const b of boxes) { try { b.remove(); } catch {} }
      if (globalThis[clearKey] === cleanup) delete globalThis[clearKey];
    };
    globalThis[clearKey] = cleanup;
    setTimeout(cleanup, 5000);
  }

  // Probe next-page button state
  let nextButtonState = 'missing';
  const nextStrategies = request?.nextStrategies || [];
  if (nextStrategies.length) {
    const foundNext = locateByStrategies(document, nextStrategies, 'one');
    if (foundNext.length === 1) {
      const btn = foundNext[0];
      const disabled = Boolean(
        btn.disabled ||
        btn.getAttribute('disabled') !== null ||
        btn.getAttribute('aria-disabled') === 'true' ||
        (btn.classList && (btn.classList.contains('is-disabled') || btn.classList.contains('disabled')))
      );
      nextButtonState = disabled ? 'disabled' : 'enabled';
    }
  }

  return {
    ok: true,
    pageUrl: typeof location !== 'undefined' ? String(location.href || '') : '',
    rowCount: rows.length,
    rows,
    duplicateKeysDetected,
    nextButtonState,
  };
}

async function execAutomationStepDom(request) {
  const startedAt = Date.now();
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const safeCss = sel => {
    if (typeof sel !== 'string') return false;
    const s = sel.trim();
    if (!s || s.length > 200) return false;
    if (/[\x00-\x1f;{}<@\\]|\/\*|\*\/|javascript:|expression\(|url\(/i.test(s)) return false;
    return /^[A-Za-z0-9_.\-#\s>+~[\]="'|:()-]+$/.test(s);
  };
  const safeAttrNames = new Set(['name', 'type', 'title', 'aria-label', 'placeholder']);
  const inferRole = el => String(el.getAttribute('role') || ({
    NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox',
    INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button' :
      ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
  })[el.tagName] || '').trim().toLowerCase().split(/\s+/)[0] || '';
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
  const getTopActiveModal = () => {
    if (typeof document?.querySelectorAll !== 'function') return null;
    const modalSel = '.el-dialog__wrapper,.ant-modal-wrap,.el-drawer__wrapper,.ant-drawer-open,dialog[open],[role="dialog"][aria-modal="true"],[aria-modal="true"]';
    let nodes = [];
    try { nodes = [...document.querySelectorAll(modalSel)]; } catch { return null; }
    let best = null;
    let bestZ = -1;
    for (const m of nodes) {
      if (!(m instanceof Element) || !m.isConnected) continue;
      if (m.id === '__workpalExecutionMaskRoot' || m.id === '__workpalHealOverlay') continue;
      if (m.style?.display === 'none' || m.style?.visibility === 'hidden') continue;
      try {
        if (typeof getComputedStyle === 'function') {
          const st = getComputedStyle(m);
          if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
        }
        const r = typeof m.getBoundingClientRect === 'function' ? m.getBoundingClientRect() : null;
        if (r && r.width <= 0 && r.height <= 0) continue;
      } catch {}
      const inner = typeof m.querySelector === 'function'
        ? m.querySelector('.el-dialog,.ant-modal,.el-drawer,.ant-drawer-content')
        : null;
      if (inner) {
        try {
          if (typeof getComputedStyle === 'function') {
            const ist = getComputedStyle(inner);
            if (ist.display === 'none' || ist.visibility === 'hidden' || ist.opacity === '0') continue;
          }
          const ir = typeof inner.getBoundingClientRect === 'function' ? inner.getBoundingClientRect() : null;
          if (ir && ir.width <= 0 && ir.height <= 0) continue;
        } catch {}
      }
      const z = effectiveZIndex(m);
      if (z >= bestZ) {
        bestZ = z;
        best = { root: inner || m, wrapper: m, zIndex: z };
      }
    }
    return best;
  };
  let activeModal = getTopActiveModal();
  const isAllowedUnderModal = el => {
    if (!activeModal) return true;
    if (typeof activeModal.wrapper.contains === 'function' && activeModal.wrapper.contains(el)) return true;
    if (typeof activeModal.root.contains === 'function' && activeModal.root.contains(el)) return true;
    const popper = typeof el.closest === 'function'
      ? el.closest('.el-select-dropdown,.ant-select-dropdown,.el-picker-panel,.ant-picker-dropdown,.el-cascader__dropdown,.el-popover,.el-dropdown-menu,[role="listbox"],[role="menu"]')
      : null;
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
  const isVisible = el => {
    if (!(el instanceof Element) || !el.isConnected) return false;
    if (!isAllowedUnderModal(el)) return false;
    if (isHiddenOrLeavingTree(el)) return false;
    try {
      const r = el.getBoundingClientRect();
      return r.width > 0 || r.height > 0;
    } catch { return true; }
  };
  const skipFixedClone = el => {
    try {
      return Boolean(el.closest && el.closest('.el-table__fixed,.el-table__fixed-right,.ant-table-fixed-left,.ant-table-fixed-right'));
    } catch { return false; }
  };
  const locateOneStrategy = (root, spec) => {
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
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))].slice(0, 3001);
    }
    if (spec.by === 'css_safe') {
      if (!safeCss(spec.selector)) return [];
      try { return [...root.querySelectorAll(spec.selector)].slice(0, 3001); } catch { return []; }
    }
    if (spec.by === 'text') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : 'a,button,[role="button"],input,span,div';
      const val = clean(spec.value);
      if (!val) return [];
      return [...root.querySelectorAll(tag)].slice(0, 3000).filter(el => {
        const txt = clean(el.innerText || el.textContent || '');
        return spec.match === 'contains' ? txt.includes(val) : txt === val;
      });
    }
    if (spec.by === 'role') {
      const nodes = [...root.querySelectorAll('a,button,input,textarea,select,[role],table,form,nav,div[role="dialog"]')].slice(0, 3000);
      return nodes.filter(el => {
        if (inferRole(el) !== spec.role) return false;
        const actual = clean(el.getAttribute('aria-label') || el.innerText || el.title || '');
        return spec.exact === false ? actual.includes(spec.name) : actual === spec.name;
      });
    }
    if (spec.by === 'label') {
      const nodes = [...root.querySelectorAll('input,textarea,select,[role="textbox"],[role="combobox"]')].slice(0, 3000);
      return nodes.filter(el => {
        let lbl = el.labels?.length === 1 ? clean(el.labels[0].innerText) : '';
        if (!lbl) {
          try {
            const formItem = el.closest?.('.el-form-item,.ant-form-item,[role="group"]');
            const fLbl = formItem?.querySelector?.('label,.el-form-item__label,.ant-form-item-label');
            if (fLbl && !fLbl.contains(el)) {
              lbl = clean((fLbl.innerText || fLbl.textContent || '').replace(/[*：:]\s*$/, ''));
            }
          } catch {}
        }
        const ph = clean(el.getAttribute('placeholder') || '');
        return lbl === spec.value || ph === spec.value;
      });
    }
    return [];
  };
  const locateByStrategies = (root, strategies, onlyVisible = true, preferUnique = true) => {
    let fallbackFound = [];
    for (const s of (Array.isArray(strategies) ? strategies.slice(0, 5) : [])) {
      const raw = locateOneStrategy(root, s).filter(el => !skipFixedClone(el));
      const found = onlyVisible ? raw.filter(isVisible) : raw.filter(el => el instanceof Element && el.isConnected);
      if (found.length === 1) return found;
      if (found.length > 0) {
        if (!preferUnique) return found;
        if (!fallbackFound.length) fallbackFound = found;
      }
    }
    return fallbackFound;
  };

  // Resolve scope root (supports static container strategies OR table row domIndex)
  const resolveScope = () => {
    if (request.withinRow) {
      const tbl = request.withinRow.tableStrategies?.length
        ? (locateByStrategies(document, request.withinRow.tableStrategies)[0] || document)
        : document;
      const rows = locateByStrategies(
        tbl,
        request.withinRow.rowStrategies || [{ by: 'css_safe', selector: 'tbody > tr' }],
        true,
        false,
      );
      const rowEl = rows[request.withinRow.domIndex];
      return rowEl ? { ok: true, root: rowEl } : { ok: false, status: 'not_found' };
    }
    if (Array.isArray(request.withinStrategies) && request.withinStrategies.length) {
      const roots = locateByStrategies(document, request.withinStrategies);
      if (roots.length === 0) return { ok: false, status: 'not_found' };
      if (roots.length > 1) return { ok: false, status: 'ambiguous', matchCount: roots.length };
      return { ok: true, root: roots[0] };
    }
    return { ok: true, root: document };
  };

  const op = request?.op;
  const allowedOps = new Set(['element_exists', 'browser.click', 'browser.fill', 'browser.select', 'browser.check', 'browser.wait_for', 'browser.download', 'data.extract_fields']);
  if (!allowedOps.has(op)) {
    return { ok: false, status: 'unsupported_op', durationMs: Date.now() - startedAt };
  }

  // 1. element_exists probe (zero side effects)
  if (op === 'element_exists') {
    const scope = resolveScope();
    if (!scope.ok) return { ok: true, status: 'applied', observed: { exists: false, matchCount: 0 }, durationMs: Date.now() - startedAt };
    const found = locateByStrategies(scope.root, request.strategies, request.visible !== false);
    const enabledOk = request.enabled ? found.every(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true') : true;
    return {
      ok: true,
      status: 'applied',
      observed: { exists: found.length > 0 && enabledOk, matchCount: found.length },
      durationMs: Date.now() - startedAt,
    };
  }

  // 2. browser.wait_for polling inside isolated world (max 30s)
  if (op === 'browser.wait_for') {
    const until = request.until || 'visible';
    const timeoutMs = Math.max(200, Math.min(30000, Number(request.timeoutMs) || 5000));
    const deadline = Date.now() + timeoutMs;
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    while (Date.now() <= deadline) {
      activeModal = getTopActiveModal();
      const scope = resolveScope();
      const found = scope.ok ? locateByStrategies(scope.root, request.strategies, until === 'visible') : [];
      if (until === 'visible' && found.length >= 1) {
        return { ok: true, status: 'applied', observed: { matchCount: found.length }, durationMs: Date.now() - startedAt };
      }
      if ((until === 'hidden' || until === 'detached') && found.length === 0) {
        return { ok: true, status: 'applied', observed: { matchCount: 0 }, durationMs: Date.now() - startedAt };
      }
      if (until === 'network_idle') {
        await sleep(Math.min(400, timeoutMs));
        return { ok: true, status: 'applied', observed: { matchCount: 0 }, durationMs: Date.now() - startedAt };
      }
      await sleep(150);
    }
    return { ok: false, status: 'timeout', durationMs: Date.now() - startedAt };
  }

  // 3. data.extract_fields (zero side effects)
  if (op === 'data.extract_fields') {
    const scope = resolveScope();
    if (!scope.ok) {
      return { ok: false, status: scope.status, observed: { matchCount: scope.matchCount || 0 }, durationMs: Date.now() - startedAt };
    }
    const extracted = {};
    const missing = [];
    for (const field of (Array.isArray(request.fields) ? request.fields : [])) {
      const found = locateByStrategies(scope.root, field.strategies, true);
      if (found.length !== 1) {
        missing.push(field.alias);
        continue;
      }
      const el = found[0];
      if (field.extract === 'value') extracted[field.alias] = String(el.value ?? '');
      else if (field.extract === 'attr' && field.attrName) extracted[field.alias] = String(el.getAttribute(field.attrName) ?? '');
      else extracted[field.alias] = clean(el.innerText || el.textContent || '');
    }
    return { ok: true, status: 'applied', observed: { extracted, missing }, durationMs: Date.now() - startedAt };
  }

  // 4. Mutating/interactive actions require strictly unique match (cardinality === 'one').
  // Support Playwright-style actionability auto-wait so SPA route/modal transitions settle cleanly.
  const actionWaitMs = request.dryRun
    ? 0
    : Math.max(0, Math.min(10000, Number(request.actionWaitMs) || 0));
  const actionDeadline = Date.now() + actionWaitMs;
  const isDisabledTarget = node =>
    (op === 'browser.click' || op === 'browser.download') &&
    (node.disabled || node.getAttribute?.('aria-disabled') === 'true');
  let scope = resolveScope();
  let found = scope.ok ? locateByStrategies(scope.root, request.strategies, true) : [];
  while (actionWaitMs > 0 && Date.now() < actionDeadline) {
    if (scope.ok && found.length === 1 && !isDisabledTarget(found[0])) break;
    await new Promise(r => setTimeout(r, 120));
    activeModal = getTopActiveModal();
    scope = resolveScope();
    found = scope.ok ? locateByStrategies(scope.root, request.strategies, true) : [];
  }
  if (!scope.ok) {
    return { ok: false, status: scope.status, observed: { matchCount: scope.matchCount || 0 }, durationMs: Date.now() - startedAt };
  }
  if (found.length === 0) {
    return { ok: false, status: 'not_found', observed: { matchCount: 0 }, durationMs: Date.now() - startedAt };
  }
  if (found.length > 1) {
    return { ok: false, status: 'ambiguous', observed: { matchCount: found.length }, durationMs: Date.now() - startedAt };
  }
  const el = found[0];
  if (request.dryRun) {
    return { ok: true, status: 'dry_run_matched', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  try { el.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch {}

  const dispatchClick = target => {
    // ElementUI / AntD put role="menuitem" on outer li.el-submenu while binding @click on .el-submenu__title
    let clickNode = target;
    try {
      if (target.classList && (target.classList.contains('el-submenu') || target.classList.contains('ant-menu-submenu'))) {
        const titleEl = target.querySelector(':scope > .el-submenu__title, :scope > .ant-menu-submenu-title');
        if (titleEl && isVisible(titleEl)) clickNode = titleEl;
      }
    } catch {}
    if (typeof clickNode.click === 'function') {
      clickNode.click();
      return;
    }
    // SVGElement / non-HTMLElement have no .click(); dispatch bubbling pointer+mouse click events
    const r = typeof clickNode.getBoundingClientRect === 'function'
      ? clickNode.getBoundingClientRect()
      : { left: 0, top: 0, width: 0, height: 0 };
    const opts = {
      bubbles: true,
      cancelable: true,
      composed: true,
      view: typeof window !== 'undefined' ? window : undefined,
      clientX: r.left + r.width / 2,
      clientY: r.top + r.height / 2,
    };
    const Ev = typeof MouseEvent === 'function' ? MouseEvent : Event;
    for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
      clickNode.dispatchEvent(new Ev(type, opts));
    }
  };

  if (op === 'browser.click') {
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') {
      return { ok: false, status: 'disabled', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
    }
    dispatchClick(el);
    return { ok: true, status: 'applied', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  if (op === 'browser.fill') {
    const val = String(request.value ?? '');
    // React/Vue controlled-input compatible setter (borrowing Page Agent patchReact idea)
    try {
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && typeof desc.set === 'function') desc.set.call(el, val);
      else el.value = val;
    } catch {
      el.value = val;
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return { ok: true, status: 'applied', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  if (op === 'browser.select') {
    const val = String(request.value ?? '');
    if (el.tagName === 'SELECT') {
      const opt = [...(el.options || [])].find(o => o.value === val || clean(o.text) === val);
      if (!opt) return { ok: false, status: 'not_found', observed: { matchCount: 0 }, durationMs: Date.now() - startedAt };
      el.value = opt.value;
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return { ok: true, status: 'applied', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
    }
    // Custom dropdown (ElementUI / AntD / ARIA listbox): click trigger then poll up to 900ms for visible option
    dispatchClick(el);
    const optSel = '.el-select-dropdown__item,.ant-select-item-option,[role="option"],.el-cascader-node';
    let hit = null;
    for (let attempt = 0; attempt < 12; attempt++) {
      await new Promise(r => setTimeout(r, 75));
      const opts = [...document.querySelectorAll(optSel)].filter(isVisible);
      hit = opts.find(o => clean(o.innerText || o.textContent || '') === val) || null;
      if (hit) break;
    }
    if (!hit) return { ok: false, status: 'not_found', observed: { matchCount: 0 }, durationMs: Date.now() - startedAt };
    dispatchClick(hit);
    // Avoid re-clicking an already-selected option during CSS fade-out (prevents multi-select toggle/double change).
    const isSelected = () =>
      Boolean((typeof hit.classList?.contains === 'function' && hit.classList.contains('selected')) ||
        hit.getAttribute?.('aria-selected') === 'true') ||
      clean(el.value || '') === val;
    await new Promise(r => setTimeout(r, 80));
    if (!isSelected() && hit.isConnected && isVisible(hit) && typeof hit.dispatchEvent === 'function') {
      const Ev = typeof MouseEvent === 'function' ? MouseEvent : Event;
      const opts = { bubbles: true, cancelable: true, composed: true };
      hit.dispatchEvent(new Ev('mousedown', opts));
      hit.dispatchEvent(new Ev('mouseup', opts));
      hit.dispatchEvent(new Ev('click', opts));
    }
    // Wait briefly for Vue/AntD popper close transition so subsequent steps see a settled DOM
    for (let settle = 0; settle < 3; settle++) {
      if (!hit.isConnected || !isVisible(hit)) break;
      await new Promise(r => setTimeout(r, 80));
    }
    return { ok: true, status: 'applied', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  if (op === 'browser.check') {
    const desired = Boolean(request.checked);
    if (Boolean(el.checked) !== desired) dispatchClick(el);
    return { ok: true, status: 'applied', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  if (op === 'browser.download') {
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') {
      return { ok: false, status: 'disabled', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
    }
    const dlAttr = clean(el.getAttribute('download') || '');
    const textHint = clean(el.getAttribute('aria-label') || el.innerText || el.textContent || el.title || '').slice(0, 48);
    dispatchClick(el);
    return {
      ok: true,
      status: 'applied',
      observed: { matchCount: 1, downloadTriggered: true, filenameHint: dlAttr || textHint || 'download' },
      durationMs: Date.now() - startedAt,
    };
  }

  return { ok: false, status: 'unsupported_op', durationMs: Date.now() - startedAt };
}

function observeCandidatesDom(request) {
  const clean = text => String(text || '').replace(/\s+/g, ' ').trim();
  const maskText = text => clean(text).replace(/\d{7,}/g, m => `${m.slice(0, 3)}****${m.slice(-4)}`).slice(0, 40);
  const safeCss = sel => {
    if (typeof sel !== 'string') return false;
    const s = sel.trim();
    if (!s || s.length > 200) return false;
    if (/[\x00-\x1f;{}<@\\]|\/\*|\*\/|javascript:|expression\(|url\(/i.test(s)) return false;
    return /^[A-Za-z0-9_.\-#\s>+~[\]="'|:()-]+$/.test(s);
  };
  const isDynamicToken = token => {
    if (!token || token.length > 48) return true;
    if (!/^[A-Za-z_-][A-Za-z0-9_-]{0,47}$/.test(token)) return true;
    if (/[0-9a-f]{6,}/i.test(token) || /\d{4,}/.test(token)) return true;
    if (/^(is-|has-|active|focus|hover|selected|disabled|ng-|v-)/i.test(token)) return true;
    return false;
  };
  const isDynamicId = id => !id || id.length > 64 || /^:r[0-9a-z]+:$/i.test(id) || /\d{4,}/.test(id) || /[0-9a-f]{8,}/i.test(id);
  const inferRole = el => String(el.getAttribute('role') || ({
    NAV: 'navigation', FORM: 'form', TABLE: 'table', A: 'link', BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox',
    INPUT: ['submit', 'button', 'image'].includes(el.type) ? 'button' :
      ['checkbox', 'radio'].includes(el.type) ? el.type : 'textbox',
  })[el.tagName] || '').trim().toLowerCase().split(/\s+/)[0] || '';
  const skipEl = el => {
    try {
      return Boolean(el.closest && el.closest('#__workpalExecutionMaskRoot,#__workpalHealOverlay,.el-table__fixed,.el-table__fixed-right,.ant-table-fixed-left,.ant-table-fixed-right'));
    } catch { return false; }
  };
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
  const getTopActiveModal = () => {
    if (typeof document?.querySelectorAll !== 'function') return null;
    const modalSel = '.el-dialog__wrapper,.ant-modal-wrap,.el-drawer__wrapper,.ant-drawer-open,dialog[open],[role="dialog"][aria-modal="true"],[aria-modal="true"]';
    let nodes = [];
    try { nodes = [...document.querySelectorAll(modalSel)]; } catch { return null; }
    let best = null;
    let bestZ = -1;
    for (const m of nodes) {
      if (!(m instanceof Element) || !m.isConnected) continue;
      if (m.id === '__workpalExecutionMaskRoot' || m.id === '__workpalHealOverlay') continue;
      if (m.style?.display === 'none' || m.style?.visibility === 'hidden') continue;
      try {
        if (typeof getComputedStyle === 'function') {
          const st = getComputedStyle(m);
          if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
        }
        const r = typeof m.getBoundingClientRect === 'function' ? m.getBoundingClientRect() : null;
        if (r && r.width <= 0 && r.height <= 0) continue;
      } catch {}
      const inner = typeof m.querySelector === 'function'
        ? m.querySelector('.el-dialog,.ant-modal,.el-drawer,.ant-drawer-content')
        : null;
      if (inner) {
        try {
          if (typeof getComputedStyle === 'function') {
            const ist = getComputedStyle(inner);
            if (ist.display === 'none' || ist.visibility === 'hidden' || ist.opacity === '0') continue;
          }
          const ir = typeof inner.getBoundingClientRect === 'function' ? inner.getBoundingClientRect() : null;
          if (ir && ir.width <= 0 && ir.height <= 0) continue;
        } catch {}
      }
      const z = effectiveZIndex(m);
      if (z >= bestZ) {
        bestZ = z;
        best = { root: inner || m, wrapper: m, zIndex: z };
      }
    }
    return best;
  };
  let activeModal = getTopActiveModal();
  const isAllowedUnderModal = el => {
    if (!activeModal) return true;
    if (typeof activeModal.wrapper.contains === 'function' && activeModal.wrapper.contains(el)) return true;
    if (typeof activeModal.root.contains === 'function' && activeModal.root.contains(el)) return true;
    const popper = typeof el.closest === 'function'
      ? el.closest('.el-select-dropdown,.ant-select-dropdown,.el-picker-panel,.ant-picker-dropdown,.el-cascader__dropdown,.el-popover,.el-dropdown-menu,[role="listbox"],[role="menu"]')
      : null;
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
  const isVisible = el => {
    if (!(el instanceof Element) || !el.isConnected || skipEl(el)) return false;
    if (!isAllowedUnderModal(el)) return false;
    if (isHiddenOrLeavingTree(el)) return false;
    try {
      const r = el.getBoundingClientRect();
      return r.width > 0 || r.height > 0;
    } catch { return true; }
  };
  const locateOne = (root, spec) => {
    if (!spec || typeof spec !== 'object') return [];
    if (spec.by === 'id' || spec.by === 'test_id') {
      const attr = spec.by === 'id' ? 'id' : 'data-testid';
      return [...root.querySelectorAll('[' + attr + '="' + CSS.escape(String(spec.value || '')) + '"]')];
    }
    if (spec.by === 'css_safe' && safeCss(spec.selector)) {
      try { return [...root.querySelectorAll(spec.selector)].slice(0, 500); } catch { return []; }
    }
    if (spec.by === 'class_tokens') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : '*';
      const tokens = Array.isArray(spec.tokens) ? spec.tokens.filter(t => /^[A-Za-z_-][A-Za-z0-9_-]{0,47}$/.test(t)) : [];
      if (!tokens.length) return [];
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))].slice(0, 500);
    }
    return [];
  };
  const locateFirst = (root, strategies) => {
    for (const s of (Array.isArray(strategies) ? strategies.slice(0, 5) : [])) {
      const found = locateOne(root, s).filter(isVisible);
      if (found.length > 0) return found;
    }
    return [];
  };

  let scopeRoot = document;
  if (request?.withinRow) {
    const tbl = request.withinRow.tableStrategies?.length
      ? (locateFirst(document, request.withinRow.tableStrategies)[0] || document)
      : document;
    const rows = locateFirst(tbl, request.withinRow.rowStrategies || [{ by: 'css_safe', selector: 'tbody > tr' }]);
    if (rows[request.withinRow.domIndex]) scopeRoot = rows[request.withinRow.domIndex];
  } else if (Array.isArray(request?.withinStrategies) && request.withinStrategies.length) {
    const roots = locateFirst(document, request.withinStrategies);
    if (roots.length === 1) scopeRoot = roots[0];
  }

  const failedLabel = clean(request?.targetLabel || '');
  const failedStrategies = Array.isArray(request?.failedStrategies) ? request.failedStrategies : [];
  const hintTexts = new Set();
  const hintRoles = new Set();
  const hintTags = new Set();
  const hintClasses = new Set();
  if (failedLabel) hintTexts.add(failedLabel.toLowerCase());
  for (const s of failedStrategies) {
    if (!s || typeof s !== 'object') continue;
    if (s.by === 'role') {
      if (s.role) hintRoles.add(String(s.role).toLowerCase());
      if (s.name) hintTexts.add(clean(s.name).toLowerCase());
    } else if (s.by === 'text' || s.by === 'label') {
      if (s.value) hintTexts.add(clean(s.value).toLowerCase());
      if (s.tag) hintTags.add(String(s.tag).toLowerCase());
    } else if (s.by === 'class_tokens') {
      if (s.tag) hintTags.add(String(s.tag).toLowerCase());
      for (const t of (s.tokens || [])) hintClasses.add(String(t).toLowerCase());
    }
  }

  const selector = 'button,a,input,textarea,select,[role="button"],[role="link"],[role="menuitem"],[role="tab"],[data-testid],[data-action]';
  const rawNodes = [...scopeRoot.querySelectorAll(selector)].filter(isVisible).slice(0, 400);
  const scored = [];
  for (const el of rawNodes) {
    const tag = el.tagName.toLowerCase();
    const role = inferRole(el);
    const ariaLabel = clean(el.getAttribute('aria-label') || '');
    const titleAttr = clean(el.getAttribute('title') || '');
    const placeholderAttr = clean(el.getAttribute('placeholder') || '');
    let formLabel = el.labels?.length === 1 ? clean(el.labels[0].innerText) : '';
    if (!formLabel) {
      try {
        const fi = el.closest?.('.el-form-item,.ant-form-item,[role="group"]');
        const fl = fi?.querySelector?.('label,.el-form-item__label,.ant-form-item-label');
        if (fl && !fl.contains(el)) formLabel = clean((fl.innerText || fl.textContent || '').replace(/[*：:]\s*$/, ''));
      } catch {}
    }
    const textRaw = clean(ariaLabel || formLabel || el.innerText || el.textContent || titleAttr || placeholderAttr || '');
    const searchPool = [textRaw, formLabel, placeholderAttr, ariaLabel, titleAttr].filter(Boolean).join(' ').toLowerCase();
    const lowerText = textRaw.toLowerCase();
    const stableClasses = [...(el.classList || [])].filter(c => !isDynamicToken(c)).slice(0, 4);
    const testId = clean(el.getAttribute('data-testid') || '');
    const idAttr = clean(el.getAttribute('id') || '');
    const dataAction = clean(el.getAttribute('data-action') || '');
    const nameAttr = clean(el.getAttribute('name') || '');

    let score = 0;
    for (const ht of hintTexts) {
      if (!ht || !searchPool) continue;
      if (lowerText === ht || formLabel.toLowerCase() === ht) score += 50;
      else if (searchPool.includes(ht) || (lowerText && ht.includes(lowerText))) score += 30;
      else {
        const chars = [...ht].filter(ch => ch.trim() && searchPool.includes(ch));
        if (chars.length >= Math.max(2, Math.ceil(ht.length * 0.5))) score += 16;
      }
    }
    if (role && hintRoles.has(role)) score += 20;
    if (hintTags.has(tag)) score += 10;
    for (const c of stableClasses) {
      if (hintClasses.has(c.toLowerCase())) score += 12;
    }
    if (testId) score += 5;
    if (score === 0 && rawNodes.length <= 12) score = 1;
    if (score <= 0) continue;

    const strategies = [];
    if (testId && testId.length <= 120) strategies.push({ by: 'test_id', value: testId });
    if (idAttr && !isDynamicId(idAttr)) strategies.push({ by: 'id', value: idAttr });
    if (formLabel && formLabel.length <= 80 && strategies.length < 5) {
      strategies.push({ by: 'label', value: formLabel });
    }
    if (placeholderAttr && placeholderAttr.length <= 80 && strategies.length < 5) {
      strategies.push({ by: 'attr', name: 'placeholder', value: placeholderAttr });
    }
    if (role && /^[a-z][a-z0-9_]{0,62}$/.test(role) && textRaw && textRaw.length <= 80 && strategies.length < 5) {
      strategies.push({ by: 'role', role, name: textRaw, exact: true });
    }
    if (textRaw && textRaw.length <= 80 && !['input', 'textarea', 'select'].includes(tag) && strategies.length < 5) {
      strategies.push({ by: 'text', tag, value: textRaw, match: 'exact' });
    }
    if (dataAction && dataAction.length <= 120 && strategies.length < 5) {
      strategies.push({ by: 'attr', name: 'data-action', value: dataAction });
    } else if (nameAttr && nameAttr.length <= 120 && strategies.length < 5) {
      strategies.push({ by: 'attr', name: 'name', value: nameAttr });
    }
    if (stableClasses.length > 0 && strategies.length < 5) {
      strategies.push({ by: 'class_tokens', tag, tokens: stableClasses });
    }
    if (!strategies.length) continue;

    const displayLabel = formLabel && placeholderAttr && formLabel !== placeholderAttr
      ? `${formLabel} (${placeholderAttr})`
      : (textRaw || placeholderAttr || testId || nameAttr || tag);
    scored.push({
      el,
      tag,
      role,
      maskedText: maskText(displayLabel),
      stableClasses,
      strategies: strategies.slice(0, 5),
      score,
    });
  }

  scored.sort((a, b) => b.score - a.score);
  const top = scored.slice(0, 8);

  // Paint lightweight numbered candidate highlights on the live page (cleaned up automatically on reload/next call)
  try {
    const oldOverlay = document.getElementById('__workpalHealOverlay');
    if (oldOverlay) oldOverlay.remove();
    if (top.length > 0 && document.documentElement) {
      const overlay = document.createElement('div');
      overlay.id = '__workpalHealOverlay';
      overlay.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483645;';
      top.forEach((item, idx) => {
        const rect = item.el.getBoundingClientRect?.();
        if (!rect || (rect.width <= 0 && rect.height <= 0)) return;
        const box = document.createElement('div');
        box.style.cssText =
          `position:fixed;left:${Math.round(rect.left)}px;top:${Math.round(rect.top)}px;` +
          `width:${Math.round(rect.width)}px;height:${Math.round(rect.height)}px;` +
          'border:2px solid #d97706;background:rgba(245,158,11,0.14);border-radius:4px;box-sizing:border-box;';
        const badge = document.createElement('span');
        badge.textContent = '#' + (idx + 1);
        badge.style.cssText =
          'position:absolute;top:-18px;left:0;background:#d97706;color:#fff;font:700 11px/16px system-ui,sans-serif;' +
          'padding:0 5px;border-radius:3px;';
        box.appendChild(badge);
        overlay.appendChild(box);
      });
      document.documentElement.appendChild(overlay);
      setTimeout(() => { try { overlay.remove(); } catch {} }, 12000);
    }
  } catch {}

  return {
    ok: true,
    candidates: top.map((item, idx) => ({
      index: idx,
      tag: item.tag,
      role: item.role,
      maskedText: item.maskedText,
      stableClasses: item.stableClasses,
      strategies: item.strategies,
      score: item.score,
    })),
  };
}

function setExecutionMaskDom(request) {
  const maskId = '__workpalExecutionMaskRoot';
  const ctrlKey = '__workpalMaskControl';
  const mode = request?.mode || 'off';

  const removeMask = () => {
    const existing = document.getElementById(maskId);
    if (existing) {
      try { existing.remove(); } catch {}
    }
    const healOverlay = document.getElementById('__workpalHealOverlay');
    if (healOverlay) {
      try { healOverlay.remove(); } catch {}
    }
  };

  if (mode === 'off') {
    removeMask();
    const lastCtrl = globalThis[ctrlKey] || 'none';
    delete globalThis[ctrlKey];
    return { ok: true, maskControl: lastCtrl };
  }

  if (request?.resetControl) {
    globalThis[ctrlKey] = 'none';
  } else if (!globalThis[ctrlKey]) {
    globalThis[ctrlKey] = 'none';
  }

  let root = document.getElementById(maskId);
  if (!root) {
    root = document.createElement('div');
    root.id = maskId;
    root.setAttribute('data-workpal-execution-mask', '1');
    document.documentElement.appendChild(root);
  }

  const progress = request?.progress || {};
  const page = Number(progress.page || 0);
  const maxPages = Number(progress.maxPages || 0);
  const succeeded = Number(progress.succeeded || 0);
  const skipped = Number(progress.skipped || 0);
  const issues = Number(progress.issues || 0);
  const statusText = String(request?.statusText || (mode === 'paused_human' ? '已暂停，请手动完成页面操作后继续' : 'WorkPal 正在执行自动化流程'));

  const isHumanPaused = mode === 'paused_human';
  root.style.cssText = isHumanPaused
    ? 'position:fixed;inset:0;pointer-events:none;z-index:2147483644;'
    : 'position:fixed;inset:0;background:rgba(15,23,42,0.12);backdrop-filter:blur(0.5px);pointer-events:all;z-index:2147483644;cursor:not-allowed;';

  let bar = root.querySelector('[data-workpal-mask-bar="1"]');
  if (!bar) {
    bar = document.createElement('div');
    bar.setAttribute('data-workpal-mask-bar', '1');
    bar.style.cssText =
      'position:fixed;top:12px;left:50%;transform:translateX(-50%);pointer-events:auto;cursor:default;' +
      'display:flex;align-items:center;gap:10px;padding:8px 14px;border-radius:10px;' +
      'background:#0f172a;color:#f8fafc;font:12.5px/1.4 system-ui,-apple-system,sans-serif;' +
      'box-shadow:0 8px 24px rgba(15,23,42,0.28);border:1px solid rgba(148,163,184,0.28);max-width:92vw;';

    const txt = document.createElement('span');
    txt.setAttribute('data-workpal-mask-text', '1');
    bar.appendChild(txt);

    const mkBtn = (label, ctrlVal, bg) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = label;
      btn.setAttribute('data-workpal-mask-btn', ctrlVal);
      btn.style.cssText =
        `padding:4px 10px;border-radius:6px;border:0;background:${bg};color:#fff;` +
        'font:600 12px/1.2 system-ui,sans-serif;cursor:pointer;';
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        globalThis[ctrlKey] = ctrlVal;
      });
      return btn;
    };

    bar.appendChild(mkBtn('暂停', 'pause_requested', '#475569'));
    bar.appendChild(mkBtn('人工接管', 'human_requested', '#d97706'));
    bar.appendChild(mkBtn('急停', 'abort_requested', '#dc2626'));
    root.appendChild(bar);
  }

  const textNode = bar.querySelector('[data-workpal-mask-text="1"]');
  if (textNode) {
    const metrics = page > 0
      ? ` · 第 ${page}${maxPages ? '/' + maxPages : ''} 页 · 成功 ${succeeded} · 跳过 ${skipped}${issues ? ' · 异常 ' + issues : ''}`
      : '';
    textNode.textContent = statusText + metrics;
  }

  for (const btn of bar.querySelectorAll('button[data-workpal-mask-btn]')) {
    btn.style.display = isHumanPaused ? 'none' : 'inline-block';
  }

  return { ok: true, mode, maskControl: globalThis[ctrlKey] || 'none' };
}

function readMaskControlDom() {
  return String(globalThis.__workpalMaskControl || 'none');
}

module.exports = {
  induceSimilarLocator,
  collectSimilarCandidatesDom,
  scanTablePageDom,
  execAutomationStepDom,
  observeCandidatesDom,
  setExecutionMaskDom,
  readMaskControlDom,
};
