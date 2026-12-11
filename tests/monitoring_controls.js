// Browser preference, dynamic camera catalogue and apply-boundary checks. No real network/data.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(0, 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const key = 'platelog.monitoring-cameras.v1';
class Element {
    constructor(tag='div') { Object.assign(this, {tag, children:[], dataset:{}, handlers:{}, textContent:'', value:'', checked:false, hidden:false}); }
    addEventListener(name, fn) { (this.handlers[name] ??= []).push(fn); }
    dispatchEvent(event) { for (const fn of this.handlers[event.type] ?? []) fn(event); }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    contains(item) { return this === item || this.children.some(child => child instanceof Element && child.contains(item)); }
    querySelectorAll(selector) { return this.children.flatMap(child => child instanceof Element ?
        [...(selector === 'input' && child.tag === 'input' ? [child] : []), ...child.querySelectorAll(selector)] : []); }
    focus() { this.focused = true; }
}
async function setup({ value='', saved, search='', blocked=false } = {}) {
    const root = new Element(), camera = new Element('input'), status = new Element(), results = new Element(), activity = new Element();
    const options = new Element(), all = new Element('input'), storageNote = new Element(), catalogNote = new Element(), picker = new Element('details'), summary = new Element('summary');
    root.dataset.cameras = JSON.stringify({entry:'Main Gate', exit:'Warehouse'}); camera.value = value;
    const elements = {'[data-monitor-options]':options, '[data-monitor-all]':all, '[data-monitor-storage]':storageNote,
        '[data-monitor-catalog-status]':catalogNote, 'details':picker, 'summary':summary};
    root.querySelector = selector => elements[selector];
    root.children = Object.values(elements);
    const storage = new Map(saved === undefined ? [] : [[key, typeof saved === 'string' ? saved : JSON.stringify(saved)]]);
    const env = { requests:[], changes:[], ready:0, intervals:[], catalog:[{id:'entry',name:'Main Gate'},{id:'exit',name:'Warehouse'}] };
    const document = { hidden:false, activeElement:null, handlers:{},
        createElement:tag => new Element(tag), createTextNode:text => ({textContent:text}),
        addEventListener(name, fn) { (this.handlers[name] ??= []).push(fn); } };
    const window = {location:{search}, localStorage:{
        getItem(name) { if (blocked) throw Error('Storage blocked'); return storage.get(name) ?? null; },
        setItem(name, content) { if (blocked) throw Error('Storage blocked'); storage.set(name, content); }},
        setInterval(fn, ms) { env.intervals.push({fn, ms}); }};
    const context = { window, document, Map, Set, URLSearchParams, queueMicrotask, console,
        AbortSignal:{timeout(){}}, Event:class {constructor(type) {this.type=type;}},
        async fetch(url) { env.requests.push(url); if (env.fetchFail) throw Error('Offline');
            return {ok:true, json:async () => ({cameras:structuredClone(env.catalog)})}; }};
    vm.runInNewContext(source, context);
    camera.addEventListener('change', () => env.changes.push(camera.value));
    camera.addEventListener('monitoringready', () => env.ready++);
    const monitor = window.createPlateLogMonitoring({root,camera,status,results,activity});
    await flush();
    Object.assign(env,{root,camera,status,results,activity,all,options,storageNote,catalogNote,picker,summary,document,window,storage,monitor});
    env.option = id => options.querySelectorAll('input').find(item => item.value === id);
    env.toggle = (id, checked) => { const item = env.option(id); assert(item); item.checked=checked; item.dispatchEvent({type:'change'}); };
    env.apply = value => { monitor.applied(value ?? camera.value, 'results'); monitor.applied(value ?? camera.value, 'stats'); };
    return env;
}
const tests=[];
function test(name, fn) { tests.push([name,fn]); }
test('All mode includes cameras added later without freezing its selection', async () => {
    const e=await setup();
    assert.equal(e.status.textContent,'Monitoring: All cameras');
    assert.equal(e.all.checked,true);
    e.catalog.push({id:'remote',name:'Remote Gate'});
    await e.monitor.refreshCatalog();
    assert.equal(e.option('remote').checked,true);
    assert.equal(e.camera.value,'');
    assert.equal(e.changes.length,0);
    assert.equal(e.intervals[0].ms,30000);
});
test('selected mode adds new cameras unticked and immediately applies a multi-camera change', async () => {
    const e=await setup({value:'entry',search:'?camera=entry'});
    e.catalog.push({id:'remote',name:'Remote Gate'});
    await e.monitor.refreshCatalog();
    assert.equal(e.option('remote').checked,false);
    e.toggle('exit',true);
    assert.equal(e.camera.value,'entry,exit');
    assert.equal(e.results.hidden,true);
    assert.equal(e.activity.hidden,true);
    assert.equal(e.camera.dataset.monitoringReady,'false');
    assert.match(e.status.textContent,/Applying.*Main Gate, Warehouse/);
    e.apply();
    assert.equal(e.status.textContent,'Monitoring: Main Gate, Warehouse');
    assert.equal(e.ready,1);
    assert.equal(e.results.hidden,false);
    assert.equal(e.camera.dataset.monitoringReady,'true');
    assert.deepEqual(JSON.parse(e.storage.get(key)),{version:1,mode:'selected',ids:['entry','exit']});
});
test('a refresh restores a browser choice only after matching rows and statistics apply', async () => {
    const e=await setup({saved:{version:1,mode:'selected',ids:['entry']}});
    assert.equal(e.camera.value,'entry');
    assert.deepEqual(e.changes,['entry']);
    assert.equal(e.monitor.pending(),true);
    e.monitor.applied('entry','results');
    assert.equal(e.results.hidden,true);
    assert.equal(e.ready,0);
    e.monitor.applied('entry','stats');
    assert.equal(e.status.textContent,'Monitoring: Main Gate');
    assert.equal(e.results.hidden,false);
});
test('an explicit camera URL wins over another saved workstation choice', async () => {
    const e=await setup({value:'exit',search:'?camera=exit',saved:{version:1,mode:'selected',ids:['entry']}});
    assert.equal(e.camera.value,'exit');
    assert.equal(e.option('exit').checked,true);
    assert.equal(e.option('entry').checked,false);
    assert.equal(e.monitor.pending(),false);
    assert.deepEqual(JSON.parse(e.storage.get(key)).ids,['exit']);
});
test('unavailable selected cameras remain selected and never broaden to All', async () => {
    const e=await setup({saved:{version:1,mode:'selected',ids:['missing']}});
    assert.equal(e.camera.value,'missing');
    assert.equal(e.option('missing').checked,true);
    assert.equal(e.all.checked,false);
    e.apply();
    assert.equal(e.status.textContent,'Monitoring: missing');
});
test('no selected cameras is explicit, persistent and distinct from All', async () => {
    const e=await setup(); e.all.checked=false; e.all.dispatchEvent({type:'change'});
    assert.equal(e.camera.value,'~none');
    assert(e.options.querySelectorAll('input').every(input => !input.checked));
    e.apply();
    assert.equal(e.status.textContent,'Monitoring: No cameras');
    const refreshed=await setup({saved:JSON.parse(e.storage.get(key))});
    assert.equal(refreshed.camera.value,'~none');
    refreshed.apply();
    assert.equal(refreshed.status.textContent,'Monitoring: No cameras');
});
test('stale async results cannot claim that a newer selection has applied', async () => {
    const e=await setup(); e.toggle('exit',false); const old=e.camera.value;
    e.toggle('entry',false); assert.equal(e.camera.value,'~none');
    e.apply(old);
    assert.equal(e.monitor.pending(),true);
    assert.equal(e.ready,0);
    e.monitor.failed(old);
    assert.match(e.status.textContent,/Applying/);
    e.monitor.failed(e.camera.value);
    assert.match(e.status.textContent,/Monitoring paused/);
    e.apply();
    assert.equal(e.ready,1);
});
test('blocked storage and catalogue errors do not widen selection or claim persistence', async () => {
    const e=await setup({value:'entry',search:'?camera=entry',blocked:true});
    assert.match(e.storageNote.textContent,/lasts for this page only/);
    e.fetchFail=true; await e.monitor.refreshCatalog();
    assert.equal(e.camera.value,'entry');
    assert.match(e.catalogNote.textContent,/retrying automatically/);
    e.document.hidden=true; e.fetchFail=false; const requests=e.requests.length;
    await e.monitor.refreshCatalog(); assert.equal(e.requests.length,requests);
});
test('corrupt or invalid saved preferences fail closed and request a new selection', async () => {
    for (const saved of ['{broken', {version:2,mode:'all',ids:[]}, {version:1,mode:'selected',ids:['~none']}]) {
        const e=await setup({saved});
        assert.equal(e.camera.value,'~none');
        assert.equal(e.all.checked,false);
        assert.match(e.storageNote.textContent,/Choose cameras again/);
        e.apply();
        assert.equal(e.status.textContent,'Monitoring: No cameras');
    }
});
test('an oversized saved camera string never broadens the selection', async () => {
    const ids=Array.from({length:100},(_,i) => String(i).padStart(3,'0')+'x'.repeat(100));
    assert(ids.join(',').length>8192);
    const e=await setup({saved:{version:1,mode:'selected',ids}});
    assert.equal(e.camera.value,'~none');
    assert.match(e.storageNote.textContent,/Choose cameras again/);
});
test('clearing filters resets selected or no cameras to All and remembers that choice', async () => {
    for (const value of ['entry','~none']) {
        const e=await setup({value,search:'?camera='+value});
        e.option('entry').checked=false; e.option('exit').checked=true; // Native form.reset resets checkbox defaults.
        e.monitor.reset();
        assert.equal(e.camera.value,'');
        assert.equal(e.all.checked,true);
        assert(e.options.querySelectorAll('input').every(input => input.checked));
        assert.deepEqual(e.changes,['']);
        assert.deepEqual(JSON.parse(e.storage.get(key)),{version:1,mode:'all',ids:[]});
        assert.equal(e.camera.dataset.monitoringReady,'false');
        assert.equal(e.results.hidden,true);
        assert.equal(e.activity.hidden,true);
        e.apply(value); // A response from before Clear filters cannot restore that scope.
        assert.equal(e.ready,0);
        e.monitor.applied('','results');
        assert.equal(e.results.hidden,true);
        e.monitor.applied('','stats');
        assert.equal(e.ready,1);
        assert.equal(e.status.textContent,'Monitoring: All cameras');
        assert.equal(e.results.hidden,false);
        assert.equal(e.activity.hidden,false);
        const refreshed=await setup({saved:JSON.parse(e.storage.get(key))});
        assert.equal(refreshed.camera.value,'');
        assert.equal(refreshed.all.checked,true);
        assert.equal(refreshed.status.textContent,'Monitoring: All cameras');
    }
});
(async () => {
    for (const [name, fn] of tests) { await fn(); console.log('PASS ' + name); }
    console.log(`${tests.length} monitoring control cases passed.`);
})().catch(error => { console.error(error); process.exitCode=1; });
