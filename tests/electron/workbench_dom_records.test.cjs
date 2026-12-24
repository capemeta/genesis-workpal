'use strict';

const assert = require('node:assert/strict');
const {test} = require('node:test');
const http = require('node:http');
const {resolve} = require('node:path');
const {
  collectPaginatedTable, readVisibleTable, domBudget,
} = require('../../jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs');

const id = value => ({by:'id', value});
const fields = ['code','note','tags'].map((name, i) => ({
  name, by:'class', value:name, cardinality:['one','optional','many'][i],
}));
const layout = {region:id('orders'), samples:[id('sA'),id('sC')], exclude:[id('ad'),id('sum')], fields};
const args = {record_layout:layout,record_key:'code',required_headers:['code','note','tags']};
const card = (code, extra='', cls='order') => '<article class="'+cls+'"><div><strong id="s'+code+
  '" class="code">'+code+'</strong></div>'+extra+'</article>';
const body = card('A','<b class="note">first</b><i class="tags">X</i><i class="tags">Y</i>') +
  '<aside class="promotion" id="ad">Sale</aside>'+card('B')+
  card('C','<b class="note">last</b>')+'<article id="sum" class="summary">Subtotal</article>';
const region = html => '<section id="orders">'+html+'</section>';
const expected = [
  {code:'A',note:'first',tags:['X','Y']}, {code:'B',note:null,tags:[]}, {code:'C',note:'last',tags:[]},
];

test('W05/W06 card boundaries, independent fields and continuity', {
  timeout:45000, skip:!process.env.SWARM_TEST_MODULES,
}, async t => {
  const {chromium} = require(resolve(process.env.SWARM_TEST_MODULES,'playwright'));
  const hits = [];
  const server = http.createServer((req,res)=>{
    const url = new URL(req.url,'http://local');
    const n = Number(url.searchParams.get('page'));
    if (n) hits.push(n);
    res.setHeader('Content-Type','text/html;charset=utf-8');
    res.end(region(n === 1 ? body : card('D','',url.pathname === '/drift' ? 'new-order' : 'order')) +
      '<nav><b aria-current="page">'+n+'</b>Page '+n+' of 2, 4 records '+
      (n === 1 ? '<a href="?page=2" rel="next">Next</a>' : '')+'</nav>');
  });
  await new Promise(done=>server.listen(0,'127.0.0.1',done));
  t.after(()=>server.close());
  const base='http://127.0.0.1:'+server.address().port;
  const origins=new Set([base]);
  const browser=await chromium.launch({executablePath:process.env.WORKPAL_TEST_CHROMIUM});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  await page.goto(base+'/feed?page=1');
  const read = (config=args) => readVisibleTable(page,undefined,origins,config.required_headers,'',undefined,undefined,
    undefined,config.record_layout,config.record_key);
  await t.test('A/B/C, B absent, two explicit exclusions and list field', async()=>{
    const result=await read();
    assert.deepEqual(result.records,expected);
    assert.equal(result.record_evidence.excluded,2);
    assert.equal(result.record_evidence.examined,5);
  });
  await t.test('navigation is local, row IDs are not reused on the next page',async()=>{
    const result=await collectPaginatedTable(page,args,origins);
    assert.deepEqual(result.records,[...expected,{code:'D',note:null,tags:[]}]);
    assert.equal(result.coverage.status,'unknown');
    assert.deepEqual(hits,[1,2]);
    assert.deepEqual(result.record_evidence,{examined:6,excluded:2,matched:4});
  });
  await t.test('counts drop details and projections retain only selected fields and keys',async()=>{
    for (const mode of ['project','count']) {
      await page.goto(base+'/feed?page=1');
      const response=await collectPaginatedTable(page,{...args,mode,columns:mode==='project'?['note']:undefined},origins);
      assert.equal(response.coverage.status,'unknown');
      assert.equal(response.record_evidence.matched,4);
      assert.deepEqual(response.records,mode==='count'?[]:[
        {note:'first',code:'A'},{note:null,code:'B'},{note:'last',code:'C'},{note:null,code:'D'},
      ]);
    }
  });
  await t.test('layout drift does not silently collect a partial or differently scoped record',async()=>{
    await page.goto(base+'/drift?page=1');
    const result=await collectPaginatedTable(page,args,origins);
    assert.equal(result.coverage.reason,'TABLE_ROWS_UNSUPPORTED');
    assert.deepEqual(result.issue,{page:2,position:1});
    assert.equal(result.coverage.captured_rows,3);
    assert.equal(result.coverage.status,'partial');
  });
  for (const [name,html,code] of [
    ['unclassified sibling',region(body+'<article>?</article>'),'TABLE_ROWS_UNSUPPORTED'],
    ['duplicate key',region(body+card('B')),'COLLECTION_DUPLICATE_KEY'],
    ['duplicate optional',region(body+card('D','<i class="note">x</i><i class="note">y</i>')),'TABLE_ROWS_UNSUPPORTED'],
    ['wrong field count',region(body+card('D','<em class="code">X</em>')),'TABLE_ROWS_UNSUPPORTED'],
    ['secret field',region(body+card('D','<b class="note"><input type="password" value="never"></b>')),'TABLE_ROWS_UNSUPPORTED'],
    ['excluded business record',region(body.replace('Sale','<b class="code">E</b>')),'TABLE_ROWS_UNSUPPORTED'],
    ['ambiguous region',region(body)+region(body),'AMBIGUOUS_TABLE'],
    ['fake empty',region(''),'FULL_SCOPE_UNVERIFIED'],
    ['hidden row',region(body+card('D').replace('<article','<article hidden')),'TABLE_ROWS_UNSUPPORTED'],
    ['loading',region(body).replace('<section','<section aria-busy="true"'),'FULL_SCOPE_UNVERIFIED'],
    ['no fallback to other table','<table><tr><th>X</th><th>Y</th></tr><tr><td>wrong</td><td>99</td></tr></table>','TABLE_NOT_FOUND'],
  ]) await t.test(name,async()=>{
    await page.setContent(html);
    const result=await read();
    assert.equal(result.error,code,JSON.stringify(result));
    assert.equal(result.records,undefined);
    assert.ok(!JSON.stringify(result).includes('never'));
  });
  await t.test('manual rule, composite key and no ambiguous samples',async()=>{
    await page.setContent(region(card('A','<b class="part">1</b>')+card('A','<b class="part">2</b>')));
    const plan={region:id('orders'),row:{by:'class',value:'order'},fields:[fields[0],{...fields[0],name:'part',value:'part'}]};
    const result=await read({record_layout:plan,record_key:['code','part'],required_headers:['code','part']});
    assert.deepEqual(result.records,[{code:'A',part:'1'},{code:'A',part:'2'}]);
    await page.setContent(region(body));
    for(const bad of [{samples:[id('sA'),id('sA')]},{samples:[id('sA')]},{css:'body'},{fields:[fields[0],fields[0]]}]){
      const invalid=await read({...args,record_layout:{...layout,...bad}});
      assert.ok(invalid.error);
    }
  });
  await t.test('different regions with identical data cannot reuse an observation', async()=>{
    await page.setContent(region(body)+region(body).replace('orders','ledger'));
    const a=await read(args);
    const b=await read({...args,record_layout:{...layout,region:id('ledger')}});
    assert.ok(a.page_fingerprint && b.page_fingerprint);
    assert.notEqual(a.page_fingerprint, b.page_fingerprint);
  });
  await t.test('overlapping fields cannot silently concatenate values', async()=>{
    await page.setContent(region(body.replace('first','first<i class="tags">nested</i>')));
    assert.equal((await read(args)).error,'TABLE_ROWS_UNSUPPORTED');
  });
  await t.test('an explicitly requested key is enforced on a single table', async()=>{
    await page.setContent('<table><tr><th>code</th><th>qty</th></tr><tr><td>A</td><td>1</td></tr>'+
      '<tr><td>A</td><td>2</td></tr></table>');
    assert.equal((await readVisibleTable(page,1,origins,['code'],'',undefined,undefined,undefined,undefined,'code')).error,
      'COLLECTION_DUPLICATE_KEY');
  });
  await t.test('card text and links cannot claim a total or advance the pager',async()=>{
    await page.setContent(region(body.replace('first','共200页，共10000条<a rel="next" href="?page=2">Next</a>')));
    const result=await collectPaginatedTable(page,args,origins);
    assert.equal(result.coverage.captured_rows,3);
    assert.equal(result.coverage.expected_rows,undefined);
    assert.equal(result.coverage.status,'unknown');
  });
  await t.test('never silently bind a different table, grid or misaligned cells',async()=>{
    const table=label=>'<table><tr><th>'+label+'</th><th>qty</th></tr><tr><td>A</td><td>1</td></tr></table>';
    await page.setContent(table('other')+table('code'));
    assert.equal((await readVisibleTable(page,1,origins,['code'])).error,'TABLE_NOT_FOUND');
    assert.equal((await readVisibleTable(page,2,origins,['code'])).records[0].code,'A');
    await page.setContent(table('code')+'<div role="grid"><div role="row"><b role="columnheader">code</b></div>'+
      '<div role="row"><i role="gridcell">X</i></div></div>');
    assert.equal((await readVisibleTable(page,undefined,origins,['code'])).error,'AMBIGUOUS_TABLE');
    await page.setContent(table('code').replace('<td>A','<td rowspan="2">A'));
    assert.equal((await readVisibleTable(page,1,origins,['code'])).error,'TABLE_ROWS_UNSUPPORTED');
    await page.setContent('<table><tr><th>code</th><th>qty</th></tr><tr><td colspan="2">No results</td></tr></table>');
    assert.equal((await readVisibleTable(page,1,origins,['code'])).error,'TABLE_ROWS_UNSUPPORTED');
  });
  await t.test('fake empty or busy ordinary table is not a zero result',async()=>{
    for(const html of ['<table><tr><th>ID</th><th>X</th></tr></table>',
      '<table aria-busy="true"><tr><th>ID</th><th>X</th></tr><tr><td>A</td><td>1</td></tr></table>']){
      await page.setContent(html);
      const result=await collectPaginatedTable(page,{mode:'count'},origins);
      assert.equal(result.error,'FULL_SCOPE_UNVERIFIED');
    }
  });
});

test('W06 inclusive byte and time boundaries use exact UTF-8 bytes and a monotonic clock', async()=>{
  const data=[{id:'一'},{id:'二'}];
  const size=Buffer.byteLength(JSON.stringify(data));
  for (const delta of [-1,0,1]) {
    let now=50;
    const limit=domBudget({max_bytes:size+delta,timeout_ms:100},()=>now);
    assert.equal(limit.append(data.slice(0,1)),true);
    assert.equal(limit.append(data.slice(1)),delta>0);
    now=150+delta;
    assert.equal(limit.expired(),delta>=0);
    const page={url:()=> 'https://one.test/x',evaluate:async()=>({columns:['id'],records:data})};
    const receipt=await collectPaginatedTable(page,{max_bytes:size+delta},new Set(['https://one.test']));
    if (delta<=0) assert.equal(receipt.error,'API_CAPTURE_LIMIT');
    else assert.deepEqual(receipt.records,data);
  }
});
