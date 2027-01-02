import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { build } from 'esbuild';
import { createRecorder } from '../../../desktop/electron/workbench_recording.cjs';

test('P5.3 teaching panel captures a real page, pauses, repairs, compiles and discards in a narrow drawer', {
  skip: !process.env.SWARM_TEST_MODULES,
}, async () => {
  const { chromium } = createRequire(import.meta.url)(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM });
  let recorder;
  try {
    const bundle = await build({
      stdin: {
        contents: `
          import { createRoot } from 'react-dom/client';
          import { useState } from 'react';
          import i18n from 'i18next';
          import { initReactI18next } from 'react-i18next';
          import { ReadProbe } from './src/genesis/workbench/ReadProbe';
          import { TeachingPanel, newTeaching } from './src/genesis/workbench/TeachingPanel';
          const root = createRoot(document.getElementById('root'));
          function Example() {
            const [editor, change] = useState(newTeaching());
            return editor ? <div data-testid="teaching-example">
              <ReadProbe tabId="tab" disabled={!!editor.live} repair={{scope:'c'.repeat(64), app_id:'orders',
                agent_id:'default',mode:'guided_auto',provider_revision:'c'.repeat(64),host:'helper.invalid'}} />
              <TeachingPanel tabId="tab" appId="orders" mode="guided_auto"
              editor={editor} agentId="default" change={change} disabled={false} /></div> : <button onClick={()=>change(newTeaching())}>Done</button>;
          }
          window.show = async (locale, resources) => {
            await i18n.use(initReactI18next).init({ lng: locale, resources: { [locale]: { translation: resources } } });
            window.jiuwenDesktop = { workbench: Object.fromEntries(['startRecording','pauseRecording','stopRecording',
              'getRecordingStatus','pickTargetElement'].map(k => [k,window[k]])) };
            window.jiuwenDesktop.workbench.pickTargetElement = (tab, opts) => {
              window.pickedTab = tab;
              return window.pickTargetElement(tab, opts);
            };
            window.jiuwenDesktop.workbench.onTabStateChanged = cb => { window.emitTab = cb; return () => {}; };
            root.render(<Example />);
          };`,
        resolveDir: process.cwd(), loader: 'tsx',
      },
      write: false, bundle: true, jsx: 'automatic', platform: 'browser',
      plugins: [{ name: 'teaching', setup(ctx) {
        ctx.onResolve({ filter: /workbenchApi$/ }, () => ({ path: 'api', namespace: 'fixture' }));
        ctx.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `
          export function reviseTask() { throw new Error('Unexpected call to reviseTask'); }
          export function automationStopReason() { throw new Error('Unexpected call to automationStopReason'); }
          export function favoriteTask() { throw new Error('Unexpected call to favoriteTask'); }
          export function reviseAutomationDraft() { throw new Error('Unexpected call to reviseAutomationDraft'); }
          export async function runAutomationDraft(scope, id, params) {
            window.preview = params;
            return { execution_mode: params.execution_mode, status: 'completed' };
          }
          export function saveTaskDraft() { throw new Error('Unexpected call to saveTaskDraft'); }
          export function switchTaskRevision() { throw new Error('Unexpected call to switchTaskRevision'); }
          export async function compileTeachingNote(scope, noteId, options) {
            if (!window.firstCompile) {
              window.firstCompile = { scope, noteId, options };
              throw new Error('compile failed');
            }
            window.retryCompile = { scope, noteId, options };
            return { ...base, catalog: { requires_batch: true, effective_inputs: [
              { ref:'arg_1', referenced:true, label:'Region', required:true },
              { ref:'arg_2', referenced:false, label:'Unused', required:true }
            ] } };
          }
          const base = { draft_id:'wbd_'+'a'.repeat(64), flow_ref:{namespace:'c'.repeat(64),task_id:'task_'+'a'.repeat(48),revision:1,definition_digest:'b'.repeat(64)},
            definition:{schema_version:2,purpose:'verified',steps:[{op:'data.collect'}]},status:'draft', runnable:false, summary: {
            name:'Inventory', sources:[{kind:'api',app_id:'orders'}], goals:[{kind:'metric'}],
            parameters:[{target:'s1.team',type:'string',mode:'ask'}], exclusions:[] } };
          export async function fetchTaskDrafts(){ return { scope:'c'.repeat(64), access:{design:true}, repair:{host:'helper.invalid',revision:'c'.repeat(64)}, drafts:[base] } }
          export async function requestRepair(context,candidates) {
            window.repairPayload = candidates;
            return {advisory:true,index:window.wrong ? 22 : 0};
          }
          export async function saveTeaching(data){
            if (window.sent) throw new Error('Original note must not be saved twice');
            window.sent=data;
            return {...base, draft_id:'wbd_'+'b'.repeat(64), summary:{ ...base.summary, name:data.name,
              goals:base.summary.goals,
              teaching:{version:3,steps:data.steps,gaps:data.gaps} }};
          }` }));
      }}],
    });
    for (const lang of ['zh','en']) {
      const resources = JSON.parse(readFileSync('src/i18n/locales/' + lang + '.json','utf8'));
      const words = resources.workbenchTeaching;
      const page = await browser.newPage({ viewport: { width: 344, height: 820 } });
      page.setDefaultTimeout(3200);
      const site = await browser.newPage();
      await site.setContent('<input type="text"><button>Find</button>');
      const frame = { executeJavaScript: code => site.evaluate(code) };
      await page.exposeFunction('startRecording', async () => {
        recorder = createRecorder({ isDestroyed: () => false, mainFrame: frame }, () => [frame], 4);
        await recorder.tick();
        return recorder.status();
      });
      await page.exposeFunction('pauseRecording', (_, id, value) => recorder.pause(value));
      await page.exposeFunction('getRecordingStatus', () => recorder.status());
      await page.exposeFunction('stopRecording', () => recorder.stop());
      let index = 0;
      await page.exposeFunction('pickTargetElement', (_, opts) => {
        if (opts.kind === 'candidates') return {ok:true,ticket:'case',candidates:[{relation:'next',symbol:'image'}]};
        if (['review','confirm'].includes(opts.kind)) {
          assert.equal(opts.index,0);
          return {ok:true,documentKey:'doc',locator:{by:'id',value:'new-next'}};
        }
        if (opts.kind === 'preview') {
          assert.equal(opts.layout.samples.length, 2);
          return ++index <= 5 ? {ok:true,observed:2} : {ok:false,reason:'PICKER_STALE'};
        }
        return {ok:true,picked:true,documentKey:'doc',locator:{by:'id',value:'r'+(++index)}};
      });
      await page.setContent('<main id="root"></main>');
      await page.addStyleTag({ path: 'src/genesis/workbench/workbench.css' });
      await page.addScriptTag({ content: bundle.outputFiles[0].text });
      await page.evaluate(([lang, data]) => window.show(lang, data), [lang, resources]);
      await page.getByTestId('workbench-probe-open').press('Enter');
      for (const id of ['region','first','second']) {
        const pick = page.getByTestId('workbench-pick-' + id);
        await pick.click({ trial:true });
        await pick.press('Enter');
        await pick.locator('bdi').waitFor();
      }
      await page.getByTestId('workbench-probe-field').fill('code');
      await page.getByTestId('workbench-probe-read').click();
      await page.getByTestId('workbench-probe-observation').waitFor();
      await page.getByTestId('workbench-probe-authorized').click();
      await page.getByTestId('workbench-probe-web').click();
      assert.equal(await page.getByTestId('workbench-probe-field').inputValue(),'code');
      assert.equal(await page.getByTestId('workbench-probe-observation').count(),0);
      await page.getByTestId('workbench-probe-read').click();
      await page.getByTestId('workbench-probe-observation').waitFor();
      await page.evaluate(() => window.emitTab({tabId:window.pickedTab,loading:true}));
      await page.getByTestId('workbench-probe-observation').waitFor({state:'detached',timeout:1500});
      await page.getByTestId('workbench-probe-read').click();
      await page.getByText(resources.workbenchProbe.error).waitFor();
      assert.equal(await page.getByTestId('workbench-probe-observation').count(),0);
      const probe = key => page.getByTestId('workbench-probe-' + key);
      await page.getByTestId('workbench-pick-within').click();
      await page.getByTestId('workbench-pick-next').click();
      await probe('suggest').click();
      assert.equal(await page.evaluate(() => window.repairPayload),undefined);
      assert.match(await page.getByTestId('teaching-example').innerText(),/helper\.invalid/);
      await page.evaluate(() => window.wrong=true);
      await probe('approve').click();
      await page.getByText(resources.workbenchProbe.unavailable).waitFor();
      assert.equal(await probe('adopt').count(),0);
      await page.evaluate(() => window.wrong=false);
      await probe('suggest').click();
      await probe('approve').click();
      await probe('adopt').waitFor();
      assert.deepEqual(await page.evaluate(() => window.repairPayload),[{relation:'next',symbol:'image'}]);
      assert.doesNotMatch(await page.getByTestId('workbench-pick-next').innerText(),/new-next/);
      await probe('adopt').click();
      await page.getByTestId('workbench-pick-next').getByText('new-next').waitFor();
      assert.equal(await probe('observation').count(),0);
      const btn = key => page.getByRole('button', { name: words[key], exact: true });
      await btn('start').click();
      await btn('pause').waitFor();
      await site.locator('input').fill('private-raw');
      await btn('pause').click();
      await btn('resume').waitFor();
      await site.locator('input').fill('private-paused');
      await btn('resume').click();
      await btn('pause').waitFor();
      await site.locator('button').dblclick();
      await btn('stop').click();
      await page.locator('li').nth(2).waitFor();
      assert.equal(await page.locator('li').count(), 3);
      // The compact recorder now saves the original and compiles it. Editing belongs to the studio.
      await btn('append').click();
      await btn('pause').waitFor();
      await site.locator('button').click();
      await btn('stop').click();
      await page.getByTestId('teaching').locator('li').nth(3).waitFor();
      await page.getByTestId('workbench-teaching-name-input').fill('Weekly inventory');
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      const save = page.getByTestId('workbench-teaching-save-compile-btn');
      await save.click();
      await page.getByText(words.invalid).waitFor();
      assert.equal(await page.getByTestId('teaching-compiled-card').count(), 0);
      await save.click();
      await page.getByTestId('teaching-compiled-card').waitFor();
      const saved = await page.evaluate(() => window.sent);
      assert.equal(saved.steps.length, 4);
      assert.equal(saved.version, 3);
      assert.ok(saved.steps.every(step => step.frame_origin === 'main'));
      assert.equal(saved.steps[1].control_ref, saved.steps[2].control_ref);
      assert.notEqual(saved.steps[2].control_ref, saved.steps[3].control_ref);
      assert.ok(saved.steps.every(step => saved.controls[step.control_ref]));
      assert.equal(saved.name, 'Weekly inventory');
      const first = await page.evaluate(() => window.firstCompile);
      assert.equal(first.noteId, 'wbd_'+'b'.repeat(64));
      assert.deepEqual(await page.evaluate(() => window.retryCompile), first);
      assert.doesNotMatch(JSON.stringify(saved), /private-|eventId|recordingId/);
      assert.doesNotMatch(await page.innerText('#root'), /workbenchTeaching\./);
      const preview = page.getByTestId('workbench-teaching-debug-run-btn');
      await preview.click();
      assert.equal(await page.evaluate(() => window.preview), undefined);
      await page.getByText(/Region/, { exact: false }).last().waitFor();
      assert.equal(await page.getByTestId('teaching-param-arg_2').count(), 0);
      await page.getByTestId('teaching-param-arg_1').fill('A01');
      await preview.click();
      await page.getByTestId('teaching-debug-passed').waitFor();
      const params = await page.evaluate(() => window.preview);
      assert.equal(params.execution_mode, 'dry_run');
      assert.deepEqual(params.inputs, { arg_1:'A01' });
      assert.equal(await page.getByTestId('teaching-debug-passed').innerText(), words.debugPassed);
      await page.getByTestId('teaching-param-arg_1').fill('B02');
      assert.equal(await page.getByTestId('teaching-debug-passed').count(), 0);
      await page.getByTestId('workbench-teaching-done-btn').click();
      await page.getByText('Done', { exact: true }).click();
      await btn('start').click();
      await btn('pause').waitFor();
      await site.locator('button').click();
      await page.getByTestId('teaching-latest').waitFor();
      await btn('discard').click();
      await btn('keep').click();
      await btn('discard').click();
      await btn('discard').click();
      await page.getByText('Done', { exact: true }).waitFor();
      assert.equal(recorder.status().recording, false);
      await page.close();
      await site.close();
    }
  } finally {
    if (recorder?.status().recording) await recorder.stop();
    await browser.close();
  }
});

test('C7 dataset mapping follows the selected range and rejects incomplete uploads', {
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
          import { UpgradeDatasetModal } from './src/genesis/workbench/AutomationBatchModal';
          const steps = ['before','city','region','after'].map(label => ({
            id: label, label, blocked: false, op: 'browser.fill', parameter: { source: 'input' },
          }));
          window.show = async (locale, resources) => {
            await i18n.use(initReactI18next).init({ lng: locale, resources: { [locale]: { translation: resources } } });
            createRoot(document.getElementById('root')).render(
              <UpgradeDatasetModal steps={steps} open busy={false} formFields={[]} onClose={()=>{}}
                onUpload={async file => ({filename:file.filename, dataset_id:'ds_1', row_count:1,
                  headers:['order','before','city','region','after'], truncated:file.filename === 'large.csv'})}
                onConfirm={async payload => { window.sent = payload; }} />
            );
          };`,
        resolveDir: process.cwd(), loader: 'tsx',
      },
      write: false, bundle: true, jsx: 'automatic', platform: 'browser',
    });
    for (const lang of ['zh', 'en']) {
      const page = await browser.newPage();
      const resources = JSON.parse(readFileSync('src/i18n/locales/' + lang + '.json', 'utf8'));
      await page.setContent('<div id="root"></div>');
      await page.addScriptTag({ content: bundle.outputFiles[0].text });
      await page.evaluate(([lang, data]) => window.show(lang, data), [lang, resources]);
      const range = page.getByTestId('workbench-batch-range');
      const submit = page.getByTestId('workbench-upgrade-dataset-submit');
      const upload = name => page.getByTestId('workbench-dataset-file-input')
        .setInputFiles({ name, mimeType: 'text/csv', buffer: Buffer.from('order,city\\n1,A01') });
      await upload('large.csv');
      await page.getByText(resources.workbenchFlow.studio.datasetIncomplete).waitFor();
      assert.equal(await submit.isDisabled(), true);
      await upload('orders.csv');
      const key = page.getByTestId('workbench-dataset-key');
      await key.waitFor();
      assert.equal(await submit.isDisabled(), true);
      await key.selectOption('order');
      assert.equal(await submit.isDisabled(), true);
      await range.locator('select').first().selectOption('2');
      await range.locator('select').last().selectOption('1');
      assert.equal(await submit.isDisabled(), true);
      await range.locator('select').first().selectOption('1');
      await range.locator('select').last().selectOption('2');
      assert.deepEqual(await range.locator('li').allTextContents(), ['city', 'region']);
      await submit.click();
      const payload = await page.evaluate(() => window.sent);
      assert.deepEqual(payload.step_ids, ['city', 'region']);
      assert.deepEqual(payload.field_mapping, { city: 'city', region: 'region' });
      assert.equal(payload.key_header, 'order');
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
