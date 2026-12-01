// Execute the exported browser script against a tiny DOM/audio/fetch fixture.
// No browser, real sound, network, camera event or application database is used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(0, 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
    let resolve, reject;
    const promise = new Promise((a, b) => { resolve = a; reject = b; });
    return { promise, resolve, reject };
}
class Element {
    constructor() { this.dataset = {}; this.attributes = {}; this.handlers = {}; this.disabled = false; this.textContent = ''; }
    addEventListener(name, fn) { this.handlers[name] = fn; }
    setAttribute(name, value) { this.attributes[name] = value; }
    async click() { assert.equal(this.disabled, false); await this.handlers.click(); await flush(); }
}
async function setup({ allowed = { registered: true, unregistered: true }, supported = true } = {}) {
    const env = { requests: [], oscillators: [], now: 0, payload: {
        server_ms: 100000, settings: allowed, has_registered_list: true, events: []
    }};
    const control = new Element(), feedback = new Element(), camera = new Element(), clear = new Element();
    camera.value = '';
    const channels = Object.fromEntries(['registered', 'unregistered'].map(kind => [kind,
        { row: new Element(), button: new Element(), status: new Element() }]));
    control.querySelector = selector => {
        if (selector === '[data-audio-status]') return feedback;
        for (const [kind, channel] of Object.entries(channels)) {
            if (selector === `[data-audio-channel="${kind}"]`) return channel.row;
            if (selector === `[data-audio-toggle="${kind}"]`) return channel.button;
            if (selector === `[data-audio-channel="${kind}"] [data-audio-kind-status]`) return channel.status;
        }
        throw Error('Unexpected selector: ' + selector);
    };
    const document = {
        hidden: false, handlers: {},
        querySelector(selector) {
            return { '#register-audio': control, '#register-search select[name="camera"]': camera,
                '[data-clear-search]': clear }[selector] ?? null;
        },
        querySelectorAll() { return []; },
        addEventListener(name, fn) { this.handlers[name] = fn; }
    };
    class Audio {
        constructor() { this.state = 'suspended'; this.currentTime = 0; env.audio = this; }
        async resume() {
            if (env.resumeWait) await env.resumeWait.promise;
            if (env.resumeError) throw Error('Audio could not start.');
            this.state = 'running';
        }
        async suspend() { this.state = 'suspended'; }
        createOscillator() {
            const osc = { frequency: {}, stops: [], connect() {}, disconnect() {}, start(at) { this.at = at; },
                stop(at) { this.stops.push(at); } };
            env.oscillators.push(osc);
            return osc;
        }
        createGain() { return { gain: { setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {}, disconnect() {} }; }
    }
    const window = { AudioContext: supported ? Audio : undefined, handlers: {},
        setInterval(fn) { env.poll = fn; }, addEventListener(name, fn) { this.handlers[name] = fn; } };
    async function fetch(url) {
        env.requests.push(url);
        if (env.fetchError) throw Error('Connection failed.');
        if (env.fetchWait) {
            const wait = env.fetchWait; env.fetchWait = undefined;
            return wait.promise;
        }
        return { ok: true, json: async () => structuredClone(env.payload) };
    }
    vm.runInNewContext(source, { window, document, performance: { now: () => env.now }, fetch,
        AbortSignal: { timeout() {} }, URLSearchParams, console });
    await flush();
    Object.assign(env, { channels, feedback, document, window, camera, clear });
    env.tick = async changes => { Object.assign(env.payload, changes); await env.poll(); await flush(); };
    env.click = kind => channels[kind].button.click();
    env.state = kind => channels[kind].status.textContent;
    return env;
}
const event = (id, kind, received_ms) => ({ id, kind, received_ms });
const cases = [];
function test(name, fn) { cases.push([name, fn]); }

test('two visible, independent controls begin muted with accurate action labels', async () => {
    const e = await setup();
    for (const kind of ['registered', 'unregistered']) {
        assert.equal(e.state(kind), 'Muted');
        assert.equal(e.channels[kind].button.textContent, 'Unmute');
        assert.equal(e.channels[kind].button.attributes['aria-pressed'], 'false');
        assert.equal(e.channels[kind].button.attributes['aria-label'], `Unmute ${kind} vehicles`);
    }
    await e.click('registered');
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.state('unregistered'), 'Muted');
    assert.equal(e.channels.registered.button.textContent, 'Mute');
    assert.equal(e.oscillators.length, 0);
});

test('mute one kind, stop only its voices and continue playing the other kind', async () => {
    const e = await setup();
    await e.click('registered'); await e.click('unregistered');
    await e.tick({ server_ms: 105000, events: [event('r1', 'registered', 101000), event('u1', 'unregistered', 101001)] });
    assert.equal(e.oscillators.length, 6);
    await e.click('registered');
    assert.equal(e.state('registered'), 'Muted');
    assert.equal(e.state('unregistered'), 'Sound on');
    assert.equal(e.audio.state, 'running');
    assert(e.oscillators.filter(x => x.type === 'sine').every(x => x.stops.length === 2));
    assert(e.oscillators.filter(x => x.type === 'square').every(x => x.stops.length === 1));
    await e.tick({ server_ms: 110000, events: [event('r2', 'registered', 106000), event('u2', 'unregistered', 106001)] });
    assert.equal(e.oscillators.length, 10);
    await e.click('registered');
    assert.equal(e.oscillators.length, 10, 'unmute cannot replay the muted event');
    await e.tick({ server_ms: 115000, events: [event('r2', 'registered', 106000), event('r3', 'registered', 111000)] });
    assert.equal(e.oscillators.length, 12);
    await e.click('unregistered');
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.state('unregistered'), 'Muted');
    await e.tick({ server_ms: 120000, events: [event('r4', 'registered', 116000), event('u3', 'unregistered', 116001)] });
    assert.equal(e.oscillators.length, 14);
    await e.click('registered');
    assert.equal(e.audio.state, 'suspended');
    assert.equal(e.state('registered'), 'Muted');
});

test('duplicates are quiet and camera changes start with a fresh baseline', async () => {
    const e = await setup(); await e.click('unregistered');
    await e.tick({ server_ms: 105000, events: [event('u1', 'unregistered', 101000)] });
    assert.equal(e.oscillators.length, 4);
    await e.poll(); assert.equal(e.oscillators.length, 4);
    e.camera.value = 'exit'; e.camera.handlers.change(); await flush();
    assert(e.requests.at(-1).includes('camera=exit'));
    assert.equal(e.oscillators.length, 4);
    await e.tick({ server_ms: 110000, events: [event('u2', 'unregistered', 106000)] });
    assert.equal(e.oscillators.length, 8);
});

test('Admin-disabled categories stay visible, cannot unmute and do not auto-enable later', async () => {
    const e = await setup({ allowed: { registered: false, unregistered: true } });
    assert.equal(e.state('registered'), 'Disabled in Admin');
    assert.equal(e.channels.registered.button.disabled, true);
    await e.click('unregistered');
    await e.tick({ settings: { registered: true, unregistered: true } });
    assert.equal(e.state('registered'), 'Muted');
    await e.click('registered');
    await e.tick({ settings: { registered: false, unregistered: true } });
    assert.equal(e.state('registered'), 'Disabled in Admin');
    assert.equal(e.state('unregistered'), 'Sound on');
    await e.tick({ settings: { registered: false, unregistered: false } });
    assert.equal(e.state('unregistered'), 'Disabled in Admin');
    assert.equal(e.audio.state, 'suspended');
});

test('connection loss and recovery show paused status without replaying old sounds', async () => {
    const e = await setup(); await e.click('registered'); await e.click('unregistered');
    e.fetchError = true; await e.poll();
    assert.equal(e.state('registered'), 'Paused - disconnected');
    assert.equal(e.state('unregistered'), 'Paused - disconnected');
    e.fetchError = false;
    await e.tick({ server_ms: 110000, events: [event('u1', 'unregistered', 105000)] });
    assert.equal(e.oscillators.length, 0);
    assert.equal(e.state('registered'), 'Sound on');
    await e.tick({ server_ms: 115000, events: [event('u2', 'unregistered', 111000)] });
    assert.equal(e.oscillators.length, 4);
});

test('hidden tabs pause both statuses and resume without replay', async () => {
    const e = await setup(); await e.click('registered'); await e.click('unregistered');
    e.document.hidden = true; e.document.handlers.visibilitychange(); await flush();
    assert.equal(e.state('registered'), 'Paused - tab hidden');
    assert.equal(e.state('unregistered'), 'Paused - tab hidden');
    const count = e.requests.length; await e.poll(); assert.equal(e.requests.length, count);
    e.payload = { ...e.payload, server_ms: 110000, events: [event('u1', 'unregistered', 105000)] };
    e.document.hidden = false; e.document.handlers.visibilitychange(); await flush();
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.oscillators.length, 0);
});

test('missing list and unsupported or blocked audio never claim to be playing', async () => {
    const e = await setup(); await e.click('registered');
    await e.tick({ has_registered_list: false });
    assert.equal(e.state('registered'), 'Waiting for vehicle list');
    await e.tick({ has_registered_list: true, server_ms: 110000, events: [event('r1', 'registered', 105000)] });
    assert.equal(e.oscillators.length, 0);
    const unsupported = await setup({ supported: false });
    assert.equal(unsupported.state('registered'), 'Audio unavailable');
    assert.equal(unsupported.channels.registered.button.disabled, true);
    const blocked = await setup(); blocked.resumeError = true; await blocked.click('registered');
    assert.equal(blocked.state('registered'), 'Muted');
    assert.equal(blocked.feedback.textContent, 'Audio could not start.');
});

test('Admin opt-out or page exit during enable cannot activate audio later', async () => {
    for (const action of ['admin', 'exit']) {
        const e = await setup(); e.resumeWait = deferred();
        const click = e.click('registered'); await flush();
        assert.equal(e.state('registered'), 'Enabling...');
        if (action === 'admin') await e.tick({ settings: { registered: false, unregistered: true } });
        else e.window.handlers.pagehide();
        e.resumeWait.resolve(); await click;
        assert.equal(e.channels.registered.button.attributes['aria-pressed'], 'false');
        assert.equal(e.oscillators.length, 0);
    }
});

test('a poll already in flight cannot play pre-unmute reads for the new category', async () => {
    const e = await setup(); await e.click('registered');
    const wait = deferred(); e.fetchWait = wait; const poll = e.poll(); await flush();
    await e.click('unregistered');
    wait.resolve({ ok: true, json: async () => ({ ...e.payload, server_ms: 105000,
        events: [event('r1', 'registered', 101000), event('u1', 'unregistered', 101001)] }) });
    await poll;
    assert.equal(e.oscillators.length, 2, 'registered sound continues, old unregistered read stays quiet');
    await e.tick({ server_ms: 110000, events: [event('u2', 'unregistered', 106000)] });
    assert.equal(e.oscillators.length, 2);
    await e.tick({ server_ms: 115000, events: [event('u3', 'unregistered', 111000)] });
    assert.equal(e.oscillators.length, 6);
});

(async () => {
    for (const [name, fn] of cases) {
        await fn();
        process.stdout.write('PASS ' + name + '\n');
    }
    process.stdout.write(`${cases.length} audio control cases passed.\n`);
})().catch(error => { console.error(error); process.exitCode = 1; });
