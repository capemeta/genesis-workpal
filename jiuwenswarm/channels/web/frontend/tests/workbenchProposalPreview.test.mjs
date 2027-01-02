import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';
import { build } from 'esbuild';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';


const require = createRequire(import.meta.url);
const i18n = require('i18next');
const { outputFiles } = await build({
  stdin: {
    contents: `
      export { FlowProposalCard } from './FlowProposalCard';
      export { TaskMaintenance } from './TaskMaintenance';
      export { proposalPreview, proposalDraft } from './proposalPreview';
      export { consumePendingWorkflowsIntent } from './workbenchBridgeEvents';
    `,
    resolveDir: fileURLToPath(new URL('../src/genesis/workbench/', import.meta.url)),
  },
  bundle: true, write: false, jsx: 'automatic', platform: 'node', format: 'cjs', packages: 'external',
  loader: { '.css': 'empty', '.svg': 'text', '.png': 'text' },
  define: { 'import.meta.env': '{}' },
  plugins: [{
    name: 'proposal-fixture',
    setup(builder) {
      builder.onResolve({ filter: /useWorkbenchStore$/ }, () => ({ path: 'store', namespace: 'fixture' }));
      builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({
        contents: `
          export const isElectronWorkbenchAvailable = () => false;
          export const useWorkbenchStore = selector => selector(globalThis.studio);
          useWorkbenchStore.getState = () => globalThis.studio;
          export const resolveEffectiveExecMode = () => 'guided_auto';
          export const resolveEffectiveAgentId = () => 'agent';
        `,
      }));
    },
  }],
});
const loaded = { exports: {} };
new Function('module', 'require', outputFiles[0].text)(loaded, require);
const bundle = loaded.exports;
const { FlowProposalCard, TaskMaintenance, proposalPreview, proposalDraft } = bundle;
const proposal = {
  proposal_id: 'p', app_id: 'erp', app_name: 'ERP', task_id: 'task', tab_id: 'target', draft_id: 'version2',
  flow_name: 'Orders', source_row_count: 24, mode: 'batch_from_dataset', input_display: [], sample_preview: [],
  mapping_display: [{ target_ref: 'amount', target_label: 'Amount', source_column: 'price' }],
};
const target = {
  app_id: 'erp', task_id: 'task', draft_id: 'version2', tab_id: 'target', agent_id: 'agent',
  revision: 2, definition_digest: 'b'.repeat(64),
};
const receipt = {
  proposal_id: 'p', mode: proposal.mode, ok: false, execution_mode: 'dry_run', status: 'failed',
  processed_rows: 0, succeeded_rows: 0, total_rows: 24, mapping_failed_rows: 21,
  mapping_failed_indices: Array.from({ length: 20 }, (_, i) => i + 4),
  available_actions: ['check_mapping'], execution_blocker: 'preview_only', mapping_checked_rows: 24,
  proposed_trial_rows: 3, dispatched_rows: 0, mapping_valid: false, mapping_indices_truncated: true,
  missing_required_refs: ['amount'], studio_target: target,
};
const draft = {
  draft_id: target.draft_id, status: 'draft', purpose: 'automation', editable: true, pending: null,
  definition: { purpose: 'automation', steps: [] }, summary: { name: 'Exact version', parameters: [] },
  flow_ref: { ...target, namespace: 'scope' },
};
const context = { appId: 'erp', tabId: 'target', agent: 'agent', mode: 'guided_auto' };

test('old receipts are preview only and mismatched receipts cannot assert success or bind a draft', () => {
  const legacy = { ...receipt };
  for (const name of ['available_actions', 'execution_blocker', 'mapping_checked_rows', 'proposed_trial_rows',
    'dispatched_rows', 'mapping_valid', 'mapping_indices_truncated', 'missing_required_refs']) delete legacy[name];
  assert.equal(proposalPreview(legacy, proposal).failed, 21);
  assert.equal(proposalPreview(legacy, proposal).target, undefined);
  for (const patch of [{ ok: true }, { proposal_id: 'other' }, { dispatched_rows: 1 }, { total_rows: 25 },
    { mapping_failed_indices: [4] }, { mapping_valid: true }, { execution_mode: 'execute' }, { available_actions: ['execute'] }]) {
    assert.equal(proposalPreview({ ...receipt, ...patch }, proposal), null);
  }
  for (const change of [{ revision: 3 }, { definition_digest: 'changed' }, { task_id: 'other' }]) {
    assert.equal(proposalDraft({ ...target, ...change }, context, [draft]), null);
  }
  for (const change of [{ appId: 'other' }, { agent: 'other' }, { mode: 'read_only' }, { tabId: 'other' }]) {
    assert.equal(proposalDraft(target, { ...context, ...change }, [draft]), null);
  }
  assert.equal(proposalDraft(target, context, [{ ...draft, pending: {} }]), null);
  assert.equal(proposalDraft(target, context, [{ ...draft, editable: false }]), null);
  assert.equal(proposalDraft(target, context, [{ ...draft, summary: { ai_callable: false } }]), null);
});

test('card checks once, discloses the cap, and locates only the bound editable draft in Studio', async t => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
  const { window } = dom;
  Object.assign(globalThis, {
    window, document: window.document, CustomEvent: window.CustomEvent, HTMLElement: window.HTMLElement,
    localStorage: window.localStorage, IS_REACT_ACT_ENVIRONMENT: true,
    studio: {
      openTabs: ['sibling', 'target'].map(tabId => ({ tabId, title: tabId, appId: 'erp', embedded: true })),
      personalApps: [{ app_id: 'erp', name: 'ERP' }], orgApps: [], activeTabId: 'sibling', selectedAgentByTab: {},
      preferences: {},
    },
  });
  const root = createRoot(document.getElementById('root'));
  t.after(() => { act(() => root.unmount()); window.close(); });
  await i18n.changeLanguage('zh');
  const requests = [];
  let respond;
  let stale = false;
  const other = { ...draft, draft_id: 'older', summary: { name: 'Wrong version' } };
  globalThis.fetch = async (url, init) => {
    requests.push([url, init]);
    if (url.includes('task-drafts?')) return Response.json({ drafts: stale ? [other] : [other, draft] });
    return new Promise(resolve => { respond = payload => resolve(Response.json(payload)); });
  };
  const show = async props => act(async () => root.render(React.createElement(FlowProposalCard, {
    proposal, sessionId: 'wb_current', agentId: 'agent', mode: 'guided_auto', disabled: false,
    expectedOrigin: 'https://erp.example', ...props,
  })));
  const actions = () => document.querySelectorAll('button');
  for (const props of [{ mode: 'read_only' }, { historical: true }, { expectedOrigin: undefined }]) {
    await show(props);
    assert.equal(actions().length, 0);
  }
  await show({ disabled: true });
  assert.ok(actions()[0].disabled);
  await show({});
  await show({ proposal: { ...proposal, available_actions: [], execution_blocker: 'disabled' } });
  assert.equal(actions().length, 0);
  await show({});
  assert.equal(actions().length, 1);
  assert.match(actions()[0].textContent, /检查字段映射/);
  act(() => { actions()[0].click(); actions()[0].click(); });
  assert.equal(requests.length, 1);
  assert.ok(actions()[0].disabled);
  const [url, init] = requests[0];
  assert.ok(url.endsWith('/runtime/callable-flows/execute-proposal'));
  assert.deepEqual(JSON.parse(init.body), {
    wb_session_id: 'wb_current', agent_id: 'agent', proposal_id: 'p', mode: 'guided_auto',
    execution_mode: 'dry_run', sample_limit: 3, tab_id: 'target', expected_origin: 'https://erp.example',
  });
  await act(async () => respond(receipt));
  const status = document.querySelector('[role="status"]').textContent;
  assert.match(status, /24.*21.*0.*3/);
  assert.match(status, /Amount/);
  assert.match(status, /20.*4, 5, 6/);
  assert.doesNotMatch(status, /执行成功|已完成|确认执行/);
  assert.equal(actions().length, 2);
  act(() => actions()[1].click());
  await act(async () => root.render(React.createElement(TaskMaintenance)));
  assert.equal(document.querySelector('[data-testid="workbench-maintain-app"]').value, 'target');
  const selected = () => document.querySelector('.wfs-flow-item.is-active')?.textContent;
  assert.match(selected(), /Exact version/);
  assert.equal(bundle.consumePendingWorkflowsIntent(), null);
  stale = true;
  await act(async () => window.dispatchEvent(new CustomEvent('workpal:open-workflows-studio', {
    detail: { appId: 'erp', proposalTarget: target },
  })));
  assert.equal(selected(), undefined);
  assert.match(document.querySelector('[role="alert"]').textContent, /请在流程工作台重新选择/);
  assert.ok(requests.slice(1).every(([url, init]) => url.includes('task-drafts?') && init.method === 'GET'));

  const single = { ...proposal, mode: 'single', source_row_count: 0 };
  await show({ proposal: single });
  act(() => actions()[0].click());
  await act(async () => respond({
    ok: false, proposal_id: 'p', execution_mode: 'dry_run', mode: 'single', status: 'paused',
    total_rows: 1, processed_rows: 0, succeeded_rows: 0, mapping_failed_rows: 0, mapping_failed_indices: [],
  }));
  assert.match(document.querySelector('[role="status"]').textContent, /未发现缺值/);
  assert.doesNotMatch(document.body.textContent, /拟试跑范围|确认运行/);
  assert.equal(actions().length, 1);
  act(() => actions()[0].click());
  assert.equal(document.querySelector('[role="status"]'), null);
  await act(async () => respond({ ...receipt, ok: true, status: 'completed' }));
  assert.ok(document.querySelector('[role="alert"]'));
  assert.equal(actions().length, 1);
  act(() => actions()[0].click());
  const last = requests.at(-1)[1].signal;
  await act(async () => root.render(null));
  assert.ok(last.aborted);
  await act(async () => respond(receipt));
  assert.equal(document.body.textContent, '');
});
