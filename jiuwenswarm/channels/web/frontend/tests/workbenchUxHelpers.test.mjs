import test from 'node:test';
import assert from 'node:assert/strict';
import {
  extractFilenameFromPath,
  formatAttachmentCharCount,
  formatAttachmentSize,
  isCompatibleTabOrigin,
  isImageFilename,
  isPdfFilename,
  collectionResumeOptions,
  mergeCollectionCoverage,
  CollectionStream,
  collectionPresentation,
  parseWorkbenchTurnRecovery,
  resolveActiveMicroStep,
  resolveLiveStageRail,
  resolvePendingAttachmentStatusText,
  resolveReadyAttachmentMetaText,
  resolveThinkingStatusLabel,
  resolveWorkbenchReviewNotice,
  resolveWorkbenchTurnOutcome,
  shouldAppendRecoveryExtraHint,
  shouldShowAutomationTimeline,
  shouldShowEmbeddedLiveBar,
  shouldShowLiveStageRail,
} from '../node_modules/.cache/workbench-ux-helpers/workbenchUxHelpers.mjs';

test('a late conflict supersedes a richer calculation preview and resets the observed badge', () => {
  const prior = { status: 'unknown', reason: 'CALCULATION_UNVERIFIED', observed_calculation: true,
    preview: { count: 1, items: [] }, total: '45' };
  const conflict = { status: 'unknown', reason: 'CALCULATION_CONFLICT' };
  assert.deepEqual(mergeCollectionCoverage(prior, conflict), conflict);
  const updated = mergeCollectionCoverage(prior, { status: prior.status, reason: prior.reason });
  assert.equal(updated.total, '45');
  assert.equal(updated.observed_calculation, undefined);
});

function pair(n = 1) {
  const id = (k) => 'ds_' + k.toString(16).padStart(32, '0');
  const p = id(n * 2);
  const q = id(n * 2 + 1);
  const base = { channel: 'api_capture', scope_digest: 'a'.repeat(64) };
  return {
    p, q,
    before: { dataset_id: p, name: 'orders', coverage: { ...base, status: 'partial', reason: 'COLLECTION_TIMEOUT',
      captured_rows: 1, traversal: 'interrupted' } },
    after: { dataset_id: q, recovered_dataset_id: p, name: 'orders', coverage: {
      ...base, status: 'unknown', captured_rows: 2, reason: 'FULL_SCOPE_UNVERIFIED', traversal: 'exhausted',
      previous_rows: 'matched', consistency: 'matched', passes: 2, distinct_keys: 2, missing_keys: 0, duplicate_keys: 0,
      fields: { status: 'partial', missing_fields: 1 },
    } },
    receipt: { sources: [{ id: q, rows: 2 }], facts: [] },
  };
}

test('recovery is turn-local, order independent and does not promote coverage or hide unrelated warnings', (t) => {
  const { before, after, p, receipt } = pair();
  for (const order of [[before, after], [after, before]]) {
    const stream = new CollectionStream();
    order.forEach((event) => stream.accept(event));
    const start = performance.now();
    for (let i = 0; i < 5000; i++) stream.accept(after);
    const extra = { ...after.coverage, provenance: { source_kind: 'api' } };
    stream.accept({ dataset_id: after.dataset_id, coverage: extra });
    assert.equal(stream.cards.length, 2);
    assert.deepEqual(stream.finish(receipt).recovered, [p]);
    const msg = { role: 'assistant', turnOutcome: 'observed', collections: stream.cards, collectionView: stream.finish(receipt) };
    const view = collectionPresentation(msg);
    assert.equal(view.rows, 2);
    assert.deepEqual(view.pending.map((item) => item.coverage), [extra]);
    assert.deepEqual(stream.cards.find((item) => item.dataset_id === p).coverage, before.coverage);
    assert.equal(resolveWorkbenchReviewNotice(msg).primaryReason, 'data_deliverable');
    for (const patch of [{ historyVerification: 'unknown' }, { continuedFromSessionId: 'elsewhere' },
      { error: true }, ...['incomplete', 'failed', 'blocked', 'cancelled', 'reply'].map(turnOutcome => ({ turnOutcome }))]) {
      assert.equal(collectionPresentation({ ...msg, ...patch }).recovered.size, 0);
    }
    const chart = { coverage: { status: 'partial', capturedRows: 17 } };
    assert.equal(resolveWorkbenchReviewNotice({ ...msg, pageTrend: chart }).partialCoverage.capturedRows, 17);
    for (let i = 0; i < 2; i++) stream.accept({ name: 'orders', coverage: { status: 'partial', captured_rows: 4 } });
    assert.equal(resolveWorkbenchReviewNotice(msg).partialCoverage.capturedRows, 4);
    assert.equal(stream.cards.length, 4);
    t.diagnostic('5000 duplicate frames and checks in ms: ' + (performance.now() - start).toFixed(1));
  }
});

test('missing, contradictory and evicted evidence never yields recovery, including after a replay', () => {
  const { before, after, p, q, receipt } = pair();
  const other = pair(2);
  const results = (events, selected = receipt) => {
    const stream = new CollectionStream();
    for (const event of events) stream.accept(event);
    assert.ok(stream.cards.length <= 12);
    return stream.finish(selected).recovered;
  };
  for (const source of [[], [{ id: p, rows: 1 }, ...receipt.sources], [{ id: q, rows: 1 }]]) {
    assert.deepEqual(results([before, after], { sources: source, facts: [] }), []);
  }
  for (const event of [
    { ...after, recovered_dataset_id: q }, { ...after, recovered_dataset_id: 'bad' },
    { ...after, recovered_dataset_id: other.p }, { ...other.after, recovered_dataset_id: p },
    { ...other.after, recovered_dataset_id: q }, { ...other.after, dataset_id: p },
    { ...before, coverage: { ...before.coverage, captured_rows: 3 } },
    { ...before, coverage: { status: 'complete' } },
  ]) assert.deepEqual(results([before, after, event, after, before]), []);
  assert.deepEqual(results([before, { ...after, recovered_dataset_id: undefined }]), []);
  assert.deepEqual(results([after]), []);
  assert.deepEqual(results([before]), []);
  const padding = Array.from({ length: 12 }, (_, i) => pair(i + 10).before);
  assert.deepEqual(results([before, after, ...padding, before, after]), []);
  assert.deepEqual(results([...padding, before, after]), [p]);
  const pairs = Array.from({ length: 13 }, (_, i) => pair(i + 1));
  assert.deepEqual(results(pairs.flatMap((item) => [item.before, item.after]), pairs.at(-1).receipt), []);
});

test('two iterations of the same source alias never share recovery or a row count', () => {
  const a = pair(1);
  const b = pair(2);
  const stream = new CollectionStream();
  for (const event of [a.after, b.before, b.after, a.before]) stream.accept(event);
  assert.deepEqual(stream.finish(a.receipt).recovered, [a.p]);
  assert.deepEqual(stream.finish(b.receipt).recovered, [b.p]);
  assert.deepEqual(stream.finish({ sources: [...a.receipt.sources, ...b.receipt.sources], facts: [] }).recovered,
    [a.p, b.p]);
  const other = new CollectionStream();
  other.accept(b.before);
  assert.deepEqual(other.finish(b.receipt).recovered, []);
});

test('a previous calculation preview cannot survive a changed result, history or interruption', () => {
  const { p, q } = pair();
  const coverage = { status: 'unknown', reason: 'CALCULATION_UNVERIFIED', preview: { items: [], count: 1 }, total: '1' };
  const msg = { collections: [p, q].map(dataset_id => ({ dataset_id, coverage })), turnOutcome: 'observed',
    collectionView: { sources: [], facts: [q], recovered: [] } };
  assert.deepEqual(collectionPresentation(msg).cards.map(item => item.coverage.total), [undefined, '1']);
  for (const patch of [{ turnOutcome: 'incomplete' }, { historyVerification: 'unknown' }, { collectionView: undefined }]) {
    assert.ok(collectionPresentation({ ...msg, ...patch }).cards.every(item => !item.coverage.preview));
  }
});

test('turn outcome uses the terminal result and supports historical messages', () => {
  assert.equal(resolveWorkbenchTurnOutcome({ turnOutcome: 'incomplete', error: false }), 'incomplete');
  assert.equal(resolveWorkbenchTurnOutcome({ error: true, errorCode: 'TURN_CANCELLED' }), 'cancelled');
  assert.equal(resolveWorkbenchTurnOutcome({ error: true }), 'failed');
  assert.equal(resolveWorkbenchTurnOutcome({ error: false }), 'reply');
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

test('resolveLiveStageRail tracks macro stage progression accurately from preparing through delivering', () => {
  assert.equal(resolveLiveStageRail([]).activeIndex, 0);
  assert.equal(
    resolveLiveStageRail([{ kind: 'stage', stageId: 'preparing', status: 'running' }]).activeIndex,
    0,
  );
  assert.equal(
    resolveLiveStageRail([
      { kind: 'stage', stageId: 'preparing', status: 'done' },
      { kind: 'stage', stageId: 'planning', status: 'running' },
    ]).activeIndex,
    1,
  );
  assert.equal(
    resolveLiveStageRail([
      { kind: 'stage', stageId: 'planning', status: 'done' },
      { kind: 'stage', stageId: 'navigating', status: 'running' },
    ]).activeIndex,
    2,
  );
  assert.equal(
    resolveLiveStageRail([
      { kind: 'stage', stageId: 'collecting', status: 'done' },
      { kind: 'stage', stageId: 'delivering', status: 'running' },
    ]).activeIndex,
    3,
  );
  assert.equal(
    resolveLiveStageRail([{ kind: 'tool', status: 'running' }]).activeIndex,
    2,
  );
});

test('resolveWorkbenchReviewNotice stays silent for normal chat, navigation, and failed/cancelled turns', () => {
  assert.equal(
    resolveWorkbenchReviewNotice({ role: 'user', content: '合计 1000 元' }),
    null,
  );
  assert.equal(
    resolveWorkbenchReviewNotice({ role: 'assistant', content: '你好，我可以帮你查询或操作当前业务系统。' }),
    null,
  );
  assert.equal(
    resolveWorkbenchReviewNotice({
      role: 'assistant',
      content: '已为你打开报销审批页面，共显示 3 个标签页。',
      stepTrace: [{ step: 1, type: 'click', label: '点击报销审批', status: 'done' }],
    }),
    null,
  );
  assert.equal(
    resolveWorkbenchReviewNotice({
      role: 'assistant',
      content: '执行失败，请重试',
      error: true,
    }),
    null,
  );
  assert.equal(
    resolveWorkbenchReviewNotice({
      role: 'assistant',
      content: '已中止执行',
      error: true,
      errorCode: 'TURN_CANCELLED',
    }),
    null,
  );
});

test('resolveWorkbenchReviewNotice elevates caution tier for objective uncertainty signals with priority order', () => {
  const incomplete = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已尝试抓取数据，部分未完成',
    turnOutcome: 'incomplete',
    usedVisualFallback: true,
  });
  assert.deepEqual(incomplete, {
    level: 'caution',
    primaryReason: 'incomplete_turn',
    reasons: ['incomplete_turn', 'visual_extract'],
  });

  // Historical ended turn downgraded to turnOutcome='incomplete' by history_store must NOT emit incomplete_turn caution.
  const endedHistory = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '统计已完成并生成 Word 报告',
    turnOutcome: 'incomplete',
    historyVerification: 'unknown',
    historyExecution: 'ended',
  });
  assert.equal(endedHistory, null);

  // Truly incomplete historical turn MUST still keep incomplete_turn caution.
  const trulyIncompleteHistory = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '执行中途断开',
    turnOutcome: 'incomplete',
    historyVerification: 'unknown',
    historyExecution: 'disconnected',
  });
  assert.deepEqual(trulyIncompleteHistory, {
    level: 'caution',
    primaryReason: 'incomplete_turn',
    reasons: ['incomplete_turn'],
  });

  const partial = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已生成统计趋势图',
    pageTrend: {
      rowCount: 60,
      excludedCount: 0,
      coverage: {
        status: 'partial',
        channel: 'api_capture',
        sourceKind: 'api',
        capturedPages: 3,
        capturedRows: 60,
        expectedRows: 200,
      },
    },
  });
  assert.deepEqual(partial, {
    level: 'caution',
    primaryReason: 'partial_coverage',
    reasons: ['partial_coverage'],
    partialCoverage: { capturedRows: 60, expectedRows: 200 },
  });

  const vision = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已识别发票金额为 1,280.00 元',
    usedVisualFallback: true,
  });
  assert.equal(vision?.level, 'caution');
  assert.equal(vision?.primaryReason, 'visual_extract');

  const stepErr = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已完成导出',
    timeline: [
      { id: '1', kind: 'tool', status: 'error', toolName: 'browser_click' },
      { id: '2', kind: 'tool', status: 'done', toolName: 'read_api_data' },
    ],
  });
  assert.equal(stepErr, null);
  for (const timeline of [[], [{ status: 'error' }, { status: 'done' }]]) {
    const result = resolveWorkbenchReviewNotice({
      role: 'assistant', content: '', turnOutcome: 'observed', timeline, collections: [{ dataset_id: 'source' }],
    });
    assert.deepEqual(result, { level: 'caution', primaryReason: 'data_deliverable', reasons: ['data_deliverable'] });
  }

  const uiExcel = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已导出表格',
    excelArtifact: {
      run_id: 'r1',
      filename: 'list.xlsx',
      file_path: '/tmp/list.xlsx',
      raw_json_path: '/tmp/list.json',
      checksum: 'abc',
      source_channel: 'ui',
      pages_fetched: 2,
      columns: ['单号'],
      summary: { total_records: 20, group_by: null, groups: [], sums: {}, avgs: {} },
      preview_rows: [],
    },
  });
  assert.equal(uiExcel?.level, 'caution');
  assert.equal(uiExcel?.primaryReason, 'ui_table_extract');

  // Login/filter browser_type during a UI-paginated chart turn must NOT override ui_table_extract with form_written.
  const uiChartWithLoginType = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已统计 45 条订单趋势',
    timeline: [{ id: 'login-1', kind: 'tool', status: 'done', toolName: 'browser_type' }],
    pageTrend: {
      rowCount: 45,
      excludedCount: 0,
      coverage: {
        status: 'unknown',
        channel: 'ui_pagination',
        sourceKind: 'dom',
        capturedPages: 5,
        capturedRows: 45,
      },
    },
  });
  assert.deepEqual(uiChartWithLoginType, {
    level: 'caution',
    primaryReason: 'ui_table_extract',
    reasons: ['ui_table_extract'],
  });
});

test('resolveWorkbenchReviewNotice uses caution tier for direct writes, API deliverables, and key numeric summaries without duplicating fill-plan notices', () => {
  const directFill = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已为您填写报销单金额与事由。',
    timeline: [{ id: '1', kind: 'tool', status: 'done', toolName: 'browser_fill' }],
  });
  assert.deepEqual(directFill, {
    level: 'caution',
    primaryReason: 'form_written',
    reasons: ['form_written'],
  });

  // When a fillPlan card already displays its own guard/applied note, do not duplicate form_written.
  const guardedFillPlan = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已为您生成填报方案，请确认后提交。',
    fillPlan: [{ field_id: 'f1', label: '金额', value: '500', source_reason: '发票' }],
    requiresHumanSubmit: true,
    timeline: [{ id: '1', kind: 'tool', status: 'done', toolName: 'browser_fill' }],
  });
  assert.equal(guardedFillPlan, null);

  const apiExcel = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已完成全部数据导出。',
    excelArtifact: {
      run_id: 'r2',
      filename: 'orders.xlsx',
      file_path: '/tmp/orders.xlsx',
      raw_json_path: '/tmp/orders.json',
      checksum: 'def',
      source_channel: 'api',
      pages_fetched: 4,
      columns: ['单号'],
      summary: { total_records: 120, group_by: null, groups: [], sums: {}, avgs: {} },
      preview_rows: [],
    },
  });
  assert.deepEqual(apiExcel, {
    level: 'caution',
    primaryReason: 'data_deliverable',
    reasons: ['data_deliverable'],
  });

  // API deliverable alongside incidental filter/login typing prioritizes data_deliverable and records form_written second.
  const apiExcelWithFilterType = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '已完成筛选并导出数据。',
    timeline: [{ id: '1', kind: 'tool', status: 'done', toolName: 'browser_type' }],
    excelArtifact: {
      run_id: 'r3',
      filename: 'filtered.xlsx',
      file_path: '/tmp/filtered.xlsx',
      raw_json_path: '/tmp/filtered.json',
      checksum: 'ghi',
      source_channel: 'api',
      pages_fetched: 2,
      columns: ['单号'],
      summary: { total_records: 30, group_by: null, groups: [], sums: {}, avgs: {} },
      preview_rows: [],
    },
  });
  assert.deepEqual(apiExcelWithFilterType, {
    level: 'caution',
    primaryReason: 'data_deliverable',
    reasons: ['data_deliverable', 'form_written'],
  });

  const amountSummary = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '本月差旅报销共计 14 笔，合计金额 38,420.50 元，较上月环比增长 12.4%。',
  });
  assert.deepEqual(amountSummary, {
    level: 'caution',
    primaryReason: 'numeric_summary',
    reasons: ['numeric_summary'],
  });

  const markdownTableSummary = resolveWorkbenchReviewNotice({
    role: 'assistant',
    content: '| 部门 | 报销金额 |\n| --- | --- |\n| 研发部 | 12000 |\n| 市场部 | 8500 |',
  });
  assert.equal(markdownTableSummary?.level, 'caution');
  assert.equal(markdownTableSummary?.primaryReason, 'numeric_summary');
});

test('blocked preflight outcomes suppress redundant review notice and stage spans show timeline', () => {
  assert.equal(
    resolveWorkbenchReviewNotice({
      role: 'assistant',
      content: '当前处于仅查看模式，无法自动打开目标菜单。',
      turnOutcome: 'blocked',
      timeline: [{ id: 'stage_planning_1', kind: 'stage', stageId: 'planning', status: 'skipped', label: '解析任务目标' }],
    }),
    null,
  );

  assert.equal(
    shouldShowAutomationTimeline({
      status: 'running',
      currentLabel: '解析任务目标与当前页面',
      activeTargetTabId: 'tab-1',
      trace: [],
      timeline: [{ id: 'stage_planning_1', kind: 'stage', stageId: 'planning', status: 'running', label: '解析任务目标' }],
      pendingApproval: null,
      phase: 'planning',
      hasPageActivity: false,
    }),
    true,
  );
});

test('parseWorkbenchTurnRecovery preserves choose_tab options, target_app_name, and rejects unknown actions', () => {
  const tabRec = parseWorkbenchTurnRecovery({
    action: 'choose_tab',
    question_key: 'workbenchPlan.ambiguousTab',
    tab_token: 'wbtab_0123456789abcdef01234567',
    target_app_id: 'app_b',
    target_app_name: '发货系统',
    tab_options: [
      { id: 'topt_1', app_id: 'app_b', app_name: '发货系统', title: '发货华东', url_path: '/shipping/east' },
      { id: 'topt_2', app_id: 'app_b', app_name: '发货系统', title: '发货华南', url_path: '/shipping/south' },
    ],
    original_prompt: '汇总三系统数据',
  });
  assert.equal(tabRec?.action, 'choose_tab');
  assert.equal(tabRec?.tab_token, 'wbtab_0123456789abcdef01234567');
  assert.equal(tabRec?.target_app_id, 'app_b');
  assert.equal(tabRec?.target_app_name, '发货系统');
  assert.equal(tabRec?.tab_options?.length, 2);
  assert.equal(tabRec?.tab_options?.[0].url_path, '/shipping/east');

  const navRec = parseWorkbenchTurnRecovery({
    action: 'confirm_menu',
    nav_token: 'navt_0123456789abcdef01234567',
    target_tab_id: 'tab_' + 'b'.repeat(32),
    target_app_name: '发货系统',
    options: [{ id: 'opt_1', label: '发货明细', path: ['物流管理'] }],
    original_prompt: '汇总三系统数据',
  });
  assert.equal(navRec?.action, 'confirm_menu');
  assert.equal(navRec?.target_app_name, '发货系统');
  assert.equal(navRec?.target_tab_id, 'tab_' + 'b'.repeat(32));

  assert.equal(parseWorkbenchTurnRecovery({ action: 'evil_action' }), undefined);
  assert.equal(parseWorkbenchTurnRecovery(null), undefined);

  assert.equal(shouldAppendRecoveryExtraHint('workbenchPlan.ambiguousTab'), true);
  assert.equal(shouldAppendRecoveryExtraHint('workbenchPlan.tabUnavailable'), true);
  assert.equal(shouldAppendRecoveryExtraHint('workbenchPlan.sourceMissing'), true);
  assert.equal(shouldAppendRecoveryExtraHint('workbenchPlan.invalid'), false);
});

test('parseWorkbenchTurnRecovery allows valid resume_ticket_id only on nav/manual resume actions', () => {
  const validTicket = 'ctrt_' + 'a1b2c3d4e5f6'.repeat(2);
  const confirmRec = parseWorkbenchTurnRecovery({
    action: 'confirm_menu',
    nav_token: 'navt_0123456789abcdef01234567',
    resume_ticket_id: validTicket,
    options: [{ id: 'opt_1', label: '发货列表' }],
  });
  assert.equal(confirmRec?.resume_ticket_id, validTicket);

  const manualRec = parseWorkbenchTurnRecovery({
    action: 'continue_on_current_page',
    resume_ticket_id: validTicket,
  });
  assert.equal(manualRec?.resume_ticket_id, validTicket);

  // Disallowed on retry / edit_prompt / choose_tab
  for (const blockedAction of ['retry', 'edit_prompt', 'choose_tab']) {
    const rec = parseWorkbenchTurnRecovery({
      action: blockedAction,
      resume_ticket_id: validTicket,
    });
    assert.equal(rec?.resume_ticket_id, undefined);
  }

  // Malformed ticket rejected
  const badRec = parseWorkbenchTurnRecovery({
    action: 'choose_menu',
    resume_ticket_id: 'forged_ticket',
  });
  assert.equal(badRec?.resume_ticket_id, undefined);
});

test('shouldAppendRecoveryExtraHint includes workbenchPlan.policyBlocked', async () => {
  const { shouldAppendRecoveryExtraHint } = await import(
    '../node_modules/.cache/workbench-ux-helpers/workbenchUxHelpers.mjs'
  );
  assert.equal(shouldAppendRecoveryExtraHint('workbenchPlan.policyBlocked'), true);
});

test('collection resume keeps the owning tab and requires a live source and a valid dataset', () => {
  const rec = { action: 'resume_collection', resume_dataset_id: 'ds_' + '1'.repeat(32), target_tab_id: 'source' };
  const tabs = [{ tabId: 'owner' }, { tabId: 'source' }];
  assert.deepEqual(collectionResumeOptions(rec, 'owner', tabs), {
    resumeDatasetId: rec.resume_dataset_id, resumeOnCurrentPage: true, mentionTabIds: ['source'],
  });
  assert.deepEqual(collectionResumeOptions(rec, 'source', tabs).mentionTabIds, []);
  assert.equal(collectionResumeOptions(rec, 'owner', tabs.slice(0, 1)), null);
  assert.equal(collectionResumeOptions({ ...rec, resume_dataset_id: '../invalid' }, 'owner', tabs), null);
});

test('parseWorkbenchTurnRecovery validates resume_collection dataset id and progress counts', () => {
  const validDs = `ds_${'c'.repeat(32)}`;
  const rec = parseWorkbenchTurnRecovery({
    action: 'resume_collection',
    original_prompt: '统计各区县数量',
    resume_dataset_id: validDs,
    captured_pages: 2,
    captured_rows: 20,
    expected_rows: 60,
  });
  assert.equal(rec?.action, 'resume_collection');
  assert.equal(rec?.resume_dataset_id, validDs);
  assert.equal(rec?.captured_pages, 2);
  assert.equal(rec?.captured_rows, 20);
  assert.equal(rec?.expected_rows, 60);

  // Malformed resume_dataset_id or disallowed action drops dataset id
  const badId = parseWorkbenchTurnRecovery({
    action: 'resume_collection',
    resume_dataset_id: 'not_a_dataset',
    captured_pages: 0,
  });
  assert.equal(badId?.resume_dataset_id, undefined);
  assert.equal(badId?.captured_pages, undefined);

  const wrongAction = parseWorkbenchTurnRecovery({
    action: 'continue_on_current_page',
    resume_dataset_id: validDs,
  });
  assert.equal(wrongAction?.resume_dataset_id, undefined);
});

test('shouldShowLiveStageRail hides 4-stage data rail until a structured data pipeline stage begins', () => {
  assert.equal(shouldShowLiveStageRail([]), false);
  assert.equal(
    shouldShowLiveStageRail([{ kind: 'stage', stageId: 'preparing', status: 'running' }]),
    false,
  );
  assert.equal(
    shouldShowLiveStageRail([
      { kind: 'stage', stageId: 'preparing', status: 'done' },
      { kind: 'stage', stageId: 'planning', status: 'running' },
    ]),
    false,
  );
  assert.equal(
    shouldShowLiveStageRail([
      { kind: 'stage', stageId: 'navigating', status: 'done' },
      { kind: 'tool', toolName: 'workbench_open_tab', status: 'done' },
      { kind: 'tool', toolName: 'browser_snapshot', status: 'running' },
    ]),
    false,
  );
  for (const dataStage of ['binding', 'collecting', 'analyzing', 'delivering']) {
    assert.equal(
      shouldShowLiveStageRail([{ kind: 'stage', stageId: dataStage, status: 'running' }]),
      true,
    );
  }
});

test('parseWorkbenchTurnRecovery sanitizes, deduplicates, and caps quick_options', () => {
  const rec = parseWorkbenchTurnRecovery({
    action: 'edit_prompt',
    original_prompt: '打开百度搜 openclaw',
    quick_options: [
      '  在临时标签打开百度搜索 openclaw  ',
      '',
      123,
      '在临时标签打开百度搜索 openclaw',
      '改在当前系统内查找',
      '选项3',
      '选项4',
      '选项5应被截断',
    ],
  });
  assert.deepEqual(rec?.quick_options, [
    '在临时标签打开百度搜索 openclaw',
    '改在当前系统内查找',
    '选项3',
    '选项4',
  ]);

  const emptyRec = parseWorkbenchTurnRecovery({
    action: 'edit_prompt',
    quick_options: ['   ', null],
  });
  assert.equal(emptyRec?.quick_options, undefined);
});

test('isCompatibleTabOrigin matches www. siblings and http-to-https upgrades without downgrading', () => {
  assert.equal(isCompatibleTabOrigin('https://www.baidu.com/s?wd=openclaw', 'https://www.baidu.com'), true);
  assert.equal(isCompatibleTabOrigin('https://www.baidu.com/s?wd=openclaw', 'https://baidu.com'), true);
  assert.equal(isCompatibleTabOrigin('https://baidu.com/s?wd=openclaw', 'https://www.baidu.com'), true);
  assert.equal(isCompatibleTabOrigin('https://www.baidu.com/s?wd=openclaw', 'http://baidu.com'), true);
  assert.equal(isCompatibleTabOrigin('http://www.baidu.com/s?wd=openclaw', 'https://www.baidu.com'), false);
  assert.equal(isCompatibleTabOrigin('https://www.baidu.com:8443/s', 'https://www.baidu.com'), false);
  assert.equal(isCompatibleTabOrigin('https://evil.example.com/', 'https://www.baidu.com'), false);
  assert.equal(isCompatibleTabOrigin('javascript:alert(1)', 'https://www.baidu.com'), false);
  assert.equal(isCompatibleTabOrigin('', 'https://www.baidu.com'), false);
});
