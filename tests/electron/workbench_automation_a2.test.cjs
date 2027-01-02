'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { loadPlaywright, launchBrowser } = require('./workbench_nav/fixtures.cjs');
const { automationScript, execAutomationStepDom } = require('../../jiuwenswarm/channels/desktop/electron/workbench_automation_dom.cjs');

const css = selector => [{ by: 'css_safe', selector }];
const local = { effect: 'local' };
const field = (id, value, op = 'browser.fill', rule = local) => ({
  op, strategies: css('#' + id), fieldId: id, fieldRule: rule,
  ...(op === 'browser.check' ? { checked: value } : { value }),
});
const playwright = loadPlaywright();

test('A17–A22 A27 field events, live values and actual save requests', { skip: !playwright }, async t => {
  const browser = await launchBrowser(playwright);
  t.after(() => browser.close());
  const page = await browser.newPage();
  const requests = [];
  await page.route('https://orders.test/**', route => {
    if (route.request().method() === 'POST') requests.push(route.request().postData());
    return route.fulfill({ body: '<main></main>', contentType: 'text/html' });
  });
  await page.goto('https://orders.test/');
  const reset = async (body, behavior = '') => {
    requests.length = 0;
    await page.setContent('<form data-record-id="A">' + body + '<button type="button" id="save">Save</button></form>');
    await page.evaluate(() => {
      globalThis.__workpalAutomationGuard = { fields: new Map(), valid: () => true };
      window.events = [];
      for (const name of ['input', 'change', 'click']) {
        document['on' + name] = e => window.events.push(name + ':' + e.target.id);
      }
      document.getElementById('save').onclick = () => {
        window.sent = fetch('/save', { method: 'POST', body: document.querySelector('form').dataset.recordId });
      };
    });
    if (behavior) await page.evaluate(behavior);
  };
  const run = payload => page.evaluate(automationScript(execAutomationStepDom, { guardRequired: true, ...payload }));
  const events = () => page.evaluate(() => window.events);
  const prepare = (spec, prior = []) => run({ ...spec, preflight: true, dryRun: true, requiredFields: prior });
  const write = async spec => {
    const ready = await prepare(spec);
    if (!ready.ok) return ready;
    return run({ ...spec, requiredFields: [spec.fieldId] });
  };
  const save = async ids => {
    const res = await run({ op: 'browser.click', strategies: css('#save'), requiredFields: ids, consumeFields: true });
    await page.evaluate(() => window.sent?.then(() => true));
    return res.ok;
  };
  for (const [name, behavior, verification] of [
    ['change clears', "a.onchange = () => a.value = ''", 'contradicted'],
    ['delayed rollback', "a.onchange = () => setTimeout(() => a.value = '1', 105)", 'contradicted'],
    ['masked', "a.onchange = () => a.value = '***'", 'inconclusive'],
    ['invalid', "a.onchange = () => a.setCustomValidity('bad')", 'contradicted'],
    ['stable', '', 'confirmed'],
  ]) {
    await t.test('A17 ' + name, async () => {
      await reset('<input id="a">', behavior);
      const receipt = await write(field('a', '001'));
      assert.equal(receipt.observed.verification, verification);
      assert.ok(!JSON.stringify(receipt).includes('001'));
      assert.deepEqual(await events(), ['input:a', 'change:a']);
      assert.equal(await save(['a']), verification === 'confirmed');
      assert.deepEqual(requests, verification === 'confirmed' ? ['A'] : []);
    });
  }
  await t.test('A17 exact decimals with declared units only', async () => {
    const rule = { ...local, format: 'decimal', unit: 'CNY', locale: 'en-US', scale: 2 };
    await reset('<input id="a">', "a.onchange = () => a.value = '1,000.00'");
    assert.ok((await write(field('a', '1000', 'browser.fill', rule))).ok);
    assert.ok(await save(['a']));
    assert.deepEqual(requests, ['A']);
    await reset('<input id="a">');
    assert.equal((await write(field('a', '1000.001', 'browser.fill', rule))).ok, false);
    assert.deepEqual(await events(), []);
  });
  for (const state of ['cancelled', 'checked', 'unchecked', 'mixed']) {
    await t.test('A18 ' + state, async () => {
      await reset('<input id="a" type="checkbox">');
      await page.evaluate(state => {
        a.checked = state === 'checked';
        a.indeterminate = state === 'mixed';
        if (state === 'cancelled') a.onclick = e => e.preventDefault();
      }, state);
      const res = await write(field('a', true, 'browser.check'));
      assert.equal(res.ok, ['checked', 'unchecked'].includes(state));
      assert.equal((await events()).filter(e => e === 'click:a').length, ['mixed', 'checked'].includes(state) ? 0 : 1);
      assert.equal(await save(['a']), res.ok);
      assert.deepEqual(requests, res.ok ? ['A'] : []);
    });
  }
  await t.test('A19 ambiguous label, explicit code and disabled options', async () => {
    const select = '<select id="a"><option value="x">X</option><option value="10">Same</option><option value="20">Same</option></select>';
    await reset(select);
    assert.equal((await write(field('a', 'Same', 'browser.select'))).ok, false);
    assert.deepEqual(await events(), []);
    const pick = field('a', '20', 'browser.select', { ...local, optionBy: 'value' });
    assert.ok((await write(pick)).ok);
    assert.equal(await page.locator('#a').inputValue(), '20');
    await page.evaluate(() => a.selectedOptions[0].textContent = 'Other');
    assert.equal(await save(['a']), false);
    await reset(select);
    assert.equal((await write({ ...pick, selectMode: 'custom' })).ok, false);
    assert.equal((await write({ ...pick, value: 'Same' })).ok, false);
    assert.deepEqual(await events(), []);
    await reset(select);
    await page.evaluate(() => a.options[1].value = '20');
    assert.equal((await write(pick)).ok, false);
    assert.deepEqual(await events(), []);
    await reset(select);
    await page.evaluate(() => a.options[2].disabled = true);
    assert.equal((await write(pick)).ok, false);
    assert.deepEqual(await events(), []);
  });
  await t.test('A19 linked portal, stale option and delayed rendering', async () => {
    await reset('<button type="button" id="a" data-value="x" role="combobox" aria-expanded="false" aria-controls="options">X</button>',
      `document.body.insertAdjacentHTML('beforeend', '<div role="option" data-value="20" id="stale">Same</div>');
      a.onclick = () => {
        a.setAttribute('aria-expanded', 'true');
        document.body.insertAdjacentHTML('beforeend', '<div id="options" role="listbox"><div id="real" role="option" data-value="20">Same</div></div>');
        real.onclick = () => setTimeout(() => {
          a.dataset.value = '20';
          a.textContent = 'Same';
          a.setAttribute('aria-expanded', 'false');
          options.remove();
        }, 240);
      }`);
    const receipt = await write(field('a', '20', 'browser.select', { ...local, optionBy: 'value', label: 'Same' }));
    assert.equal(receipt.ok, true, JSON.stringify(receipt));
    assert.deepEqual(await events(), ['click:a', 'click:real']);
  });
  await t.test('A20 A22 linked reset, same-code form replacement, changed record and lost context', async () => {
    for (const script of ["a.value = ''", "a.form.replaceWith(a.form.cloneNode(true))",
      "a.form.dataset.recordId = 'B'", "globalThis.__workpalAutomationGuard.fields.clear()"]) {
      await reset('<input id="a"><input id="b">');
      assert.ok((await write(field('a', '1'))).ok);
      const b = field('b', '2');
      assert.ok((await prepare(b, ['a'])).ok);
      assert.ok((await run({ ...b, requiredFields: ['a', 'b'] })).ok);
      await page.evaluate(script);
      assert.equal(await save(['a', 'b']), false);
      assert.deepEqual(requests, []);
    }
  });
  await t.test('A21 deny unknown and autosaving controls before input', async () => {
    for (const rule of [{}, { effect: 'autosave' }, local]) {
      await reset('<input id="a"' + (rule === local ? ' data-autosave' : '') + '>', 'a.oninput = save.onclick');
      assert.equal((await write(field('a', '9', 'browser.fill', rule))).ok, false);
      assert.deepEqual(await events(), []);
      assert.deepEqual(requests, []);
    }
  });
  await t.test('A20 A22 no overwrite on resume and no submit after asynchronous rollback', async () => {
    await reset('<input id="a" value="001">');
    const same = { ...field('a', '001'), verifyOnly: true };
    const res = await write(same);
    assert.equal(res.observed.dispatch, 'not_dispatched');
    await page.evaluate(() => a.value = '002');
    assert.equal(await save(['a']), false);
    assert.deepEqual(await events(), []);
    assert.deepEqual(requests, []);
    await reset('<input id="a" value="002">');
    assert.equal((await write(same)).ok, false);
    assert.equal(await page.locator('#a').inputValue(), '002');
    assert.deepEqual(await events(), []);
  });

  await t.test('A20 dependency stays invalid when the original dialog is replaced', async () => {
    await reset('<dialog open role="dialog"><input id="a"><button id="go" type="button">Save</button></dialog>',
      'go.onclick = save.onclick');
    const ok = await write(field('a', '001'));
    assert.ok(ok.ok, JSON.stringify(ok));
    await page.evaluate(() => {
      const old = document.querySelector('dialog');
      const other = document.createElement('dialog');
      other.setAttribute('role', 'dialog');
      old.replaceWith(other);
      other.append(...old.childNodes);
      other.showModal();
    });
    assert.equal((await run({ op: 'browser.click', strategies: css('#go'), requiredFields: ['a'] })).ok, false);
    assert.deepEqual(requests, []);
  });

  await t.test('A19 a partial list, disabled option or unrelated popup never receives a selection', async () => {
    for (const attrs of ['aria-setsize="100"', 'aria-disabled="true"', 'aria-busy="true"']) {
      await reset('<button type="button" id="a" role="combobox" data-value="x" aria-controls="choices" aria-expanded="false">Other</button>',
        `a.onclick = () => {
          a.setAttribute('aria-expanded', 'true');
          document.body.insertAdjacentHTML('beforeend', '<div id="choices" role="listbox"><div id="partial" role="option" data-value="20" ${attrs}>Same</div></div>');
          partial.onclick = save.onclick;
        }`);
      const attempt = await write(field('a', '20', 'browser.select', { ...local, optionBy: 'value', label: 'Same' }));
      assert.equal(attempt.ok, false);
      assert.deepEqual(await events(), ['click:a']);
      assert.deepEqual(requests, []);
    }
  });

  await t.test('A27 stale third control and dependent mount', async () => {
    await reset('<input id="a"><input id="b">');
    assert.ok((await prepare(field('a', 'X'))).ok);
    assert.ok((await prepare(field('b', 'Y'), ['a'])).ok);
    assert.equal((await prepare(field('c', 'Z'), ['a', 'b'])).ok, false);
    assert.deepEqual(await events(), []);
    await reset('<input id="a">', `a.onchange = () => setTimeout(() => a.insertAdjacentHTML('afterend', '<input id="b">'), 40)`);
    assert.ok((await write(field('a', 'X'))).ok);
    const child = field('b', 'Y');
    assert.ok((await prepare(child, ['a'])).ok);
    assert.ok((await run({ ...child, requiredFields: ['a','b'] })).ok);
    assert.ok(await save(['a', 'b']));
    assert.deepEqual(requests, ['A']);
  });

  await t.test('A21 authorized tracked autosave dispatches once and clears field boundary', async () => {
    await reset('<input id="a" data-autosave="true">', 'a.onchange = save.onclick');
    const rule = { effect: 'autosave', autosaveAuthorized: true };
    const spec = { ...field('a', 'AUTO-01', 'browser.fill', rule), autosaveTracked: true };
    const receipt = await write(spec);
    assert.equal(receipt.ok, true, JSON.stringify(receipt));
    assert.equal(receipt.observed.dispatch, 'dispatched');
    await page.evaluate(() => window.sent?.then(() => true));
    assert.deepEqual(requests, ['A']);
    const pendingSize = await page.evaluate(() => globalThis.__workpalAutomationGuard.fields.size);
    assert.equal(pendingSize, 0);
  });

  await t.test('A24 mask abort during actionWaitMs stops before dispatching late-appearing button', async () => {
    await reset('<div id="slot"></div>');
    await page.evaluate(() => {
      globalThis.__workpalMaskControl = 'none';
      setTimeout(() => { globalThis.__workpalMaskControl = 'abort_requested'; }, 60);
      setTimeout(() => {
        const btn = document.createElement('button');
        btn.id = 'late';
        btn.type = 'button';
        btn.textContent = 'Late Save';
        btn.onclick = document.getElementById('save').onclick;
        document.getElementById('slot').appendChild(btn);
      }, 140);
    });
    const res = await run({ op: 'browser.click', strategies: css('#late'), actionWaitMs: 600 });
    assert.equal(res.ok, false);
    assert.equal(res.status, 'mask_interrupted');
    assert.equal(res.maskControl, 'abort_requested');
    assert.equal(res.observed?.dispatch, 'not_dispatched');
    assert.deepEqual(requests, []);
    await page.evaluate(() => { delete globalThis.__workpalMaskControl; });
  });
});
