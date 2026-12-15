// Execute the exported search updater with a deterministic DOM/fetch fixture.
// Usage: node tests/search_progress.js <exported-app.js>  (or pass JS on stdin)
// No browser, network, camera events or application database is used.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.argv[2] ?? 0, 'utf8');
const start = source.indexOf('async function update(page,');
const end = source.indexOf('async function updateStats()', start);
assert(start >= 0 && end > start, 'Expected the exported PlateLog search updater');
const updater = source.slice(start, end).trim();
const flush = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
    let resolve, reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
}

function response(status = 200, html = '<table>Updated results</table>') {
    return { status, ok: status >= 200 && status < 300,
        text: async () => html, json: async () => ({ detail: 'Invalid search values.' }) };
}

function setup({ liveMode = false, status = '', camera = 'entry' } = {}) {
    const env = { requests: [], redirects: [], history: [], applied: [], failed: [],
        snapshotCalls: 0, page: 1, attributes: { 'aria-busy': 'false' } };
    const table = { scrollLeft: 0, querySelectorAll: () => [] };
    env.progress = { hidden: true };
    env.results = {
        innerHTML: '<table>Previous results</table>',
        setAttribute(name, value) { env.attributes[name] = value; },
        querySelector(selector) { return selector === '.scroll' ? table : null; },
        contains() { return false; },
        scrollIntoView() {}
    };
    env.status = { textContent: status };
    const inputs = {
        plate: { name: 'plate', value: '' },
        camera: { name: 'camera', value: camera },
        registration: { name: 'registration', value: '' }
    };
    const form = { elements: { ...inputs, range: { value: 'relative' },
        duration: { value: '10' }, unit: { value: 'minutes' } } };
    class FormData {
        constructor(target) {
            assert.equal(target, form);
            this.entries = Object.entries(target.elements).map(([name, input]) => [name, input.value]);
        }
        [Symbol.iterator]() { return this.entries[Symbol.iterator](); }
    }
    const context = vm.createContext({
        URLSearchParams, AbortController, FormData,
        pending: undefined, timeEditRevision: 0, timeDirty: false,
        liveMode, filtersApplied: true, pagePath: liveMode ? '/' : '/search',
        appliedParams: new URLSearchParams('range=relative&duration=10&unit=minutes'),
        form, ...inputs,
        rendered: env.results.innerHTML, results: env.results, status: env.status,
        searchProgress: env.progress, snapshot: { value: '1900000000000' },
        document: { hidden: false, activeElement: {} },
        window: { location: { search: '', assign(url) { env.redirects.push(url); } } },
        history: { state: { fixture: true }, replaceState(state, title, path) { env.history.push(path); } },
        syncSnapshot() { env.snapshotCalls += 1; },
        currentPage() { return env.page; },
        monitor: {
            applied(scope, kind) { env.applied.push([scope, kind]); },
            failed(scope) { env.failed.push(scope); }
        },
        fetch(url, options) {
            const request = { ...deferred(), url, signal: options.signal };
            env.requests.push(request);
            return request.promise;
        }
    });
    context.canRefresh = () => context.liveMode && context.filtersApplied && env.page === 1 && !context.document.hidden;
    vm.runInContext(updater, context, { filename: 'platelog-search-update.js' });
    env.update = (...args) => context.update(...args);
    env.pending = () => context.pending;
    env.context = context;
    return env;
}

const tests = [];
function test(name, fn) { tests.push([name, fn]); }
function assertBusy(env, active, spinner = active) {
    assert.equal(env.attributes['aria-busy'], String(active));
    assert.equal(env.progress.hidden, !spinner);
}

test('manual search announces pending work and clears progress after success', async () => {
    const env = setup();
    const completed = env.update(1);
    assert.equal(env.requests.length, 1);
    assertBusy(env, true);
    assert.match(env.requests[0].url, /^\/register\/results\?/);
    env.requests[0].resolve(response());
    await completed;
    assertBusy(env, false);
    assert.equal(env.pending(), undefined);
    assert.equal(env.results.innerHTML, '<table>Updated results</table>');
    assert.equal(env.snapshotCalls, 1);
    assert.deepEqual(env.applied, [['entry', 'results']]);
    assert.equal(env.status.textContent, '');
});

test('archive failure clears progress and a retry clears the error before waiting', async () => {
    const env = setup();
    const oldHTML = env.results.innerHTML;
    const failed = env.update(1);
    env.requests[0].resolve(response(503));
    await failed;
    assertBusy(env, false);
    assert.equal(env.results.innerHTML, oldHTML);
    assert.match(env.status.textContent, /Required archived data is unavailable/);
    assert.deepEqual(env.failed, ['entry']);
    assert.equal(env.history.length, 0);
    const retried = env.update(1, { newSearch: true });
    assertBusy(env, true);
    assert.equal(env.status.textContent, '');
    env.requests[1].resolve(response());
    await retried;
    assertBusy(env, false);
    assert.equal(env.status.textContent, '');
    assert.equal(env.results.innerHTML, '<table>Updated results</table>');
});

test('a superseded successful body cannot hide the newer search spinner', async () => {
    const env = setup();
    const body = deferred();
    let textStarted = false;
    const old = env.update(1);
    env.requests[0].resolve({ ...response(), text() { textStarted = true; return body.promise; } });
    await flush();
    assert.equal(textStarted, true);
    const current = env.update(1, { newSearch: true });
    assert.equal(env.requests[0].signal.aborted, true);
    assertBusy(env, true);
    body.resolve('<table>Stale results</table>');
    await old;
    assertBusy(env, true);
    assert.notEqual(env.results.innerHTML, '<table>Stale results</table>');
    assert.equal(env.applied.length, 0);
    env.requests[1].resolve(response(200, '<table>Newest results</table>'));
    await current;
    assertBusy(env, false);
    assert.equal(env.results.innerHTML, '<table>Newest results</table>');
    assert.equal(env.applied.length, 1);
});

test('a superseded aborted request cannot clear current progress or show an error', async () => {
    const env = setup();
    const old = env.update(1);
    const current = env.update(1);
    env.requests[0].reject(Object.assign(new Error('Cancelled by new search'), { name: 'AbortError' }));
    await old;
    assertBusy(env, true);
    assert.equal(env.status.textContent, '');
    assert.equal(env.failed.length, 0);
    env.requests[1].resolve(response());
    await current;
    assertBusy(env, false);
});

test('authentication expiry redirects and clears the search progress state', async () => {
    const env = setup();
    const completed = env.update(1);
    env.requests[0].resolve({ ...response(401), text() { throw Error('Do not render unauthorized response'); } });
    await completed;
    assertBusy(env, false);
    assert.equal(env.pending(), undefined);
    assert.equal(env.redirects.length, 1);
    const redirect = new URL(env.redirects[0], 'https://platelog.example.internal');
    assert.equal(redirect.pathname, '/login');
    assert.match(redirect.searchParams.get('next'), /^\/search\?/);
    assert.equal(env.results.innerHTML, '<table>Previous results</table>');
    assert.equal(env.failed.length, 0);
});

test('automatic refresh stays quiet while marking results busy', async () => {
    const env = setup({ liveMode: true, status: 'Existing notice' });
    const completed = env.update(1, { automatic: true });
    assert.equal(env.requests.length, 1);
    assertBusy(env, true, false);
    assert.equal(env.status.textContent, 'Existing notice');
    env.requests[0].resolve(response());
    await completed;
    assertBusy(env, false);
    assert.equal(env.status.textContent, 'Existing notice');
    assert.equal(env.history.length, 0);
});

test('automatic refresh does not preempt a manual search in progress', async () => {
    const env = setup({ liveMode: true });
    const manual = env.update(1);
    const request = env.pending();
    await env.update(1, { automatic: true });
    assert.equal(env.requests.length, 1);
    assert.equal(env.pending(), request);
    assert.equal(request.signal.aborted, false);
    assertBusy(env, true);
    env.requests[0].resolve(response());
    await manual;
    assertBusy(env, false);
});

test('network failure clears progress and leaves an actionable error', async () => {
    const env = setup();
    const completed = env.update(1);
    env.requests[0].reject(new Error('Connection lost; try Search again.'));
    await completed;
    assertBusy(env, false);
    assert.equal(env.pending(), undefined);
    assert.equal(env.status.textContent, 'Connection lost; try Search again.');
    assert.deepEqual(env.failed, ['entry']);
});

(async () => {
    for (const [name, fn] of tests) {
        await fn();
        console.log('PASS ' + name);
    }
    console.log(tests.length + ' search progress cases passed.');
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
