import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';

test('scope, recovery and permissions remain usable in a narrow WorkPal drawer', {
  skip: !process.env.SWARM_TEST_MODULES,
}, async () => {
  const { chromium } = createRequire(import.meta.url)(resolve(process.env.SWARM_TEST_MODULES, 'playwright'));
  const browser = await chromium.launch({ executablePath: process.env.WORKPAL_TEST_CHROMIUM || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 344, height: 820 } });
    const bundle = await build({
      stdin: {
        contents: `
          import { createRoot } from 'react-dom/client';
          import i18n from 'i18next';
          import { initReactI18next } from 'react-i18next';
          import { VerifiedDraftCard, TaskDraftList } from './src/genesis/workbench/TaskDraftCards';
          import { WorkbenchSkillRunnerView } from './src/genesis/workbench/WorkbenchSkillRunnerView';
          import { WorkbenchStorage } from './src/genesis/workbench/WorkbenchStorage';
          import { WorkbenchScopeCard, TaskPlanCard } from './src/genesis/workbench/WorkbenchScopeCard';
          import { WorkbenchCollectionCard } from './src/genesis/workbench/WorkbenchCollectionCard';
          import { WorkbenchSlashMenu, removeSlashQuery } from './src/genesis/workbench/WorkbenchSlashMenu';
          import { matchesDraftTrial, parseTaskPlan } from './src/genesis/workbench/verification';
          import { enabledRead } from './src/genesis/workbench/TaskDraftCards';
          window.star = undefined;
          window.trial = undefined;
          const root = createRoot(document.getElementById('drawer'));
          window.unmount = () => root.unmount();
          window.pickSkill = () => {
            const live = {flow_ref:{namespace:'c'.repeat(64),task_id:'task_'+'a'.repeat(48),revision:1,definition_digest:'b'.repeat(64)},
            definition:{schema_version:2,purpose:'verified',steps:[{op:'data.collect'}]},status:'draft',runnable:false,activation:{status:'active',passed:2,activation_id:'a'.repeat(32),version:'f'.repeat(64)}};
            window.valid = [live, {...live,activation:{...live.activation,passed:1}},
              {...live,activation:{...live.activation,status:'invalid'}}, {...live,activation:null}].map(enabledRead);
            window.remaining = removeSlashQuery('核对 /库存保留差异并交付 Excel', 3, '库存');
            window.picked = [];
            root.render(<div style={{paddingTop:440}}><div className="gwb-ai-composer"><WorkbenchSlashMenu open state="ready" query="" onClose={() => {}}
              items={[{slug:'guide',name:'Guide',kind:'method',revision:'d'.repeat(64),badge:'AI',description:'Review'},
                {slug:'stock',name:'Stock',kind:'read',badge:'Read',description:'Confirm'}]}
              onSelect={item => window.picked.push(item)} /></div></div>);
          };
          window.show = async (locale, resources, snapshot = false) => {
            window.cleanupCalls = 0;
            window.acceptFixed = false;
            window.invalid = false;
            await i18n.use(initReactI18next).init({ lng: locale, resources: { [locale]: { translation: resources } } });
            const plan = { sources: [{ tab_id: 'tab_a', grain: 'order', key_path: 'id',
              url: 'https://example.test/orders', scope_digest: 'f'.repeat(64), scope_values: { team: 'West' } }],
              metrics: [{ metric: 'sum', value_column: 'cost', measure_unit: 'CNY',
                date_column:'day', time_bucket:'day', from_date:'2024-02-01', until_date:'2024-03-01' }], comparisons: [], formats: [], charts: true };
            const calendar = {time_zone:'Asia/Shanghai', business_date:'2024-03-02', ranges:{
              g1:{ period:'previous_month', start:'2024-02-01', end_exclusive:'2024-03-01' }
            }};
            const {measure_unit, ...metric} = plan.metrics[0];
            const draft = { version:3, original:'Read stock', intent_digest:'e'.repeat(64), token:'a'.repeat(32),
              draft_id:'wbd_'+'f'.repeat(64), pin:{calendar, entry_id:null, activation_id:null, entry_digest:'b'.repeat(64),
                flow_ref:{revision:2, namespace:'d'.repeat(64),task_id:'task_'+'f'.repeat(48),definition_digest:'f'.repeat(64)},
                coverage:[{goal_id:'g1',kind:'metric',evidence:'g1.metric',step_ids:['metric_1']}]},
              intent:{ route:'data', full_scope:true, exclusions:[], goals:[{kind:'metric',metric,quote:'stock'}],
                sources:[{kind:'api',tab_id:'tab_a',record_key:'id',scope_filters:{team:'West'}}]},
              read_contract:{...plan,version:2,charts:false,sources:[{...plan.sources[0],app_id:'orders'}]} };
            const reviewed = parseTaskPlan(draft,'Read stock');
            const bad = structuredClone(draft);
            bad.pin.calendar.ranges.g1.end_exclusive = '2024-03-02';
            const scoped = structuredClone(draft);
            scoped.activation_id = scoped.pin.activation_id = 'a'.repeat(32);
            scoped.pin.entry_id = 'local';
            const entry = parseTaskPlan(scoped, 'Read stock');
            const trial = { draft_id:scoped.draft_id,flow_ref:scoped.pin.flow_ref,activation_id:scoped.activation_id,
              entry_id:'local',entry_key:scoped.pin.entry_digest,values:{} };
            window.calendarChecks = [!!reviewed, !!parseTaskPlan(bad, 'Read stock'), matchesDraftTrial(entry,trial),
              matchesDraftTrial(entry,{...trial,entry_id:'all'}), matchesDraftTrial(entry,{...trial,entry_key:'0'.repeat(64)})];
            const props = { t: i18n.t.bind(i18n), onDraft: value => window.draft = value, onPage: () => window.pageClick = true };
            root.render(<>
              <WorkbenchScopeCard t={props.t} plan={plan} tabName={() => 'Orders'} onConfirm={() => window.plan = plan} />
              <TaskPlanCard t={props.t} plan={snapshot === 'calendar' ? reviewed : { original: 'Read stock', draft_id: snapshot ? 'draft' : undefined, read_contract: snapshot ? plan : undefined, intent: {
                goals: [{ quote: 'stock', metric: { metric: 'count' } }], exclusions: ['No exports'],
                sources: [{ kind: 'mcp', server: 'inventory', tool: 'list', path: ['rows'], arguments: { area: 'A'.repeat(120) } }],
              } }} disabled={false} onConfirm={v => window.selected = v.original} onEdit={v => window.edit = v} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'partial', reason: 'COLLECTION_TOTAL_CONFLICT',
                conflicting_page: 2, expected_rows: 20, conflicting_rows: 2, recovery: 'retry' } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', reason: 'COLLECTION_AUTH_EXPIRED',
                recovery: 'access' } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', reason: 'TABLE_ROWS_UNSUPPORTED',
                issue: { page: 2, position: 4 }, recovery:'export' } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', channel: 'vision_extract',
                reason: 'VISION_VISIBLE_ONLY', captured_rows: 5 } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', mode: 'page_total',
                expected_rows: 123, captured_rows: 0 } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'partial', reason: 'DOM_LIMIT_PREDICTED',
                expected_pages: 1000, expected_rows: 50000, limits: { pages: 200, rows: 10000 } } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'partial', reason: 'ROW_LIMIT_REACHED',
                captured_pages: 200, captured_rows: 10000, limits: { pages: 200, rows: 10000 } } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', mode: 'count',
                captured_rows: 385, expected_rows: 399, captured_pages: 10, recovery: 'export', reason: 'ROW_COUNT_CONFLICT' } }} />
              <WorkbenchCollectionCard {...props} item={{ coverage: { status: 'unknown', metric: 'sum', total: '13',
                preview: {count: 2, items:[{label:'East',value:'10'}, {label:'West',value:'3'}]} } }} />
              <VerifiedDraftCard source={{ entryKey:'8'.repeat(64),app_id:'orders',agent_id:'default',
                mode:'guided_auto',run_id:'run-entry' }} disabled={false} />
              <VerifiedDraftCard source={{ original: 'Read inventory', intent: {
                goals: [{ kind:'metric', quote:'Read inventory', metric: { metric:'sum',value_column:'cost',
                  date_column:'day', time_bucket:'day', from_date:'2024-02-01', until_date:'2024-03-01' } }], context: [], exclusions:['No sharing'],
                sources:[{kind:'api',tab_id:'tab_a'}]},
                run_id:'run-test', contract: { ...plan, charts:false, sources:[{ ...plan.sources[0],app_id:'orders' }] } }} disabled={false} />
              <TaskDraftList appId="orders" agentId="default" mode="guided_auto" disabled={false}
                onMethod={(method) => window.method = method} onTrial={(prompt, trial) => window.trial = { prompt, trial }} />
              <WorkbenchSkillRunnerView slug="orders" appId="orders" execMode="guided_auto" tabId="tab_a"
                agentId="default" existingRun={{sessionId:'session',instanceId:'instance',runId:'run-a'}} />
              <WorkbenchStorage sessionId="wb_storage" busy={false} />
            </>);
          };
        `, resolveDir: process.cwd(), loader: 'tsx',
      },
      bundle: true, write: false, jsx: 'automatic', platform: 'browser',
      plugins: [{ name: 'local-quota-fixture', setup(ctx) {
        ctx.onResolve({ filter: /workbenchApi$/ }, () => ({ path: 'quota', namespace: 'fixture' }));
        ctx.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `
          export function automationStopReason() { throw new Error('Unexpected call to automationStopReason'); }
          export function reviseAutomationDraft() { throw new Error('Unexpected call to reviseAutomationDraft'); }
          export function runAutomationDraft() { throw new Error('Unexpected call to runAutomationDraft'); }
          export class WorkbenchApiError extends Error {}
          export async function getWorkbenchRun(){return {run_id:'run-a',state_version:2,step_index:2,goal_count:5,
            actions:[],status:'paused',verification:'unknown',reason_key:null,observed_rows:null};}
          export async function updateWorkbenchRun(){throw Error();}
          const saved = { edit_version:'d'.repeat(64), draft_id:'wbd_'+'a'.repeat(64), prompt:'Inventory', flow_ref:{namespace:'c'.repeat(64),task_id:'task_'+'a'.repeat(48),revision:1,definition_digest:'b'.repeat(64)},
            definition:{schema_version:2,purpose:'verified',steps:[{op:'data.collect'}]},status:'draft', runnable:false,
            summary: {  destination:'local', name:'Inventory', exclusions:['No sharing'], context: [],
              sources:[{kind:'api',app_id:'orders',grain:'order',key_path:'id'}],
              parameters:[{target:'s1.team',mode:'ask',type:'string'}],
              goals:[{kind:'metric',metric:{metric:'sum',value_column:'cost',measure_unit:'CNY'}}]} };
          export async function favoriteTask(scope, namespace, key, enabled) {
            window.star = {scope,namespace,key,enabled};
            return {key,enabled};
          }
          export async function reviseTask(scope, row, action, settings) {
            window.lastEdit = {scope,action,settings};
            if (window.rejectEdit) throw Error();
            return {...row,edit_version:'a'.repeat(64),pending:row.definition,pending_summary:row.summary};
          }
          export async function saveTaskDraft(data){
            window.sentDraft=data;
            if (!window.acceptFixed) return saved;
            return {...saved, summary:{...saved.summary,
              time_zone:'Asia/Shanghai',
              goals:[{kind:'metric',metric:{...saved.summary.goals[0].metric,date_column:'day',time_bucket:'day'}}],
              parameters:[{target:'s1.team',mode:'fixed',type:'string',value:'West'},
                ...['from_date','until_date'].map(k=>({target:'g1.'+k,mode:'relative_date',type:'date',period:'previous_month'}))]}};
          }
          let enabled=false;
          export async function fetchTaskDrafts(){
            const activation={status:window.invalid?'invalid':enabled?'active':'ready', version:'a'.repeat(64),
              passed:window.invalid?0:2, variable:true, activation_id:enabled?'c'.repeat(32):null};
            return {scope:'c'.repeat(64),access:{design:true,favorite:true},entries:[{
              key:'8'.repeat(64),entry_id:'department',name:'Regional orders',prompt:'Read orders',fields:[],
              activation_id:'a'.repeat(32),flow_ref:saved.flow_ref,draft_id:saved.draft_id,favorite:!!window.star?.enabled
            }],drafts:[{...saved,activation,editable:true},{status:'needs_review',runnable:false,draft_id:'note',
              summary:{version:2,name:'Manual demo'}}],
              methods:[{slug:'guide',revision:'b'.repeat(64),action:'assistant',runnable:false}]};
          }
          export async function switchTaskRevision(data){window.switched=data; enabled=data.enable}
          export async function fetchSessionStorage(id, clean) {
            if (id !== 'wb_storage') throw Error();
            if (clean && clean !== 'verified-preview') throw Error();
            window.cleanupCalls = (window.cleanupCalls || 0) + Number(!!clean);
            return { preview: "verified-preview", total_bytes: 4096, limit_bytes: 8192, datasets_bytes: 1024, uploads_bytes: 0,
              artifacts_bytes: 0, history_bytes: 0, checkpoints_bytes: 3072, reclaimable_count: clean ? 0 : 1,
              reclaimable_bytes: 3072, removed_count: clean ? 1 : 0, removed_bytes: clean ? 3072 : 0 };
          }` }));
      }}],
    });
    for (const lang of ['zh', 'en']) {
      const read = folder => JSON.parse(readFileSync(folder, 'utf8'));
      const resources = read('src/i18n/locales/' + lang + '.json');
      Object.assign(resources.workbenchRuntime, read('src/i18n/overrides/genesis.' + lang + '.json').workbenchRuntime);
      const overrides = read('src/i18n/overrides/genesis.' + lang + '.json').workbenchCollection;
      Object.assign(resources.workbenchCollection.reason, overrides.reason);
      Object.assign(resources.workbenchCollection, { ...overrides, reason: resources.workbenchCollection.reason });
      await page.setContent('<main id="drawer"></main>');
      await page.addStyleTag({ path: 'src/genesis/workbench/workbench.css' });
      await page.addScriptTag({ content: bundle.outputFiles[0].text });
      await page.evaluate(args => window.show(...args), [lang, resources]);
      const progress = page.getByTestId('workbench-step-progress');
      await progress.waitFor({ timeout: 2000 });
      assert.match(await progress.innerText(), /1–2.*3–5/);
      await page.getByTestId('workbench-edit-plan').click();
      assert.equal(await page.evaluate(() => window.edit), 'Read stock');
      assert.match(await page.getByTestId('workbench-task-plan').innerText(), /inventory \/ list/);
      await page.getByTestId('workbench-mcp-read').click();
      assert.equal(await page.evaluate(() => window.selected), 'Read stock');
      await page.evaluate(args => window.show(...args), [lang, resources, true]);
      await page.getByText(resources.workbenchPlan.reviewSnapshot).waitFor({ timeout: 2500 });
      assert.match(await page.getByTestId('workbench-task-plan').innerText(), /CNY/);
      assert.deepEqual(await page.evaluate(() => window.calendarChecks), [true, false, true, false, false]);
      await page.evaluate(args => window.show(...args), [lang, resources, 'calendar']);
      const calendarText = await page.getByTestId('workbench-plan-calendar').innerText();
      assert.match(calendarText, /Asia\/Shanghai/);
      assert.match(calendarText, /2024-02-01.*2024-03-01/);
      await page.getByTestId('workbench-confirm-scope').click();
      assert.equal(await page.evaluate(() => window.plan.sources[0].scope_values.team), 'West');
      await page.getByTestId('workbench-recovery-retry').click();
      assert.equal(await page.evaluate(() => window.draft), resources.workbenchCollection.retryDraft);
      const issue = page.getByTestId('workbench-record-issue');
      const alert = page.getByRole('alert').filter({ has: issue });
      assert.equal(await issue.innerText(), resources.workbenchCollection.recordPosition
        .replace('{{page}}', '2').replace('{{position}}', '4'));
      assert.ok((await alert.innerText()).includes(resources.workbenchCollection.reason.TABLE_ROWS_UNSUPPORTED));
      assert.equal(await alert.evaluate(el => el.scrollWidth <= el.clientWidth), true);
      await alert.getByTestId('workbench-recovery-export').click();
      assert.equal(await page.evaluate(() => window.draft), resources.workbenchCollection.exportDraft);
      await page.getByTestId('workbench-recovery-export').last().click();
      assert.equal(await page.evaluate(() => window.draft), resources.workbenchCollection.countExportDraft);
      const exportDrafts = page.getByTestId('workbench-dom-export');
      assert.equal(await exportDrafts.count(), 2);
      await exportDrafts.first().click();
      assert.equal(await page.evaluate(() => window.draft), resources.workbenchCollection.domExportDraft);
      const stopped = page.getByRole('alert').filter({ hasText: resources.workbenchCollection.stopped });
      await stopped.locator('summary').click();
      assert.match(await stopped.innerText(), /10000/);
      assert.doesNotMatch(await stopped.innerText(), /已保存|batches saved|rows saved/i);
      assert.match(await page.getByRole('alert').filter({ hasText: resources.workbenchCollection.predicted }).innerText(), /50000/);
      await page.getByTestId('workbench-recovery-page').click();
      assert.equal(await page.evaluate(() => window.pageClick), true);
      await page.locator('details').first().locator('summary').click();
      await page.locator('.gwb-result-preview summary').click();
      await page.getByTestId('workbench-storage-toggle').click();
      await page.getByTestId('workbench-storage-clean').click();
      assert.equal(await page.evaluate(() => window.cleanupCalls), 0);
      await page.getByTestId('workbench-storage-apply').click();
      await page.getByTestId('workbench-storage-clean').waitFor({ state: 'detached' });
      assert.equal(await page.evaluate(() => window.cleanupCalls), 1);
      await page.getByTestId('workbench-draft-open').click();
      await page.getByTestId('workbench-draft-name').fill('Inventory');
      const fixed = page.getByTestId('workbench-draft-fixed-s1.team');
      assert.equal(await fixed.isChecked(), false);
      await fixed.check();
      const start = page.getByTestId('workbench-draft-fixed-g1.from_date');
      await start.check();
      const period = page.getByTestId('workbench-draft-period-g1');
      await period.selectOption('previous_day');
      assert.equal(await start.count(), 0);
      await period.selectOption('');
      assert.equal(await start.isChecked(), false);
      await period.selectOption('previous_month');
      const zone = page.getByTestId('workbench-draft-time-zone');
      await zone.fill('');
      assert.equal(await page.getByTestId('workbench-draft-save').isDisabled(), true);
      await zone.fill('Asia/Shanghai');
      await page.getByTestId('workbench-draft-save').click();
      await page.getByTestId('workbench-draft-preview').getByRole('alert').waitFor({ timeout: 2000 });
      assert.equal(await page.getByTestId('workbench-draft-saved').count(), 0);
      await page.evaluate(() => window.acceptFixed = true);
      await page.getByTestId('workbench-draft-save').click();
      await page.getByTestId('workbench-draft-saved').waitFor({ timeout: 2000 });
      assert.deepEqual(await page.evaluate(() => window.sentDraft.fixed), ['s1.team']);
      assert.deepEqual(await page.evaluate(() => window.sentDraft.relative_dates), {g1:'previous_month'});
      assert.equal(await page.evaluate(() => window.sentDraft.time_zone), 'Asia/Shanghai');
      const shortcut = page.getByTestId('workbench-result-favorite');
      await shortcut.click();
      await page.getByText(resources.workbenchFlow.unstar, {exact:true}).first().waitFor();
      assert.equal(await page.evaluate(() => window.star.enabled && !window.trial),true);
      await shortcut.click();
      await page.waitForFunction(() => window.star.enabled === false);
      await page.getByTestId('workbench-star-department').click();
      await page.getByTestId('workbench-entry-department').click();
      assert.equal(await page.evaluate(() => window.star.enabled && !window.trial),true);
      await page.getByTestId('workbench-review-department').click();
      assert.deepEqual(await page.evaluate(() => window.trial.trial.values), {});
      assert.equal(await page.evaluate(() => window.trial.trial.entry_key),'8'.repeat(64));
      await page.getByTestId('workbench-draft-select').click();
      await page.getByTestId('workbench-edit-task').click();
      await page.getByTestId('workbench-expert').click();
      await page.getByTestId('workbench-timeout').fill('8');
      await page.getByTestId('workbench-simple').click();
      await page.getByTestId('workbench-group-g1').fill('department');
      await page.evaluate(() => window.rejectEdit=true);
      await page.getByTestId('workbench-save-settings').click();
      await page.getByTestId('workbench-editor').getByRole('alert').waitFor({timeout:2000});
      assert.deepEqual(await page.evaluate(() => window.lastEdit.settings), {timeout_ms:8000,groups:{g1:'department'}});
      await page.getByTestId('workbench-reset-settings').click();
      const trial = page.getByTestId('workbench-draft-trial');
      assert.equal(await trial.isDisabled(), true);
      await page.getByTestId('workbench-draft-value-s1.team').fill('North');
      await trial.click();
      assert.deepEqual(await page.evaluate(() => window.trial.trial.values), { 's1.team':'North' });
      await page.getByTestId('skill-method').click();
      assert.equal(await page.evaluate(() => window.method.revision), 'b'.repeat(64));
      assert.equal(await page.getByRole('button', { name: /Manual demo/ }).isDisabled(), true);
      await page.getByTestId('skill-switch').click();
      await page.getByTestId('skill-run').waitFor({ timeout: 2000 });
      assert.equal(await page.evaluate(() => window.switched.version), 'a'.repeat(64));
      assert.equal(await page.evaluate(() => window.switched.edit_version), 'd'.repeat(64));
      assert.equal(await page.evaluate(() => window.switched.flow_ref.revision), 1);
      assert.ok(await page.evaluate(() => window.switched.request_id.length >= 8));
      await page.getByTestId('workbench-draft-value-s1.team').fill('West');
      await page.getByTestId('skill-run').click();
      assert.equal(await page.evaluate(() => window.trial.trial.activation_id), 'c'.repeat(32));
      await page.evaluate(() => { window.invalid=true; });
      await page.getByTestId('skill-refresh').click();
      await page.getByTestId('skill-invalid').waitFor({ timeout: 2000 });
      assert.equal(await page.getByTestId('skill-run').count(), 0);
      assert.equal(await page.getByTestId('workbench-draft-trial').count(), 0);
      await page.getByTestId('skill-switch').click();
      await trial.waitFor({ timeout: 2000 });
      assert.equal(await page.evaluate(() => window.switched.enable), false);
      const text = await page.innerText('#drawer');
      assert.ok(text.includes(resources.workbenchDraft.applyFilters));
      assert.equal(await page.getByTestId('workbench-edit-plan').innerText(), resources.workbenchDraft.back);
      assert.ok(text.includes(resources.workbenchVerification.chart));
      assert.ok(text.includes(resources.workbenchCollection.reason.VISION_VISIBLE_ONLY));
      assert.ok(text.includes(resources.workbenchStorage.none));
      assert.match(text, /123/);
      assert.match(text, /385/);
      assert.match(text, /399/);
      assert.match(text, /East/);
      assert.match(text, /West/);
      assert.match(text, /20/);
      assert.doesNotMatch(text, /workbench(Collection|Verification|Draft|Skills)\./);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.mouse.move(2, 2);
      await page.evaluate(() => window.pickSkill());
      await page.getByRole('listbox').waitFor({ timeout: 2500 });
      assert.deepEqual(await page.evaluate(() => window.valid), [true, false, false, false]);
      assert.equal(await page.evaluate(() => window.remaining), '核对 保留差异并交付 Excel');
      const box = await page.getByRole('listbox').boundingBox();
      assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= 344 && box.y + box.height <= 820);
      await page.keyboard.press('Enter');
      await page.getByRole('option', {name: /Guide/}).click({ timeout: 2500 });
      const choices = await page.evaluate(() => window.picked);
      assert.deepEqual(choices.map(item => item.kind), ['read', 'method']);
      assert.equal(choices[1].revision, 'd'.repeat(64));
      await page.evaluate(() => window.unmount());
    }
  } finally {
    await browser.close();
  }
});
