import {build} from 'esbuild';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
import test from 'node:test';

test('P5.4 the WorkPal drawer preserves prompt text and routes a flow and a method separately', {
  skip: !process.env.SWARM_TEST_MODULES,
}, async () => {
  const {chromium}=createRequire(import.meta.url)(resolve(process.env.SWARM_TEST_MODULES,'playwright'));
  const out=await build({stdin:{contents:`
  import {createRoot} from 'react-dom/client';
  import {WorkbenchAiDrawer} from './src/genesis/workbench/WorkbenchAiDrawer';
  import {useWorkbenchStore} from './src/genesis/workbench/useWorkbenchStore';
  import './src/genesis/workbench/workbench.css';
  const tab={tabId:'tab_'+'a'.repeat(32),appId:'test',title:'Orders',url:'https://orders.example.test'};
  const app={app_id:'test',name:'Orders',url:tab.url};
  window.trials=[];
  useWorkbenchStore.setState({openTabs:[tab],activeTabId:tab.tabId,aiDrawerOpen:true,execModeByTab:{[tab.tabId]:'guided_auto'},
    runAiAnalysis:async (id,app,prompt,options)=>window.trials.push({prompt,options})});
  createRoot(document.querySelector('#root')).render(<WorkbenchAiDrawer tab={tab} app={app}/>);
  `,resolveDir:process.cwd(),loader:'tsx'},bundle:true,write:false,outdir:'out',platform:'browser',jsx:'automatic',define:{'import.meta.env':'{}'},loader:{'.svg':'dataurl','.png':'dataurl','.jpg':'dataurl','.woff':'empty','.woff2':'empty','.ttf':'empty'},logLevel:'silent'});
  const browser=await chromium.launch({executablePath:process.env.WORKPAL_TEST_CHROMIUM});
  try{
  const page=await browser.newPage({viewport:{width:420,height:880}});
  page.setDefaultTimeout(7000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const id='wbd_'+'d'.repeat(64);
  await page.route('**/*',route=>{
   const path=new URL(route.request().url()).pathname;
   if(path==='/')return route.fulfill({contentType:'text/html',body:'<div id="root" style="height:100vh;display:flex"></div>'});
   return route.fulfill({json:path.endsWith('/task-drafts')?{scope:'test',methods:[{slug:'guide',action:'assistant',revision:'e'.repeat(64),runnable:false}],drafts:[
   {draft_id:id,flow_ref:{namespace:'c'.repeat(64),task_id:'task_'+'a'.repeat(48),revision:1,definition_digest:'b'.repeat(64)},
            definition:{schema_version:2,purpose:'verified',steps:[{op:'data.collect'}]},status:'draft',runnable:false,prompt:'Stock',activation:{status:'active',activation_id:'f'.repeat(32),passed:2,version:'d'.repeat(64)},
   summary:{name:'Stock',sources:[],goals:[],parameters:[],exclusions:[],context:[]}}]}:{agents:[],sessions:[],items:[]}});
  });
  await page.goto('http://127.0.0.1/');
  for(const file of out.outputFiles)if(file.path.endsWith('.css'))await page.addStyleTag({content:file.text});
  await page.addScriptTag({content:out.outputFiles.find(f=>f.path.endsWith('.js')).text});
  const input=page.locator('.gwb-ai-textarea');
  await input.fill('Keep original /Stock');
  await page.getByRole('option',{name:/Stock/}).click();
  assert.equal(await page.getByTestId('skill-run').isDisabled(), true);
  assert.equal(await page.evaluate(()=>window.trials.length), 0);
  await page.getByRole('tab').first().click();
  await input.fill('/Stock');
  await page.getByRole('option',{name:/Stock/}).click();
  await page.getByTestId('skill-run').click();
  const calls=await page.evaluate(()=>window.trials);
  assert.equal(calls.length,1);
  assert.equal(calls[0].options.draftTrial.activation_id,'f'.repeat(32));
  await input.fill('Keep original /guide');
  await page.getByRole('option',{name:/Guide/i}).click();
  await input.press('Enter');
  await page.waitForFunction(() => window.trials.length === 2);
  const method=await page.evaluate(()=>window.trials[1]);
  assert.equal(method.prompt.trim(),'Keep original');
  assert.equal(method.options.explicitSkill.revision,'e'.repeat(64));
  assert.deepEqual(errors,[]);

  }finally{await browser.close()}
});
