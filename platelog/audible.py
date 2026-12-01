"""Browser chimes for newly received vehicle passages."""

from html import escape

from .admin_ui import help_tip


DEFAULT_SETTINGS = {"registered": False, "unregistered": False}

REGISTER_CONTROL = """<section id="register-audio" class="register-audio" aria-label="Vehicle sounds">
    <div class="audio-channel" data-audio-channel="registered" data-state="checking">
        <div><strong>Registered vehicles</strong><span data-audio-kind-status role="status">Checking...</span></div>
        <button type="button" data-audio-toggle="registered" aria-label="Unmute registered vehicles" aria-pressed="false" disabled>Unmute</button></div>
    <div class="audio-channel" data-audio-channel="unregistered" data-state="checking">
        <div><strong>Unregistered vehicles</strong><span data-audio-kind-status role="status">Checking...</span></div>
        <button type="button" data-audio-toggle="unregistered" aria-label="Unmute unregistered vehicles" aria-pressed="false" disabled>Unmute</button></div>
    <p class="audio-note">Mute controls apply to this browser tab only.</p>
    <span class="audio-feedback" data-audio-status role="status">Checking sound settings.</span></section>"""


def settings_form(csrf: str, settings: dict) -> str:
    known = " checked" if settings["registered"] else ""
    unknown = " checked" if settings["unregistered"] else ""
    registered_help = help_tip("sound-registered", "Registered vehicle sound", "A soft success chime for a fresh read that matches Registered vehicles. The plate log's camera filter applies.")
    unregistered_help = help_tip("sound-unregistered", "Unregistered vehicle sound", "A sharper four-pulse alert for a fresh read absent from Registered vehicles. An empty registered list, hidden tab or duplicate replay will not sound.")
    return f"""<section id="audible-alerts"><h3>Vehicle sounds</h3>
        <form class="form-grid" method="post" action="/admin/audible-alerts">
        <input type="hidden" name="csrf" value="{escape(csrf)}">
        <div class="enable field-wide"><label class="enable"><input type="checkbox" name="registered" value="yes"{known}> Registered vehicle · success chime</label>{registered_help}</div>
        <div class="enable field-wide"><label class="enable"><input type="checkbox" name="unregistered" value="yes"{unknown}> Unregistered vehicle · alert chime</label>{unregistered_help}</div>
        <div class="form-actions"><button type="submit">Save sounds</button></div></form>
        <div class="sound-tests"><button type="button" data-test-audio="registered">Test success sound</button>
        <button type="button" data-test-audio="unregistered">Test alert sound</button>
        <span data-audio-test-status role="status"></span></div>
        <p>On the Plate log, unmute registered and unregistered vehicle sounds separately at each desk.
        Each control shows its current status. Sounds play while the tab is visible.</p></section>"""


JS = """
(() => {
    let audio;
    const kinds = ['registered', 'unregistered'];
    const active = { registered: false, unregistered: false };
    const starting = { registered: false, unregistered: false };
    const kindVersion = { registered: 0, unregistered: 0 };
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
    const playing = new Map();
    const heard = new Map();
    const control = document.querySelector('#register-audio');
    const status = control?.querySelector('[data-audio-status]');
    const channels = control ? Object.fromEntries(kinds.map(kind => [kind, {
        row: control.querySelector('[data-audio-channel="' + kind + '"]'),
        button: control.querySelector('[data-audio-toggle="' + kind + '"]'),
        status: control.querySelector('[data-audio-channel="' + kind + '"] [data-audio-kind-status]')
    }])) : {};
    const camera = document.querySelector('#register-search select[name="camera"]');

    async function enableAudio() {
        const Context = window.AudioContext || window.webkitAudioContext;
        if (!Context) throw new Error('Audio is unavailable in this browser.');
        audio ??= new Context();
        await audio.resume();
        if (audio.state !== 'running') throw new Error('Click Unmute to allow audio.');
    }

    function chime(kind, offset = 0) {
        const success = kind === 'registered';
        const notes = success ? [660, 880] : [880, 1320, 880, 1320];
        const begins = audio.currentTime + 0.02 + offset;
        notes.forEach((frequency, index) => {
            const at = begins + index * (success ? 0.16 : 0.125);
            const oscillator = audio.createOscillator();
            const gain = audio.createGain();
            oscillator.type = success ? 'sine' : 'square';
            oscillator.frequency.value = frequency;
            gain.gain.setValueAtTime(0, at);
            gain.gain.linearRampToValueAtTime(success ? 0.18 : 0.16, at + (success ? 0.015 : 0.006));
            gain.gain.exponentialRampToValueAtTime(0.001, at + (success ? 0.14 : 0.10));
            oscillator.connect(gain);
            gain.connect(audio.destination);
            oscillator.start(at);
            oscillator.stop(at + (success ? 0.15 : 0.11));
            playing.set(oscillator, kind);
            oscillator.onended = () => { playing.delete(oscillator); oscillator.disconnect(); gain.disconnect(); };
        });
    }

    for (const test of document.querySelectorAll('[data-test-audio]')) {
        test.addEventListener('click', async () => {
            const feedback = document.querySelector('[data-audio-test-status]');
            try {
                await enableAudio();
                chime(test.dataset.testAudio);
                feedback.textContent = test.dataset.testAudio === 'registered' ? 'Success sound played.' : 'Alert sound played.';
            } catch (error) {
                feedback.textContent = error.message;
            }
        });
    }
    if (!control) return;

    function anyActive() { return kinds.some(kind => active[kind]); }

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
            else if (starting[kind]) { state = 'checking'; text = 'Enabling...'; }
            else if (active[kind]) {
                if (document.hidden) { state = 'paused'; text = 'Paused - tab hidden'; }
                else if (connection !== 'ready') { state = 'paused'; text = 'Paused - disconnected'; }
                else if (!hasList) { state = 'paused'; text = 'Waiting for vehicle list'; }
                else if (audio?.state !== 'running') { state = 'paused'; text = 'Audio paused'; }
                else { state = 'on'; text = 'Sound on'; }
            }
            channel.row.dataset.state = state;
            if (channel.status.textContent !== text) channel.status.textContent = text;
            channel.button.textContent = active[kind] ? 'Mute' : 'Unmute';
            channel.button.setAttribute('aria-label', (active[kind] ? 'Mute ' : 'Unmute ') + kind + ' vehicles');
            channel.button.setAttribute('aria-pressed', String(active[kind]));
            channel.button.disabled = starting[kind] || !settings?.[kind] || !supported;
            channel.button.title = settings && !settings[kind] ? 'This sound is disabled in Admin > Audible alerts.' :
                (active[kind] ? 'Mute ' : 'Unmute ') + kind + ' vehicle sounds in this browser tab only.';
        }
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
        starting[kind] = false;
        active[kind] = false;
        delete after[kind];
        stopChimes(kind);
        if (!anyActive()) {
            reset();
            if (audio) void audio.suspend();
        }
        render();
    }

    function muteAll() { kinds.forEach(mute); }

    for (const kind of kinds) {
        channels[kind].button.addEventListener('click', async () => {
            if (active[kind]) {
                mute(kind);
                status.textContent = kind === 'registered' ? 'Registered vehicle sound muted.' : 'Unregistered vehicle sound muted.';
                return;
            }
            if (!settings?.[kind]) return;
            const version = ++kindVersion[kind];
            starting[kind] = true;
            render();
            try {
                await enableAudio();
                if (version !== kindVersion[kind] || !settings[kind] || document.hidden) return;
                const first = !anyActive();
                active[kind] = true;
                if (first) reset();
                delete after[kind];
                status.textContent = 'Sound enabled for new ' + kind + ' vehicle reads.';
                await poll();
            } catch (error) {
                status.textContent = error.message;
            } finally {
                if (version === kindVersion[kind]) starting[kind] = false;
                render();
            }
        });
    }

    async function poll() {
        if (pending || document.hidden) return;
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
            settings = { registered: result.settings.registered === true, unregistered: result.settings.unregistered === true };
            hasList = result.has_registered_list === true;
            connection = 'ready';
            const changed = settingsKey !== JSON.stringify(settings);
            settingsKey = JSON.stringify(settings);
            for (const kind of kinds) {
                if (!settings[kind] && (active[kind] || starting[kind])) mute(kind);
            }
            if (!anyActive()) {
                status.textContent = settings.registered || settings.unregistered ?
                    'Unmute either vehicle sound for new reads from the selected camera.' :
                    'Vehicle sounds are disabled in Admin > Audible alerts.';
                return;
            }
            if (audio.state !== 'running') {
                muteAll();
                status.textContent = 'Click Unmute to resume audio.';
                return;
            }
            if (!hasList) {
                started = result.server_ms;
                reconnecting = true;
                status.textContent = 'Load a registered vehicle list to use sound.';
                return;
            }
            const baseline = changed || reconnecting || started === undefined || performance.now() - lastPoll > 15000;
            if (baseline) {
                started = result.server_ms;
                heard.clear();
                for (const kind of kinds) {
                    if (active[kind] && versions[kind] === kindVersion[kind]) after[kind] = result.server_ms;
                }
                status.textContent = 'Sound ready for new reads. Each vehicle sound has its own mute control.';
            } else {
                // A newly unmuted category starts at a fresh server timestamp;
                // it cannot replay reads accumulated while it was muted.
                for (const kind of kinds) {
                    if (active[kind] && after[kind] === undefined && versions[kind] === kindVersion[kind]) after[kind] = result.server_ms;
                }
                for (const [id, received] of heard) {
                    if (received < result.server_ms - 60000) heard.delete(id);
                }
                const fresh = result.events.filter(event => !heard.has(event.id));
                fresh.forEach(event => heard.set(event.id, event.received_ms));
                const audible = fresh.filter(event => active[event.kind] && settings[event.kind] &&
                    versions[event.kind] === kindVersion[event.kind] && event.received_ms > after[event.kind]);
                audible.forEach((event, index) => chime(event.kind, index * 0.55));
                if (audible.length) {
                    const last = audible[audible.length - 1];
                    status.textContent = last.kind === 'registered' ? 'Registered vehicle · success sound played.' : 'Unregistered vehicle · alert sound played.';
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
    document.querySelector('[data-clear-search]')?.addEventListener('click', () => { reset(); render(); void poll(); });
    document.addEventListener('visibilitychange', () => {
        reset();
        if (document.hidden) {
            if (anyActive()) {
                void audio.suspend();
                status.textContent = 'Sound paused while this tab is hidden.';
            }
        } else if (anyActive()) {
            void audio.resume().then(poll).catch(() => {
                muteAll();
                status.textContent = 'Click Unmute to resume audio.';
            });
        } else {
            void poll();
        }
        render();
    });
    window.addEventListener('pagehide', muteAll);
    window.setInterval(poll, 5000);
    render();
    void poll();
})();
"""
