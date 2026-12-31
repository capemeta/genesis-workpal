import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  WorkbenchCollectionCard,
  isCollectionItemCleanObserved,
  isCollectionItemVerified,
} from '../node_modules/.cache/workbench-collection-card/WorkbenchCollectionCard.mjs';

const zh = JSON.parse(readFileSync(resolve('src/i18n/locales/zh.json'), 'utf8'));
const en = JSON.parse(readFileSync(resolve('src/i18n/locales/en.json'), 'utf8'));

function makeT(dict) {
  return (key, params = {}) => {
    const parts = key.split('.');
    let cur = dict;
    for (const part of parts) {
      cur = cur && typeof cur === 'object' ? cur[part] : undefined;
    }
    if (typeof cur !== 'string') {
      return typeof params.defaultValue === 'string' ? params.defaultValue : key;
    }
    return cur.replace(/\{\{(\w+)\}\}/g, (_, k) => (params[k] !== undefined ? String(params[k]) : ''));
  };
}

test('host-paged tables and their computations stay distinct from snapshots and genuine failures', () => {
  const source = {
    channel: 'ui_pagination', traversal: 'exhausted', observed_source: true, captured_rows: 45,
    captured_pages: 5, status: 'unknown', reason: 'FULL_SCOPE_UNVERIFIED', recovery: 'export',
  };
  const calculated = {
    status: 'unknown', observed_calculation: true, reason: 'CALCULATION_UNVERIFIED', recovery: 'compare',
  };
  const render = (coverage, history = false) => renderToStaticMarkup(React.createElement(WorkbenchCollectionCard, {
    item: { coverage }, t: makeT(zh), history, onDraft() {},
  }));
  const clean = (coverage) => isCollectionItemCleanObserved({ coverage }, false);
  assert.match(render(source), /已读取 5 页，共保存 45 条记录/);
  assert.equal(clean({ ...source, channel: 'url_pagination' }), true);
  assert.match(render(calculated), /已完成计算/);
  assert.doesNotMatch(render(source) + render(calculated), /起草|alert|完整范围未核验/);
  assert.doesNotMatch(render(source, true), /已完成分页采集/);
  assert.equal(isCollectionItemVerified({ coverage: source }, false), false);
  for (const change of [{ status: 'partial' }, { expected_rows: 50 }, { duplicate_keys: 1 },
    { traversal: 'unknown' }, { issues: ['COLLECTION_PAGE_GAP'] }, { missing_keys: 1 },
    { consistency: 'changed' }, { observed_source: false }, { captured_pages: 0 }]) {
    assert.equal(clean({ ...source, ...change }), false, JSON.stringify(change));
  }
  assert.equal(clean({ ...calculated, observed_calculation: false }), false);
  assert.equal(clean({ ...calculated, reason: 'CALCULATION_CONFLICT' }), false);
  assert.match(render({ ...source, expected_rows: 50 }), /role="alert"/);
});

const sampleObservedItem = {
  dataset_id: 'ds_0123456789abcdef0123456789abcdef',
  name: '政务数据协同平台（列表数据）',
  coverage: {
    status: 'unknown',
    channel: 'api_capture',
    traversal: 'exhausted',
    captured_pages: 40,
    captured_rows: 399,
    expected_rows: 399,
    reason: 'FULL_SCOPE_UNVERIFIED',
    provenance: {
      source_kind: 'api',
      endpoint: 'GET /cloudcertify/cert/application/list',
      dimensions: [
        {
          label: '颁证部门',
          field: 'certification.dept.deptName',
          role: 'group',
          alignment: 'exact',
          dict_translated: false,
        },
        {
          label: '状态',
          field: 'status',
          role: 'group',
          alignment: 'partition',
          dict_translated: true,
        },
      ],
    },
  },
};

test('WorkbenchCollectionCard renders two-layer progressive provenance disclosure in zh and en', () => {
  const htmlZh = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: sampleObservedItem,
      history: false,
      t: makeT(zh),
    }),
  );

  // Layer 1: clean business language (no raw technical keys inside business block)
  const businessMatch = htmlZh.match(/data-testid="workbench-provenance-business"[\s\S]*?<\/div>\s*<details/);
  assert.ok(businessMatch, 'Business provenance block should render before details');
  assert.ok(businessMatch[0].includes('统计口径'));
  assert.ok(businessMatch[0].includes('颁证部门'));
  assert.ok(businessMatch[0].includes('取自页面对应列（自动对齐）'));
  assert.ok(businessMatch[0].includes('状态'));
  assert.ok(businessMatch[0].includes('按页面对应列自动匹配 · 字典译名'));
  assert.ok(businessMatch[0].includes('如发现口径或统计列不符'));
  assert.ok(!businessMatch[0].includes('certification.dept.deptName'));
  assert.ok(!businessMatch[0].includes('/cloudcertify/cert/application/list'));

  // Layer 2: sanitized endpoint and exact field mapping inside single collapsible details
  assert.ok(htmlZh.includes('查看采集明细'));
  assert.ok(htmlZh.includes('GET /cloudcertify/cert/application/list'));
  assert.ok(htmlZh.includes('certification.dept.deptName'));
  assert.ok(htmlZh.includes('已按系统字典译名'));

  // English locale renders cleanly without missing keys
  const htmlEn = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: sampleObservedItem,
      history: false,
      t: makeT(en),
    }),
  );
  assert.ok(htmlEn.includes('Statistical scope'));
  assert.ok(htmlEn.includes('View collection details'));
  assert.ok(htmlEn.includes('Dictionary translated'));
});

test('WorkbenchCollectionCard preserves history provenance without live adjust hint and leaves verdicts intact', () => {
  const htmlHistory = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: sampleObservedItem,
      history: true,
      t: makeT(zh),
    }),
  );
  assert.ok(htmlHistory.includes('data-testid="workbench-provenance-business"'));
  assert.ok(htmlHistory.includes('GET /cloudcertify/cert/application/list'));
  assert.ok(!htmlHistory.includes('如发现口径或统计列不符'));

  // Provenance never alters verification classification helpers
  assert.equal(isCollectionItemCleanObserved(sampleObservedItem, false), true);
  assert.equal(isCollectionItemVerified(sampleObservedItem, false), false);

  // Card without provenance keeps original details summary and renders no provenance container
  const plainItem = {
    ...sampleObservedItem,
    coverage: { ...sampleObservedItem.coverage, provenance: undefined },
  };
  const htmlPlain = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: plainItem,
      history: false,
      t: makeT(zh),
    }),
  );
  assert.ok(!htmlPlain.includes('data-testid="workbench-provenance-business"'));
  assert.ok(htmlPlain.includes('查看采集明细'));

  // Count-only provenance (endpoint present, dimensions empty) omits Layer 1 block and keeps Layer 2 endpoint
  const endpointOnlyItem = {
    ...sampleObservedItem,
    coverage: {
      ...sampleObservedItem.coverage,
      provenance: {
        source_kind: 'api',
        endpoint: 'GET /cloudcertify/cert/application/list',
        dimensions: [],
      },
    },
  };
  const htmlEndpointOnly = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: endpointOnlyItem,
      history: false,
      t: makeT(zh),
    }),
  );
  assert.ok(!htmlEndpointOnly.includes('data-testid="workbench-provenance-business"'));
  assert.ok(htmlEndpointOnly.includes('data-testid="workbench-provenance-endpoint"'));
  assert.ok(htmlEndpointOnly.includes('查看采集明细'));
});

test('WorkbenchCollectionCard renders Turn ID inside technical details and warns on all_empty dimensions', () => {
  const emptyDimItem = {
    ...sampleObservedItem,
    coverage: {
      ...sampleObservedItem.coverage,
      provenance: {
        source_kind: 'api',
        endpoint: 'GET /cloudcertify/cert/application/list',
        dimensions: [
          {
            label: '状态',
            field: 'flowStatusDesc',
            role: 'group',
            alignment: 'semantic',
            dict_translated: false,
            all_empty: true,
          },
        ],
      },
    },
  };
  const html = renderToStaticMarkup(
    React.createElement(WorkbenchCollectionCard, {
      item: emptyDimItem,
      history: false,
      turnId: 'wbt_afc4b296d613',
      diagCopyAction: React.createElement('button', { type: 'button', 'data-testid': 'copy-turn-btn' }, 'copy'),
      t: makeT(zh),
    }),
  );

  // Layer 1 shows calm warning for all_empty dimension and never leaks Turn ID into Layer 1
  const businessMatch = html.match(/data-testid="workbench-provenance-business"[\s\S]*?<\/div>\s*<details/);
  assert.ok(businessMatch);
  assert.ok(businessMatch[0].includes('data-testid="workbench-provenance-all-empty"'));
  assert.ok(businessMatch[0].includes('该列在已采数据中全为空值'));
  assert.ok(!businessMatch[0].includes('wbt_afc4b296d613'));

  // Layer 2 shows Turn ID, copy button, and short empty badge
  assert.ok(html.includes('data-testid="workbench-provenance-turn-id"'));
  assert.ok(html.includes('wbt_afc4b296d613'));
  assert.ok(html.includes('data-testid="copy-turn-btn"'));
  assert.ok(html.includes('全为空值'));
});
