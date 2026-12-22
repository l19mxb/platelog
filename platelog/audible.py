"""Browser chimes for newly received vehicle passages."""

from html import escape

from .admin_ui import help_tip


DEFAULT_SETTINGS = {"registered": True, "unregistered": True, "blacklisted": True}


def effective_settings(saved: dict | None) -> dict[str, bool]:
    saved = saved or {}
    return {key: saved[key] if type(saved.get(key)) is bool else default
            for key, default in DEFAULT_SETTINGS.items()}

REGISTER_CONTROL = """<section id="register-audio" class="register-audio" aria-label="Vehicle sounds">""" + help_tip(
    "operator-sounds", "Vehicle sounds",
    "Each browser tab remembers Site Registered and Site Unregistered mute choices separately. "
    "Sound starts automatically when the browser allows it. Otherwise, a normal click, tap or keypress on this page "
    "can start sound; Resume sound is also available. Sounds play only while this tab is visible. "
    "Offboarded Users use the Site Unregistered sound. Blacklist sound is Admin only and has no operator mute."
) + """
    <div class="audio-channel" data-audio-channel="registered" data-state="checking">
        <div><strong title="Site Registered vehicles">Site Registered</strong><span data-audio-kind-status role="status">Checking...</span></div>
        <button type="button" data-audio-toggle="registered" aria-label="Mute Site Registered vehicles" aria-pressed="true" disabled>Mute</button></div>
    <div class="audio-channel" data-audio-channel="unregistered" data-state="checking">
        <div><strong title="Site Unregistered vehicles">Site Unregistered</strong><span data-audio-kind-status role="status">Checking...</span></div>
        <button type="button" data-audio-toggle="unregistered" aria-label="Mute Site Unregistered vehicles" aria-pressed="true" disabled>Mute</button></div>
    <div class="audio-channel audio-blacklist" data-audio-channel="blacklisted" data-state="checking" hidden aria-hidden="true">
        <div><strong title="Blacklisted vehicles">Blacklist</strong><span data-audio-kind-status role="status">Checking...</span></div>
        <span class="audio-admin-only" title="Only Admin can disable blacklist sound; operators cannot mute it.">Admin only</span></div>
    <p class="audio-note" data-audio-preference-note hidden>Mute choices are remembered for this browser tab.</p>
    <button type="button" class="audio-resume" data-resume-audio hidden>Resume sound</button>
    <span class="audio-feedback" data-audio-status role="status">Checking sound settings.</span></section>"""


def settings_form(csrf: str, settings: dict) -> str:
    known = " checked" if settings["registered"] else ""
    unknown = " checked" if settings["unregistered"] else ""
    blacklisted = " checked" if settings["blacklisted"] else ""
    registered_help = help_tip("sound-registered", "Site Registered vehicle sound", "A soft success chime for a fresh read that matches the current site registration list. The plate log's camera filter applies.")
    unregistered_help = help_tip("sound-unregistered", "Site Unregistered vehicle sound", "A sharper four-pulse alert for a fresh Site Unregistered or Offboarded User read. An empty imported directory, hidden tab or duplicate replay will not sound.")
    blacklist_help = help_tip("sound-blacklisted", "Blacklisted vehicle sound", "A short, rounded police-style whoop-whoop chirp, enabled by default. Takes priority over either normal vehicle chime and works without a registration CSV. Operators cannot mute it from Plate log. The selected camera filter applies; the browser needs sound permission and a visible tab.")
    return f"""<section id="audible-alerts"><h3>Vehicle sounds</h3>
        <form class="form-grid" method="post" action="/admin/audible-alerts">
        <input type="hidden" name="csrf" value="{escape(csrf)}">
        <input type="hidden" name="sound_version" value="2">
        <div class="enable field-wide"><label class="enable"><input type="checkbox" name="registered" value="yes"{known}> Site Registered vehicle · success chime</label>{registered_help}</div>
        <div class="enable field-wide"><label class="enable"><input type="checkbox" name="unregistered" value="yes"{unknown}> Site Unregistered vehicle · alert chime</label>{unregistered_help}</div>
        <div class="enable field-wide"><label class="enable"><input type="checkbox" name="blacklisted" value="yes"{blacklisted}> Blacklisted vehicle · rounded whoop-whoop chirp</label>{blacklist_help}</div>
        <div class="form-actions"><button type="submit">Save sounds</button></div></form>
        <div class="sound-tests"><button type="button" data-test-audio="registered">Test success sound</button>
        <button type="button" data-test-audio="unregistered">Test alert sound</button>
        <button type="button" data-test-audio="blacklisted">Test blacklist sound</button>
        <span data-audio-test-status role="status"></span></div>
        <p>The Plate log defaults both sounds to unmuted. Each tab remembers its mute choices across refresh.
        Blacklist alerts have no operator mute control; only Admin can disable them.
        Sound starts automatically when the browser allows it; otherwise, click, tap or press a key on Plate log.
        Resume sound remains available. Sounds play while the tab is visible.</p></section>"""


CHIME_FACTORY_JS = """
((getAudio, playing = new Map()) => {
    let blacklistTone;
    const kindByStatus = { registered: 'registered', unregistered: 'unregistered',
        offboarded: 'unregistered', blacklisted: 'blacklisted' };
    function kindForStatus(status) { return Object.hasOwn(kindByStatus, status) ? kindByStatus[status] : null; }
    function chime(kind, offset = 0) {
        const audio = getAudio();
        kind = kindForStatus(kind) ?? kind;
        const success = kind === 'registered';
        const blacklist = kind === 'blacklisted';
        const notes = blacklist ? [500, 500] : success ? [660, 880] : [880, 1320, 880, 1320];
        const begins = audio.currentTime + 0.02 + offset;
        notes.forEach((frequency, index) => {
            const at = begins + index * (blacklist ? 0.38 : success ? 0.16 : 0.125);
            const oscillator = audio.createOscillator();
            const gain = audio.createGain();
            if (blacklist) {
                // Same rounded harmonic profile and contour as the approved preview.
                blacklistTone ??= {
                    wave: audio.createPeriodicWave(new Float32Array(4),
                        new Float32Array([0, 0.86, 0.12, 0.035]), { disableNormalization: true }),
                    pitch: Float32Array.from({ length: 301 }, (_, step) => {
                        const t = step / 1000, u = Math.min(1, t / 0.22);
                        return 500 + 430 * u * u * (3 - 2 * u) - (t > 0.24 ? 30 * (t - 0.24) / 0.06 : 0);
                    }),
                    envelope: Float32Array.from({ length: 301 }, (_, step) => {
                        const t = step / 1000;
                        return 0.24 * (t < 0.024 ? Math.sin(Math.PI / 2 * t / 0.024) ** 2 :
                            t < 0.20 ? 1 : Math.cos(Math.PI / 2 * (t - 0.20) / 0.10) ** 2);
                    })
                };
                oscillator.setPeriodicWave(blacklistTone.wave);
                oscillator.frequency.setValueCurveAtTime(blacklistTone.pitch, at, 0.30);
                gain.gain.setValueCurveAtTime(blacklistTone.envelope, at, 0.30);
            } else {
                oscillator.type = success ? 'sine' : 'square';
                oscillator.frequency.value = frequency;
                gain.gain.setValueAtTime(0, at);
                gain.gain.linearRampToValueAtTime(success ? 0.18 : 0.16, at + (success ? 0.015 : 0.006));
                gain.gain.exponentialRampToValueAtTime(0.001, at + (success ? 0.14 : 0.10));
            }
            oscillator.connect(gain);
            gain.connect(audio.destination);
            oscillator.start(at);
            oscillator.stop(at + (blacklist ? 0.305 : success ? 0.15 : 0.11));
            playing.set(oscillator, kind);
            oscillator.onended = () => { playing.delete(oscillator); oscillator.disconnect(); gain.disconnect(); };
        });
    }
    return { chime, kindForStatus };
})
"""


JS = """
(() => {
    let audio;
    const mutableKinds = ['registered', 'unregistered'];
    const kinds = [...mutableKinds, 'blacklisted'];
    const active = { registered: true, unregistered: true, blacklisted: true };
    const kindVersion = { registered: 0, unregistered: 0, blacklisted: 0 };
    const after = {};
    let settings;
    let hasList = false;
    let connection = 'checking';
    let generation = 0;
    let started;
    let settingsKey;
    let pending = false;
    let reconnecting = true;
    let lastPoll = 0;
    let restoreAudio = true;
    let resumeVersion = 0;
    let playbackStopped = false;
    let storageAvailable = true;
    const preferenceKey = 'platelog.vehicle-sounds.v1';
    const waitingForList = 'Site Registered and Site Unregistered sounds are waiting for a vehicle list. Add a vehicle or import a list in Admin.';
    const playing = new Map();
    const heard = new Map();
    const control = document.querySelector('#register-audio');
    const status = control?.querySelector('[data-audio-status]');
    const resume = control?.querySelector('[data-resume-audio]');
    const preferenceNote = control?.querySelector('[data-audio-preference-note]');
    const channels = control ? Object.fromEntries(kinds.map(kind => [kind, {
        row: control.querySelector('[data-audio-channel="' + kind + '"]'),
        button: control.querySelector('[data-audio-toggle="' + kind + '"]'),
        status: control.querySelector('[data-audio-channel="' + kind + '"] [data-audio-kind-status]')
    }])) : {};
    const camera = document.querySelector('#register-search [name="camera"]') ||
        document.querySelector('#register-search select[name="camera"]');

    async function enableAudio() {
        const Context = window.AudioContext || window.webkitAudioContext;
        if (!Context) throw new Error('Audio is unavailable in this browser.');
        audio ??= new Context();
        await audio.resume();
        if (audio.state !== 'running') throw new Error('Click Unmute to allow audio.');
    }

    const { chime } = """ + CHIME_FACTORY_JS + """(() => audio, playing);

    for (const test of document.querySelectorAll('[data-test-audio]')) {
        test.addEventListener('click', async () => {
            const feedback = document.querySelector('[data-audio-test-status]');
            try {
                await enableAudio();
                chime(test.dataset.testAudio);
                feedback.textContent = test.dataset.testAudio === 'blacklisted' ? 'Blacklist whoop-whoop chirp played.' :
                    test.dataset.testAudio === 'registered' ? 'Success sound played.' : 'Alert sound played.';
            } catch (error) {
                feedback.textContent = error.message;
            }
        });
    }
    if (!control) return;

    try {
        let saved;
        const value = window.sessionStorage.getItem(preferenceKey);
        try { saved = JSON.parse(value); } catch { /* Ignore a corrupt old preference. */ }
        if (saved?.version === 1) {
            for (const kind of mutableKinds) if (typeof saved[kind] === 'boolean') active[kind] = saved[kind];
        }
    } catch { storageAvailable = false; }

    function remember() {
        try { window.sessionStorage.setItem(preferenceKey, JSON.stringify({ version: 1,
            registered: active.registered, unregistered: active.unregistered })); }
        catch { storageAvailable = false; }
    }

    function anyActive() { return kinds.some(kind => active[kind] && settings?.[kind]); }

    function stopChimes(kind) {
        for (const [oscillator, category] of playing) {
            if (kind === undefined || category === kind) {
                oscillator.stop();
                playing.delete(oscillator);
            }
        }
    }

    function render() {
        const supported = !!(window.AudioContext || window.webkitAudioContext);
        for (const kind of kinds) {
            const channel = channels[kind];
            let state = 'muted', text = 'Muted';
            if (connection === 'checking') { state = 'checking'; text = 'Checking...'; }
            else if (!settings) { state = 'paused'; text = 'Unavailable'; }
            else if (!settings[kind]) { state = 'disabled'; text = 'Disabled in Admin'; }
            else if (!supported) { state = 'disabled'; text = 'Audio unavailable'; }
            else if (active[kind]) {
                if (document.hidden) { state = 'paused'; text = 'Paused - tab hidden'; }
                else if (connection !== 'ready') { state = 'paused'; text = 'Paused - disconnected'; }
                else if (!hasList && kind !== 'blacklisted') { state = 'paused'; text = 'Waiting for vehicle list'; }
                else if (audio?.state !== 'running') { state = 'paused'; text = 'Unmuted - waiting for browser'; }
                else { state = 'on'; text = 'Sound on'; }
            }
            channel.row.dataset.state = state;
            if (channel.status.textContent !== text) channel.status.textContent = text;
            if (kind === 'blacklisted') continue;
            channel.button.textContent = active[kind] ? 'Mute' : 'Unmute';
            const siteLabel = kind === 'registered' ? 'Site Registered' : 'Site Unregistered';
            channel.button.setAttribute('aria-label', (active[kind] ? 'Mute ' : 'Unmute ') + siteLabel + ' vehicles');
            channel.button.setAttribute('aria-pressed', String(active[kind]));
            channel.button.disabled = !settings?.[kind] || !supported;
            channel.button.title = settings && !settings[kind] ? 'This sound is disabled in Admin > Audible alerts.' :
                (active[kind] ? 'Mute ' : 'Unmute ') + siteLabel + ' vehicle sounds in this browser tab only.';
        }
        resume.hidden = !supported || !anyActive() || document.hidden || audio?.state === 'running';
        resume.disabled = connection !== 'ready';
        preferenceNote.textContent = storageAvailable ? 'Mute choices are remembered for this browser tab.' :
            'Browser storage is unavailable; mute choices cannot survive refresh.';
        preferenceNote.hidden = storageAvailable;
    }

    function reset() {
        generation++;
        started = undefined;
        reconnecting = true;
        heard.clear();
        for (const kind of kinds) delete after[kind];
        stopChimes();
    }

    function mute(kind) {
        kindVersion[kind]++;
        active[kind] = false;
        delete after[kind];
        stopChimes(kind);
        if (!anyActive()) {
            resumeVersion++;
            reset();
            if (audio) void audio.suspend();
        }
        render();
    }

    function stopPlayback() {
        playbackStopped = true;
        resumeVersion++;
        reset();
        if (audio) void audio.suspend();
        restoreAudio = true;
        render();
    }

    function resumePlayback() {
        restoreAudio = false;
        if (!anyActive() || document.hidden) return;
        playbackStopped = false;
        if (audio?.state === 'running') { render(); void poll(); return; }
        const version = ++resumeVersion;
        try {
            const Context = window.AudioContext || window.webkitAudioContext;
            if (!Context) throw new Error('Audio is unavailable in this browser.');
            audio ??= new Context();
            // A browser can leave this promise pending until a user gesture.
            // Keep the preference, show Resume sound and never block polling.
            void audio.resume().then(() => {
                if (playbackStopped || !anyActive() || document.hidden) { void audio.suspend(); render(); return; }
                if (version !== resumeVersion) return;
                reset();
                render();
                void poll();
            }).catch(error => {
                if (version !== resumeVersion || playbackStopped || document.hidden) return;
                status.textContent = error.message;
                render();
            });
        } catch (error) { status.textContent = error.message; }
        render();
    }

    resume.addEventListener('click', resumePlayback);

    function resumeFromPageGesture(event) {
        if (event.isTrusted !== true || document.hidden || playbackStopped || !anyActive() || audio?.state === 'running') return;
        // Dedicated sound controls own their mute/resume actions. A click on
        // Mute must not also act as an automatic request to resume playback.
        if (event.target?.closest?.('[data-audio-toggle], [data-resume-audio]')) return;
        if (event.type === 'keydown' && (event.repeat || event.ctrlKey || event.altKey || event.metaKey ||
            ['Escape', 'Shift', 'Control', 'Alt', 'Meta', 'CapsLock', 'NumLock', 'ScrollLock', 'PrintScreen', 'Pause'].includes(event.key))) return;
        if (event.type === 'pointerdown' && event.pointerType !== 'mouse') return;
        if (event.type === 'pointerup' && event.pointerType === 'mouse') return;
        // Keep resume synchronous with a real browser gesture. This requests
        // permission; it neither synthesises activation nor overrides policy.
        resumePlayback();
    }
    for (const name of ['click', 'keydown', 'pointerdown', 'pointerup', 'touchend']) {
        document.addEventListener(name, resumeFromPageGesture, { capture: true, passive: true });
    }

    for (const kind of mutableKinds) {
        channels[kind].button.addEventListener('click', () => {
            if (active[kind]) {
                mute(kind);
                remember();
                render();
                status.textContent = kind === 'registered' ? 'Site Registered vehicle sound muted.' : 'Site Unregistered vehicle sound muted.';
                return;
            }
            if (!settings?.[kind]) return;
            kindVersion[kind]++;
            active[kind] = true;
            remember();
            delete after[kind];
            status.textContent = hasList ? 'Sound enabled for new ' + kind + ' vehicle reads.' : waitingForList;
            resumePlayback();
        });
    }

    async function poll() {
        if (pending || document.hidden) return;
        if (camera?.dataset?.monitoringReady === 'false') return;
        pending = true;
        const version = generation;
        const versions = { ...kindVersion };
        const selected = camera?.value || '';
        const query = new URLSearchParams({ camera: selected });
        if (anyActive() && !reconnecting && started !== undefined) query.set('since', String(started));
        try {
            const response = await fetch('/register/audible-alerts?' + query, { signal: AbortSignal.timeout(8000) });
            if (!response.ok) throw new Error('Sign in or check the connection to resume sound.');
            const result = await response.json();
            if (version !== generation || document.hidden) return;
            settings = { registered: result.settings.registered === true, unregistered: result.settings.unregistered === true,
                blacklisted: result.settings.blacklisted === true };
            const previousList = hasList;
            hasList = result.has_registered_list === true;
            if (previousList !== hasList) for (const kind of mutableKinds) {
                after[kind] = result.server_ms;
                stopChimes(kind);
            }
            connection = 'ready';
            const changed = settingsKey !== JSON.stringify(settings);
            settingsKey = JSON.stringify(settings);
            if (changed) {
                restoreAudio = true;
                for (const kind of kinds) {
                    if (!settings[kind]) { kindVersion[kind]++; delete after[kind]; stopChimes(kind); }
                }
            }
            if (!anyActive()) {
                stopChimes();
                if (audio?.state === 'running') void audio.suspend();
                status.textContent = settings.registered || settings.unregistered ?
                    'Unmute either vehicle sound for new reads from the selected camera.' :
                    'Vehicle sounds are disabled in Admin > Audible alerts.';
                return;
            }
            if (audio?.state !== 'running') {
                if (restoreAudio) resumePlayback();
                reconnecting = true;
                started = result.server_ms;
                status.textContent = 'Sound is unmuted. A click, tap or keypress can let the browser start it; Resume sound is also available.';
                return;
            }
            if (!hasList && !settings.blacklisted) {
                started = result.server_ms;
                reconnecting = true;
                status.textContent = waitingForList;
                return;
            }
            const baseline = changed || reconnecting || started === undefined || performance.now() - lastPoll > 15000;
            if (baseline || previousList !== hasList) {
                const waiting = !hasList && mutableKinds.some(kind => active[kind] && settings[kind]);
                status.textContent = waiting ? waitingForList : settings.blacklisted ?
                    'Sound ready. Blacklist alerts are controlled in Admin only.' :
                    'Sound ready for new reads. Each ordinary vehicle sound has its own mute control.';
            }
            if (baseline) {
                started = result.server_ms;
                heard.clear();
                for (const kind of kinds) {
                    if (active[kind] && versions[kind] === kindVersion[kind]) after[kind] = result.server_ms;
                }
            } else {
                // A newly unmuted category starts at a fresh server timestamp;
                // it cannot replay reads accumulated while it was muted.
                for (const kind of kinds) {
                    if (active[kind] && after[kind] === undefined && versions[kind] === kindVersion[kind]) after[kind] = result.server_ms;
                }
                for (const [id, received] of heard) {
                    if (received.at < result.server_ms - 60000) heard.delete(id);
                }
                // A late OCR correction may upgrade an already-chimed passage
                // to blacklisted once. Never follow a blacklist alert with a success chime.
                const fresh = result.events.filter(event => kinds.includes(event.kind) &&
                    (!heard.has(event.id) || event.kind === 'blacklisted' && heard.get(event.id).kind !== 'blacklisted'));
                fresh.forEach(event => heard.set(event.id, {at:event.received_ms,kind:event.kind}));
                const audible = fresh.filter(event => active[event.kind] && settings[event.kind] &&
                    (hasList || event.kind === 'blacklisted') &&
                    versions[event.kind] === kindVersion[event.kind] && event.received_ms > after[event.kind]);
                audible.sort((a,b) => Number(b.kind === 'blacklisted') - Number(a.kind === 'blacklisted'));
                let offset = 0;
                audible.forEach(event => { chime(event.kind, offset); offset += event.kind === 'blacklisted' ? 0.80 : 0.55; });
                if (audible.length) {
                    const last = audible[audible.length - 1];
                    status.textContent = audible.some(event => event.kind === 'blacklisted') ? 'Blacklisted vehicle · whoop-whoop chirp played.' :
                        audible.some(event => event.offboarded) ? 'Offboarded User · alert sound played.' :
                        last.kind === 'registered' ? 'Site Registered vehicle · success sound played.' : 'Site Unregistered vehicle · alert sound played.';
                }
            }
            reconnecting = false;
            lastPoll = performance.now();
        } catch (error) {
            reconnecting = true;
            connection = 'failed';
            stopChimes();
            status.textContent = error.message;
        } finally {
            pending = false;
            render();
        }
    }

    camera?.addEventListener('change', () => { reset(); render(); void poll(); });
    camera?.addEventListener('monitoringready', () => { reset(); render(); void poll(); });
    document.querySelector('[data-clear-search]')?.addEventListener('click', () => { reset(); render(); void poll(); });
    document.addEventListener('visibilitychange', () => {
        reset();
        if (document.hidden) {
            if (anyActive()) {
                if (audio) void audio.suspend();
                status.textContent = 'Sound paused while this tab is hidden.';
            }
        } else if (anyActive()) {
            resumePlayback();
        } else {
            void poll();
        }
        render();
    });
    window.addEventListener('pagehide', stopPlayback);
    window.setInterval(poll, 5000);
    render();
    void poll();
})();
"""
