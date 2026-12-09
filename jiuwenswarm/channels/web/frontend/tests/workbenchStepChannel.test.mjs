import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

await build({
  entryPoints: ['./src/genesis/workbench/stepChannel.ts'],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/workbench-step-channel/stepChannel.mjs',
});

const {
  resolveWorkbenchStepChannel,
  resolveWorkbenchTraceDisplayChannel,
} = await import('../node_modules/.cache/workbench-step-channel/stepChannel.mjs');

test('resolveWorkbenchStepChannel classifies exact browser UI operations as UI', () => {
  const uiOps = [
    'click',
    'navigate',
    'fill',
    'select',
    'scroll',
    'switch_tab',
    'go_back',
    'capture_screenshot',
    'inspect_page',
    'extract_table',
    'browser_click',
    'browser_navigate',
    'workbench_browser__browser_click',
    'mcp__playwright__browser_fill_form',
    'workbench_browser_snapshot',
    'workbench_capture_visible_table',
    'workbench_switch_target',
  ];
  for (const op of uiOps) {
    assert.equal(resolveWorkbenchStepChannel(op), 'UI', `expected UI for ${op}`);
  }
});

test('resolveWorkbenchStepChannel classifies API and Python operations accurately', () => {
  for (const op of [
    'list_apis',
    'read_api_data',
    'fetch_paginated',
    'capture_api',
    'workbench_list_apis',
    'workbench_export_api_data',
    'workbench_fetch_paginated_api',
  ]) {
    assert.equal(resolveWorkbenchStepChannel(op), 'API', `expected API for ${op}`);
  }

  for (const op of [
    'export_excel',
    'run_transform',
    'workbench_export_excel',
    'workbench_reconcile_datasets',
    'workbench_generate_reconciliation_reports',
  ]) {
    assert.equal(resolveWorkbenchStepChannel(op), 'Python', `expected Python for ${op}`);
  }
});

test('resolveWorkbenchStepChannel returns undefined for wait, control-flow, and non-UI host tools', () => {
  const nonUiOps = [
    '',
    '   ',
    null,
    undefined,
    'wait',
    'wait_for',
    'browser_wait_for',
    'human_checkpoint',
    'foreach_row',
    'workbench_list_datasets',
    'workbench_list_read_targets',
    'workbench_deliver_file',
    'run_workbench_automation_skill',
    'search_workbench_knowledge',
    'read_attachment',
    'bash',
    'read_file',
    'unknown_custom_tool',
  ];
  for (const op of nonUiOps) {
    assert.equal(resolveWorkbenchStepChannel(op), undefined, `expected undefined for ${String(op)}`);
  }
});

test('resolveWorkbenchTraceDisplayChannel prevents false UI pills on legacy or ambiguous trace items', () => {
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'navigate', channel: 'UI' }), 'UI');
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'click', channel: undefined }), 'UI');
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'list_apis', channel: 'API' }), 'API');
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'fetch_paginated', channel: 'UI' }), 'API');
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'wait', channel: 'UI' }), undefined);
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: 'workbench_deliver_file', channel: 'UI' }), undefined);
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: '', channel: 'UI' }), undefined);
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: '', channel: 'API' }), 'API');
  assert.equal(resolveWorkbenchTraceDisplayChannel({ type: '', channel: 'Python' }), 'Python');
});
