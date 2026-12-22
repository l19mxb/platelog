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
const storageKey = 'platelog.vehicle-sounds.v1';
async function setup({ allowed = { registered: true, unregistered: true, blacklisted: false }, supported = true,
    preferences = { registered: false, unregistered: false }, storage = new Map(), autoplayBlocked = false,
    storageBlocked = false, hasList = true } = {}) {
    const env = { requests: [], oscillators: [], gains: [], now: 0, payload: {
        server_ms: 100000, settings: allowed, has_registered_list: hasList, events: []
    }};
    if (preferences !== null && !storage.has(storageKey)) storage.set(storageKey, JSON.stringify({ version: 1, ...preferences }));
    env.storage = storage;
    env.gesture = false;
    const blockedResumes = [];
    const control = new Element(), feedback = new Element(), camera = new Element(), clear = new Element();
    const resume = new Element(), preferenceNote = new Element();
    camera.value = '';
    const channels = Object.fromEntries(['registered', 'unregistered', 'blacklisted'].map(kind => [kind,
        { row: new Element(), button: kind === 'blacklisted' ? null : new Element(), status: new Element() }]));
    control.querySelector = selector => {
        if (selector === '[data-audio-status]') return feedback;
        if (selector === '[data-resume-audio]') return resume;
        if (selector === '[data-audio-preference-note]') return preferenceNote;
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
            env.resumeCalls = (env.resumeCalls ?? 0) + 1;
            if (autoplayBlocked && !env.gesture) await new Promise(resolve => blockedResumes.push(resolve));
            else blockedResumes.splice(0).forEach(resolve => resolve());
            if (env.resumeWait) await env.resumeWait.promise;
            if (env.resumeError) throw Error('Audio could not start.');
            this.state = 'running';
        }
        async suspend() { this.state = 'suspended'; }
        createPeriodicWave(real, imag, options) { return { real: [...real], imag: [...imag], options }; }
        createOscillator() {
            const frequency = { automation: [],
                setValueAtTime(value, at) { this.automation.push({method:'set',value,at}); },
                setValueCurveAtTime(values, at, duration) { this.automation.push({method:'curve',values:[...values],at,duration}); },
                linearRampToValueAtTime(value, at) { this.automation.push({method:'linear',value,at}); } };
            const osc = { frequency, stops: [], connect() {}, disconnect() {}, start(at) { this.at = at; },
                setPeriodicWave(wave) { this.wave = wave; this.type = 'custom'; },
                stop(at) { this.stops.push(at); } };
            env.oscillators.push(osc);
            return osc;
        }
        createGain() {
            const node={gain:{automation:[],setValueAtTime() {},linearRampToValueAtTime() {},exponentialRampToValueAtTime() {},
                setValueCurveAtTime(values, at, duration) { this.automation.push({method:'curve',values:[...values],at,duration}); }},
                connect() {},disconnect() {}};
            env.gains.push(node);
            return node;
        }
    }
    const window = { AudioContext: supported ? Audio : undefined, handlers: {},
        sessionStorage: { getItem(key) { if (storageBlocked) throw Error('Storage blocked'); return storage.get(key) ?? null; },
            setItem(key, value) { if (storageBlocked) throw Error('Storage blocked'); storage.set(key, value); } },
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
    Object.assign(env, { channels, feedback, document, window, camera, clear, resume, preferenceNote });
    env.tick = async changes => { Object.assign(env.payload, changes); await env.poll(); await flush(); };
    env.click = async kind => { env.gesture = true; try { await channels[kind].button.click(); } finally { env.gesture = false; } };
    env.resumeClick = async () => { env.gesture = true; try { await resume.click(); } finally { env.gesture = false; } };
    env.pageGesture = async (type = 'click', values = {}) => {
        const event = { type, isTrusted: true, pointerType: 'mouse', key: 'a',
            target: { closest: () => null }, ...values };
        env.gesture = event.isTrusted === true;
        try { document.handlers[type](event); await flush(); } finally { env.gesture = false; }
    };
    env.state = kind => channels[kind].status.textContent;
    return env;
}
const event = (id, kind, received_ms) => ({ id, kind, received_ms });
const cases = [];
function test(name, fn) { cases.push([name, fn]); }

test('saved mute choices give two independent controls accurate action labels', async () => {
    const e = await setup();
    for (const kind of ['registered', 'unregistered']) {
        assert.equal(e.state(kind), 'Muted');
        assert.equal(e.channels[kind].button.textContent, 'Unmute');
        assert.equal(e.channels[kind].button.attributes['aria-pressed'], 'false');
        assert.equal(e.channels[kind].button.attributes['aria-label'], `Unmute Site ${kind === 'registered' ? 'Registered' : 'Unregistered'} vehicles`);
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
    await e.click('unregistered');
    assert.match(e.feedback.textContent, /Add a vehicle or import a list in Admin/);
    await e.tick({ has_registered_list: true, server_ms: 110000, events: [event('r1', 'registered', 105000)] });
    assert.equal(e.oscillators.length, 0);
    const unsupported = await setup({ supported: false });
    assert.equal(unsupported.state('registered'), 'Audio unavailable');
    assert.equal(unsupported.channels.registered.button.disabled, true);
    unsupported.document.hidden = true;
    unsupported.document.handlers.visibilitychange();
    const blocked = await setup(); blocked.resumeError = true; await blocked.click('registered');
    assert.equal(blocked.state('registered'), 'Unmuted - waiting for browser');
    assert.equal(blocked.feedback.textContent, 'Audio could not start.');
});

test('an empty directory explains the ordinary sound hold while blacklist stays on', async () => {
    const e = await setup({ allowed: { registered: true, unregistered: true, blacklisted: true }, preferences: null, hasList: false });
    assert.equal(e.state('registered'), 'Waiting for vehicle list');
    assert.equal(e.state('unregistered'), 'Waiting for vehicle list');
    assert.equal(e.state('blacklisted'), 'Sound on');
    assert.match(e.feedback.textContent, /Add a vehicle or import a list in Admin/);
    await e.tick({ has_registered_list: true, server_ms: 110000, events: [event('old', 'unregistered', 105000)] });
    assert.equal(e.state('unregistered'), 'Sound on');
    assert.match(e.feedback.textContent, /^Sound ready/);
    assert.equal(e.oscillators.length, 0);
    await e.tick({ server_ms: 115000, events: [event('new', 'unregistered', 111000)] });
    assert.equal(e.oscillators.length, 4);
});

test('Admin opt-out or page exit during resume cannot start late sounds', async () => {
    for (const action of ['admin', 'exit']) {
        const e = await setup(); e.resumeWait = deferred();
        const click = e.click('registered'); await flush();
        assert.equal(e.state('registered'), 'Unmuted - waiting for browser');
        if (action === 'admin') await e.tick({ settings: { registered: false, unregistered: true } });
        else { e.document.hidden = true; e.window.handlers.pagehide(); }
        e.resumeWait.resolve(); await click;
        assert.equal(e.state('registered'), action === 'admin' ? 'Disabled in Admin' : 'Paused - tab hidden');
        assert.equal(e.oscillators.length, 0);
    }
});

test('fresh tabs default both sounds to unmuted and restore audio when permitted', async () => {
    const e = await setup({ preferences: null });
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.state('unregistered'), 'Sound on');
    assert.equal(e.resume.hidden, true);
    assert.equal(e.oscillators.length, 0);
});

test('explicit per-category mute choices survive refresh and page exit', async () => {
    const storage = new Map();
    const e = await setup({ preferences: null, storage });
    await e.click('registered');
    assert.equal(e.state('registered'), 'Muted');
    e.document.hidden = true; e.window.handlers.pagehide(); await flush();
    const refreshed = await setup({ preferences: null, storage });
    assert.equal(refreshed.state('registered'), 'Muted');
    assert.equal(refreshed.state('unregistered'), 'Sound on');
    await refreshed.click('unregistered');
    const quiet = await setup({ preferences: null, storage });
    assert.equal(quiet.state('registered'), 'Muted');
    assert.equal(quiet.state('unregistered'), 'Muted');
    assert.equal(quiet.audio, undefined);
    await quiet.click('registered');
    const restored = await setup({ preferences: null, storage });
    assert.equal(restored.state('registered'), 'Sound on');
    assert.equal(restored.state('unregistered'), 'Muted');
});

test('autoplay blocking preserves unmuted preferences, polls normally and offers Resume sound', async () => {
    const e = await setup({ preferences: null, autoplayBlocked: true });
    assert.equal(e.state('registered'), 'Unmuted - waiting for browser');
    assert.equal(e.state('unregistered'), 'Unmuted - waiting for browser');
    assert.equal(e.channels.registered.button.textContent, 'Mute');
    assert.equal(e.resume.hidden, false);
    await e.tick({ server_ms: 105000, events: [event('u1', 'unregistered', 101000)] });
    assert.equal(e.oscillators.length, 0);
    await e.resumeClick();
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.state('unregistered'), 'Sound on');
    assert.equal(e.oscillators.length, 0, 'resuming must not play the blocked backlog');
    await e.tick({ server_ms: 110000, events: [event('u2', 'unregistered', 106000)] });
    assert.equal(e.oscillators.length, 4);
});

test('a normal trusted page click starts permitted sound without a separate Resume click or backlog', async () => {
    const e = await setup({ preferences: null, autoplayBlocked: true });
    assert.equal(e.state('registered'), 'Unmuted - waiting for browser');
    await e.tick({ server_ms: 105000, events: [event('waiting', 'unregistered', 101000)] });
    await e.pageGesture();
    assert.equal(e.state('registered'), 'Sound on');
    assert.equal(e.state('unregistered'), 'Sound on');
    assert.equal(e.resume.hidden, true);
    assert.equal(e.oscillators.length, 0, 'starting sound cannot replay reads received while blocked');
    await e.tick({ server_ms: 110000, events: [event('waiting', 'unregistered', 101000), event('fresh', 'unregistered', 106000)] });
    assert.equal(e.oscillators.length, 4);
    assert.equal(e.channels.registered.button.textContent, 'Mute');
    assert.equal(e.channels.unregistered.button.textContent, 'Mute');
});

test('keyboard and touch gestures can start sound while scripted events and shortcuts cannot', async () => {
    const keyboard = await setup({ preferences: null, autoplayBlocked: true });
    const calls = keyboard.resumeCalls;
    for (const values of [{ isTrusted: false }, { key: 'Escape' }, { key: 'Control' },
                           { ctrlKey: true }, { metaKey: true }, { repeat: true }]) {
        await keyboard.pageGesture('keydown', values);
    }
    assert.equal(keyboard.resumeCalls, calls);
    assert.equal(keyboard.audio.state, 'suspended');
    await keyboard.pageGesture('keydown', { key: 'Tab' });
    assert.equal(keyboard.state('registered'), 'Sound on');
    const touch = await setup({ preferences: null, autoplayBlocked: true });
    await touch.pageGesture('pointerdown', { pointerType: 'touch' });
    assert.equal(touch.audio.state, 'suspended');
    await touch.pageGesture('pointerup', { pointerType: 'touch' });
    assert.equal(touch.state('unregistered'), 'Sound on');
});

test('generic gestures preserve mute choices and do not resume hidden or departed pages', async () => {
    const muted = await setup({ autoplayBlocked: true });
    await muted.pageGesture();
    assert.equal(muted.audio, undefined);
    assert.equal(muted.state('registered'), 'Muted');
    assert.equal(muted.state('unregistered'), 'Muted');
    const mixed = await setup({ preferences: { registered: false, unregistered: true }, autoplayBlocked: true });
    await mixed.pageGesture();
    assert.equal(mixed.state('registered'), 'Muted');
    assert.equal(mixed.state('unregistered'), 'Sound on');
    const hidden = await setup({ preferences: null, autoplayBlocked: true });
    const calls = hidden.resumeCalls;
    hidden.document.hidden = true;
    await hidden.pageGesture();
    hidden.document.hidden = false;
    hidden.window.handlers.pagehide();
    await hidden.pageGesture();
    assert.equal(hidden.resumeCalls, calls);
    assert.equal(hidden.audio.state, 'suspended');
});

test('sound control gestures retain their own action and stale resume failures cannot replace success', async () => {
    const e = await setup({ preferences: null, autoplayBlocked: true });
    const calls = e.resumeCalls;
    await e.pageGesture('click', { target: { closest: () => e.channels.registered.button } });
    assert.equal(e.resumeCalls, calls);
    e.resumeWait = deferred();
    await e.resumeClick();
    const previous = e.resumeWait;
    e.resumeWait = undefined;
    await e.pageGesture();
    assert.equal(e.state('registered'), 'Sound on');
    e.resumeError = true;
    previous.resolve();
    await flush();
    assert.equal(e.state('registered'), 'Sound on');
    assert(!e.feedback.textContent.includes('Audio could not start'));
});

test('Admin availability cannot erase an operator preference or bypass its saved mute', async () => {
    const storage = new Map();
    const e = await setup({ preferences: null, storage });
    await e.click('registered');
    await e.tick({ settings: { registered: false, unregistered: false } });
    assert.equal(e.state('registered'), 'Disabled in Admin');
    await e.tick({ settings: { registered: true, unregistered: true } });
    assert.equal(e.state('registered'), 'Muted');
    assert.equal(e.state('unregistered'), 'Sound on');
    const refreshed = await setup({ preferences: null, storage });
    assert.equal(refreshed.state('registered'), 'Muted');
    assert.equal(refreshed.state('unregistered'), 'Sound on');
});

test('corrupt or blocked browser storage degrades honestly without disabling sound', async () => {
    const corrupt = await setup({ preferences: null, storage: new Map([[storageKey, '{invalid']]) });
    assert.equal(corrupt.state('registered'), 'Sound on');
    assert(!corrupt.preferenceNote.textContent.includes('unavailable'));
    const blocked = await setup({ preferences: null, storageBlocked: true });
    assert.equal(blocked.state('registered'), 'Sound on');
    assert(blocked.preferenceNote.textContent.includes('cannot survive refresh'));
    await blocked.click('registered');
    assert.equal(blocked.state('registered'), 'Muted');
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

test('blacklist alerts work with both operator channels muted and no blacklist button', async () => {
    const e = await setup({ allowed: { registered:true, unregistered:true, blacklisted:true } });
    assert.equal(e.state('registered'),'Muted');
    assert.equal(e.state('unregistered'),'Muted');
    assert.equal(e.state('blacklisted'),'Sound on');
    assert.equal(e.channels.blacklisted.button,null);
    await e.tick({server_ms:105000,events:[event('black1','blacklisted',101000),event('r1','registered',101001)]});
    assert.equal(e.oscillators.length,2);
    assert(e.oscillators.every(x=>x.type==='custom'));
});

test('blacklist matches the rounded preview: two short smooth chirps with a gap and no overlapping alerts', async () => {
    const e=await setup({allowed:{registered:false,unregistered:false,blacklisted:true}});
    await e.tick({server_ms:105000,events:[event('b1','blacklisted',101000),event('b2','blacklisted',101001)]});
    assert.equal(e.oscillators.length,4);
    for (const osc of e.oscillators) {
        const curve=osc.frequency.automation[0],values=curve.values;
        assert.equal(curve.method,'curve');
        assert.equal(curve.at,osc.at);
        assert(values.length>=100,'pitch interpolation must remain smooth');
        assert.equal(values[0],500);
        assert(Math.abs(Math.max(...values)-930)<1);
        assert(Math.abs(values.at(-1)-900)<1,'finish near the high pitch without a rasping reset');
        assert(values.every(x=>x>=500 && x<=931));
        assert(osc.stops[0]>curve.at+curve.duration);
        assert(osc.stops[0]-osc.at<0.35,'each approved chirp must remain short');
        assert.equal(osc.wave.options.disableNormalization,true);
        assert(osc.wave.imag[1]>5*osc.wave.imag[2]);
        assert(osc.wave.imag[2]>osc.wave.imag[3] && osc.wave.imag.length===4,'no harsh upper harmonics');
    }
    for (const gain of e.gains) {
        const curve=gain.gain.automation[0],values=curve.values;
        assert.equal(values[0],0);
        assert(values.at(-1)<1e-12,'end silently');
        assert(Math.max(...values)<=0.241 && Math.max(...values)>0.23);
        assert(values[1]>0 && values[1]<values[10],'soft attack');
        assert(values.at(-2)>values.at(-1),'soft release');
    }
    assert(e.oscillators[1].at>e.oscillators[0].stops[0],'two audible whoops need a gap');
    assert(e.oscillators[1].stops[0]-e.oscillators[0].at<0.75,'approved chirp pair must finish promptly');
    assert(e.oscillators[2].at>e.oscillators[1].stops[0],'separate blacklist alerts cannot overlap');
});

test('muting both normal channels cannot stop a playing or subsequent blacklist tone', async () => {
    const e = await setup({ preferences:null, allowed:{registered:true,unregistered:true,blacklisted:true} });
    await e.tick({server_ms:105000,events:[event('r1','registered',101000),event('b1','blacklisted',101001),event('u1','unregistered',101002)]});
    assert.equal(e.oscillators.length,8);
    assert(e.oscillators.slice(0,2).every(x=>x.type==='custom'));
    await e.click('registered');await e.click('unregistered');
    assert.equal(e.audio.state,'running');
    assert.equal(e.state('blacklisted'),'Sound on');
    assert(e.oscillators.slice(0,2).every(x=>x.stops.length===1));
    await e.tick({server_ms:110000,events:[event('b2','blacklisted',106000),event('r2','registered',106001)]});
    assert.equal(e.oscillators.length,10);
});

test('saved or forged blacklist mute preferences cannot alter the Admin-only channel', async () => {
    const e = await setup({preferences:{registered:false,unregistered:false,blacklisted:false},
        allowed:{registered:true,unregistered:true,blacklisted:true}});
    assert.equal(e.state('blacklisted'),'Sound on');
    await e.click('registered');
    const saved=JSON.parse(e.storage.get(storageKey));
    assert(!Object.hasOwn(saved,'blacklisted'));
    await e.tick({server_ms:105000,events:[event('b1','blacklisted',101000)]});
    assert.equal(e.oscillators.length,2);
});

test('blacklist sound works without a CSV, and only Admin can disable or re-enable it', async () => {
    const e=await setup({allowed:{registered:false,unregistered:false,blacklisted:true}});
    await e.tick({has_registered_list:false,server_ms:105000,events:[event('b1','blacklisted',101000)]});
    assert.equal(e.oscillators.length,2);
    assert.equal(e.state('blacklisted'),'Sound on');
    await e.tick({server_ms:110000,settings:{registered:false,unregistered:false,blacklisted:false}});
    assert.equal(e.audio.state,'suspended');
    assert.equal(e.state('blacklisted'),'Disabled in Admin');
    await e.tick({server_ms:115000,settings:{registered:false,unregistered:false,blacklisted:true},events:[event('b2','blacklisted',111000)]});
    assert.equal(e.oscillators.length,2,'Admin re-enable must not replay a backlog');
    await e.tick({server_ms:120000,events:[event('b3','blacklisted',116000)]});
    assert.equal(e.oscillators.length,4);
});

test('a late OCR correction upgrades a normal chime to blacklist once, without a success downgrade', async () => {
    const e=await setup({preferences:null,allowed:{registered:true,unregistered:true,blacklisted:true}});
    await e.tick({server_ms:105000,events:[event('pass1','unregistered',101000)]});
    assert.equal(e.oscillators.length,4);
    await e.tick({server_ms:110000,events:[event('pass1','blacklisted',101000)]});
    assert.equal(e.oscillators.length,6);
    await e.tick({server_ms:115000,events:[event('pass1','blacklisted',101000)]});
    await e.tick({server_ms:120000,events:[event('pass1','registered',101000)]});
    assert.equal(e.oscillators.length,6);
});

test('blacklist respects browser playback permission and hidden-tab baseline without backlog', async () => {
    const e=await setup({autoplayBlocked:true,allowed:{registered:false,unregistered:false,blacklisted:true}});
    assert.equal(e.state('blacklisted'),'Unmuted - waiting for browser');
    assert.equal(e.resume.hidden,false);
    await e.resumeClick();
    await e.tick({server_ms:105000,events:[event('b1','blacklisted',101000)]});
    assert.equal(e.oscillators.length,2);
    e.document.hidden=true;e.document.handlers.visibilitychange();await flush();
    assert.equal(e.state('blacklisted'),'Paused - tab hidden');
    e.payload={...e.payload,server_ms:110000,events:[event('b2','blacklisted',106000)]};
    e.document.hidden=false;e.document.handlers.visibilitychange();await flush();
    assert.equal(e.oscillators.length,2);
    assert.equal(e.state('blacklisted'),'Unmuted - waiting for browser');
    await e.resumeClick();
    await e.tick({server_ms:115000,events:[event('b3','blacklisted',111000)]});
    assert.equal(e.oscillators.length,4);
});

test('Admin changing ordinary sound settings cannot disable the blacklist channel', async () => {
    const e=await setup({preferences:null,allowed:{registered:true,unregistered:true,blacklisted:true}});
    await e.tick({server_ms:105000,settings:{registered:false,unregistered:false,blacklisted:true}});
    assert.equal(e.state('blacklisted'),'Sound on');
    assert.equal(e.audio.state,'running');
    await e.tick({server_ms:110000,events:[event('b1','blacklisted',106000)]});
    assert.equal(e.oscillators.length,2);
});

test('an allowed browser resumes blacklist audio after visibility changes without replay', async () => {
    const e=await setup({allowed:{registered:false,unregistered:false,blacklisted:true}});
    e.document.hidden=true;e.document.handlers.visibilitychange();await flush();
    e.payload={...e.payload,server_ms:110000,events:[event('old','blacklisted',106000)]};
    e.document.hidden=false;e.document.handlers.visibilitychange();await flush();
    assert.equal(e.state('blacklisted'),'Sound on');
    assert.equal(e.oscillators.length,0);
    await e.tick({server_ms:115000,events:[event('fresh','blacklisted',111000)]});
    assert.equal(e.oscillators.length,2);
});

test('offboarded users use the ordinary alert channel and retain its mute control', async () => {
    const e=await setup();
    await e.click('unregistered');
    await e.tick({server_ms:105000,events:[{...event('former1','unregistered',101000),offboarded:true}]});
    assert.equal(e.oscillators.length,4);
    assert.equal(e.feedback.textContent,'Offboarded User · alert sound played.');
    await e.click('unregistered');
    await e.tick({server_ms:110000,events:[{...event('former2','unregistered',106000),offboarded:true}]});
    assert.equal(e.oscillators.length,4);
});

test('camera monitoring waits for rows and counters then starts a fresh sound baseline', async () => {
    const e=await setup({preferences:null});
    await e.tick({server_ms:105000,events:[event('before','registered',101000)]});
    assert.equal(e.oscillators.length,2);
    e.camera.dataset.monitoringReady='false';
    e.camera.value='entry,exit';
    e.camera.handlers.change(); await flush();
    assert(e.oscillators.every(osc => osc.stops.length===2), 'changing scope stops queued voices');
    const before=e.requests.length;
    await e.tick({server_ms:110000,events:[event('during','unregistered',106000)]});
    assert.equal(e.requests.length,before,'pending view cannot poll or sound');
    e.camera.dataset.monitoringReady='true';
    e.camera.handlers.monitoringready(); await flush();
    assert.equal(e.oscillators.length,2,'reads accumulated while applying must not replay');
    assert(new URL(e.requests.at(-1),'https://example.invalid').searchParams.get('camera')==='entry,exit');
    await e.tick({server_ms:115000,events:[event('fresh','unregistered',111000)]});
    assert.equal(e.oscillators.length,6,'fresh selected-camera reads still sound');
});

(async () => {
    for (const [name, fn] of cases) {
        await fn();
        process.stdout.write('PASS ' + name + '\n');
    }
    process.stdout.write(`${cases.length} audio control cases passed.\n`);
})().catch(error => { console.error(error); process.exitCode = 1; });
