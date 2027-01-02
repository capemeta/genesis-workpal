import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

test('A reopened finance run downloads only the displayed reconciliation and clears a rejected result', {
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
          import { OrderCheckResult } from './src/genesis/workbench/OrderCheckResult';
          window.show = async (locale, resources) => {
            await i18n.use(initReactI18next).init({lng:locale, resources:{[locale]:{translation:resources}}});
            const check = {role:'finance', order_run:'run_0123456789ab', month:'2026-12', orders:{app:'orders'}};
            const result = {run_id:'run_abcdef012345', execution_mode:'execute', status:'completed',read_page:{check,matched:3}};
            createRoot(document.getElementById('root')).render(
              <OrderCheckResult scope={{app_id:'finance',agent_id:'default',mode:'guided_auto'}} result={result} />
            );
          };`,
        resolveDir: process.cwd(), loader: 'tsx',
      },
      write: false, bundle: true, jsx: 'automatic', platform: 'browser',
      plugins: [{ name: 'local-interface', setup(ctx) {
        ctx.onResolve({ filter: /^\.\.\/\.\.\/(i18n|utils\/env)$/ }, ({ path }) => ({ path, namespace: 'fixture' }));
        ctx.onLoad({ filter: /.*/, namespace: 'fixture' }, ({ path }) => ({
          contents: path.endsWith('env') ? 'export const getApiBase=()=>"https://fixture.test";' :
            'export {default} from "i18next";', resolveDir: process.cwd(),
        }));
      } }],
    });
    for (const lang of ['zh','en']) {
      const page = await browser.newPage();
      const resources = JSON.parse(readFileSync('src/i18n/locales/' + lang + '.json', 'utf8'));
      const words = resources.workbenchFlow.studio;
      const digest = 'a'.repeat(64);
      const requests = [];
      await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        if (url.pathname === '/') return route.fulfill({ contentType:'text/html', body:'<div id="root"></div>' });
        requests.push(url);
        if (requests.length === 1) {
          return route.fulfill({json:{
            order_run:'run_0123456789ab', finance_run:'run_abcdef012345', month:'2026-12',
            order_app:'orders',finance_app:'finance', matched:1, different:1, left_only:1, right_only:1,
            order_count:3, finance_count:3, entity:'HQ', as_of:'2027-01-01T00:00:00Z',
            order_total:'11.00', posted_total:'10.99', net:'0.01', result_digest:digest,
          }});
        }
        if (requests.length === 2) return route.fulfill({
          contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', body:'fixture',
        });
        return route.fulfill({status:409, json:{error:{code:'ORDER_CHECK_SOURCE_CHANGED'}}});
      });
      await page.goto('https://fixture.test/');
      await page.addScriptTag({ content:bundle.outputFiles[0].text });
      await page.evaluate(([lang, data]) => window.show(lang, data), [lang, resources]);
      await page.getByText(words.checkNow).click();
      const download = page.getByText(words.checkDownload);
      const pending = page.waitForEvent('download');
      await download.click();
      assert.equal((await pending).suggestedFilename(), 'orders-finance-run_abcdef012345.xlsx');
      assert.equal(requests[1].searchParams.get('result_digest'), digest);
      assert.equal(requests[1].searchParams.get('app_id'), 'finance');
      await download.click();
      await page.getByRole('alert').waitFor();
      assert.equal(await download.count(), 0);
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
