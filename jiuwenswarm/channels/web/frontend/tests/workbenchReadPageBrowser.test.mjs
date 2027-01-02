import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

test('Read-only task cards require a matching preview and invalidate it on input change', {
  skip: !process.env.SWARM_TEST_MODULES,
}, async () => {
  const { chromium } = createRequire(import.meta.url)(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM });
  try {
    const bundle = await build({
      stdin: {
        contents: `
          import { createRoot } from 'react-dom/client';
          import i18n from 'i18next';
          import { initReactI18next } from 'react-i18next';
          import { TaskDraftList } from './src/genesis/workbench/TaskDraftCards';
          window.show = async (locale, resources) => {
            await i18n.use(initReactI18next).init({lng:locale, resources:{[locale]:{translation:resources}}});
            window.requests = [];
            createRoot(document.getElementById('root')).render(
              <TaskDraftList appId="orders" agentId="default" mode={window.paging ? 'guided_auto' : 'read_only'} disabled={false}
                tabId="tab" tabUrl="https://orders.test/table" onTrial={()=>{}} />
            );
          };`,
        resolveDir: process.cwd(), loader: 'tsx',
      },
      write: false, bundle: true, jsx: 'automatic', platform: 'browser',
      plugins: [{ name: 'page-reuse', setup(ctx) {
        ctx.onResolve({ filter: /workbenchApi$/ }, () => ({ path: 'api', namespace: 'fixture' }));
        ctx.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `
          export const automationStopReason = value => value;
          const reject = () => {
            throw new Error("Unexpected mutation");
          };
          export { reject as reviseAutomationDraft, reject as reviseTask, reject as favoriteTask,
            reject as saveTaskDraft, reject as switchTaskRevision };
          export const fetchTaskDrafts = async () => ({
            scope:'c'.repeat(64), access:{design:true}, entries:[], drafts:[{
              draft_id:'page', purpose:'automation', status:'draft', runnable:false, editable:false,
              definition:{purpose:'automation', steps:[{op:'table.for_each_row'}]},
              flow_ref:{task_id:'orders', revision:1, definition_digest:'a'.repeat(64)},
              summary:{name:'Orders', risk_tier:'readonly'},
              catalog:{parameterized_page:true, admission_category:window.paging ? 'guarded_paging' : 'strict_readonly', read_paging:window.paging,
                effective_inputs:[{ref:'arg_1', label:'Status', referenced:true, required:true}]}
            }],
          });
          export const runAutomationDraft = async (scope, id, options, signal) => {
            window.requests.push({scope,id,options});
            if (window.waitForStop && options.confirm_page_turns) {
              return new Promise((_,reject) => signal.addEventListener('abort', () => reject(new Error('aborted'))));
            }
            return {run_id:'run_' + window.requests.length, status:'completed',
              execution_mode:options.execution_mode, read_page:{scope:window.paging || 'current_page', rows:3, matched:1, pages:2, expected_pages:2, expected_rows:6, max_pages:20, max_rows:5000}};
          };` }));
      } }],
    });
    for (const lang of ['zh','en']) for (const paging of [undefined, 'read_next', 'read_append']) {
      const page = await browser.newPage();
      const resources = JSON.parse(readFileSync('src/i18n/locales/' + lang + '.json', 'utf8'));
      await page.setContent('<div id="root"></div>');
      await page.addScriptTag({ content:bundle.outputFiles[0].text });
      await page.evaluate(([lang, data, scope]) => { window.paging = scope; return window.show(lang, data); }, [lang, resources, paging]);
      await page.getByTestId('workbench-automation-quickrun-page').click();
      const input = page.getByTestId('workbench-automation-params-page').locator('input');
      const action = page.getByTestId('workbench-automation-exec-params-page');
      const words = resources.workbenchFlow.studio;
      const confirm = paging ? words.confirmPaging : words.executePage;
      await action.click();
      assert.equal(await page.evaluate(() => window.requests.length), 0);
      await input.fill('Open');
      await action.click();
      await action.getByText(confirm).waitFor();
      await input.fill('Closed');
      assert.equal(await action.innerText(), words.previewPage);
      await action.click();
      await action.getByText(confirm).waitFor();
      await action.click();
      await action.getByText(words.previewPage).waitFor();
      const requests = await page.evaluate(() => window.requests);
      assert.deepEqual(requests.map(item => item.options.execution_mode), ['dry_run','dry_run','execute']);
      assert.equal(requests[2].options.preview_run_id, 'run_2');
      assert.deepEqual(requests[2].options.inputs, {arg_1:'Closed'});
      assert.equal(requests[2].scope.mode, paging ? 'guided_auto' : 'read_only');
      assert.equal(requests[0].options.confirm_page_turns, undefined);
      assert.equal(requests[2].options.confirm_page_turns, paging ? true : undefined);
      assert.equal(requests[2].id, 'page');
      if (paging) {
        await page.evaluate(() => { window.waitForStop = true; });
        await action.click();
        await action.getByText(confirm).waitFor();
        await action.click();
        await page.getByText(words.stopPaging, {exact:true}).click();
        await page.getByText(words.pagingStopped).waitFor();
        assert.equal(await action.innerText(), words.previewPage);
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
