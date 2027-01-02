import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { loadCallback } from './loadProductionCallback.mjs';
import {
  formatSkillMessageForCopy,
  resolveSkillDisplayName,
  tokenizeMessageSkillContent,
} from '../node_modules/.cache/skill-chip-display/skillChipDisplay.mjs';

test('resolveSkillDisplayName prefers Chinese display_name and falls back to canonical slug', () => {
  const map = {
    'academic-polish-student': '论文句子学术润色（学生版）',
    'browser-skill': '  浏览器自动化  ',
  };
  assert.equal(resolveSkillDisplayName('academic-polish-student', map), '论文句子学术润色（学生版）');
  assert.equal(resolveSkillDisplayName('browser-skill', map), '浏览器自动化');
  assert.equal(resolveSkillDisplayName('unknown-skill', map), 'unknown-skill');
  assert.equal(resolveSkillDisplayName('academic-polish-student', {}), 'academic-polish-student');
});

test('formatSkillMessageForCopy strips raw {{skill:...}} markers using localized display names', () => {
  const map = { 'academic-polish-student': '论文句子学术润色（学生版）' };
  assert.equal(
    formatSkillMessageForCopy('{{skill:academic-polish-student}}帮我润色', map),
    '论文句子学术润色（学生版） 帮我润色',
  );
  assert.equal(
    formatSkillMessageForCopy('{{skill:academic-polish-student}} 帮我润色', map),
    '论文句子学术润色（学生版） 帮我润色',
  );
});

test('tokenizeMessageSkillContent parses explicit {{skill:...}} markers and trims single trailing space', () => {
  assert.deepEqual(
    tokenizeMessageSkillContent('{{skill:academic-polish-student}} 润色这段文字'),
    [
      { kind: 'skill', name: 'academic-polish-student' },
      { kind: 'text', value: '润色这段文字' },
    ],
  );
  assert.deepEqual(
    tokenizeMessageSkillContent('请用{{skill:browser-skill}}打开 https://shop.yingdao.com/'),
    [
      { kind: 'text', value: '请用' },
      { kind: 'skill', name: 'browser-skill' },
      { kind: 'text', value: '打开 https://shop.yingdao.com/' },
    ],
  );
});

test('tokenizeMessageSkillContent reconstructs chips from history-restored message.skills without markers', () => {
  // Exact production regression case: history.jsonl strips {{skill:...}} leaving "browser-skill打开..."
  assert.deepEqual(
    tokenizeMessageSkillContent(
      'browser-skill打开 https://shop.yingdao.com/ 账号是admin',
      ['browser-skill'],
    ),
    [
      { kind: 'skill', name: 'browser-skill' },
      { kind: 'text', value: '打开 https://shop.yingdao.com/ 账号是admin' },
    ],
  );

  // Must not slice inside a longer ASCII identifier, and must prepend unmatched skills cleanly.
  assert.deepEqual(
    tokenizeMessageSkillContent(
      '请检查 my-browser-skill-v2 的输出',
      ['browser-skill'],
    ),
    [
      { kind: 'skill', name: 'browser-skill' },
      { kind: 'text', value: '请检查 my-browser-skill-v2 的输出' },
    ],
  );
});

test('InputArea extractRichContent recursively preserves nested skill chips and line breaks', () => {
  const dom = new JSDOM(
    '<div contenteditable="true"><div><span contenteditable="false" data-skill="academic-polish-student"><span class="chat-input-chip-inline__icon"></span><span class="chat-input-chip-inline__label">论文句子学术润色（学生版）</span></span>\u200B帮我润色</div><div>第二段</div></div>',
  );
  try {
    const editor = dom.window.document.querySelector('div[contenteditable="true"]');
    const extractRichContent = loadCallback('components/ChatPanel/InputArea.tsx', 'extractRichContent', {
      inputRef: { current: editor },
      Node: dom.window.Node,
    });
    assert.equal(
      extractRichContent(),
      '{{skill:academic-polish-student}}帮我润色\n第二段',
    );
  } finally {
    dom.window.close();
  }
});

test('InputArea insertSkillChip renders localized display_name while keeping canonical data-skill', () => {
  const dom = new JSDOM('<div contenteditable="true"></div>');
  try {
    const { window } = dom;
    const { document } = window;
    const editor = document.querySelector('div');
    const mockSessionStore = {
      getState: () => ({
        skillDisplayNames: {
          'academic-polish-student': '论文句子学术润色（学生版）',
        },
        removeSelectedSkill: () => undefined,
      }),
    };
    const mockChatStore = {
      getState: () => ({
        activeSessionId: 's1',
        setInputValue: () => undefined,
      }),
    };
    const insertSkillChip = loadCallback('components/ChatPanel/InputArea.tsx', 'insertSkillChip', {
      inputRef: { current: editor },
      savedRangeRef: { current: null },
      isComposingRef: { current: false },
      window,
      document,
      useChatStore: mockChatStore,
      useSessionStore: mockSessionStore,
      createComposerSkillRange: () => {
        const range = document.createRange();
        range.selectNodeContents(editor);
        range.collapse(false);
        return range;
      },
      extractPlainText: () => '',
      closeSvg: '',
    });

    insertSkillChip('academic-polish-student');
    const chip = editor.querySelector('[data-skill="academic-polish-student"]');
    assert.ok(chip, 'chip must preserve canonical data-skill slug');
    assert.equal(
      chip.querySelector('.chat-input-chip-inline__label')?.textContent,
      '论文句子学术润色（学生版）',
    );
    assert.equal(
      chip.getAttribute('title'),
      '论文句子学术润色（学生版） (academic-polish-student)',
    );
  } finally {
    dom.window.close();
  }
});
