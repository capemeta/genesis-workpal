import test from 'node:test';
import assert from 'node:assert/strict';
import {
  extractFilenameFromPath,
  formatAttachmentCharCount,
  formatAttachmentSize,
  isImageFilename,
  isPdfFilename,
  resolveActiveMicroStep,
  resolvePendingAttachmentStatusText,
  resolveReadyAttachmentMetaText,
  resolveThinkingStatusLabel,
  resolveWorkbenchTurnOutcome,
  shouldShowAutomationTimeline,
  shouldShowEmbeddedLiveBar,
} from '../node_modules/.cache/workbench-ux-helpers/workbenchUxHelpers.mjs';

test('turn outcome uses the terminal result and supports historical messages', () => {
  assert.equal(resolveWorkbenchTurnOutcome({ turnOutcome: 'incomplete', error: false }), 'incomplete');
  assert.equal(resolveWorkbenchTurnOutcome({ error: true, errorCode: 'TURN_CANCELLED' }), 'cancelled');
  assert.equal(resolveWorkbenchTurnOutcome({ error: true }), 'failed');
  assert.equal(resolveWorkbenchTurnOutcome({ error: false }), 'completed');
});

test('file type & filename helpers handle images, PDFs, and Windows/POSIX paths', () => {
  assert.equal(isImageFilename('身份证.png'), true);
  assert.equal(isImageFilename('scan.WEBP'), true);
  assert.equal(isImageFilename('blob', 'image/jpeg'), true);
  assert.equal(isImageFilename('report.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'), false);

  assert.equal(isPdfFilename('合同.pdf'), true);
  assert.equal(isPdfFilename('doc', 'application/pdf'), true);
  assert.equal(isPdfFilename('notes.md'), false);

  assert.equal(extractFilenameFromPath('C:\\Users\\demo\\Pictures\\身份证.png'), '身份证.png');
  assert.equal(extractFilenameFromPath('/workspace/library/报表.xlsx'), '报表.xlsx');
  assert.equal(extractFilenameFromPath(''), '未命名文件');
});

test('attachment size and char count formatting', () => {
  assert.equal(formatAttachmentSize(0), '');
  assert.equal(formatAttachmentSize(512), '512 B');
  assert.equal(formatAttachmentSize(131072), '128 KB');
  assert.equal(formatAttachmentSize(2.5 * 1024 * 1024), '2.5 MB');

  assert.equal(formatAttachmentCharCount(0), '');
  assert.equal(formatAttachmentCharCount(420), '420 字');
  assert.equal(formatAttachmentCharCount(1850), '1.9k 字');
});

test('pending attachment status communicates immediate reading, parsing, elapsed time, and errors', () => {
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'reading', isImage: true, isPdf: false, source: 'upload' },
      0,
    ),
    '读取文件中…',
  );
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'parsing', isImage: true, isPdf: false, source: 'upload' },
      0.5,
    ),
    '解析文件中…',
  );
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'parsing', isImage: true, isPdf: false, source: 'upload' },
      4.2,
    ),
    '解析文件中 · 4s',
  );
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'parsing', isImage: false, isPdf: true, source: 'upload' },
      3.0,
    ),
    '解析文档中 · 3s',
  );
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'parsing', isImage: false, isPdf: false, source: 'library' },
      1.0,
    ),
    '载入文件中…',
  );
  assert.equal(
    resolvePendingAttachmentStatusText(
      { status: 'error', isImage: true, isPdf: false, source: 'upload', errorMessage: '图片识别超时' },
      5,
    ),
    '图片识别超时',
  );
});

test('ready attachment metadata distinguishes OCR images from parsed text documents', () => {
  assert.equal(
    resolveReadyAttachmentMetaText({ size_bytes: 128 * 1024, char_count: 230, ocr_used: true }),
    'OCR 已识别 · 128 KB',
  );
  assert.equal(
    resolveReadyAttachmentMetaText({ size_bytes: 64 * 1024, char_count: 1500, ocr_used: false }),
    '64 KB · 1.5k 字',
  );
  assert.equal(
    resolveReadyAttachmentMetaText({ size_bytes: 0, char_count: 0, ocr_used: false }),
    '已就绪',
  );
});

test('shouldShowAutomationTimeline stays false for pure chat/thinking turns and activates only for real automation', () => {
  const baseRun = {
    status: 'running',
    currentLabel: '正在思考…',
    activeTargetTabId: 'tab-1',
    trace: [],
    pendingApproval: null,
    phase: 'thinking',
    streamingText: '',
    hasPageActivity: false,
  };

  assert.equal(shouldShowAutomationTimeline(null), false);
  assert.equal(shouldShowAutomationTimeline(baseRun), false);
  assert.equal(
    shouldShowAutomationTimeline({ ...baseRun, phase: 'responding', streamingText: '目录下有 3 个文件' }),
    false,
  );
  assert.equal(
    shouldShowAutomationTimeline({
      ...baseRun,
      hasPageActivity: true,
      trace: [{ step: 1, type: 'browser_click', label: '点击统计菜单', status: 'done' }],
    }),
    true,
  );
  assert.equal(
    shouldShowAutomationTimeline({ ...baseRun, status: 'waiting_approval' }),
    true,
  );
  assert.equal(
    shouldShowAutomationTimeline({ ...baseRun, explicitSkillName: '导出日报' }),
    true,
  );
});

test('shouldShowEmbeddedLiveBar avoids cluttering viewport during plain chat when drawer is visible', () => {
  const plainChatRun = {
    status: 'running',
    currentLabel: '正在思考…',
    activeTargetTabId: 'tab-1',
    trace: [],
    pendingApproval: null,
    hasPageActivity: false,
  };

  assert.equal(
    shouldShowEmbeddedLiveBar(plainChatRun, { drawerVisible: true, drawerYielded: false }),
    false,
  );
  assert.equal(
    shouldShowEmbeddedLiveBar(plainChatRun, { drawerVisible: false, drawerYielded: false }),
    true,
  );
  assert.equal(
    shouldShowEmbeddedLiveBar({ ...plainChatRun, hasPageActivity: true }, { drawerVisible: true, drawerYielded: false }),
    true,
  );
});

test('resolveActiveMicroStep never fabricates page-structure inspection copy', () => {
  const thinkingRun = {
    status: 'running',
    currentLabel: '正在思考…',
    activeTargetTabId: 'tab-1',
    trace: [],
    pendingApproval: null,
    phase: 'thinking',
    hasPageActivity: false,
  };
  assert.equal(resolveActiveMicroStep(thinkingRun), null);

  const afterStepRun = {
    ...thinkingRun,
    hasPageActivity: true,
    trace: [{ step: 1, type: 'click', label: '点击查询', status: 'done' }],
  };
  const nextStep = resolveActiveMicroStep(afterStepRun);
  assert.ok(nextStep);
  assert.doesNotMatch(nextStep.title, /读取当前页面结构|控件/);
  assert.doesNotMatch(nextStep.detail, /识别页面菜单|表单元素/);

  // Once assistant text is streaming, no synthetic micro-step is needed.
  assert.equal(
    resolveActiveMicroStep({ ...afterStepRun, streamingText: '已经完成查询…' }),
    null,
  );
});

test('resolveThinkingStatusLabel progresses calmly without mentioning page inspection', () => {
  assert.equal(resolveThinkingStatusLabel(0), '正在思考…');
  assert.equal(resolveThinkingStatusLabel(4), '正在思考与处理…');
  assert.equal(resolveThinkingStatusLabel(10), '仍在深度处理中…');
});
