"""Browser-local camera monitoring controls; never change camera intake or rules."""

import json
from html import escape

from .camera_filters import camera_ids


def selection_label(value: str, names: dict[str, str]) -> str:
    ids = camera_ids(value)
    return "All cameras" if ids is None else ", ".join(names.get(key, key) for key in ids) or "No cameras"


def controls(value: str, cameras: dict[str, str], tip: str) -> str:
    return (f'<div id="camera-monitoring" class="camera-monitoring" data-cameras="{escape(json.dumps(cameras))}">'
            f'<input type="hidden" name="camera" value="{escape(value)}" data-monitoring-ready="true">'
            '<span class="monitoring-label">Cameras to monitor</span>'
            '<details class="monitoring-picker"><summary>Monitor cameras</summary>'
            '<div class="monitoring-panel"><fieldset><legend>Cameras</legend>'
            '<label class="monitoring-all"><input type="checkbox" data-monitor-all> All cameras</label>'
            '<small>Includes cameras added later.</small><div data-monitor-options></div></fieldset>'
            f'<p class="monitoring-help">{tip} Only this browser is affected.</p>'
            '<small data-monitor-storage></small><small data-monitor-catalog-status role="status"></small>'
            '</div></details></div>')


CSS = """
.camera-monitoring { position:relative; min-width:0; }
.monitoring-label { display:block; font-size:.8125rem; margin-bottom:4px; }
.monitoring-picker > summary { padding:10px 12px; border:1px solid #8190a0; border-radius:5px;
    background:white; cursor:pointer; min-height:44px; box-sizing:border-box; font-size:.875rem; }
.monitoring-picker > summary:focus-visible { outline:3px solid #ac5d00; outline-offset:2px; }
.monitoring-panel { position:absolute; top:calc(100% + 6px); left:0; z-index:12; width:22rem;
    max-width:calc(100vw - 32px); box-sizing:border-box; padding:14px; border:1px solid #a2b2c2;
    border-radius:6px; box-shadow:0 6px 18px #17263826; background:white; }
.monitoring-panel fieldset { display:block; min-width:0; }
.monitoring-panel label { display:flex; gap:8px; align-items:center; white-space:normal; padding:6px 0;
    font-size:.875rem; min-height:32px; overflow-wrap:anywhere; }
.monitoring-panel input { flex:none; width:18px; height:18px; }
.monitoring-panel [data-monitor-options] { max-height:17rem; overflow:auto; margin-top:6px;
    border-top:1px solid #d3dce5; }
.monitoring-panel small { display:block; color:#4b5d70; font-size:.75rem; }
.monitoring-panel .monitoring-help { margin-top:10px; font-size:.8125rem; color:#4b5d70; }
.monitoring-status { margin:0 0 10px; padding:8px 12px; border-left:3px solid #194b79;
    background:#e9f1f8; color:#172638; font-size:.875rem; font-weight:650; overflow-wrap:anywhere; }
.monitoring-status[data-pending="true"] { border-color:#9a5d00; background:#fff5d6; }
"""


JS = r"""
// This controller owns a browser preference, not a server setting or permission.
window.createPlateLogMonitoring = function ({ root, camera, status, results, activity }) {
    if (!root) return null;
    const key = 'platelog.monitoring-cameras.v1';
    const options = root.querySelector('[data-monitor-options]');
    const all = root.querySelector('[data-monitor-all]');
    const storageNote = root.querySelector('[data-monitor-storage]');
    const catalogNote = root.querySelector('[data-monitor-catalog-status]');
    const picker = root.querySelector('details');
    let catalog = new Map(Object.entries(JSON.parse(root.dataset.cameras)));
    let selected = decode(camera.value);
    let pending = false;
    let resultsReady = true, statsReady = true;
    let catalogPending = false;
    const initial = camera.value;

    function decode(value) {
        if (!value.trim()) return null;
        return new Set(value === '~none' ? [] : value.split(',').map(id => id.trim()).filter(Boolean));
    }
    function encode() { return selected === null ? '' : [...selected].sort().join(',') || '~none'; }
    function label() {
        return selected === null ? 'All cameras' : [...selected].sort().map(id => catalog.get(id) ?? id).join(', ') || 'No cameras';
    }
    function paintStatus() {
        status.dataset.pending = String(pending);
        status.textContent = pending ? `Applying camera selection: ${label()}…` : `Monitoring: ${label()}`;
        status.title = 'The selected cameras control Live rows, counters, graph and sounds in this browser. All cameras continue logging; server alarm rules are unchanged.';
    }
    function save() {
        try {
            window.localStorage.setItem(key, JSON.stringify({ version:1, mode:selected === null ? 'all' : 'selected', ids:selected === null ? [] : [...selected].sort() }));
            storageNote.textContent = '';
        } catch { storageNote.textContent = 'Browser storage is unavailable. This choice lasts for this page only.'; }
    }
    function validSaved(saved) {
        return saved?.version === 1 && (saved.mode === 'all' || saved.mode === 'selected') &&
            Array.isArray(saved.ids) && saved.ids.length <= 128 && saved.ids.every(id =>
                typeof id === 'string' && id.length > 0 && id.length <= 128 && id.trim() === id && !id.includes(',') && id !== '~none') &&
            saved.ids.join(',').length <= 8192;
    }
    function invalidSaved() {
        selected = new Set();
        storageNote.textContent = 'Saved camera choice is invalid. Choose cameras again; no cameras are monitored.';
    }
    function renderOptions() {
        const focusId = options.contains(document.activeElement) ? document.activeElement.value : null;
        const ids = [...new Set([...catalog.keys(), ...(selected ?? [])])].sort((a,b) =>
            (catalog.get(a) ?? a).localeCompare(catalog.get(b) ?? b));
        all.checked = selected === null;
        options.replaceChildren(...ids.map(id => {
            const row = document.createElement('label');
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox'; checkbox.value = id;
            checkbox.checked = selected === null || selected.has(id);
            checkbox.dataset.monitorCamera = id;
            checkbox.addEventListener('change', () => {
                if (selected === null) selected = new Set(catalog.keys());
                if (checkbox.checked) selected.add(id); else selected.delete(id);
                change();
            });
            row.append(checkbox, document.createTextNode(' ' + (catalog.get(id) ?? id) + (catalog.has(id) ? '' : ' (unavailable)')));
            return row;
        }));
        if (focusId !== null) [...options.querySelectorAll('input')].find(input => input.value === focusId)?.focus();
        paintStatus();
    }
    function begin() {
        pending = true; resultsReady = false; statsReady = false;
        camera.dataset.monitoringReady = 'false';
        results.hidden = true;
        if (activity) activity.hidden = true;
        paintStatus();
    }
    function change() {
        camera.value = encode(); save(); begin(); renderOptions();
        camera.dispatchEvent(new Event('change', { bubbles:true }));
    }
    function reset() { selected = null; change(); }
    function applied(value, part) {
        if (value !== camera.value) return;
        if (part === 'results') resultsReady = true;
        if (part === 'stats') statsReady = true;
        if (pending && resultsReady && statsReady) {
            pending = false; camera.dataset.monitoringReady = 'true';
            results.hidden = false;
            if (activity) activity.hidden = false;
            paintStatus();
            camera.dispatchEvent(new Event('monitoringready'));
        }
    }
    function failed(value) {
        if (value !== camera.value || !pending) return;
        status.textContent = `Monitoring paused: could not apply ${label()}. Click Filter to retry.`;
    }
    async function refreshCatalog() {
        if (document.hidden || catalogPending) return;
        catalogPending = true;
        try {
            const response = await fetch('/register/cameras', { signal:AbortSignal.timeout(8000) });
            if (!response.ok) throw Error('Camera list unavailable.');
            const data = await response.json();
            if (!Array.isArray(data.cameras) || data.cameras.length > 10000 || data.cameras.some(item =>
                typeof item.id !== 'string' || typeof item.name !== 'string')) throw Error('Invalid camera list.');
            catalog = new Map(data.cameras.map(item => [item.id, item.name]));
            renderOptions(); catalogNote.textContent = '';
        } catch { catalogNote.textContent = 'Camera list unavailable; retrying automatically.'; }
        finally { catalogPending = false; }
    }
    all.addEventListener('change', () => { selected = all.checked ? null : new Set(); change(); });
    document.addEventListener('click', event => { if (!root.contains(event.target)) picker.open = false; });
    root.addEventListener('keydown', event => {
        if (event.key === 'Escape') { picker.open = false; root.querySelector('summary').focus(); }
    });
    // Explicit URLs win. Opening Live without a camera query restores this browser's choice.
    try {
        if (!new URLSearchParams(window.location.search).has('camera')) {
            const raw = window.localStorage.getItem(key);
            if (raw !== null) {
                let saved;
                try { saved = JSON.parse(raw); } catch { invalidSaved(); }
                if (validSaved(saved)) selected = saved.mode === 'all' ? null : new Set(saved.ids);
                else invalidSaved();
            }
        } else save();
    } catch { storageNote.textContent = 'Browser storage is unavailable. This choice lasts for this page only.'; }
    camera.value = encode();
    renderOptions();
    if (camera.value !== initial) {
        begin();
        queueMicrotask(() => camera.dispatchEvent(new Event('change', { bubbles:true })));
    }
    window.setInterval(refreshCatalog, 30000);
    document.addEventListener('visibilitychange', refreshCatalog);
    return { applied, failed, pending:() => pending, refreshCatalog, reset };
};
"""
