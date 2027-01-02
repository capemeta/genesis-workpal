'use strict';

// Use the real isolated host and the authenticated Python bridge with a disposable workspace.
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, writeFileSync } = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { app, BrowserWindow, BaseWindow, WebContentsView, session, shell, webContents } = require('electron');
const { createWorkbenchViews } = require('../../jiuwenswarm/channels/desktop/electron/workbench_views.cjs');
const { createTargetHandler } = require('../../jiuwenswarm/channels/desktop/electron/browser_panels.cjs');

const root = mkdtempSync(path.join(os.tmpdir(), 'workpal-recording-'));
app.setPath('userData', path.join(root, 'electron'));
const receipts = [];
function prepareTable(kind, fault) {
  const append = kind === 'read_append';
  const table = document.querySelector('#orders');
  table.tHead.rows[0].cells[1].textContent = 'Status';
  const nav = document.querySelector('#orderPager');
  nav.hidden = false;
  nav.dataset.queryId = 'scope-v1';
  const button = nav.querySelector('button');
  const label = nav.querySelector('span');
  button.textContent = append ? 'Load more' : 'Next page';
  window.turns = 0;
  const check = ['orders', 'finance', 'duplicate_key', 'bad_precision', 'different_time'].includes(fault);
  const render = index => {
    const ids = [[1, 2], [3, 4], [5]][index - 1];
    const body = table.tBodies[0];
    if (index === 1 || append === (fault === 'wrongmode')) body.replaceChildren();
    const markup = ids.map(n => '<tr><td><span class="number">00' +
      (n === 3 && fault === 'duplicate' ? 1 : n) + '</span></td><td>' + (n % 2 ? 'Open' : 'Closed') + '</td></tr>');
    if (check) {
      table.tHead.innerHTML = '<tr>' + ['Line','Business Month','Order','Amount','Currency','As of','Entity']
        .map(name => '<th>' + name + '</th>').join('') + '</tr>';
      body.insertAdjacentHTML('beforeend', ids.map(n => {
        const order = fault === 'orders';
        const key = fault === 'duplicate_key' && n === 3 ? '001' : (!order && n === 5 ? '006' : '00' + n);
        const value = n === 3 ? (order ? '0.30' : '0.29') : (fault === 'bad_precision' ? '1.005' : '9007199254740993.01');
        return '<tr><td>'+n+'</td><td>'+(n % 2 ? '2026-12' : '2026-11')+'</td>' +
          '<td class="key">'+key+'</td><td class="price">'+value+'</td><td class="unit">CNY</td>' +
          '<td class="cutoff">2027-01-01T00:00:0'+(fault === 'different_time' ? '1' : '0')+'Z</td><td class="entity">HQ</td></tr>';
      }).join(''));
    } else body.insertAdjacentHTML('beforeend', markup.join(''));
    if (index === 2 && fault === 'prefix') body.rows[0].cells[1].textContent = 'Closed';
    if (index === 2 && fault === 'repeat') body.rows[0].querySelector('.number').textContent = '002';
    if (index === 2 && fault === 'drift') nav.dataset.queryId = 'changed';
    label.textContent = 'Page ' + index + ' of 3, ' + (index === 2 && fault === 'conflict' ? 6 : 5) + ' items';
    if (fault === 'limit') label.textContent = 'Page 1 of 3, 9 items';
    if (fault === 'start') label.textContent = 'Page 2 of 3, 5 items';
    if (fault === 'early') button.setAttribute('aria-disabled', 'true');
    else button.removeAttribute('aria-disabled');
    if (fault === 'foreign') nav.dataset.forTable = 'another';
    else delete nav.dataset.forTable;
    button.disabled = index === 3;
    table.removeAttribute('aria-busy');
  };
  button.onclick = () => {
    ++window.turns;
    if (fault === 'unchanged') return;
    table.setAttribute('aria-busy','true');
    setTimeout(() => render(fault === 'gap' ? 3 : window.turns + 1), 90);
  };
  render(1);
}

function serve(req, res) {
  if (req.url === '/turns' || /^\/read_(next|append)\//.test(req.url)) {
    const target = webContents.getAllWebContents().find(item => item.getURL() === 'http://127.0.0.1:' + req.socket.localPort + '/form');
    if (req.url === '/turns') {
      target.executeJavaScript('window.turns').then(count => res.end(String(count)));
      return;
    }
    const [, kind, fault] = req.url.split('/');
    target.executeJavaScript('(' + prepareTable.toString() + ')(' + JSON.stringify(kind) + ',' + JSON.stringify(fault) + ')')
      .then(() => res.end('ok'), () => res.end('failed'));
    return;
  }
  const changes = {
    '/replace-headline': 'document.querySelector(".headline").outerHTML = document.querySelector(".headline").outerHTML',
    '/empty-text': 'document.querySelector(".headline").textContent = ""',
    '/normal-text': 'document.querySelector(".headline").textContent = "Private 12345678"',
    '/more-text': 'document.querySelector(".headline").after(document.querySelector(".headline").cloneNode(true))',
    '/less-text': 'document.querySelectorAll(".headline")[1].remove()',
    '/replace-target': 'document.querySelector(".number").outerHTML = document.querySelector(".number").outerHTML',
    '/reorder': 'orders.tBodies[0].append(orders.tBodies[0].rows[0])',
    '/missing-value': 'orders.tBodies[0].rows[0].cells[1].textContent = ""',
    '/missing-column': 'orders.tHead.rows[0].cells[1].textContent = "Other"',
  };
  if (Object.hasOwn(changes, req.url)) {
    const contents = webContents.getAllWebContents().find(item => item.getURL() === 'http://127.0.0.1:' + req.socket.localPort + '/form');
    contents.executeJavaScript(changes[req.url])
      .then(() => res.end('ok'), () => res.end('failed'));
    return;
  }
  if (req.url === '/receipts') return res.end(JSON.stringify(receipts));
  if (req.url.startsWith('/commit?')) {
    receipts.push(new URL(req.url, 'http://localhost').searchParams.get('fields'));
    return res.end('ok');
  }
  res.writeHead(200, { 'Content-Type': 'text/html' });
  res.end(req.url === '/child' ? '<button data-test="save">Save</button>' : `
    <style>body { padding-top: 100px }</style>
    <div><span class="headline">Private 12345678</span><span class="alternate">Next</span></div>
    <form><input data-test="query" placeholder="Search"><input data-testid="query" placeholder="Search">
    <label for="opt"><span id="toggle">Enable</span></label><input type="checkbox" id="opt">
    <select id="area"><option value="x">Choose</option><option value="alpha">Same</option>
      <option value="beta">Same</option></select>
    <button id="city" type="button" role="combobox" data-value="none" aria-expanded="false"
      aria-controls="choices">Choose</button>
    <button type="button" data-testid="save" data-test="commit">Save</button></form>
    <button data-test="save">Save</button>
    <section><table id="orders"><thead><tr><th>Order</th><th>Status</th></tr></thead><tbody>
      <tr><td><span class="number">001</span></td><td>Open</td></tr>
      <tr><td><span class="number">002</span></td><td>Closed</td></tr>
      <tr><td><span class="number">003</span></td><td>Open</td></tr>
    </tbody></table>
    <nav id="orderPager" aria-controls="orders" hidden><span></span><button type="button">Next page</button></nav>
    </section>
    <iframe src="/child"></iframe>
    <div id="choices" role="listbox" hidden>
      <div role="option" data-value="A01">Private Place</div>
      <div role="option" data-value="B02">Private Place</div>
    </div>
    <div id="other" role="listbox"><div role="option" data-value="A01">Other</div></div>
    <script>
      const trigger = document.querySelector('#city');
      const popup = document.querySelector('#choices');
      trigger.onclick = () => {
        trigger.setAttribute('aria-expanded','true');
        popup.hidden = false;
      };
      popup.onclick = e => {
        trigger.setAttribute('data-value', e.target.dataset.value);
        trigger.textContent = e.target.textContent;
        trigger.setAttribute('aria-expanded','false');
        popup.hidden = true;
      };
      document.querySelector('[data-test=commit]').onclick = () => {
        const fields = [document.querySelector('input').value, document.querySelector('[data-testid=query]').value, opt.checked, city.dataset.value, area.value];
        const req = new XMLHttpRequest();
        req.open('GET', '/commit?fields=' + encodeURIComponent(JSON.stringify(fields)), false);
        req.send();
      };
      window.clicks = []; document.onclick = e => clicks.push(e.target.dataset.test)</script>`);
}

const server = http.createServer(serve);
const financeServer = http.createServer(serve);

const replay = `
import json
from pathlib import Path
import sys
from jiuwenswarm.genesis_automation.run_state import RunStateStore
from jiuwenswarm.genesis_workbench.automation_runner import ElectronAutomationBridgeClient, UnifiedAutomationRunner, WriteContract
from jiuwenswarm.genesis_workbench.automation_flow import apply_automation_revision, AutomationRevisionRequest
from jiuwenswarm.genesis_workbench.automation_dataset import AutomationDatasetStore
from jiuwenswarm.genesis_workbench.automation_safety import ConfirmationTokenStore, TrialEvidenceStore
from jiuwenswarm.genesis_workbench.flow_contract import FlowError
from jiuwenswarm.genesis_workbench.skills_recorder import SaveTeaching
from jiuwenswarm.genesis_workbench.task_drafts import DraftStore

data = json.load(sys.stdin)
root = Path(data["root"])
binding = dict(owner="test", app_id="orders", agent_id="default-general", mode="guided_auto", policy_digest="a" * 64)
store = DraftStore(root, binding)
runner = UnifiedAutomationRunner(driver=ElectronAutomationBridgeClient(root / "endpoint.json"),
                                 run_store=RunStateStore(root / "runs"))
runner.application_binding = binding
for name, capture in data["captures"].items():
    steps = [dict(kind=s["kind"], frame=s["frame"], frame_origin=s["frame_origin"],
                  control=s["control"], control_ref=s["controlRef"]) for s in capture["steps"]]
    note = store.save_teaching(SaveTeaching(
        scope=store.namespace, name=name, app_id="orders", agent_id="default-general", mode="guided_auto",
        read_only=False, version=capture["version"], steps=steps, controls=capture.get("controls"),
        gaps=capture["gaps"], page_path=capture.get("pagePath"),
    ))
    draft = store.compile_teaching_note(note["draft_id"], app_id="orders")
    document, ref, _ = store.load_automation_document(draft["draft_id"])
    args = dict(document=document, namespace=store.namespace, tab_id=data["tabId"], expected_origin=data["origin"])
    if name in ("blocked", "ambiguous"):
        assert draft["catalog"]["recording_blocked"]
        assert not any(s["op"] == "browser.click" for s in draft["definition"]["steps"])
        for call in (runner.preflight, runner.execute):
            try:
                call(**args)
            except FlowError as exc:
                assert str(exc) == "recording_review_required"
            else:
                raise AssertionError("blocked recording admitted")
        continue
    assert not draft["catalog"]["recording_blocked"]
    assert draft["catalog"]["targets"]["t_1"]["strategies"][0] == {"by":"attr", "name":"data-test", "value":"query"}
    assert draft["catalog"]["targets"]["t_2"]["strategies"][:2] == [
        {"by":"test_id","value":"save"}, {"by":"attr","name":"data-test","value":"commit"}
    ]
    def revise(doc, action, payload):
        return apply_automation_revision(doc, AutomationRevisionRequest(
            app_id="orders", agent_id="default-general", mode="guided_auto", expected_edit_version="0"*64,
            action=action, payload=payload,
        ), store.namespace)
    actions = draft["definition"]["steps"]
    assert [s["op"] for s in actions] == ["browser.fill", "browser.click", "browser.check", "browser.select", "browser.select"]
    assert actions[2]["checked"] is True
    assert actions[3]["mode"] == "custom" and actions[4]["mode"] == "native"
    assert actions[3]["option_binding"] == {"source":"input", "ref":"arg_2"}
    linear = dict(args, inputs={"arg_1":"query","arg_2":"A01","arg_3":"beta"})
    from jiuwenswarm.genesis_workbench.errors import WorkbenchError
    for run, overrides in ((runner.execute, {}), (runner.preflight, {}), (runner.execute_single_step, {"step_id":"step_4"})):
        try:
            run(**dict(linear, inputs={"arg_1":"query","arg_3":"beta"}), **overrides)
        except WorkbenchError as exc:
            assert exc.code == "WORKBENCH_INPUT_MISSING", exc.code
        else:
            raise AssertionError("missing popup value was accepted")
    try:
        runner.preflight(**linear)
    except WorkbenchError as exc:
        assert exc.status in (403, 409)
    else:
        raise AssertionError("interactive recording bypassed admission")
    match = runner.execute_single_step(**linear, step_id="step_1")
    assert match["status"] == "completed" and match["observed"]["dispatch"] == "not_dispatched", match
    doc = revise(document, "delete_step", {"step_id":"step_2"})
    doc = revise(doc, "insert_picked_field", {
        "label":"Note", "op":"browser.fill", "strategies":[{"by":"test_id","value":"query"}],
    })
    doc = revise(doc, "insert_picked_click", {"label":"Save","mutating":True,
                 "strategies":draft["catalog"]["targets"]["t_2"]["strategies"]})
    try:
        revise(doc, "upgrade_dataset_batch", {"key_header":"order","step_ids":["step_1","step_4"]})
    except FlowError as exc:
        assert str(exc) == "non_contiguous_step_selection", exc
    else:
        raise AssertionError("non-contiguous batch accepted")
    doc = revise(doc, "upgrade_dataset_batch", {
        "key_header":"order", "field_mapping":{"arg_1":"query","step_4":"city","step_5":"region"},
        "step_ids":[s["id"] for s in doc["revision"]["definition"]["steps"]],
    })
    args["document"] = doc
    args["inputs"] = {"arg_4":"common"}
    definition = doc["revision"]["flow_ref"]["definition_digest"]
    for field in ("step_1", "step_3", "step_4", "step_5", "step_pick_5"):
        runner.field_rules[(store.namespace, data["origin"], definition, field)] = {"effect":"local"}
    runner.token_store = ConfirmationTokenStore(root, store.namespace)
    runner.evidence_store = TrialEvidenceStore(root, store.namespace)
    runner.dataset_store = AutomationDatasetStore(root, store.namespace)
    args["dataset_id"] = runner.dataset_store.save_bytes(filename="orders.csv", raw_bytes=b"order,query,city,region\\n1,replayed,A01,beta\\n2,next,B02,alpha\\n")["dataset_id"]
    from urllib.request import build_opener, ProxyHandler
    http = build_opener(ProxyHandler({}))
    def receipts():
        with http.open(data["origin"] + "/receipts", timeout=3) as response:
            return [json.loads(value) for value in json.load(response)]
    def verify(request):
        expected = {"1":["replayed", "common", True, "A01", "beta"], "2":["next", "common", True, "B02", "alpha"]}[request["row"]["key"]]
        count = receipts().count(expected)
        ok = (request["phase"] == "before" and count == 0) or (request["phase"] == "after" and count == 1)
        return {**request, "proof":"fixture", "version":"v1",
                "status":("ready" if request["phase"] == "before" else "confirmed") if ok else "unknown"}
    runner.write_contracts[("test", "orders", data["origin"], definition)] = WriteContract("save", verify)
    assert receipts() == [], receipts()
    preview = runner.execute(**args, execution_mode="dry_run")
    assert preview["status"] == "completed", preview
    args["execution_mode"] = "sample_trial"
    assert receipts() == [], receipts()
    bad = runner.dataset_store.save_bytes(filename="missing.csv", raw_bytes=b"order,query,city,region\\n1,one,A01,beta\\n2,two,B02,alpha\\n3,three,A01,beta\\n4,four,,alpha\\n")
    try:
        runner.preflight(**dict(args, dataset_id=bad["dataset_id"]))
    except WorkbenchError as exc:
        assert exc.code == "WORKBENCH_INPUT_MISSING", exc.code
    else:
        raise AssertionError("blank value outside sample admitted")
    rule = runner.field_rules[(store.namespace, data["origin"], definition, "step_5")]
    rule["optionBy"] = "label"
    try:
        runner.preflight(**args)
    except WorkbenchError as exc:
        assert exc.code == "WORKBENCH_DRAFT_INVALID"
    else:
        raise AssertionError("conflicting field rule admitted")
    del rule["optionBy"]
    ticket = runner.preflight(**args)["confirmation_token"]
    assert receipts() == []
    result = runner.execute(**args, confirmation_token=ticket, request_id="req_c14_test_01")
    assert result["status"] == "completed", result
    repeat = runner.execute(**args, confirmation_token=ticket, request_id="req_c14_test_01")
    assert repeat["run_id"] == result["run_id"]
    assert receipts() == [["replayed","common",True,"A01","beta"],["next","common",True,"B02","alpha"]]

    import asyncio
    import httpx
    from fastapi import FastAPI
    from types import SimpleNamespace
    from jiuwenswarm.genesis_workbench import runtime_bridge
    from jiuwenswarm.genesis_workbench.runtime_execution import WorkbenchExecution
    ctx = dict(app_id="orders", agent_id="default-general", mode="read_only")
    access = {"design":True, "favorite":True}
    policy = {"origins":[data["origin"]], "owner":"test"}
    def fresh_execution():
        agent = SimpleNamespace(agent_id=ctx["agent_id"], enabled=True, bound_app_ids=["orders", "finance"],
            kind="default", default_exec_mode="read_only", tool_allowlist=[], skills=[], knowledge_bases=[],
            mcps=[], system_prompt="", dynamic_app_skills=False)
        execution = WorkbenchExecution(
            owner=lambda: policy["owner"], agent_for=lambda agent_id: agent,
            origins_for=lambda app, agent: list(policy["origins"]) if app == "orders" else list(policy["finance"]), skills_dir=root / "skills",
        )
        execution.task_access = lambda owner: access
        return execution
    read_binding = fresh_execution().draft_binding(**ctx, strict_catalog=True)
    read_store = DraftStore(root, read_binding)
    note = read_store.save_teaching(SaveTeaching(
        **ctx, scope=read_store.namespace, name="Read orders", read_only=False,
        version=capture["version"], steps=steps, controls=capture["controls"], gaps=[],
    ))
    saved = read_store.compile_teaching_note(note["draft_id"], app_id="orders")
    def edit(current, action, payload):
        return read_store.revise_automation_draft(current["draft_id"], AutomationRevisionRequest(
            **ctx, expected_edit_version=current["edit_version"], action=action, payload=payload,
        ))
    saved = edit(saved, "insert_extract_fields", {"fields":[
        {"label":"Order", "selector":".number", "within_row":True, "alias":"number", "required":True}
    ]})
    for item in actions:
        saved = edit(saved, "delete_step", {"step_id":item["id"]})
    saved = edit(saved, "upgrade_batch", {
        "key_header":"Order", "filter_header":"Status", "filter_parameter":True,
        "step_ids":[saved["definition"]["steps"][0]["id"]],
        "table_strategies":[{"by":"id", "value":"orders"}],
    })
    assert saved["catalog"]["effective_inputs"][0]["ref"] == "arg_1"
    execution = fresh_execution()
    assert not execution.workers and not execution.flow_entries
    assert execution.draft_binding(**ctx, strict_catalog=True) == read_binding
    runtime_bridge.get_workbench_runtime_bridge = lambda: SimpleNamespace(
        execution=execution, _resolve_skills_dir=lambda: root / "skills",
    )
    runtime_bridge.get_workspace_root_dir = lambda: root
    runtime_bridge.UnifiedAutomationRunner = lambda: UnifiedAutomationRunner(
        driver=runner.driver, run_store=runner.run_store,
    )
    app = FastAPI()
    runtime_bridge.register_workbench_http_routes(app)
    base = "/api/v1/genesis/workbench/task-drafts/automation/"
    path = base + saved["draft_id"]
    async def learn():
        from jiuwenswarm.genesis_workbench.callable_flows import discover_callable_flows, bind_automation_call
        note = read_store.save_teaching(SaveTeaching(
            **ctx, scope=read_store.namespace, name="Private 12345678", read_only=False,
            version=capture["version"], steps=steps, controls=capture["controls"], gaps=[],
        ))
        original = read_store.compile_teaching_note(note["draft_id"], app_id="orders")
        original = edit(original, "insert_extract_fields", {"fields":[
            {"label":"Private 12345678", "selector":".headline", "alias":"title", "required":True}
        ]})
        for item in actions:
            original = edit(original, "delete_step", {"step_id":item["id"]})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
                                     headers={"Origin":"http://127.0.0.1:5173"}) as client:
            args = dict(**ctx, tab_id=data["tabId"], expected_origin=data["origin"])
            async def run(draft, mode="dry_run", inputs=None):
                res = await client.post(base+draft["draft_id"]+"/run", json={
                    **args,"execution_mode":mode,"inputs":inputs or {},
                })
                assert res.status_code == 200, res.text[:300]
                return res.json()
            async def change(action, key, draft, **opts):
                return await client.post(base+"experience/"+action+"/"+key, json={
                    **ctx, "expected_edit_version":draft["edit_version"], **opts,
                })
            async def publish(draft, trial):
                return await change("publish",draft["draft_id"],draft,reviewed=True,regression_run_id=trial["run_id"])
            def discover():
                items = discover_callable_flows(root, owner_key="test", read_targets={"orders":[data["origin"]]},
                    read_target_tabs={data["tabId"]:"orders"}, draft_bindings_by_app={"orders":read_binding})
                return [item for item in items if item.ref_id == candidate["draft_id"]]
            def page(path):
                with http.open(data["origin"]+path, timeout=4) as res:
                    assert res.read() == b"ok"
            result = await run(original,"execute")
            assert result.get("learnable"), str(result)[:900]
            created = await change("create",result["run_id"],original)
            assert created.status_code == 200, created.text[:400]
            candidate = created.json()
            assert not candidate["summary"]["ai_callable"] and not discover()
            assert "Private" not in json.dumps(candidate) and "12345678" not in json.dumps(candidate)
            assert (await change("create",result["run_id"],original)).json() == candidate
            trial = await run(candidate)
            assert trial["status"] == "completed", trial
            assert not (root/"runs"/trial["run_id"]/"extracted.jsonl").exists()
            assert (await change("publish",candidate["draft_id"],candidate,regression_run_id=trial["run_id"])).status_code == 409
            for fault, reset in (("/empty-text","/normal-text"),("/more-text","/less-text")):
                page(fault)
                assert (await run(candidate))["status"] != "completed"
                assert (await publish(candidate,trial)).status_code == 409
                page(reset)
            trial = await run(candidate)
            access["design"] = False
            assert (await publish(candidate,trial)).status_code == 403
            access["design"] = True
            enabled = await publish(candidate,trial)
            assert enabled.status_code == 200, enabled.text[:350]
            candidate = enabled.json()
            entry, = discover()
            doc, authorize = bind_automation_call(entry,read_store,execution,read_binding,[data["origin"]])
            engine = UnifiedAutomationRunner(driver=runner.driver,run_store=runner.run_store)
            engine.application_binding = read_binding
            engine.reauthorize = authorize
            def invoke():
                return engine.execute(document=doc, namespace=read_store.namespace, draft_id=entry.ref_id,
                        tab_id=data["tabId"],expected_origin=data["origin"],execution_mode="execute")
            assert invoke()["status"] == "completed"
            def rejected():
                try:
                    invoke()
                except WorkbenchError:
                    return
                raise AssertionError("Stale callback executed")
            access["design"] = False
            rejected()
            access["design"] = True
            policy["origins"] = []
            rejected()
            policy["origins"] = [data["origin"]]
            # Revoke between two real reads. The second dispatch and result file must both be suppressed.
            from jiuwenswarm.genesis_workbench.experience import ExperienceRequest, switch
            host = runner.driver.exec_step
            calls = []
            def revoke_during_read(tab, payload):
                response = host(tab, payload)
                calls.append(payload["op"])
                switch(read_store, runner.run_store, candidate["draft_id"],
                       ExperienceRequest(**ctx,expected_edit_version=candidate["edit_version"]),
                       read_binding,lambda origin: None)
                return response
            runner.driver.exec_step = revoke_during_read
            try:
                interrupted = invoke()
                assert interrupted["status"] != "completed" and not interrupted["counters"]["extracted"]
                assert calls == ["data.extract_fields"]
            finally:
                runner.driver.exec_step = host
            assert not discover()
            candidate = read_store._describe(candidate["draft_id"])[0]
            enabled = await publish(candidate,await run(candidate))
            assert enabled.status_code == 200
            candidate = enabled.json()
            disabled = await change("revoke",candidate["draft_id"],candidate)
            assert disabled.status_code == 200 and not discover()
            candidate = disabled.json()
            rejected()
            assert (await publish(candidate,trial)).status_code == 409
            enabled = await publish(candidate,await run(candidate))
            assert enabled.status_code == 200
            candidate = enabled.json()
            rejected()
            assert discover()[0].flow_id != entry.flow_id
            revised = edit(candidate, "update_target", {"target_id":"t_text","strategies":[{"by":"css_safe","selector":".alternate"}]})
            assert not revised["summary"]["ai_callable"] and not discover()
            assert (await publish(candidate,trial)).status_code == 409
            candidate = revised
            assert (await run(candidate))["status"] == "completed"
            trial = await run(candidate)
            enabled = await publish(candidate,trial)
            assert enabled.status_code == 200
            candidate = enabled.json()
            latest, = discover()
            doc, engine.reauthorize = bind_automation_call(latest,read_store,execution,read_binding,[data["origin"]])
            entry = latest
            assert invoke()["status"] == "completed"
            edit(original, "set_ai_callable", {"ai_callable":False})
            assert not discover()
            rejected()
            assert (await change("revoke",candidate["draft_id"],candidate)).status_code == 200
            print("Experience: sanitized draft, failed regression, activation, stale callback and edit verified",flush=True)
            note = read_store.save_teaching(SaveTeaching(
                **ctx, scope=read_store.namespace, name="Multi", read_only=False,
                version=capture["version"], steps=steps, controls=capture["controls"], gaps=[],
            ))
            source = read_store.compile_teaching_note(note["draft_id"], app_id="orders")
            source = edit(source, "insert_extract_fields", {"fields":[
                {"label":"Private 12345678", "selector":".headline", "alias":"title", "required":True},
                {"label":"Other", "selector":".alternate", "alias":"second", "required":True},
            ]})
            for item in actions:
                source = edit(source, "delete_step", {"step_id":item["id"]})
            result = await run(source, "execute")
            assert result["learning_fields"] == {"title":".headline","second":".alternate"}
            for invalid in ({}, {"match_field":"absent"}):
                assert (await change("create",result["run_id"],source,**invalid)).status_code == 409
            created = await change("create",result["run_id"],source,match_field="second")
            assert created.status_code == 200, created.text[:350]
            candidate = created.json()
            assert "Private" not in json.dumps(candidate) and "12345678" not in json.dumps(candidate)
            assert candidate["catalog"]["experience"]["match_field"] == "field_2"
            assert candidate["catalog"]["effective_inputs"][0]["referenced"]
            assert (await change("create",result["run_id"],source,match_field="title")).status_code == 409
            params = {"match_text":"Next"}
            for invalid in ({}, {"match_text":" Next"}, {"match_text":1}, {**params, "extra":"x"}):
                denied = await client.post(base+candidate["draft_id"]+"/run", json={
                    **args, "execution_mode":"dry_run", "inputs":invalid,
                })
                assert denied.status_code == 409, denied.text[:200]
            preflight = base+candidate["draft_id"]+"/preflight"
            assert (await client.post(preflight, json={**args,"inputs":params})).status_code == 403
            engine.reauthorize = lambda: True
            draft, _, _ = read_store.load_automation_document(candidate["draft_id"])
            check = dict(document=draft, namespace=read_store.namespace, draft_id=candidate["draft_id"],
                         tab_id=data["tabId"], expected_origin=data["origin"])
            try:
                engine.preflight(**check)
            except WorkbenchError as exc:
                assert exc.code == "WORKBENCH_EXPERIENCE_CHANGED"
            else:
                raise AssertionError("Missing input accepted")
            assert engine.preflight(**check, inputs=params)["admission_category"] == "strict_readonly"
            trial = await run(candidate, inputs=params)
            assert trial["status"] == "completed", trial
            assert not runner.run_store.get_state(trial["run_id"])["params"]
            mismatch = await run(candidate, "execute", {"match_text":"next"})
            assert mismatch["status"] != "completed" and not mismatch["counters"]["extracted"]
            page("/more-text")
            assert (await run(candidate,inputs=params))["status"] != "completed"
            assert (await publish(candidate,trial)).status_code == 409
            page("/less-text")
            trial = await run(candidate,inputs=params)
            enabled = await publish(candidate,trial)
            assert enabled.status_code == 200, enabled.text[:250]
            candidate = enabled.json()
            entry, = discover()
            assert not entry.requires_confirmation and entry.inputs[0].ref == "match_text"
            doc, engine.reauthorize = bind_automation_call(entry,read_store,execution,read_binding,[data["origin"]])
            def invoke_multi():
                return engine.execute(document=doc, namespace=read_store.namespace, draft_id=entry.ref_id,
                    tab_id=data["tabId"], expected_origin=data["origin"], execution_mode="execute", inputs=params)
            success = invoke_multi()
            assert success["status"] == "completed" and success["counters"]["extracted"] == 1, success
            content = (root/"runs"/success["run_id"]/"extracted.jsonl").read_text(encoding="utf-8")
            assert "12345678" in content and "Next" in content
            page("/empty-text")
            assert not invoke_multi()["counters"]["extracted"]
            page("/normal-text")
            calls = []
            def replace_between_reads(tab, payload):
                response = host(tab, payload)
                calls.append(payload["op"])
                if len(calls) == 1:
                    page("/replace-headline")
                return response
            runner.driver.exec_step = replace_between_reads
            try:
                result = invoke_multi()
                assert result["status"] != "completed" and not result["counters"]["extracted"]
                assert len(calls) == 2
            finally:
                runner.driver.exec_step = host
            assert (await change("revoke",candidate["draft_id"],candidate)).status_code == 200
            assert not discover()
            print("Experience verified: multi-field match, mismatch, regression, publication, drift, revocation",flush=True)
    asyncio.run(learn())
    async def read_orders():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
                                      headers={"Origin":"http://127.0.0.1:5173"}) as client:
            async def run(status, preview_id=None):
                payload = {**ctx, "tab_id":data["tabId"], "expected_origin":data["origin"],
                           "inputs":{"arg_1":status}}
                if preview_id:
                    payload.update(execution_mode="execute", preview_run_id=preview_id)
                res = await client.post(path + "/run", json=payload)
                assert res.status_code == 200, res.text
                return res.json()
            ids = []
            denied = {**ctx, "tab_id":data["tabId"], "expected_origin":data["origin"], "inputs":{"arg_1":"Open"}}
            access["design"] = False
            assert (await client.post(path + "/run", json=denied)).status_code == 403
            access["design"] = True
            policy["origins"] = []
            assert (await client.post(path + "/run", json=denied)).status_code in (403, 409)
            policy["origins"] = [data["origin"]]
            print("Read-authority: new execution context, no dialogue, denial and reauthorization verified", flush=True)
            for status, values in (("Open", ["001","003"]), ("Closed", ["002"]), ("None", [])):
                preview = await run(status)
                assert preview["status"] == "completed" and preview["read_page"]["matched"] == len(values), preview
                assert not (root / "runs" / preview["run_id"] / "extracted.jsonl").exists()
                result = await run(status, preview["run_id"])
                assert result["status"] == "completed" and result["llm_calls"] == 0, result
                assert result["read_page"] == {"scope":"current_page", "rows":3, "matched":len(values)}
                ids.append(result["run_id"])
                detail = await client.get(base + "runs/" + result["run_id"], params=ctx)
                assert detail.json()["read_page"] == result["read_page"]
                if values:
                    records = (root / "runs" / result["run_id"] / "extracted.jsonl").read_text(encoding="utf-8").splitlines()
                    assert [json.loads(record)["values_by_alias"]["number"] for record in records] == values
            history = (await client.get(path + "/history", params=ctx)).json()
            assert [item["run_id"] for item in history["read_runs"]] == ids[::-1], history["read_runs"]
            for change in ("/replace-target", "/reorder"):
                preview = await run("Open")
                assert preview["status"] == "completed"
                with http.open(data["origin"] + change, timeout=3) as response:
                    assert response.read() == b"ok"
                drift = await run("Open", preview["run_id"])
                assert drift["stop_reason"] == "READ_PAGE_CHANGED" and drift["counters"]["extracted"] == 0, drift
            for change in ("/missing-value", "/missing-column"):
                with http.open(data["origin"] + change, timeout=3) as response:
                    assert response.read() == b"ok"
                incomplete = await run("Open")
                assert incomplete["stop_reason"] == "READ_PAGE_INCOMPLETE" and not incomplete.get("read_page"), incomplete
    asyncio.run(read_orders())
    ctx["mode"] = "guided_auto"
    execution = fresh_execution()
    read_store = DraftStore(root, execution.draft_binding(**ctx, strict_catalog=True))
    note = read_store.save_teaching(SaveTeaching(
        **ctx, scope=read_store.namespace, name="Orders all pages", read_only=False,
        version=capture["version"], steps=steps, controls=capture["controls"], gaps=[],
    ))
    seed = read_store.compile_teaching_note(note["draft_id"], app_id="orders")
    seed = edit(seed, "insert_extract_fields", {"fields":[
        {"label":"Order", "selector":".number", "within_row":True, "alias":"number", "required":True}
    ]})
    for item in actions:
        seed = edit(seed, "delete_step", {"step_id":item["id"]})
    async def walk_orders():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
                                      headers={"Origin":"http://127.0.0.1:5173"}) as client:
            for kind in ("read_next", "read_append"):
                # Restore the extraction revision before authoring another scope.
                current = seed if kind == "read_next" else edit(saved_loop, "restore_revision", {
                    "source_draft_id":seed["draft_id"],
                })
                saved_loop = edit(current, "upgrade_batch", {
                    "key_header":"Order", "filter_header":"Status", "filter_parameter":True,
                    "pagination_mode":kind, "max_pages":3, "max_rows":8,
                    "step_ids":[current["definition"]["steps"][0]["id"]],
                    "table_strategies":[{"by":"id", "value":"orders"}],
                })
                assert saved_loop["catalog"]["admission_category"] == "guarded_paging"
                target = base + saved_loop["draft_id"] + "/run"
                async def open_test(case):
                    with http.open(data["origin"] + "/" + kind + "/" + case, timeout=4) as response:
                        assert response.read() == b"ok"
                payload = {**ctx, "tab_id":data["tabId"], "expected_origin":data["origin"], "inputs":{"arg_1":"Open"}}
                for invalid in ("limit", "start", "early", "foreign"):
                    await open_test(invalid)
                    check = await client.post(target, json=payload)
                    assert check.status_code == 200 and check.json()["status"] != "completed", (invalid, check.text)
                    with http.open(data["origin"] + "/turns", timeout=4) as response:
                        assert int(response.read()) == 0
                for fault in ("normal", "none", "revoke", "stale", "duplicate", "gap", "conflict", "drift", "unchanged", "wrongmode", "prefix" if kind == "read_append" else "repeat"):
                    await open_test(fault)
                    selected = {**payload, "inputs":{"arg_1":"None"}} if fault == "none" else payload
                    preview = await client.post(target, json=selected)
                    assert preview.status_code == 200 and preview.json()["status"] == "completed", (kind, preview.text)
                    preview = preview.json()
                    assert preview["read_page"]["pages"] == 1 and preview["read_page"]["verified"] is False
                    req = {**selected, "execution_mode":"execute", "preview_run_id":preview["run_id"]}
                    assert (await client.post(target, json=req)).status_code == 403
                    req["confirm_page_turns"] = True
                    if fault == "normal":
                        assert (await client.post(target.replace('/run', '/preflight'), json={**payload, 'execution_mode':'execute'})).status_code == 409
                        assert (await client.post(target, json={**req, "inputs":{"arg_1":"Closed"}})).status_code == 409
                        access["design"] = False
                        assert (await client.post(target, json=req)).status_code == 403
                        access["design"] = True
                    if fault == "stale":
                        await open_test("normal")
                    if fault == "revoke":
                        host_exec = runner.driver.exec_step
                        def revoke_after_turn(tab, command):
                            receipt = host_exec(tab, command)
                            if command.get("op") == "browser.turn_read_page":
                                policy["origins"] = []
                            return receipt
                        runner.driver.exec_step = revoke_after_turn
                        try:
                            denied = await client.post(target, json=req)
                            assert denied.status_code == 403, denied.text
                            with http.open(data["origin"] + "/turns", timeout=4) as response:
                                assert int(response.read()) == 1
                        finally:
                            runner.driver.exec_step = host_exec
                            policy["origins"] = [data["origin"]]
                        assert (await client.post(target, json=req)).status_code == 409
                        print("Page-authority:", kind, "revoked after one turn", flush=True)
                        continue
                    response = await client.post(target, json=req)
                    assert response.status_code == 200, response.text
                    result = response.json()
                    assert result["llm_calls"] == 0
                    if fault == "none":
                        assert result["status"] == "completed" and result["read_page"]["verified"], result
                        assert result["read_page"]["rows"] == 5 and result["read_page"]["matched"] == 0
                    elif fault == "normal":
                        assert result["status"] == "completed", result
                        assert result["read_page"]["verified"] and result["read_page"]["rows"] == 5
                        assert result["read_page"]["pages"] == 3 and result["read_page"]["matched"] == 3
                        records = (root / "runs" / result["run_id"] / "extracted.jsonl").read_text(encoding="utf-8").splitlines()
                        assert [json.loads(r)["values_by_alias"]["number"] for r in records] == ["001","003","005"]
                    else:
                        assert result["status"] != "completed" and not result.get("read_page"), (kind,fault,result)
                        assert result["counters"]["extracted"] == 0, result
                        export = await client.get(base + "runs/" + result["run_id"] + "/extracted/export", params=ctx)
                        assert export.status_code == 409
                    if fault in ("normal", "none"):
                        from io import BytesIO
                        from openpyxl import load_workbook
                        export = await client.get(base + "runs/" + result["run_id"] + "/extracted/export", params=ctx)
                        assert export.status_code == 200, export.text[:120] if export.status_code != 200 else ""
                        workbook = load_workbook(BytesIO(export.content), read_only=True)
                        try:
                            expected = [] if fault == "none" else ["001", "003", "005"]
                            rows = list(workbook.active.values)
                            assert [record[-1] for record in rows[1:]] == expected, rows[:5]
                        finally:
                            workbook.close()
                        report = await client.get(target.replace('/run', '/history'), params=ctx)
                        latest = report.json()["read_runs"][0]
                        assert latest["run_id"] == result["run_id"] and latest["verified"] and latest["pages"] == 3, latest
                    assert (await client.post(target, json=req)).status_code == 409
                    with http.open(data["origin"] + "/turns", timeout=4) as response:
                        assert int(response.read()) == (2 if fault in ("normal","none") else 0 if fault == "stale" else 1), fault
                    print("Page-chain:", kind, fault, result["status"], result.get("stop_reason"), flush=True)
    asyncio.run(walk_orders())
    policy["finance"] = [data["financeOrigin"]]
    async def run_check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:5173",
                                     headers={"Origin":"http://127.0.0.1:5173"}) as client:
            async def collect(side, fault, link=None):
                origin = data["origin"] if side == "orders" else data["financeOrigin"]
                tab = data["tabId"] if side == "orders" else data["financeTab"]
                kind = "read_next" if side == "orders" else "read_append"
                with http.open(origin + "/" + kind + "/" + fault, timeout=5) as res:
                    assert res.read() == b"ok"
                source = {**ctx, "app_id":side}
                local = DraftStore(root, fresh_execution().draft_binding(**source, strict_catalog=True))
                def revise(doc, action, payload):
                    return local.revise_automation_draft(doc["draft_id"], AutomationRevisionRequest(
                        **source, expected_edit_version=doc["edit_version"], action=action, payload=payload,
                    ))
                scoped = json.loads(json.dumps({"steps":steps,"controls":capture["controls"]}).replace(data["origin"], origin))
                teaching = local.save_teaching(SaveTeaching(
                    **source, scope=local.namespace, name="Check "+fault, read_only=False, version=capture["version"],
                    steps=scoped["steps"], controls=scoped["controls"], gaps=[],
                ))
                doc = local.compile_teaching_note(teaching["draft_id"], app_id=side)
                all_steps = doc["definition"]["steps"]
                fields = [("order_id","key"),("order_amount" if side == "orders" else "posted_amount","price"),
                          ("currency","unit"),("as_of","cutoff"),("entity","entity")]
                doc = revise(doc, "insert_extract_fields", {"fields":[
                    {"label":alias, "selector":"."+field, "within_row":True, "alias":alias, "required":True}
                    for alias, field in fields
                ]})
                for action in all_steps:
                    doc = revise(doc, "delete_step", {"step_id":action["id"]})
                doc = revise(doc, "upgrade_batch", {
                    "key_header":"Line","filter_header":"Business Month","filter_parameter":True,
                    "pagination_mode":kind,"max_pages":3,"max_rows":8,
                    "step_ids":[doc["definition"]["steps"][0]["id"]],
                    "table_strategies":[{"by":"id","value":"orders"}],
                })
                assert doc["catalog"]["check_role"] == side
                url = base + doc["draft_id"] + "/run"
                args = dict(**source, tab_id=tab, expected_origin=origin, inputs={"arg_1":"2026-12"})
                if link:
                    args["order_run_id"] = link
                    denied = await client.post(url, json={**args, "inputs":{"arg_1":"2026-11"}})
                    assert denied.status_code == 409, denied.text
                preview = await client.post(url, json=args)
                assert preview.status_code == 200 and preview.json()["status"] == "completed", preview.text[:800]
                ready = {**args, "execution_mode":"execute","confirm_page_turns":True,
                         "preview_run_id":preview.json()["run_id"]}
                if link:
                    assert preview.json()["read_page"]["check"]["orders"]["count"] == 3
                    drift = await client.post(url, json={**ready, "order_run_id":None})
                    assert drift.status_code == 409, drift.text[:600]
                response = await client.post(url, json=ready)
                assert response.status_code == 200 and response.json()["status"] == "completed", response.text[:800]
                return response.json()["run_id"]

            left = await collect("orders","orders")
            right = await collect("finance","finance",left)
            path = base+"runs/"+right+"/order-check"
            params = {**ctx, "app_id":"finance"}
            detail = await client.get(base+"runs/"+right, params=params)
            assert detail.json()["read_page"]["check"]["order_run"] == left
            history = await client.get(base+detail.json()["draft_id"]+"/history", params=params)
            assert history.json()["read_runs"][0]["run_id"] == right
            result = await client.get(path, params=params)
            assert result.status_code == 200, result.text[:600]
            report = result.json()
            assert [report[k] for k in ("matched","different","left_only","right_only","net")] == [1,1,1,1,"0.01"], report
            assert report["order_total"] == "18014398509481986.32", report
            assert (await client.get(path, params=ctx)).status_code != 200
            assert (await client.get(path, params={**params,"result_digest":"0"*64})).status_code == 409
            download = await client.get(path, params={**params,"result_digest":report["result_digest"]})
            assert download.status_code == 200, download.content[:220]
            from openpyxl import load_workbook
            from io import BytesIO
            book = load_workbook(BytesIO(download.content),read_only=True)
            assert dict(list(book["Summary"].values)[1:])["result_digest"] == report["result_digest"]
            lines = list(book["Orders-Finance"].values)[1:]
            assert [row[0] for row in lines] == ["001","003","005","006"]
            assert lines[1] == ("003","different","0.30","0.29","0.01")
            assert [row[2] for row in list(book["Sources"].values)[1:]] == [left,right]
            book.close()
            policy["origins"] = []
            assert (await client.get(path, params={**params,"result_digest":report["result_digest"]})).status_code in (403,409)
            policy["origins"] = [data["origin"]]
            policy["finance"] = []
            assert (await client.get(path, params=params)).status_code in (403,409)
            policy["finance"] = [data["financeOrigin"]]
            policy["owner"] = "another"
            assert (await client.get(path, params=params)).status_code in (403,409)
            policy["owner"] = "test"
            for issue in ("duplicate_key", "bad_precision", "different_time"):
                changed = await collect("finance", issue, left)
                denied = await client.get(base+"runs/"+changed+"/order-check",params=params)
                assert denied.status_code == 409, (issue,denied.status_code)
            assert (await client.get(path, params=params)).json() == report
            with runner.run_store.claim_workbench_execution(left):
                assert (await client.get(path, params=params)).status_code == 409
            target_file = root/"runs"/left/"extracted.jsonl"
            with target_file.open("ab") as fp:
                fp.write(target_file.read_bytes().splitlines()[0]+b"\\n")
            assert (await client.get(path, params={**params,"result_digest":report["result_digest"]})).status_code == 409
            print("Order-check: independent assignments, exact cents, drift, duplicates, revocation and XLSX verified",flush=True)
    asyncio.run(run_check())
    assert len(receipts()) == 2
    print("Read-page: preview, verify and reuse with different inputs", flush=True)
`;

app.whenReady().then(async () => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = 'http://127.0.0.1:' + server.address().port;
  financeServer.listen(0, '127.0.0.1');
  await once(financeServer, 'listening');
  const financeOrigin = 'http://127.0.0.1:' + financeServer.address().port;
  const win = new BrowserWindow({ show: false });
  const Menu = {
    buildFromTemplate(items) {
      return {
        popup: () => items.find(item => item.label.endsWith('test_id = save')).click(),
        closePopup() {},
      };
    },
  };
  const wb = createWorkbenchViews({ BaseWindow, WebContentsView, session, shell, Menu, getOwner: () => win });
  const { tabId } = await wb.open('orders', origin + '/form', 'Orders', { embedded: true });
  const contents = webContents.getAllWebContents().find(c => c.getURL() === origin + '/form');
  wb.setViewport(tabId, { x: 0, y: 0, width: 800, height: 550 });
  if (contents.isLoading()) await once(contents, 'did-stop-loading');
  contents.setBackgroundThrottling(false);
  await contents.executeJavaScript('document.fonts.ready.then(() => true)');
  const token = randomUUID();
  const routes = { begin: 'beginAutomation', end: 'endAutomation', 'exec-step': 'execAutomationStep',
    'scan-table': 'scanTablePage', mask: 'setExecutionMask', 'observe-candidates': 'observeAutomationCandidates' };
  const bridge = http.createServer(createTargetHandler({
    token,
    handleAutomation: async (route, body) => {
      const result = await wb[routes[route.split('/').pop()]](body.tabId, body);
      if (!result.ok) console.error(route, body.op, result.status, result.observed?.reason);
      return result;
    },
  }));
  bridge.listen(0, '127.0.0.1');
  await once(bridge, 'listening');
  writeFileSync(path.join(root, 'endpoint.json'), JSON.stringify({
    target_resolver: 'http://127.0.0.1:' + bridge.address().port,
    env_json: { PLAYWRIGHT_MCP_TARGET_RESOLVER_TOKEN: token },
  }));
  const send = (method, params) => contents.debugger.sendCommand(method, params);
  const click = async selector => {
    const point = await contents.executeJavaScript(`(() => {
      const r = document.querySelector('${selector}').getBoundingClientRect();
      return {x:r.x+10, y:r.y+10};
    })()`);
    for (const type of ['mousePressed', 'mouseReleased']) {
      await send('Input.dispatchMouseEvent', { ...point, type, button: 'left', clickCount: 1 });
    }
  };
  const capture = async callback => {
    const { recordingId } = await wb.startRecording(tabId);
    await callback();
    return wb.stopRecording(tabId, recordingId);
  };
  try {
    contents.debugger.attach('1.3');
    // Hidden views may not yet route pointer events. Probe with harmless movement before recording.
    await contents.executeJavaScript('window.pointerReady = false; document.addEventListener("mousemove", () => { pointerReady = true; }, { once: true });');
    for (let i = 0; i < 30; i++) {
      await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 10 + i, y: 10 });
      if (await contents.executeJavaScript('window.pointerReady')) break;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.equal(await contents.executeJavaScript('window.pointerReady'), true);
    const good = await capture(async () => {
      await click('input');
      await send('Input.insertText', { text: 'private-' });
      await send('Input.insertText', { text: 'value' });
      await click('[data-testid=save]');
    });
    assert.deepEqual(good.steps.map(s => s.kind), ['input', 'click'], JSON.stringify({
      gaps:good.gaps, main: contents.mainFrame === contents.mainFrame.framesInSubtree[0],
      size: await contents.executeJavaScript('[innerWidth, innerHeight, document.activeElement.tagName, window.clicks]'),
    }));
    assert.deepEqual(good.gaps, []);
    assert.doesNotMatch(JSON.stringify(good), /private-value/);
    await contents.executeJavaScript('document.querySelector("#area").focus()');
    const fields = await capture(async () => {
      await click('#toggle');
      await click('#city');
      await click('#choices [role=option]');
      await contents.executeJavaScript('document.querySelector("#area").focus()');
      for (const type of ['keyDown', 'keyUp']) {
        await send('Input.dispatchKeyEvent', { type, key: 'ArrowDown', code: 'ArrowDown', windowsVirtualKeyCode: 40 });
      }
    });
    assert.deepEqual(fields.steps.map(s => s.kind), ['check','select_popup','select'], JSON.stringify(fields.gaps));
    assert.deepEqual(fields.gaps, []);
    assert.doesNotMatch(JSON.stringify(fields), /A01|B02|Private Place|alpha|beta/);
    const toggles = await capture(async () => {
      await click('#toggle');
      await click('#toggle');
    });
    assert.deepEqual(toggles.steps.map(item => item.kind), ['uncheck', 'check']);
    const ambiguous = await capture(async () => {
      await click('#city');
      await click('#other [role=option]');
    });
    assert.ok(ambiguous.gaps.length > 0);
    assert.deepEqual(ambiguous.steps, []);
    await contents.executeJavaScript('document.querySelector("#choices").hidden=true; city.setAttribute("aria-expanded","false")');
    await contents.executeJavaScript('document.querySelector("#choices [role=option]").setAttribute("aria-setsize","50")');
    const partial = await capture(async () => {
      await click('#city');
      await click('#choices [role=option]');
    });
    assert.deepEqual(partial.steps, []);
    assert.ok(partial.gaps.some(item => item.reason === 'unsupported'));
    await contents.executeJavaScript('document.querySelector("#choices [role=option]").removeAttribute("aria-setsize")');
    const blocked = await capture(async () => {
      await click('iframe');
      await contents.executeJavaScript('document.querySelector("[data-testid=save]").focus()');
      await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
    });
    assert.deepEqual(blocked.steps.map(s => s.kind), ['enter']);
    assert.ok(blocked.gaps.some(g => g.reason === 'frame'));
    assert.equal(blocked.steps[0].frame_origin, 'main');
    assert.equal(blocked.controls[blocked.steps[0].controlRef].testId, 'save');
    assert.equal(blocked.controls[blocked.steps[0].controlRef].dataAttrs['data-test'], 'commit');
    contents.debugger.detach();
    for (const step of fields.steps) {
      const key = 'c_2_' + step.control;
      good.controls[key] = fields.controls[step.controlRef];
      good.steps.push({ ...step, frame:2, controlRef:key });
    }
    good.stepCount = good.steps.length;
    await contents.executeJavaScript(`area.value = "x"; city.textContent = "Choose"; city.dataset.value = "none"; opt.checked = false;`);
    await contents.executeJavaScript('document.querySelector("input").value = ""; window.clicks = []');
    assert.equal(receipts.length, 1);
    receipts.length = 0;
    const replayPath = path.join(root, 'replay.py');
    writeFileSync(replayPath, replay);
    const child = spawn(process.env.SWARM_TEST_PYTHON || 'python', ['-B', replayPath], {
      stdio: ['pipe', 'inherit', 'inherit'], env: { ...process.env, JIUWENSWARM_DATA_DIR: root },
    });
    const finance = await wb.open('finance', financeOrigin + '/form', 'Finance', { embedded:true });
    wb.setViewport(finance.tabId, {x:0,y:0,width:800,height:550});
    const financeContents = webContents.getAllWebContents().find(c => c.getURL() === financeOrigin + '/form');
    if (financeContents.isLoading()) await once(financeContents, 'did-stop-loading');
    financeContents.setBackgroundThrottling(false);
    child.stdin.end(JSON.stringify({ root, tabId, origin, financeOrigin, financeTab:finance.tabId, captures: { blocked, ambiguous, good } }));
    assert.equal((await once(child, 'exit'))[0], 0);
    wb.close(finance.tabId);
    wb.setViewport(tabId, { x: 0, y: 0, width: 800, height: 550 });
    assert.deepEqual(await contents.executeJavaScript('[...document.querySelectorAll("input:not([type=checkbox])")].map(i=>i.value)'),
      ['next', 'common']);
    assert.deepEqual(await contents.executeJavaScript('[opt.checked, city.dataset.value, area.value]'), [true, 'B02', 'alpha']);
    assert.deepEqual(await contents.executeJavaScript('window.clicks.filter(Boolean)'), ['commit', 'commit']);
    const picked = await wb.pickTargetElement(tabId, { kind: 'control' });
    assert.deepEqual(picked.strategies, [
      { by: 'test_id', value: 'save' }, { by: 'attr', name: 'data-test', value: 'commit' },
    ]);
    for (const [id, kind] of [['area', 'native'], ['city', 'custom'], ['opt', 'checkbox']]) {
      Menu.buildFromTemplate = items => ({
        popup: () => items.find(item => item.label.endsWith('id = ' + id)).click(),
        closePopup() {},
      });
      const field = await wb.pickTargetElement(tabId, { kind: 'control' });
      assert.equal(field.fieldKind, kind);
      assert.doesNotMatch(JSON.stringify(field), /Private Place|Same|B02|alpha/);
    }
    const strategies = [{ by: 'attr', name: 'data-test', value: 'save' }, { by: 'text', tag: 'button', value: 'Save' }];
    const probe = () => wb.pickTargetElement(tabId, { kind: 'highlight_verify', strategies });
    assert.equal((await probe()).status, 'unique');
    await contents.executeJavaScript('document.querySelector("[data-test=save]").removeAttribute("data-test")');
    assert.equal((await probe()).status, 'none');
    console.log('C1–C7: real Electron capture, compile, preflight, replay and scoped identity verified');
  } finally {
    wb.close(tabId);
    win.destroy();
    bridge.close();
    financeServer.close();
    server.close();
  }
}).then(() => app.exit(0), err => {
  console.error(err);
  app.exit(1);
});
