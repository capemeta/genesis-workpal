import test from 'node:test';
import assert from 'node:assert/strict';
import {
  applyAtMentionSelection,
  extractMentionedOpenTabs,
  filterMentionableTabs,
  findAtMentionTrigger,
} from '../node_modules/.cache/workbench-mentions/mentionUtils.mjs';

const sampleTabs = [
  {
    tabId: 'app-video',
    appId: 'app-video',
    title: '视频办',
    url: 'https://poc.remoteinquest.com:9443/cloudvideo',
    source: 'org',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
  },
  {
    tabId: 'app-studio',
    appId: 'app-studio',
    title: '启元AI Studio',
    url: 'http://127.0.0.1:8100/genesis',
    source: 'org',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
  },
  {
    tabId: 'app-qiyuan',
    appId: 'app-qiyuan',
    title: '启元',
    url: 'http://127.0.0.1:8200/home',
    source: 'org',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
  },
  {
    tabId: 'app-baidu',
    appId: 'app-baidu',
    title: '百度',
    url: 'https://www.baidu.com',
    source: 'personal',
    loading: false,
    embedded: true,
    hibernated: false,
    canGoBack: false,
    canGoForward: false,
  },
];

test('findAtMentionTrigger detects @ at start or after whitespace and ignores emails', () => {
  assert.deepEqual(findAtMentionTrigger('@', 1), { triggerStart: 0, query: '' });
  assert.deepEqual(findAtMentionTrigger('请对比 @启元', 7), { triggerStart: 4, query: '启元' });
  assert.equal(findAtMentionTrigger('联系 user@baidu.com', 17), null);
  assert.equal(findAtMentionTrigger('@视频办 帮我统计', 9), null);
});

test('filterMentionableTabs filters opened tabs by title and url', () => {
  const otherTabs = sampleTabs.filter((t) => t.appId !== 'app-video');
  assert.deepEqual(
    filterMentionableTabs(otherTabs, 'studio').map((t) => t.appId),
    ['app-studio'],
  );
  assert.deepEqual(
    filterMentionableTabs(otherTabs, 'baidu.com').map((t) => t.appId),
    ['app-baidu'],
  );
  assert.equal(filterMentionableTabs(otherTabs, '').length, 3);
});

test('applyAtMentionSelection replaces active @query with @Title and trailing space', () => {
  const res = applyAtMentionSelection('请核对 @启元 的记录', 4, 7, '启元AI Studio');
  assert.equal(res.nextValue, '请核对 @启元AI Studio 的记录');
  assert.equal(res.nextCursor, '请核对 @启元AI Studio '.length);
});

test('extractMentionedOpenTabs matches longest opened tab title, ignores self, emails, and unopened apps', () => {
  const found = extractMentionedOpenTabs(
    '将当前页与 @启元AI Studio 和 @百度 核对，忽略 admin@百度.com、@视频办 与 @未打开ERP系统',
    sampleTabs,
    'app-video',
  );
  assert.deepEqual(
    found.map((t) => t.appId),
    ['app-studio', 'app-baidu'],
  );
});
