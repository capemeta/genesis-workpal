import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

test('Publishing requires a reviewed regression for this exact revision and revocation removes the approval', {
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
          import { ExperienceReview } from './src/genesis/workbench/ExperienceReview';
          const root = createRoot(document.getElementById('root'));
          window.show = async (locale, resources) => {
            await i18n.use(initReactI18next).init({lng:locale, resources:{[locale]:{translation:resources}}});
            const scope = {app_id:'orders', agent_id:'default', mode:'read_only'};
            const draft = {draft_id:'draft', edit_version:'a'.repeat(64), flow_ref:{revision:2, definition_digest:'d'},
              summary:{ai_callable:false}, catalog:{experience:{origin:'https://site.test',path:'/form',source:'r1',
              fields:{field_1:{tag:'SPAN',parent:'DIV'},field_2:{tag:'SPAN',parent:'DIV'}},match_field:'field_2'},
              targets:{t_field_1:{strategies:[{by:'css_safe',selector:'.headline'}]},
                t_field_2:{strategies:[{by:'css_safe',selector:'.alternate'}]}}}};
            window.learn = () => root.render(<ExperienceReview
              key="source" scope={scope} draft={{...draft, catalog:{...draft.catalog, experience:null}}}
              result={{run_id:'source', status:'completed', revision:2, draft_id:'draft', definition_digest:'d',
                execution_mode:'execute', learnable:true, learning_fields:{title:'.headline',second:'.alternate'}}}
              onChange={() => {}} />);
            window.render = (revision, status, run_id) => {
              const result = {run_id, status, revision, draft_id:'draft',definition_digest:'d',execution_mode:'dry_run'};
              root.render(<ExperienceReview scope={scope} draft={draft} result={result} key={run_id}
                onChange={next => { Object.assign(draft,next); window.render(2,'completed',next.edit_version); }} />);
            };
            window.render(1,'completed','run_1');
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
      const calls = [];
      await page.route('**/*', async route => {
        if (new URL(route.request().url()).pathname === '/') {
          return route.fulfill({ contentType:'text/html', body:'<div id="root"></div>' });
        }
        calls.push(route.request().postDataJSON());
        return route.fulfill({json:{summary:{ai_callable:calls.length === 1},edit_version:'b'.repeat(64)}});
      });
      await page.goto('https://fixture.test/');
      await page.addScriptTag({ content:bundle.outputFiles[0].text });
      await page.evaluate(([lang, data]) => window.show(lang, data), [lang, resources]);
      const publish = page.getByText(words.publishRead);
      await publish.waitFor();
      assert.equal(await page.locator('code').count(), 3);
      assert.match(await page.locator('code').last().innerText(), /\.alternate/);
      await page.getByText(words.matchValue).waitFor();
      assert.equal(await publish.isDisabled(), true);
      await page.evaluate(() => window.render(2,'completed','run_2'));
      await page.getByRole('checkbox').check();
      await page.evaluate(() => window.render(2,'failed','run_3'));
      await page.getByText(words.regressionRequired).waitFor();
      assert.equal(await publish.isDisabled(), true);
      await page.evaluate(() => window.render(2,'completed','run_4'));
      await page.getByRole('checkbox').check();
      await publish.click();
      await page.getByText(words.revokeRead).click();
      await publish.waitFor();
      assert.equal(await publish.isDisabled(), true);
      assert.equal(calls[0].reviewed, true);
      assert.equal(calls[0].regression_run_id, 'run_4');
      assert.equal(calls[1].expected_edit_version, 'b'.repeat(64));
      assert.equal(calls[1].regression_run_id, undefined);
      await page.evaluate(() => window.learn());
      const learn = page.getByText(words.learnRead);
      await learn.waitFor();
      assert.equal(await learn.isDisabled(), true);
      await page.getByRole('combobox').selectOption('second');
      await learn.click();
      await page.waitForFunction(() => !document.querySelector('[aria-busy=true]'));
      assert.equal(calls[2].match_field, 'second');
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
