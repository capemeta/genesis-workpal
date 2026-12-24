'use strict';

// Run with the project's Electron binary. Only host menu selection is simulated.
const { app, BaseWindow, WebContentsView, View, session, shell } = require('electron');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
app.setPath('userData', fs.mkdtempSync(path.join(app.getPath('temp'), 'wp-pick-')));
app.disableHardwareAcceleration();
app.whenReady().then(async () => {
  let requests = 0, downloads = 0, contents, choose;
  const server = http.createServer((req,res) => {
    if (req.url !== '/' && req.url !== '/favicon.ico') requests++;
    res.end('<button id="go" onpointerdown="bad()" onclick="bad()">Send</button>' +
      '<a data-testid="go" download href="/download">Save</a><input type="password" value="secret">' +
      '<button id="dup">X</button><button id="dup">X</button><span style="position:relative"><button id="covered">Hidden</button><b style="position:absolute;inset:0"></b></span>' +
      '<script>window.count=0;function bad(){count++;fetch("/effect")} ' +
      'for(const event of ["pointerdown","mousedown","keydown","focus","dragstart","click","submit"])document.addEventListener(event,bad,true);' +
      'window.__genesisPickerReplay=bad;window.__genesisPickerResult={picked:true};' +
      '</script>');
  });
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const win = new BaseWindow({show:false});
  app.on('web-contents-created', (_, wc) => { contents = wc; });
  const Menu = {buildFromTemplate(items) {
    return {popup: () => { choose(items).catch(error => {console.error(error);app.exit(1);}); },closePopup() {}};
  }};
  const wb = createWorkbenchViews({BaseWindow, WebContentsView, View, session, shell, Menu, getOwner: () => win});
  await wb.open('case', 'http://127.0.0.1:' + server.address().port + '/', 'fixture', {embedded:true});
  wb.setViewport('case', {x:0,y:0,width:900,height:600}, false);
  contents.session.on('will-download', event => { event.preventDefault(); downloads++; });
  const run = code => contents.executeJavaScript(code, false);
  await run('window.count=0');
  for (const by of ['id','test_id']) {
    choose = async items => {
      assert.equal(items.length,2,JSON.stringify(items));
      items.find(i => i.label.includes('·  ' + by + ' = go')).click();
    };
    const result = await wb.pickTargetElement('case');
    assert.equal(result.ok,true,JSON.stringify(result));
    assert.deepEqual(result.locator,{by,value:'go'});
  }
  choose = async items => {
    await assert.rejects(wb.startRecording('case'), /TAB_BUSY/);
    await run('go.replaceWith(go.cloneNode(true))');
    items[0].click();
  };
  assert.equal((await wb.pickTargetElement('case')).reason, 'PICKER_STALE');
  choose = async items => { await wb.cancelPickTarget('case'); items[0].click(); };
  assert.equal((await wb.pickTargetElement('case')).cancelled,true);
  await run(`document.body.insertAdjacentHTML('beforeend',
    '<section id="orders"><div id="row1"><span data-field="code">A</span></div><div id="row2"><span data-field="code">B</span></div></section>')`);
  const picks = [];
  for (const id of ['orders','row1','row2']) {
    choose = async items => items.find(i => i.label.includes('id = ' + id)).click();
    const result = await wb.pickTargetElement('case', { kind:'anchor', documentKey:picks[0]?.documentKey });
    assert.equal(result.ok,true);
    assert.equal(result.locator.value,id);
    picks.push(result);
  }
  const preview = { kind:'preview', documentKey:picks[0].documentKey,
    layout:{region:picks[0].locator,samples:picks.slice(1).map(p=>p.locator),
      fields:[{name:'key',by:'data_field',value:'code',cardinality:'one'}]} };
  const sample = await wb.pickTargetElement('case',preview);
  assert.deepEqual(sample,{ok:true,observed:2});
  await run(`document.body.insertAdjacentHTML('beforeend',
    '<nav id="pager"><span aria-current="page">1</span><button id="danger" type="submit">Submit confidential-778899</button>' +
    '<a href="?page=2" id="more" rel="next"><img alt="Next"></a></nav>')`);
  const seek = { ...preview, kind:'candidates', within:{by:'id',value:'pager'} };
  const found = await wb.pickTargetElement('case',seek);
  assert.equal(found.ok,true,JSON.stringify(found));
  assert.deepEqual(found.candidates,[{relation:'next',symbol:'image'}]);
  assert.doesNotMatch(JSON.stringify(found),/confidential|danger|more|page=|pager|Submit/);
  const accept = { ...seek, kind:'review', ticket:found.ticket, index:0 };
  const advice = await wb.pickTargetElement('case',accept);
  assert.deepEqual(advice.locator,{by:'id',value:'more'});
  assert.equal((await wb.pickTargetElement('case',accept)).ok,false);
  const confirm = {...accept,kind:'confirm'};
  assert.deepEqual((await wb.pickTargetElement('case',confirm)).locator,advice.locator);
  assert.equal((await wb.pickTargetElement('case',confirm)).ok,false);
  const inspectAgain = async () => {
    const observation = await wb.pickTargetElement('case',seek);
    assert.equal(observation.ok,true);
    return {...accept,ticket:observation.ticket};
  };
  assert.equal((await wb.pickTargetElement('case',{...await inspectAgain(),index:9})).ok,false);
  const pending = await inspectAgain();
  assert.equal((await wb.pickTargetElement('case',pending)).ok,true);
  await run('more.replaceWith(more.cloneNode(true))');
  assert.equal((await wb.pickTargetElement('case',{...pending,kind:'confirm'})).ok,false);
  const changed = await inspectAgain();
  await run('more.replaceWith(more.cloneNode(true))');
  assert.equal((await wb.pickTargetElement('case',changed)).ok,false);
  const covered = await inspectAgain();
  await run("document.body.insertAdjacentHTML('beforeend','<div id=cover style=position:fixed;inset:0;z-index:100000></div>')");
  assert.equal((await wb.pickTargetElement('case',covered)).ok,false);
  assert.equal((await wb.pickTargetElement('case',seek)).ok,false);
  await run("cover.style.pointerEvents='none';cover.style.background='white'");
  assert.equal((await wb.pickTargetElement('case',seek)).ok,false);
  await run("cover.remove();more.removeAttribute('rel');more.innerHTML='Submit'");
  assert.equal((await wb.pickTargetElement('case',seek)).ok,false);
  await run("pager.remove()");
  assert.equal((await wb.pickTargetElement('case',{...preview,documentKey:'stale'})).ok,false);
  assert.equal((await wb.pickTargetElement('case',{...preview,next:{locator:{by:'id',value:'go'},within:picks[0].locator}})).ok,false);
  await run("document.getElementById('row2').innerHTML='<span data-field=code>A</span>'");
  assert.equal((await wb.pickTargetElement('case',preview)).ok,false);
  assert.equal(await run('window.count'),0);
  assert.equal(requests + downloads,0);
  const click = args => wb.executePageAction('case', {type:'click', waitTimeoutMs:0, ...args}, 'guided_auto');
  assert.equal((await click({text:'X'})).ok, false);
  assert.equal((await click({testId:'covered',text:'Send'})).ok, false);
  assert.equal((await click({text:'Hidden'})).ok, false);
  assert.equal((await click({text:'Se'})).ok, false);
  assert.equal(await run('window.count'),0);
  const wait = args => wb.executePageAction('case', {type:'wait',ms:150,...args},'read_only');
  assert.equal((await wait({})).ok,false);
  assert.equal((await wait({target:{locator:{by:'id',value:'dup'}}})).ok,false);
  assert.equal((await wait({target:{locator:{by:'test_id',value:'go'}}})).ok,true);
  await run(`document.body.innerHTML='<select data-genesis-field-id="city"><option>East</option><option>Western</option></select>' +
    '<input data-genesis-field-id="state" onchange="this.value=0"><input data-genesis-field-id="text">'`);
  const fill = fillItems => wb.executePageAction('case', {type:'fill',fillItems},'guided_auto');
  const result = await fill([{fieldId:'city',value:'West'}, {fieldId:'state',value:'Pending'}, {fieldId:'text',value:'ok'}]);
  assert.equal(result.ok,false);
  assert.equal(await run('document.querySelector("select").value'),'East');
  assert.equal(result.appliedCount,1);
  assert.equal(result.skipped.length,2);
  console.log('W03 Electron PASS');
  server.close();
  win.destroy();
  app.exit(0);
}).catch(error => {console.error(error);app.exit(1);});
