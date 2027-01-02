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

const { intersectStrategyResults, testAttributes } = require('./workbench_element_evidence.cjs');

function selectStrategyMatches(strategies, locate, plural = false) {
  const sets = [];
  for (const strategy of (Array.isArray(strategies) ? strategies.slice(0, 5) : [])) {
    const ids = locate(strategy);
    const identity = strategy?.by === 'test_id' ||
      (strategy?.by === 'attr' && ['data-test', 'data-testid'].includes(strategy.name));
    if (identity && !ids.length) return [];
    sets.push({ strong: ['id', 'test_id', 'attr', 'css_safe', 'role', 'text', 'label'].includes(strategy?.by), ids });
  }
  const result = intersectStrategyResults(sets);
  if (plural && result.status === 'conflict') return [];
  return result.status === 'conflict' ? [...new Set(sets.flatMap(set => set.ids))] : result.ids;
}

// Inject the scanner explicitly because the isolated world has no module scope.
function hasFrameChain(value) {
  return value !== null && typeof value === 'object' && Object.entries(value).some(([key, item]) =>
    (['frame_chain', 'frameChain'].includes(key) && (!Array.isArray(item) || item.length)) || hasFrameChain(item));
}

function automationScript(fn, payload) {
  if (hasFrameChain(payload)) return '({ ok: false, status: "unsupported_frame_chain" })';
  const hasRowScope = payload.op === 'browser.turn_read_page' || payload.withinRow || payload.rowGuard ||
    (Array.isArray(payload.fields) && payload.fields.some(field => field?.scope?.withinRow));
  const scan = hasRowScope ? scanTablePageDom.toString() : 'undefined';
  const helpers = [intersectStrategyResults, selectStrategyMatches, testAttributes].join('\n');
  return '(() => {' + helpers + ';return (' + fn.toString() + ')(' + JSON.stringify(payload) + ', ' + scan + ');})()';
}

function scanTablePageDom(request, resolveRow = false, allowTurn = false) {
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
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))];
    }
    if (spec.by === 'css_safe') {
      if (!safeCss(spec.selector)) return [];
      try { return [...root.querySelectorAll(spec.selector)]; } catch { return []; }
    }
    if (spec.by === 'text') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : 'a,button,[role="button"],span,div,td,th';
      const val = clean(spec.value);
      if (!val) return [];
      return [...root.querySelectorAll(tag)].filter(el => {
        const txt = clean(el.innerText || el.textContent || '');
        return spec.match === 'contains' ? txt.includes(val) : txt === val;
      });
    }
    if (spec.by === 'role') {
      const nodes = [...root.querySelectorAll('a,button,input,textarea,select,[role],table,form,nav')];
      return nodes.filter(el => {
        if (inferRole(el) !== spec.role) return false;
        const actual = clean(el.getAttribute('aria-label') || el.innerText || el.title || '');
        return spec.exact === false ? actual.includes(spec.name) : actual === spec.name;
      });
    }
    return [];
  };
  const locateByStrategies = (root, strategies, plural = false) =>
    selectStrategyMatches(strategies, s => locateOneStrategy(root, s).filter(el => isVisible(el) && !skipFixedClone(el)), plural);

  // Skip fixed-column duplicate clones in ElementUI / AntDesign tables
  const skipFixedClone = el => {
    try {
      return Boolean(el.closest && el.closest('.el-table__fixed,.el-table__fixed-right,.ant-table-fixed-left,.ant-table-fixed-right'));
    } catch { return false; }
  };

  const tableStrategies = request?.tableStrategies || [];
  const fail = status => ({ ok: false, status, rows: [] });
  if (!tableStrategies.length) return fail('scope_missing');
  const tables = locateByStrategies(document, tableStrategies).filter(el => !skipFixedClone(el));
  if (!tables.length) return fail('scope_missing');
  if (tables.length !== 1) return fail('scope_ambiguous');
  const tableRoot = tables[0];
  const guard = globalThis.__workpalAutomationGuard;
  if (request.guardRequired && !guard?.valid()) return fail('precondition_changed');
  const headerMap = new Map();
  const duplicateHeaders = new Set();
  const keyColumnRefs = Array.isArray(request?.keyColumnRefs) ? request.keyColumnRefs : [];
  if (resolveRow && (!keyColumnRefs.length || !Array.isArray(request.expectedKeyParts) ||
      keyColumnRefs.length !== request.expectedKeyParts.length)) return fail('row_key_missing');

  const rowStrategies = request?.rowStrategies || [{ by: 'css_safe', selector: 'tbody > tr' }];
  const rowNodes = locateByStrategies(tableRoot, rowStrategies, true).filter(el => !skipFixedClone(el));
  const columns = request?.columns || {};
  const gridSelector = 'table,[role="grid"],[role="table"],[role="treegrid"]';
  const cellSelector = 'td,th,[role="cell"],[role="gridcell"],[role="rowheader"],[role="columnheader"]';
  const cellsOf = row => [...row.children].filter(cell => cell.matches(cellSelector));
  const grid = tableRoot.matches(gridSelector) ? tableRoot : tableRoot.closest(gridSelector);
  const positive = (el, attr, expected) => {
    const value = el.getAttribute(attr);
    return value === null || (/^[1-9]\d*$/.test(value) && Number(value) === expected);
  };
  const visible = el => isVisible(el) && !el.closest('[hidden],[aria-hidden="true"],[inert]');
  const isSelection = cell => Boolean(cell.querySelector('input[type="checkbox"],[role="checkbox"]'));
  const validateGrid = () => {
    if (!grid) {
      // A list may use row-local locators, but never borrow a grid's column positions.
      if (tableRoot.querySelector(gridSelector) || Object.values(columns).some(c => !c?.strategies?.length)) return null;
      if (rowNodes.some(row => row.querySelector(gridSelector))) return null;
      return 'list';
    }
    if (grid.querySelector(gridSelector) || grid.hasAttribute('aria-owns')) return null;
    const native = grid.tagName === 'TABLE';
    const component = grid.closest('.el-table,.ant-table');
    const peers = component ? [...component.querySelectorAll(gridSelector)].filter(el => !skipFixedClone(el)) : [grid];
    if (!peers.includes(grid) || peers.length > 2) return null;
    // Fixed clones are excluded at table selection. A marked row inside the
    // primary table can still span later rows, so it cannot be skipped here.
    const allRows = [...grid.querySelectorAll('tr,[role="row"]')];
    if (allRows.some(row => skipFixedClone(row) || row.parentElement?.closest('tr,[role="row"]'))) return null;
    let headers = allRows.filter(row => row.closest('thead') || row.querySelector('[role="columnheader"]'));
    if (!headers.length && native && allRows[0]?.querySelector('th:not([scope="row"])')) headers = [allRows[0]];
    if (peers.length === 2) {
      const peer = peers.find(el => el !== grid);
      if (headers.length || !native || peer.tagName !== 'TABLE' || peer.querySelector('tbody tr,tfoot tr,table')) return null;
      headers = [...peer.querySelectorAll('thead tr')];
      if (headers.length !== 1 || peer.rows.length !== 1) return null;
    }
    if (headers.length > 1 || (headers.length && allRows.includes(headers[0]) && allRows[0] !== headers[0])) return null;
    const header = headers[0];
    if (header && header.closest('tfoot')) return null;
    if (header && header.querySelector('th[scope="row"],[role="rowheader"]')) return null;
    const dataRows = allRows.filter(row => row !== header && !row.closest('tfoot'));
    const dataSet = new Set(dataRows);
    if (rowNodes.some(row => !dataSet.has(row))) return null;
    if (request.readPage && (rowNodes.length !== dataRows.length ||
        rowNodes.some((row, i) => row !== dataRows[i]) || !header ||
        grid.closest('[aria-busy=true]') || grid.querySelector('[aria-busy=true]'))) return null;
    const headerCells = header ? cellsOf(header) : [];
    const width = headerCells.length || (dataRows.length ? cellsOf(dataRows[0]).length : 0);
    if ((header && !headerCells.length) || !positive(grid, 'aria-colcount', width) ||
        !positive(grid, 'aria-rowcount', allRows.length)) return null;
    const checkRow = (row, index) => {
      if (!visible(row) || row.hasAttribute('aria-owns') || !positive(row, 'aria-rowindex', index) ||
          !positive(row, 'aria-colindex', 1) || row.matches('.summary-row,.ant-table-summary,.el-table__row--summary,' +
            '.ant-table-placeholder,.ant-table-measure-row,.el-table__empty-block,[data-row-type="summary"]')) return false;
      const cells = cellsOf(row);
      if (!width || cells.length !== width || cells.length !== row.children.length) return false;
      return cells.every((cell, col) => {
        if (!visible(cell) || cell.hasAttribute('aria-owns') || !positive(cell, 'aria-colindex', col + 1) ||
            !positive(cell, 'aria-rowindex', index) || cell.rowSpan > 1 || cell.colSpan > 1 ||
            ['rowspan', 'colspan', 'aria-rowspan', 'aria-colspan'].some(attr => !positive(cell, attr, 1))) return false;
        if (row !== header && cell.matches('[role="columnheader"],th[scope="col"]')) return false;
        if (row !== header && header && (isSelection(cell) !== isSelection(headerCells[col]))) return false;
        if (row !== header && header && cell.hasAttribute('data-column-key') &&
            cell.getAttribute('data-column-key') !== headerCells[col].getAttribute('data-column-key')) return false;
        if (header && row !== header && cell.hasAttribute('headers') &&
            (!headerCells[col].id || cell.getAttribute('headers') !== headerCells[col].id)) return false;
        return true;
      });
    };
    if (header && !checkRow(header, 1)) return null;
    if (dataRows.some((row, index) => !checkRow(row, index + 1 + Number(Boolean(header))))) return null;
    const labels = headerCells.map((th, idx) => {
      const label = clean(th.innerText || th.textContent || '');
      if (headerMap.has(label)) duplicateHeaders.add(label);
      if (label && !headerMap.has(label)) headerMap.set(label, idx);
      return label;
    });
    if (Object.values(columns).some(c => c?.by === 'header_match' &&
        (!headerMap.has(clean(c.header)) || duplicateHeaders.has(clean(c.header))))) return null;
    return JSON.stringify([native, width, labels, headerCells.map(cell => [
      cell.id, cell.getAttribute('data-column-key'), isSelection(cell),
    ])]);
  };
  let layout;
  try { layout = validateGrid(); } catch { layout = null; }
  const tableInstance = guard?.tableId(tableRoot, layout) ?? null;
  if (!layout) return fail(resolveRow ? 'precondition_changed' : 'scope_ambiguous');
  if (resolveRow && (request.tableInstance ?? null) !== tableInstance) return fail('precondition_changed');
  const rows = [];
  const seenKeys = new Set();
  let duplicateKeysDetected = false;

  for (let i = 0; i < rowNodes.length; i++) {
    const rowEl = rowNodes[i];
    const cellNodes = grid ? cellsOf(rowEl) : [];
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
        const found = locateByStrategies(rowEl, spec.strategies);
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
      if (parts.some(part => !part || part.includes('|') || /[*…]|•{2}|[.]{3}/.test(part))) {
        return fail('row_key_missing');
      }
      rawKey = parts.join('|');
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

    // Bind all visible cells, including columns outside the filter, to the guarded action.
    const rowStamp = request.readPager && !resolveRow && guard?.pagerId
      ? guard.pagerId(rowEl, rowEl.innerText) : null;
    rows.push({
      ...(rowStamp ? { rowStamp } : {}),
      domIndex: i,
      rawKey,
      tableInstance,
      recordVersion: rowEl.getAttribute('data-version') ?? rowEl.getAttribute('data-revision') ?? null,
      cells,
      cellMissing,
    });
  }

  if (resolveRow) {
    if (duplicateKeysDetected) return fail('row_key_collision');
    if (!request.expectedKeyParts.every(p => typeof p === 'string' && p.trim())) return fail('row_key_missing');
    const row = rows.find(item => keyColumnRefs.every((k, j) => item.cells[k] === request.expectedKeyParts[j]));
    if (!row) return fail('row_key_missing');
    if (!request.expectedCells || Object.keys(request.expectedCells).length !== Object.keys(columns).length ||
        row.cellMissing.length ||
        Object.entries(request.expectedCells).some(([ref, value]) => row.cells[ref] !== value) ||
        (request.recordVersion ?? null) !== row.recordVersion) return fail('precondition_changed');
    const root = rowNodes[row.domIndex];
    const editor = document.activeElement;
    if (editor && root.contains?.(editor) && editor.matches?.('input,textarea,select,[contenteditable=true]') &&
        (editor.value !== editor.defaultValue || editor.isContentEditable)) return fail('precondition_changed');
    if (guard?.edited(root)) return fail('precondition_changed');
    return { ok: true, root };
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

  // Probe next-page button state and optional same-panel pager telemetry
  let nextButtonState = 'missing';
  let candidateCount = 0;
  let nextBtnEl = null;
  // Navigation is available only through a named control owned by this table.
  const readMode = request.readPage && request.readPager;
  if (request.readPage && tableRoot.tagName !== 'TABLE' && readMode) return fail('scope_ambiguous');
  const nextStrategies = request?.nextStrategies || [];
  if (readMode) {
    if (!['read_next', 'read_append'].includes(readMode) || !grid?.id || grid !== tableRoot ||
        document.querySelectorAll('#' + CSS.escape(grid.id)).length !== 1 ||
        grid.matches('[aria-owns],[data-virtualized=true]') || grid.closest('[data-virtualized=true],.virtual-list')) {
      return fail('scope_ambiguous');
    }
    const label = readMode === 'read_next' ? /^(?:下一页|Next(?: page)?)$/i : /^(?:加载更多|Load more)$/i;
    const controls = [...document.querySelectorAll('nav button, [role=navigation] button, .pagination button, .pager button')]
      .filter(button => {
        const panel = button.closest('nav,[role=navigation],.pagination,.pager');
        const linked = panel.getAttribute('aria-controls') || panel.getAttribute('data-for-table');
        return linked === grid.id && label.test(clean(button.innerText)) && isVisible(button);
      });
    if (controls.length !== 1) return fail('pager_ambiguous');
    const button = controls[0];
    const name = clean(button.getAttribute('aria-label') || button.innerText);
    if ((button.hasAttribute('role') && button.getAttribute('role') !== 'button') ||
        (button.hasAttribute('aria-controls') && button.getAttribute('aria-controls') !== grid.id) ||
        !label.test(name) || button.type !== 'button' || button.form || button.hasAttribute('form') ||
        button.closest('a,form,[contenteditable]:not([contenteditable=false]),[inert],[aria-hidden=true]') ||
        button.matches('[formaction],[popovertarget],[command],[aria-haspopup],[download],[formtarget]') ||
        button.querySelector('a,input,button,select,textarea,[role=button]')) return fail('pager_ambiguous');
    nextBtnEl = button;
    candidateCount = 1;
    nextButtonState = button.matches(':disabled,[aria-disabled=true],.disabled,.is-disabled') ? 'disabled' : 'enabled';
  } else if (nextStrategies.length) {
    const foundNext = locateByStrategies(document, nextStrategies);
    candidateCount = foundNext.length;
    if (foundNext.length === 1) {
      nextBtnEl = foundNext[0];
      const disabled = Boolean(
        nextBtnEl.disabled ||
        nextBtnEl.getAttribute('disabled') !== null ||
        nextBtnEl.getAttribute('aria-disabled') === 'true' ||
        (nextBtnEl.classList && (nextBtnEl.classList.contains('is-disabled') || nextBtnEl.classList.contains('disabled')))
      );
      nextButtonState = disabled ? 'disabled' : 'enabled';
    } else if (foundNext.length > 1) {
      nextButtonState = 'ambiguous';
    }
  }

  let pagerCurrent = null;
  let pagerPageCount = null;
  let pagerTotalRows = null;
  let pagerBusy = false;
  try {
    const tableScope = (tableRoot !== document && tableRoot.closest && tableRoot.closest('.el-table,.ant-table,[role="table"],[role="grid"]')) || tableRoot;
    pagerBusy = Boolean(
      tableScope?.getAttribute?.('aria-busy') === 'true' ||
      tableScope?.querySelector?.('.el-loading-mask,.ant-spin-spinning,[aria-busy="true"]')
    );
    const pagerRoot = nextBtnEl?.closest?.('nav,.el-pagination,.ant-pagination,[role="navigation"],.pagination,.pager') || null;
    if (pagerRoot) {
      const panel = pagerRoot.parentElement;
      const target = tableRoot.closest?.('table,[role="grid"],[role="table"]') || tableRoot;
      const linked = pagerRoot.getAttribute('data-for-table') || pagerRoot.getAttribute('aria-controls');
      const tables = [...panel.querySelectorAll('table,[role="grid"],[role="table"]')].filter(el => !skipFixedClone(el));
      const belongs = linked ? target.id && target.id === linked && document.getElementById(linked) === target
        : tables.length === 1 && tables[0] === target && !panel.querySelector('[role="list"]');
      if (!belongs) nextButtonState = 'ambiguous';
      else {
        const activeNodes = [...pagerRoot.querySelectorAll('.active,.ant-pagination-item-active,[aria-current="page"]')].filter(isVisible);
        const numbers = new Set(activeNodes.map(el => clean(el.innerText || el.textContent || '')));
        const pages = new Set();
        const totals = new Set();
        for (const el of pagerRoot.querySelectorAll('span,div,p,.el-pagination__total,.ant-pagination-total-text')) {
          if (!isVisible(el) || el.closest('button,a,[hidden],[aria-hidden="true"]')) continue;
          const text = clean(el.innerText || el.textContent || '');
          const page = text.match(/^(?:共\s*(\d+)\s*页|第\s*(\d+)\s*\/\s*(\d+)\s*页|Page\s+(\d+)\s+of\s+(\d+))(?:[,，\s]+(?:共\s*)?(\d+)\s*(?:条|records|items|results))?$/i);
          if (page) {
            if (page[2] || page[4]) numbers.add(page[2] || page[4]);
            pages.add(Number(page[1] || page[3] || page[5]));
            if (page[6]) totals.add(Number(page[6]));
          }
          const total = text.match(/^(?:共|Total)\s*(\d+|\d{1,3}(?:,\d{3})+)\s*(?:条(?:记录|数据)?|records|items|results)$/i);
          if (total) totals.add(Number(total[1].replaceAll(',', '')));
        }
        const current = [...numbers][0];
        if (numbers.size === 1 && /^[1-9]\d*$/.test(current) && Number.isSafeInteger(Number(current))) pagerCurrent = Number(current);
        if (pages.size === 1 && Number.isSafeInteger([...pages][0]) && [...pages][0] > 0) pagerPageCount = [...pages][0];
        if (totals.size === 1 && Number.isSafeInteger([...totals][0])) pagerTotalRows = [...totals][0];
        if (pages.size > 1 || totals.size > 1 || numbers.size > 1 ||
            (pagerPageCount !== null && pagerCurrent > pagerPageCount)) nextButtonState = 'ambiguous';
      }
    }
  } catch {
    nextButtonState = 'ambiguous';
  }

  let turn = null;
  if (readMode) {
    const nav = nextBtnEl.closest('nav,[role=navigation],.pagination,.pager');
    const query = nav?.getAttribute('data-query-id') || tableRoot.getAttribute('data-query-id');
    const total = pagerTotalRows;
    if (!guard?.valid() || !nav ||
        (nav.hasAttribute('data-for-table') && nav.getAttribute('data-for-table') !== grid.id) ||
        !query?.trim() || query.length > 256 ||
        [nav, tableRoot].some(node => node.hasAttribute('data-query-id') && node.getAttribute('data-query-id') !== query) ||
        !Number.isSafeInteger(pagerCurrent) || !Number.isSafeInteger(pagerPageCount) ||
        !Number.isSafeInteger(total) || nextButtonState === 'ambiguous' ||
        (nav.hasAttribute('aria-controls') && nav.getAttribute('aria-controls') !== grid.id)) return fail('pager_unverified');
    pagerBusy ||= Boolean(nav.closest('[aria-busy=true]') || nav.querySelector('[aria-busy=true]'));
    const panel = nav.parentElement;
    if (panel.querySelectorAll('table,[role="grid"],[role="table"]').length !== 1 || !panel.contains(grid) ||
        !guard.pagerId || panel.closest('[aria-busy=true]') || panel.matches('[aria-hidden=true]') ||
        grid.closest('[class*="virtual" i]') || grid.querySelector('[class*="virtual" i]') ||
        grid.querySelector('tbody input,tbody textarea,tbody select,tbody [contenteditable]')) return fail('scope_ambiguous');
    const filters = [...panel.querySelectorAll('input,select,textarea,[contenteditable=true],[aria-pressed],[aria-selected]')]
      .filter(item => !nav.contains(item))
      .map(item => [item.id, item.name, item.value, item.checked, item.getAttribute('aria-pressed'),
        item.getAttribute('aria-selected'), item.isContentEditable ? item.textContent : null]);
    const key = JSON.stringify([layout, query, location.href, readMode, pagerPageCount, total, filters,
      [...grid.querySelectorAll('th')].map(th => th.getAttribute('aria-sort'))]);
    const receipt = {
      scopeId: guard.pagerId(tableRoot, key),
      pagerId: guard.pagerId(nav, key),
      turnId: guard.pagerId(nextBtnEl, JSON.stringify([key, pagerCurrent, nextButtonState, rows, location.href])),
    };
    if (allowTurn && request.op === 'browser.turn_read_page') {
      if (request.turnId !== receipt.turnId || request.scopeId !== receipt.scopeId ||
          request.pagerId !== receipt.pagerId || pagerBusy || nextButtonState !== 'enabled' ||
          pagerCurrent >= pagerPageCount || rows.length >= total || duplicateKeysDetected ||
          (globalThis.__workpalMaskControl && globalThis.__workpalMaskControl !== 'none')) return fail('precondition_changed');
      const rect = nextBtnEl.getBoundingClientRect();
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      if (!hit || !nextBtnEl.contains(hit) || !guard.valid() || !nextBtnEl.isConnected ||
          guard.sentTurns.has(receipt.turnId)) return fail('precondition_changed');
      guard.sentTurns.add(receipt.turnId);
      HTMLElement.prototype.click.call(nextBtnEl);
      return { ok: true, status: 'turn_sent', turnId: receipt.turnId };
    }
    turn = receipt;
  }
  const queryRef = typeof location !== 'undefined'
    ? String((location.pathname || '') + (location.search || '') + (location.hash || '')) || null
    : null;

  return {
    ok: true,
    pageUrl: typeof location !== 'undefined' ? String(location.href || '') : '',
    rowCount: rows.length,
    ...(request.readPage ? { pageId: guard?.pageId?.(tableRoot, layout) } : {}),
    tableInstance,
    rows,
    duplicateKeysDetected,
    nextButtonState,
    ...(turn ? { turn } : {}),
    pager: {
      current: pagerCurrent,
      pageCount: pagerPageCount,
      totalRows: pagerTotalRows,
      nextState: nextButtonState,
      candidateCount,
      busy: pagerBusy,
      tableRef: tableInstance,
      queryRef,
    },
  };
}

async function execAutomationStepDom(request, scan) {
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
      if (m === globalThis.__workpalTrustedMask?.node || m === globalThis.__workpalOwnedHealOverlay) continue;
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
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))];
    }
    if (spec.by === 'css_safe') {
      if (!safeCss(spec.selector)) return [];
      try { return [...root.querySelectorAll(spec.selector)]; } catch { return []; }
    }
    if (spec.by === 'text') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : 'a,button,[role="button"],input,span,div';
      const val = clean(spec.value);
      if (!val) return [];
      return [...root.querySelectorAll(tag)].filter(el => {
        const txt = clean(el.innerText || el.textContent || '');
        return spec.match === 'contains' ? txt.includes(val) : txt === val;
      });
    }
    if (spec.by === 'role') {
      const nodes = [...root.querySelectorAll('a,button,input,textarea,select,[role],table,form,nav,div[role="dialog"]')];
      return nodes.filter(el => {
        if (inferRole(el) !== spec.role) return false;
        const actual = clean(el.getAttribute('aria-label') || el.innerText || el.title || '');
        return spec.exact === false ? actual.includes(spec.name) : actual === spec.name;
      });
    }
    if (spec.by === 'label') {
      const nodes = [...root.querySelectorAll('input,textarea,select,[role="textbox"],[role="combobox"]')];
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
  const locateByStrategies = (root, strategies, onlyVisible = true) =>
    selectStrategyMatches(strategies, s => locateOneStrategy(root, s).filter(el =>
      !skipFixedClone(el) && (onlyVisible ? isVisible(el) : el instanceof Element && el.isConnected)));

  // The scan index is a display hint only. Resolve the live key again after each await.
  const resolveScope = () => {
    if (request.guardRequired && !globalThis.__workpalAutomationGuard?.valid()) {
      return { ok: false, status: 'precondition_changed' };
    }
    if (request.unboundScope || (request.withinStrategies && !request.withinStrategies.length)) {
      return { ok: false, status: 'scope_missing' };
    }
    if (request.rowGuard) {
      const original = scan?.(request.rowGuard, true);
      if (!original?.ok) return { ok: false, status: original?.status || 'scope_missing' };
    }
    if (request.withinRow) return scan ? scan(request.withinRow, true) : { ok: false, status: 'scope_missing' };
    if (Array.isArray(request.withinStrategies) && request.withinStrategies.length) {
      const roots = locateByStrategies(document, request.withinStrategies, true, false);
      if (roots.length === 0) return { ok: false, status: 'scope_missing' };
      if (roots.length > 1) return { ok: false, status: 'scope_ambiguous', matchCount: roots.length };
      return { ok: true, root: roots[0] };
    }
    return { ok: true, root: document };
  };

  const op = request?.op;
  if (op === 'browser.turn_read_page') {
    if (!scan || !request.guardRequired || !request.turnId || request.dryRun !== false ||
        !request.readPage || !request.readPager || request.expectedOrigin !== location.origin) {
      return { ok: false, status: 'precondition_changed' };
    }
    return scan(request, false, true);
  }
  const allowedOps = new Set(['element_exists', 'browser.verify_candidate', 'browser.click', 'browser.fill', 'browser.select', 'browser.check', 'browser.wait_for', 'browser.download', 'data.extract_fields']);
  if (!allowedOps.has(op)) {
    return { ok: false, status: 'unsupported_op', durationMs: Date.now() - startedAt };
  }
  const maskInterrupt = (dispatched = false) => {
    const ctrl = String(globalThis.__workpalMaskControl || 'none');
    if (ctrl === 'none') return null;
    return {
      ok: false,
      status: 'mask_interrupted',
      maskControl: ctrl,
      observed: { dispatch: dispatched ? 'dispatched' : 'not_dispatched' },
      durationMs: Date.now() - startedAt,
    };
  };

  // 1. element_exists probe (zero side effects)
  if (op === 'element_exists') {
    const scope = resolveScope();
    if (!scope.ok && scope.status === 'scope_missing' && request.withinStrategies?.length && !request.rowGuard) {
      return { ok: true, status: 'applied', observed: { exists: false, matchCount: 0 } };
    }
    if (!scope.ok) return { ok: false, status: scope.status };
    const found = locateByStrategies(scope.root, request.strategies, request.visible !== false);
    if (found.length > 1 && (request.withinRow || request.withinStrategies)) return { ok: false, status: 'ambiguous' };
    const enabledOk = request.enabled ? found.every(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true') : true;
    return {
      ok: true,
      status: 'applied',
      observed: { exists: found.length > 0 && enabledOk, matchCount: found.length },
      durationMs: Date.now() - startedAt,
    };
  }

  // Strict element hidden check (Stagehand checkState-inspired): never treats read error or overlay occlusion as hidden.
  const isElementTrulyHidden = el => {
    if (!el || !el.isConnected) return true;
    try {
      let cur = el;
      for (let d = 0; cur && cur !== document.documentElement && d < 64; d++, cur = cur.parentElement) {
        if (cur.hidden === true) return true;
        if (typeof getComputedStyle === 'function') {
          const st = getComputedStyle(cur);
          if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return true;
        }
      }
      if (typeof el.getBoundingClientRect === 'function') {
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 && rect.height <= 0) return true;
      }
      return false;
    } catch {
      return null;
    }
  };

  // 2. browser.wait_for polling inside isolated world (max 30s)
  if (op === 'browser.wait_for') {
    const until = request.until || 'visible';
    const timeoutMs = Math.max(200, Math.min(30000, Number(request.timeoutMs) || 5000));
    const deadline = Date.now() + timeoutMs;
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const corrId = typeof request.actionCorrelationId === 'string' && request.actionCorrelationId
      ? request.actionCorrelationId
      : '';
    const guardGen = globalThis.__workpalAutomationGuard?.generation || 'noguard';
    const trackedKey = corrId ? `${guardGen}:${corrId}` : '';
    const trackedMap = globalThis.__workpalTrackedNodes instanceof Map ? globalThis.__workpalTrackedNodes : null;
    const trackedNode = trackedKey && trackedMap ? trackedMap.get(trackedKey) || null : null;
    if (corrId && !trackedNode) {
      return { ok: false, status: 'instance_unknown', observed: { state: 'unknown' }, durationMs: Date.now() - startedAt };
    }

    while (Date.now() <= deadline) {
      const masked = maskInterrupt(false);
      if (masked) return masked;
      activeModal = getTopActiveModal();
      const scope = resolveScope();
      // Lost parent/frame/row/guard scope MUST fail with unknown, never satisfy hidden/detached.
      if (!scope.ok) {
        return { ok: false, status: scope.status, observed: { state: 'unknown' }, durationMs: Date.now() - startedAt };
      }

      if (until === 'network_idle') {
        return {
          ok: false,
          status: 'network_idle_unverifiable',
          observed: { dispatch: 'not_dispatched', effect: 'read', state: 'unknown', matchCount: 0 },
          durationMs: Date.now() - startedAt,
        };
      }

      // If a correlated instance was tracked before the action, verify it directly even if its text/role changed.
      if (trackedNode && (until === 'hidden' || until === 'detached')) {
        if (!trackedNode.isConnected) {
          trackedMap?.delete(trackedKey);
          return { ok: true, status: 'applied', observed: { state: 'detached', matchCount: 0 }, durationMs: Date.now() - startedAt };
        }
        if (until === 'hidden') {
          const hid = isElementTrulyHidden(trackedNode);
          if (hid === true) {
            trackedMap?.delete(trackedKey);
            return { ok: true, status: 'applied', observed: { state: 'hidden', matchCount: 1 }, durationMs: Date.now() - startedAt };
          }
        }
        await sleep(150);
        continue;
      }

      const connected = locateByStrategies(scope.root, request.strategies, false, true);
      if (until === 'visible') {
        const visibleNodes = connected.filter(el => isVisible(el));
        if (visibleNodes.length >= 1) {
          return { ok: true, status: 'applied', observed: { state: 'visible', matchCount: visibleNodes.length }, durationMs: Date.now() - startedAt };
        }
      } else if (until === 'hidden') {
        if (connected.length === 0) {
          return { ok: true, status: 'applied', observed: { state: 'detached', matchCount: 0 }, durationMs: Date.now() - startedAt };
        }
        const statuses = connected.map(isElementTrulyHidden);
        if (statuses.every(s => s === true)) {
          return { ok: true, status: 'applied', observed: { state: 'hidden', matchCount: connected.length }, durationMs: Date.now() - startedAt };
        }
      } else if (until === 'detached') {
        if (connected.length === 0) {
          return { ok: true, status: 'applied', observed: { state: 'detached', matchCount: 0 }, durationMs: Date.now() - startedAt };
        }
      }
      await sleep(150);
    }
    if (trackedKey && trackedMap) trackedMap.delete(trackedKey);
    return { ok: false, status: 'timeout', observed: { state: 'unknown' }, durationMs: Date.now() - startedAt };
  }

  // 3. data.extract_fields (zero side effects, per-field explicit scope, strict key-set partition)
  if (op === 'data.extract_fields') {
    const stepScope = resolveScope();
    const fieldScopeCache = new Map();
    const resolveFieldScope = (fieldScope) => {
      if (!fieldScope || typeof fieldScope !== 'object') {
        return stepScope;
      }
      if (fieldScope.unboundScope) {
        return { ok: false, status: 'scope_missing' };
      }
      const cacheKey = JSON.stringify(fieldScope);
      if (fieldScopeCache.has(cacheKey)) {
        return fieldScopeCache.get(cacheKey);
      }
      let root = document;
      if (fieldScope.withinRow) {
        const rowRes = scan ? scan(fieldScope.withinRow, true) : { ok: false, status: 'scope_missing' };
        if (!rowRes || !rowRes.ok) {
          const miss = { ok: false, status: rowRes?.status || 'scope_missing' };
          fieldScopeCache.set(cacheKey, miss);
          return miss;
        }
        root = rowRes.root;
      }
      if (Array.isArray(fieldScope.withinStrategiesChain) && fieldScope.withinStrategiesChain.length) {
        for (const strats of fieldScope.withinStrategiesChain) {
          const roots = locateByStrategies(root, strats, true, false);
          if (roots.length === 0) {
            const miss = { ok: false, status: 'scope_missing' };
            fieldScopeCache.set(cacheKey, miss);
            return miss;
          }
          if (roots.length > 1) {
            const amb = { ok: false, status: 'scope_ambiguous', matchCount: roots.length };
            fieldScopeCache.set(cacheKey, amb);
            return amb;
          }
          root = roots[0];
        }
      } else if (Array.isArray(fieldScope.withinStrategies) && fieldScope.withinStrategies.length) {
        const roots = locateByStrategies(root, fieldScope.withinStrategies, true, false);
        if (roots.length === 0) {
          const miss = { ok: false, status: 'scope_missing' };
          fieldScopeCache.set(cacheKey, miss);
          return miss;
        }
        if (roots.length > 1) {
          const amb = { ok: false, status: 'scope_ambiguous', matchCount: roots.length };
          fieldScopeCache.set(cacheKey, amb);
          return amb;
        }
        root = roots[0];
      }
      const resolved = { ok: true, root };
      fieldScopeCache.set(cacheKey, resolved);
      return resolved;
    };

    const rawFields = Array.isArray(request.fields) ? request.fields : [];
    const hasPerFieldScopes = rawFields.some(f => f && f.scope && typeof f.scope === 'object');
    if (!stepScope.ok && (!hasPerFieldScopes || request.rowGuard || request.withinRow)) {
      return {
        ok: false,
        status: stepScope.status,
        observed: {
          dispatch: 'not_dispatched',
          effect: 'read',
          matchCount: stepScope.matchCount || 0,
          ...(request.actionCorrelationId ? { actionCorrelationId: request.actionCorrelationId } : {}),
        },
        durationMs: Date.now() - startedAt,
      };
    }

    // A failed row binding invalidates the entire read, even if another field is global.
    for (const field of rawFields) {
      if (!field?.scope?.withinRow) continue;
      const scope = resolveFieldScope(field.scope);
      if (!scope.ok) {
        return { ok: false, status: scope.status, observed: { dispatch: 'not_dispatched', effect: 'read' } };
      }
    }
    const extracted = {};
    const readTargets = {};
    const experienceFields = {};
    const missing = [];
    const missingReasons = {};
    for (const field of rawFields) {
      const fScope = resolveFieldScope(field.scope);
      if (!fScope.ok) {
        missing.push(field.alias);
        missingReasons[field.alias] = fScope.status === 'scope_ambiguous' ? 'scope_ambiguous' : 'scope_missing';
        continue;
      }
      const found = locateByStrategies(fScope.root, field.strategies, true);
      if (found.length === 0) {
        missing.push(field.alias);
        missingReasons[field.alias] = 'missing';
        continue;
      }
      if (found.length > 1) {
        missing.push(field.alias);
        missingReasons[field.alias] = 'ambiguous';
        continue;
      }
      const el = found[0];
      if (request.experienceProbe && field.extract === 'text') {
        const guard = globalThis.__workpalAutomationGuard;
        if (request.guardRequired && guard?.valid() && location.origin === request.expectedOrigin &&
            !location.hash && !location.search && !el.children.length && el.parentElement &&
            !el.closest('form,button,a,[contenteditable],[inert],[aria-hidden=true],[aria-busy=true],[role=button]') &&
            !el.matches('input,textarea,select,script,style') && isVisible(el)) {
          experienceFields[field.alias] = { tag: el.tagName, parent: el.parentElement.tagName,
            node: guard.pageId(el, 'experience-text') };
        }
      }
      if (field.scope?.withinRow?.readPage) {
        if (!globalThis.__workpalAutomationGuard?.pageId || !isVisible(el) || el.closest('[aria-busy=true],[aria-hidden=true]')) {
          missing.push(field.alias);
          missingReasons[field.alias] = 'missing';
          continue;
        }
        readTargets[field.alias] = globalThis.__workpalAutomationGuard.pageId(el, 'read-field');
      }
      if (field.extract === 'value') extracted[field.alias] = String(el.value ?? '');
      else if (field.extract === 'attr' && field.attrName) extracted[field.alias] = String(el.getAttribute(field.attrName) ?? '');
      else extracted[field.alias] = clean(el.innerText || el.textContent || '');
    }
    return {
      ok: true,
      status: 'applied',
      observed: {
        dispatch: 'not_dispatched',
        effect: 'read',
        extracted,
        ...(Object.keys(readTargets).length ? { readTargets } : {}),
        ...(request.experienceProbe ? { experience: { path: location.pathname, fields: experienceFields } } : {}),
        missing,
        missingReasons,
        ...(request.actionCorrelationId ? { actionCorrelationId: request.actionCorrelationId } : {}),
      },
      durationMs: Date.now() - startedAt,
    };
  }

  // 4. Mutating/interactive actions require strictly unique match (cardinality === 'one').
  // Support Playwright-style actionability auto-wait so SPA route/modal transitions settle cleanly.
  const actionWaitMs = request.dryRun && !request.preflight
    ? 0
    : Math.max(0, Math.min(10000, Number(request.actionWaitMs) || 0));
  const actionDeadline = Date.now() + actionWaitMs;
  const isDisabledTarget = node =>
    node.disabled || node.getAttribute?.('aria-disabled') === 'true' || node.closest?.('[inert]');
  const resolveEventTarget = target => {
    let clickNode = target;
    try {
      if (target?.classList && (target.classList.contains('el-submenu') || target.classList.contains('ant-menu-submenu'))) {
        const titleEl = target.querySelector(':scope > .el-submenu__title, :scope > .ant-menu-submenu-title');
        if (titleEl && isVisible(titleEl)) clickNode = titleEl;
      }
    } catch {}
    return clickNode;
  };
  const isTransientLoadingBlocker = node => {
    if (!(node instanceof Element)) return false;
    try {
      return Boolean(node.closest(
        '.el-loading-mask,.ant-spin-nested-loading > .ant-spin,.ant-spin-spinning,[aria-busy="true"],[role="progressbar"],[data-loading="true"],.loading-mask,.spinner-overlay',
      ));
    } catch { return false; }
  };
  // Multi-point fragment hit-test skipping ONLY the host-registered trusted execution mask backdrop (G1-16/17, G2-18).
  const probeClickableHitTest = target => {
    const elNode = resolveEventTarget(target);
    if (!elNode || !elNode.isConnected) return { reachable: false, reason: 'not_connected' };
    const rootNode = typeof elNode.getRootNode === 'function' ? elNode.getRootNode() : document;
    if (typeof rootNode?.elementsFromPoint !== 'function' && typeof rootNode?.elementFromPoint !== 'function') {
      return { reachable: false, reason: 'occlusion_unverifiable' };
    }
    const labels = Array.from(elNode.labels || []);
    const reaches = hit => {
      if (!hit) return false;
      for (let n = hit; n;) {
        if (n === elNode || n === target) return true;
        n = n.parentNode || n.host || null;
      }
      return labels.some(l => l === hit || l.contains(hit));
    };
    let bounds;
    try { bounds = elNode.getBoundingClientRect(); } catch { return { reachable: false, reason: 'measure_failed' }; }
    if (!bounds || !(bounds.width > 0 && bounds.height > 0)) {
      return { reachable: false, reason: 'zero_bounds' };
    }
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;
    let clipLeft = 0;
    let clipTop = 0;
    let clipRight = vw;
    let clipBottom = vh;
    let anc = elNode.parentElement;
    for (let d = 0; anc && anc !== document.documentElement && d < 16; d++, anc = anc.parentElement) {
      try {
        const st = getComputedStyle(anc);
        if (/(?:auto|scroll|hidden|clip)/.test(`${st.overflowX} ${st.overflowY}`)) {
          const ar = anc.getBoundingClientRect();
          clipLeft = Math.max(clipLeft, ar.left);
          clipTop = Math.max(clipTop, ar.top);
          clipRight = Math.min(clipRight, ar.right);
          clipBottom = Math.min(clipBottom, ar.bottom);
        }
      } catch {}
    }
    const rawRects = typeof elNode.getClientRects === 'function' ? Array.from(elNode.getClientRects()) : [bounds];
    const validFragments = rawRects.filter(r => r && r.width > 0 && r.height > 0);
    const fragments = validFragments.length ? validFragments : [bounds];
    const clippedFragments = [];
    for (const f of fragments) {
      const l = Math.max(f.left, clipLeft);
      const t = Math.max(f.top, clipTop);
      const r = Math.min(f.right, clipRight);
      const b = Math.min(f.bottom, clipBottom);
      if (r - l >= 1 && b - t >= 1) {
        clippedFragments.push({ left: l, top: t, width: r - l, height: b - t });
      }
    }
    if (!clippedFragments.length) {
      return { reachable: false, reason: 'clipped_or_offscreen' };
    }
    const trustedMask = globalThis.__workpalTrustedMask;
    const activeGen = globalThis.__workpalAutomationGuard?.generation ? String(globalThis.__workpalAutomationGuard.generation) : '';
    const isTrustedMaskBackdrop = hit => {
      if (!hit || !trustedMask || hit !== trustedMask.node) return false;
      if (activeGen && trustedMask.generation && trustedMask.generation !== activeGen) return false;
      return true;
    };
    const offsets = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75]];
    let sawLoading = false;
    let sawUnverifiable = false;
    for (const rect of clippedFragments) {
      for (const [fx, fy] of offsets) {
        const x = rect.left + rect.width * fx;
        const y = rect.top + rect.height * fy;
        if (typeof rootNode.elementsFromPoint === 'function') {
          const stack = rootNode.elementsFromPoint(x, y) || [];
          let blocker = null;
          for (const hit of stack) {
            if (isTrustedMaskBackdrop(hit)) continue;
            blocker = hit;
            break;
          }
          if (reaches(blocker)) {
            return { reachable: true, reason: 'reachable', point: { x, y } };
          }
          if (blocker && isTransientLoadingBlocker(blocker)) sawLoading = true;
        } else {
          const hit = rootNode.elementFromPoint(x, y);
          if (reaches(hit)) return { reachable: true, reason: 'reachable', point: { x, y } };
          if (isTrustedMaskBackdrop(hit)) sawUnverifiable = true;
          else if (hit && isTransientLoadingBlocker(hit)) sawLoading = true;
        }
      }
    }
    if (sawUnverifiable) return { reachable: false, reason: 'occlusion_unverifiable' };
    if (sawLoading) return { reachable: false, reason: 'occluded_loading' };
    return { reachable: false, reason: 'occluded' };
  };
  // 3b. Read-only live candidate re-verification before confirming a heal ticket (G2-07, zero dispatch)
  if (op === 'browser.verify_candidate') {
    const scope = resolveScope();
    if (!scope.ok) {
      return { ok: false, status: scope.status, observed: { dispatch: 'not_dispatched', matchCount: 0 }, durationMs: Date.now() - startedAt };
    }
    const requireInteractive = request.targetKind !== 'extract';
    const found = locateByStrategies(scope.root, request.strategies, false, !requireInteractive);
    if (found.length === 0) {
      return { ok: false, status: 'not_found', observed: { dispatch: 'not_dispatched', matchCount: 0 }, durationMs: Date.now() - startedAt };
    }
    if (found.length > 1) {
      return { ok: false, status: 'ambiguous', observed: { dispatch: 'not_dispatched', matchCount: found.length }, durationMs: Date.now() - startedAt };
    }
    const target = found[0];
    if (!isVisible(target)) {
      return { ok: false, status: 'not_found', observed: { dispatch: 'not_dispatched', matchCount: 0 }, durationMs: Date.now() - startedAt };
    }
    if (requireInteractive) {
      if (isDisabledTarget(target)) {
        return { ok: false, status: 'disabled', observed: { dispatch: 'not_dispatched', matchCount: 1 }, durationMs: Date.now() - startedAt };
      }
      const hit = probeClickableHitTest(resolveEventTarget(target));
      if (!hit.reachable) {
        return {
          ok: false,
          status: hit.reason === 'occluded_loading' ? 'occluded' : (hit.reason || 'occluded'),
          observed: { dispatch: 'not_dispatched', matchCount: 1, hitReason: hit.reason },
          durationMs: Date.now() - startedAt,
        };
      }
    }
    return {
      ok: true,
      status: 'verified',
      observed: {
        dispatch: 'not_dispatched',
        matchCount: 1,
        tag: String(target.tagName || '').toLowerCase(),
        role: String(target.getAttribute?.('role') || '').toLowerCase(),
      },
      durationMs: Date.now() - startedAt,
    };
  }

  const needsHitCheck = !request.dryRun && !request.preflight && ['browser.click', 'browser.download', 'browser.check'].includes(op);

  let scope = resolveScope();
  let found = scope.ok ? locateByStrategies(scope.root, request.strategies, true) : [];
  while (actionWaitMs > 0 && Date.now() < actionDeadline) {
    const masked = maskInterrupt(false);
    if (masked) return masked;
    if (!scope.ok && (request.withinRow || request.withinStrategies || request.rowGuard ||
        scope.status === 'precondition_changed')) break;
    if (scope.ok && found.length === 1 && !isDisabledTarget(found[0])) {
      if (!needsHitCheck) break;
      const hitCheck = probeClickableHitTest(found[0]);
      if (hitCheck.reachable || hitCheck.reason !== 'occluded_loading') break;
    }
    await new Promise(r => setTimeout(r, 120));
    const maskedAfter = maskInterrupt(false);
    if (maskedAfter) return maskedAfter;
    activeModal = getTopActiveModal();
    scope = resolveScope();
    found = scope.ok ? locateByStrategies(scope.root, request.strategies, true) : [];
  }
  const maskedBeforeDispatch = maskInterrupt(false);
  if (maskedBeforeDispatch) return maskedBeforeDispatch;
  if (!scope.ok) {
    return { ok: false, status: scope.status, observed: { dispatch: 'not_dispatched', matchCount: scope.matchCount || 0 }, durationMs: Date.now() - startedAt };
  }
  if (found.length === 0) {
    return { ok: false, status: 'not_found', observed: { dispatch: 'not_dispatched', matchCount: 0 }, durationMs: Date.now() - startedAt };
  }
  if (found.length > 1) {
    return { ok: false, status: 'ambiguous', observed: { dispatch: 'not_dispatched', matchCount: found.length }, durationMs: Date.now() - startedAt };
  }
  const el = found[0];
  const fieldAction = ['browser.fill', 'browser.select', 'browser.check'].includes(op);
  const purchase = request.purchase;
  const purchaseForm = () => {
    const form = el.form;
    if (!request.guardRequired || !globalThis.__workpalAutomationGuard?.valid() ||
        location.origin !== request.expectedOrigin || location.pathname !== purchase.path ||
        location.search || location.hash || !form || form.id !== 'purchase' ||
        form.dataset.organization !== purchase.organization || form.dataset.currency !== 'CNY' ||
        form.dataset.principal !== purchase.principal || form.dataset.grant !== purchase.grant ||
        form.closest('[data-autosave],[data-auto-save]') ||
        form.querySelector('[data-autosave],[data-auto-save],[aria-busy=true]')) return null;
    const controls = ['#order', '#amount', '#submitOrder', 'input[name="operation_id"]'];
    if (controls.some(selector => document.querySelectorAll(selector).length !== 1 ||
        document.querySelector(selector).form !== form)) return null;
    const hidden = form.querySelector('input[name="operation_id"]');
    const button = form.querySelector('#submitOrder');
    if (!hidden || hidden.type !== 'hidden' || hidden.value || hidden.disabled || !button ||
        button.tagName !== 'BUTTON' || button.type !== 'button' || button.disabled ||
        form.elements.length !== 4 || form.querySelectorAll('input[type=text],input:not([type])').length !== 2 ||
        (op === 'browser.click' ? el !== button : op !== 'browser.fill' || !['order','amount'].includes(el.id))) return null;
    return hidden;
  };
  if (purchase && !purchaseForm()) {
    return { ok: false, status: 'purchase_unverified', observed: { dispatch: 'not_dispatched' } };
  }
  if (request.dryRun && !request.preflight) {
    return { ok: true, status: 'dry_run_matched', observed: { dispatch: 'not_dispatched', matchCount: 1 }, durationMs: Date.now() - startedAt };
  }

  if (!request.preflight) {
    try { el.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch {}
  }

  const stillBound = () => {
    if ((globalThis.__workpalMaskControl || 'none') !== 'none') return false;
    activeModal = getTopActiveModal();
    const live = resolveScope();
    if (!live.ok || live.root !== scope.root) return false;
    const matches = locateByStrategies(live.root, request.strategies, true);
    return matches.length === 1 && matches[0] === el;
  };
  const maskedBeforeBound = maskInterrupt(false);
  if (maskedBeforeBound) return maskedBeforeBound;
  if (!stillBound()) return { ok: false, status: 'precondition_changed', observed: { dispatch: 'not_dispatched' } };
  if (isDisabledTarget(el)) return { ok: false, status: 'disabled', observed: { dispatch: 'not_dispatched', matchCount: 1 } };
  if (needsHitCheck) {
    const finalHit = probeClickableHitTest(el);
    if (!finalHit.reachable) {
      return {
        ok: false,
        status: finalHit.reason === 'clipped_or_offscreen' ? 'clipped_or_offscreen' : 'occluded',
        observed: { dispatch: 'not_dispatched', matchCount: 1, occlusionReason: finalHit.reason },
        durationMs: Date.now() - startedAt,
      };
    }
  }

  const fields = globalThis.__workpalAutomationGuard?.fields;
  const formRoot = node => node.form || node.closest('form,[role=form],[role=dialog],dialog,[data-form-id]') ||
    (request.withinRow || request.withinStrategies ? scope.root : null);
  const formIdentity = root => root && JSON.stringify([
    root.id, root.getAttribute('data-record-id'), root.getAttribute('data-business-id'), root.getAttribute('data-form-id'), root.getAttribute('data-version'),
    [...root.querySelectorAll('input[type=hidden],[data-record-id],[data-business-id]')].map(item =>
      [item.name, item.value, item.getAttribute('data-record-id'), item.getAttribute('data-business-id')]),
  ]);
  const dependenciesValid = (root, changing = null) => {
    if (!fields) return !request.requiredFields?.length;
    const required = request.requiredFields || [];
    if (required.length !== fields.size || new Set(required).size !== required.length ||
        required.some(id => !fields.has(id))) return false;
    for (const field of fields.values()) {
      if (field === changing) continue;
      if (!root || field.root !== root || (field.check ? field.check() !== true : !field.ready())) return false;
    }
    return true;
  };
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
      if (!stillBound()) throw Error('precondition_changed');
      clickNode.dispatchEvent(new Ev(type, opts));
    }
  };

  if (op === 'browser.click') {
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') {
      return { ok: false, status: 'disabled', observed: { matchCount: 1 }, durationMs: Date.now() - startedAt };
    }
    if (typeof request.actionCorrelationId === 'string' && request.actionCorrelationId && Array.isArray(request.trackContainerStrategies) && request.trackContainerStrategies.length) {
      const trackedTargets = locateByStrategies(document, request.trackContainerStrategies, true, true);
      if (trackedTargets.length === 1) {
        if (!(globalThis.__workpalTrackedNodes instanceof Map)) {
          globalThis.__workpalTrackedNodes = new Map();
        }
        const guardGen = globalThis.__workpalAutomationGuard?.generation || 'noguard';
        const tKey = `${guardGen}:${request.actionCorrelationId}`;
        if (globalThis.__workpalTrackedNodes.size >= 16) {
          const oldest = globalThis.__workpalTrackedNodes.keys().next().value;
          if (oldest !== undefined) globalThis.__workpalTrackedNodes.delete(oldest);
        }
        globalThis.__workpalTrackedNodes.set(tKey, trackedTargets[0]);
      }
    }
    if (fields?.size || request.requiredFields?.length) {
      const root = formRoot(el);
      if (!dependenciesValid(root) || [...fields.values()].some(field => !field.check) ||
          root.querySelector('[aria-invalid=true],[aria-busy=true],:invalid') || !stillBound()) {
        return { ok: false, status: 'field_dependency_changed', observed: { dispatch: 'not_dispatched' } };
      }
    }
    if (purchase) {
      const hidden = purchaseForm();
      if (!hidden || !/^[a-f0-9]{32}$/.test(purchase.operation) || request.requiredFields?.length !== 2 ||
          !request.consumeFields || !stillBound()) {
        return { ok: false, status: 'purchase_unverified', observed: { dispatch: 'not_dispatched' } };
      }
      hidden.value = purchase.operation;
      if (hidden.value !== purchase.operation) {
        return { ok: false, status: 'purchase_unverified', observed: { dispatch: 'not_dispatched' } };
      }
    }
    dispatchClick(el);
    if (request.consumeFields) fields?.clear();
    const observed = { matchCount: 1, dispatch: 'dispatched' };
    if (request.requiredFields?.length) observed.fieldsVerified = true;
    if (purchase) observed.purchaseOperation = purchase.operation;
    return { ok: true, status: 'applied', observed, durationMs: Date.now() - startedAt };
  }

  if (fieldAction) {
    // Only the host supplies local-only contracts. A page attribute cannot grant permission.
    const rule = request.fieldRule;
    const id = request.fieldId;
    const result = (verification, reason, dispatched = false) => ({
      ok: verification === 'confirmed',
      status: verification === 'confirmed' ? 'applied' : 'field_unverified',
      observed: { verification, reason, dispatch: dispatched ? 'dispatched' : 'not_dispatched' },
    });
    const unknown = reason => result('inconclusive', reason);
    const mayPersist = () => el.closest('[data-autosave]:not([data-autosave="false"]),[data-auto-save]:not([data-auto-save="false"])');
    const authorizedAutosave = Boolean(
      rule?.effect === 'autosave' && rule?.autosaveAuthorized === true && request.autosaveTracked === true,
    );
    if (!fields || typeof id !== 'string' || !id || (rule?.effect !== 'local' && !authorizedAutosave) ||
        (!authorizedAutosave && mayPersist())) {
      return unknown('FIELD_EFFECT_UNKNOWN');
    }
    const root = formRoot(el);
    const modal = activeModal?.wrapper;
    const identity = formIdentity(root);
    const bound = () => stillBound() && (!purchase || Boolean(purchaseForm())) &&
      activeModal?.wrapper === modal && (authorizedAutosave || !mayPersist()) &&
      !isDisabledTarget(el) && formRoot(el) === root &&
      formIdentity(root) === identity && !el.matches(':disabled,[readonly],[aria-readonly=true]');
    if (!root || !bound() || !dependenciesValid(root)) return unknown('FIELD_CONTEXT_CHANGED');

    if (op !== 'browser.check' && !['string', 'number'].includes(typeof request.value)) return unknown('FIELD_INPUT_MISSING');
    if (el.required && op !== 'browser.check' && request.value === '') return unknown('FIELD_INPUT_MISSING');
    const expected = String(request.value);
    if (op === 'browser.fill' && (
      (el.required && !expected) || (el.maxLength >= 0 && expected.length > el.maxLength) ||
      (el.minLength > 0 && expected && expected.length < el.minLength)
    )) return unknown('FIELD_INPUT_INVALID');
    const tag = el.tagName;
    const optionLabel = opt => clean(opt.label ?? opt.innerText ?? opt.textContent);
    const byCode = rule.optionBy === 'value';
    if (op === 'browser.select' && request.selectMode &&
        request.selectMode !== (tag === 'SELECT' ? 'native' : 'custom')) return unknown('OPTION_UNRESOLVED');
    const findOption = options => {
      const hits = options.filter(item => {
        const value = item.tagName === 'OPTION' ? item.value : item.getAttribute('data-value');
        return byCode ? value === expected : optionLabel(item) === expected;
      });
      if (hits.length !== 1) return null;
      const hit = hits[0];
      const code = hit.tagName === 'OPTION' ? hit.value : hit.getAttribute('data-value');
      if (!code || !optionLabel(hit) || hit.closest('optgroup:disabled,[aria-disabled=true]') ||
          options.filter(o => (o.tagName === 'OPTION' ? o.value : o.getAttribute('data-value')) === code).length !== 1 ||
          hit.matches(':disabled,[aria-disabled=true],.is-disabled,.ant-select-item-option-disabled') ||
          (!byCode && options.filter(o => optionLabel(o) === optionLabel(hit)).length > 1)) return null;
      return hit;
    };
    const snapshot = () => JSON.stringify([el.name, el.type, el.getAttribute('aria-label'), el.value, el.checked, el.indeterminate, el.getAttribute('aria-checked'),
      el.getAttribute('data-value'), el.getAttribute('aria-controls'), el.selectedIndex,
      el.selectedOptions?.[0]?.label, el.isContentEditable ? el.innerText : null,
      el.options && Array.from(el.options, opt => [opt.value, opt.label, opt.matches(':disabled')])]);
    let verify;
    let apply;
    const change = () => el.dispatchEvent(new Event('change', { bubbles: true }));
    const selectPopup = tag !== 'SELECT' && op === 'browser.select';
    if (rule.optionBy && !['value', 'label'].includes(rule.optionBy)) return unknown('OPTION_UNRESOLVED');
    if (op === 'browser.fill') {
      if (!(el instanceof HTMLTextAreaElement || (el instanceof HTMLInputElement &&
          ['text', 'email', 'tel', 'search', 'url', 'number', 'date', 'time', 'datetime-local'].includes(el.type)))) {
        return unknown('FIELD_UNSUPPORTED');
      }
      if (el.type === 'datetime-local' && !rule.timeZone) return unknown('FORMAT_UNKNOWN');
      if (['date', 'time', 'datetime-local'].includes(el.type)) {
        const probe = document.createElement('input');
        probe.type = el.type;
        probe.value = expected;
        if (probe.value !== expected) return unknown('FORMAT_UNKNOWN');
      }
      const normalize = value => {
        if (rule.format !== 'decimal') return value;
        const scale = rule.scale;
        if (!Number.isInteger(scale) || scale < 0 || scale > 12 || typeof rule.unit !== 'string' || !rule.unit ||
            rule.locale !== 'en-US' || !/^-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?$/.test(value)) return null;
        const [whole, fraction = ''] = value.replaceAll(',', '').split('.');
        if (fraction.length > scale) return null;
        return whole + '.' + fraction.padEnd(scale, '0');
      };
      if (el.maxLength >= 0 && expected.length > el.maxLength) return unknown('FIELD_INPUT_INVALID');
      const target = normalize(expected);
      if (target === null || (rule.format && !['text', 'decimal'].includes(rule.format))) return unknown('FORMAT_UNKNOWN');
      verify = () => {
        if (el.type === 'password' || el.hasAttribute('data-masked') ||
            /[*•●]{2,}/.test(el.value)) return null;
        return normalize(el.value) === target;
      };
      apply = () => {
        const proto = tag === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, expected);
        el.dispatchEvent(new Event('input', { bubbles: true }));
        if (bound()) change();
      };
    } else if (op === 'browser.check') {
      const native = tag === 'INPUT' && ['checkbox', 'radio'].includes(el.type);
      const desired = request.checked;
      if (typeof desired !== 'boolean' || (!native && !el.matches('[role=checkbox],[role=switch]')) ||
          (el.type === 'radio' && !desired)) return unknown('CHECK_UNSUPPORTED');
      verify = () => {
        if (native) return el.indeterminate ? null : el.checked === desired;
        const state = el.getAttribute('aria-checked');
        return ['true', 'false'].includes(state) ? state === String(desired) : null;
      };
      if (verify() === null) return unknown('CHECK_MIXED');
      apply = () => {
        const guard = globalThis.__workpalAutomationGuard;
        guard.activating = el;
        try { dispatchClick(el); } finally { guard.activating = null; }
      };
    } else if (!selectPopup) {
      if (el.multiple || el.matches('[aria-busy=true]') || !el.options.length || el.options.length > 5000) {
        return unknown('OPTIONS_INCOMPLETE');
      }
      const option = findOption([...el.options]);
      if (!option) return unknown('OPTION_UNRESOLVED');
      if (rule.optionBy === 'label' && clean(expected) !== expected) return unknown('OPTION_UNRESOLVED');
      const code = option.value;
      const label = optionLabel(option);
      if (rule.label && label !== rule.label) return unknown('OPTION_CONFLICT');
      verify = () => {
        const current = findOption([...el.options]);
        return !el.multiple && !el.matches('[aria-busy=true]') && !!current && current.selected && current.value === code && optionLabel(current) === label && el.value === code;
      };
      apply = () => {
        if (!bound() || option !== findOption([...el.options]) || option.value !== code || optionLabel(option) !== label) return;
        el.value = code;
        change();
      };
    } else {
      const ownedList = () => {
        const controls = el.getAttribute('aria-controls');
        const owns = el.getAttribute('aria-owns');
        if (controls && owns && controls !== owns) return null;
        const id = controls || owns;
        return id && id.length <= 128 && !/\s/.test(id) ? id : null;
      };
      const listId = ownedList();
      if (el.getAttribute('role') !== 'combobox' || (el.tagName === 'BUTTON' && el.type !== 'button')) {
        return unknown('OPTION_UNBOUND');
      }
      if (!listId || !byCode || !expected || !el.hasAttribute('data-value') ||
          el.getAttribute('aria-expanded') !== 'false') return unknown('OPTION_UNBOUND');
      const label = () => clean(el.tagName === 'INPUT' ? el.value : el.innerText);
      let chosen = rule.label || null;
      if (el.getAttribute('data-value') === expected && (!chosen || label() !== chosen)) {
        return unknown('OPTION_READBACK_REQUIRED');
      }
      verify = () => ownedList() === listId && !!chosen && el.getAttribute('data-value') === expected && label() === chosen &&
        el.getAttribute('aria-expanded') === 'false';
      apply = async () => {
        const previous = document.getElementById(listId);
        if (ownedList() !== listId || (previous && isVisible(previous)) ||
            !probeClickableHitTest(el).reachable || !bound()) return;
        dispatchClick(el);
        const deadline = Date.now() + 900;
        do {
          await new Promise(resolve => setTimeout(resolve, 50));
          if ((globalThis.__workpalMaskControl || 'none') !== 'none') return;
          if (!bound() || !dependenciesValid(root, plan)) return;
          if (el.getAttribute('aria-expanded') !== 'true') continue;
          if (ownedList() !== listId) return;
          const list = document.getElementById(listId);
          if (!list || !isVisible(list) || !list.matches('[role=listbox]') || list.matches('[aria-busy=true],[aria-multiselectable=true]')) continue;
          if (list.querySelector('[aria-busy=true]') || list.querySelector('[aria-setsize="-1"]')) continue;
          if (document.querySelectorAll('#' + CSS.escape(listId)).length !== 1) return;
          const options = [...list.querySelectorAll('[role=option],.el-select-dropdown__item,.ant-select-item-option')];
          if (!options.length || options.length > 5000 || options.some(opt =>
            opt.hasAttribute('aria-setsize') && Number(opt.getAttribute('aria-setsize')) !== options.length)) continue;
          const option = findOption(options);
          if (!option || !isVisible(option)) continue;
          const text = optionLabel(option);
          if (!text || (chosen && chosen !== text)) return;
          const hit = probeClickableHitTest(option);
          if (!hit.reachable || !bound() || !dependenciesValid(root, plan) ||
              ownedList() !== listId || document.getElementById(listId) !== list ||
              !list.contains(option) || el.getAttribute('aria-expanded') !== 'true' ||
              list.matches('[aria-busy=true],[aria-multiselectable=true]') || list.querySelector('[aria-busy=true]') ||
              findOption([...list.querySelectorAll('[role=option],.el-select-dropdown__item,.ant-select-item-option')]) !== option ||
              optionLabel(option) !== text) return;
          chosen = text;
          dispatchClick(option);
          return;
        } while (Date.now() < deadline);
      };
    }

    if (request.preflight) {
      if (request.verifyOnly && verify() !== true) return unknown('FIELD_READBACK_REQUIRED');
      if (op === 'browser.fill' && tag === 'INPUT' && ['date', 'time', 'datetime-local', 'number'].includes(el.type)) {
        const preview = el.cloneNode(false);
        preview.value = expected;
        if (preview.value !== expected || preview.validity?.valid === false ||
            (el.type === 'datetime-local' && !rule.timeZone)) return unknown('FIELD_INPUT_INVALID');
      }
      if (!request.dryRun) return unknown('FIELD_CONTEXT_CHANGED');
      if (fields.has(id) || [...fields.values()].some(field => field.el === el || field.root !== root)) {
        return unknown('FIELD_CONTEXT_CHANGED');
      }
      const old = snapshot();
      const preview = () => bound() && snapshot() === old;
      fields.set(id, { root, el, ready: preview });
      return { ok: true, status: 'field_ready', observed: { dispatch: 'not_dispatched' } };
    }
    if (request.dryRun) return unknown('FIELD_CONTEXT_CHANGED');
    const plan = fields.get(id);
    if (plan?.el !== el || plan.root !== root || !plan.ready?.()) return unknown('FIELD_PREVIEW_CHANGED');
    const dispatched = verify() !== true;
    if (request.verifyOnly && dispatched) return unknown('FIELD_READBACK_REQUIRED');
    if (dispatched) {
      try { await apply(); } catch { return result('inconclusive', 'FIELD_CONTEXT_CHANGED', true); }
    }
    const check = () => {
      if (!bound() || el.closest('[aria-busy=true]') || el.getAttribute('aria-invalid') === 'true' ||
          el.validity?.valid === false) return false;
      return verify();
    };
    // One event sequence only. Let reactive handlers settle, then check once more at the submit boundary.
    const settleMs = Math.min(3000, Math.max(160, Number(rule.settleMs) || 160));
    const deadline = Date.now() + Math.max(800, settleMs + 500);
    let since = 0;
    do {
      await new Promise(resolve => setTimeout(resolve, 40));
      const maskedDuringSettle = maskInterrupt(dispatched);
      if (maskedDuringSettle) return maskedDuringSettle;
      if (!bound()) return result('inconclusive', 'FIELD_CONTEXT_CHANGED', dispatched);
      const match = check();
      if (match !== true) since = 0;
      else if (!since) since = Date.now();
      if (match === true && Date.now() - since >= settleMs) {
        if (fields.get(id) !== plan || !dependenciesValid(root, plan)) return result('inconclusive', 'FIELD_CONTEXT_CHANGED', dispatched);
        if (authorizedAutosave) {
          fields.clear();
        } else {
          fields.set(id, { root, el, check });
        }
        return result('confirmed', 'FIELD_MATCHED', dispatched);
      }
    } while (Date.now() < deadline);
    return result(check() === false ? 'contradicted' : 'inconclusive', 'FIELD_NOT_VERIFIED', dispatched);
  }

  if (op === 'browser.download') {
    if ((fields?.size || request.requiredFields?.length) && !dependenciesValid(formRoot(el))) {
      return { ok: false, status: 'field_dependency_changed' };
    }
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

function observeCandidatesDom(request, scan) {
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
      if (m === globalThis.__workpalTrustedMask?.node || m === globalThis.__workpalOwnedHealOverlay) continue;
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
    if (spec.by === 'attr' && /^(data-[a-z0-9_-]{1,40}|name|type|title|aria-label|placeholder)$/.test(spec.name)) {
      return [...root.querySelectorAll('[' + spec.name + '="' + CSS.escape(String(spec.value || '')) + '"]')];
    }
    if (spec.by === 'css_safe' && safeCss(spec.selector)) {
      try { return [...root.querySelectorAll(spec.selector)]; } catch { return []; }
    }
    if (spec.by === 'class_tokens') {
      const tag = /^[a-z][a-z0-9_-]{0,23}$/i.test(spec.tag || '') ? spec.tag : '*';
      const tokens = Array.isArray(spec.tokens) ? spec.tokens.filter(t => /^[A-Za-z_-][A-Za-z0-9_-]{0,47}$/.test(t)) : [];
      if (!tokens.length) return [];
      return [...root.querySelectorAll(tag + tokens.map(t => '.' + CSS.escape(t)).join(''))];
    }
    return [];
  };
  const locateFirst = (root, strategies) =>
    selectStrategyMatches(strategies, s => locateOne(root, s).filter(isVisible));

  let scopeRoot = document;
  if (request?.rowGuard || request?.unboundScope || (request?.withinStrategies && !request.withinStrategies.length)) {
    return { ok: false, status: 'scope_missing', candidates: [] };
  }
  if (request?.withinRow) {
    if (!scan) return { ok: false, status: 'scope_missing', candidates: [] };
    const scope = scan(request.withinRow, true);
    if (!scope.ok) return { ok: false, status: scope.status, candidates: [] };
    scopeRoot = scope.root;
  } else if (Array.isArray(request?.withinStrategies) && request.withinStrategies.length) {
    const roots = locateFirst(document, request.withinStrategies);
    if (roots.length !== 1) return { ok: false, status: roots.length ? 'scope_ambiguous' : 'scope_missing', candidates: [] };
    scopeRoot = roots[0];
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

  const isTrustedHostMask = (node) => {
    const trusted = globalThis.__workpalTrustedMask;
    if (!trusted || !trusted.node) return false;
    const guardGen = globalThis.__workpalAutomationGuard?.generation || '';
    if (trusted.generation && guardGen && trusted.generation !== guardGen) return false;
    return node === trusted.node || (typeof trusted.node.contains === 'function' && trusted.node.contains(node));
  };
  const isCandidateOccluded = (el) => {
    if (typeof document.elementsFromPoint !== 'function') return true;
    let rect;
    try { rect = el.getBoundingClientRect(); } catch { return true; }
    if (!rect || rect.width <= 0 || rect.height <= 0) return true;
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    if (cx < 0 || cy < 0) return true;
    let stack = [];
    try { stack = document.elementsFromPoint(cx, cy) || []; } catch { return true; }
    if (!Array.isArray(stack) || !stack.length) return true;
    for (const top of stack) {
      if (!top) continue;
      if (isTrustedHostMask(top)) continue;
      if (top === el || (typeof el.contains === 'function' && el.contains(top)) || (typeof top.contains === 'function' && top.contains(el))) {
        return false;
      }
      return true;
    }
    return false;
  };
  const isCandidateDisabled = (el) => Boolean(
    el.disabled || el.getAttribute?.('aria-disabled') === 'true' || el.classList?.contains?.('is-disabled')
  );
  const isExtractMode = request?.targetKind === 'extract';
  const hasExplicitScope = Boolean(request?.withinRow || (Array.isArray(request?.withinStrategies) && request.withinStrategies.length));
  const selector = isExtractMode
    ? (hasExplicitScope
      ? '[data-testid],[data-test],[data-field],td,th,span[id],div[id],dd,p,button,a'
      : '[data-testid],[data-test],[data-field],button,a,input,textarea,select,[role="button"],[role="link"]')
    : 'button,a,input,textarea,select,[role="button"],[role="link"],[role="menuitem"],[role="tab"],[data-testid],[data-test],[data-action]';
  const pool = scopeRoot.querySelectorAll(selector);
  if (pool.length > 400) return { ok: false, status: 'scan_incomplete', candidates: [] };
  const rawNodes = [...pool].filter(el => {
    if (!isVisible(el)) return false;
    if (!isExtractMode && isCandidateDisabled(el)) return false;
    if (!isExtractMode && isCandidateOccluded(el)) return false;
    return true;
  });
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
    const identity = testAttributes(el);
    if (!identity) continue;
    const { testId, dataTest } = identity;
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
    if (testId || dataTest) score += 5;
    if (score === 0 && rawNodes.length <= 12) score = 1;
    if (score <= 0) continue;

    const strategies = [];
    if (testId) strategies.push({ by: 'test_id', value: testId });
    if (dataTest) strategies.push({ by: 'attr', name: 'data-test', value: dataTest });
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
      : (textRaw || placeholderAttr || testId || dataTest || nameAttr || tag);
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
  const sensitive = request?.withinRow?.expectedKeyParts || [];
  const top = scored.filter(item => {
    if (!sensitive.length) return true;
    const evidence = JSON.stringify([item.maskedText, item.strategies, item.stableClasses]);
    return !sensitive.some(part => evidence.includes(part));
  }).slice(0, 8);

  // Paint lightweight numbered candidate highlights on the live page (cleaned up automatically on reload/next call)
  try {
    const oldOverlay = globalThis.__workpalOwnedHealOverlay;
    if (oldOverlay) oldOverlay.remove();
    if (top.length > 0 && document.documentElement) {
      const overlay = document.createElement('div');
      globalThis.__workpalOwnedHealOverlay = overlay;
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
    const existing = document.getElementById(maskId);
    const existingGen = existing?.getAttribute?.('data-generation') || existing?.dataset?.generation || '';
    if (request?.generation && existingGen && existingGen !== String(request.generation)) {
      return { ok: false, status: 'ownership_lost', maskControl: globalThis[ctrlKey] || 'none' };
    }
    removeMask();
    delete globalThis.__workpalTrustedMask;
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
  if (request?.generation) {
    root.setAttribute('data-generation', String(request.generation));
  }
  // Register exact host-created mask node & generation in isolated world so fake page masks can never be bypassed (G1-16).
  globalThis.__workpalTrustedMask = {
    node: root,
    generation: request?.generation ? String(request.generation) : '',
  };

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
  automationScript,
  induceSimilarLocator,
  collectSimilarCandidatesDom,
  scanTablePageDom,
  execAutomationStepDom,
  observeCandidatesDom,
  setExecutionMaskDom,
  readMaskControlDom,
};
