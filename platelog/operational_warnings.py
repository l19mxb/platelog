"""Summarize actionable faults for the Live header without exposing their data."""

import json
from contextlib import closing
from datetime import datetime

from .camera_health import states
from .daily_csv import report_warning
from .registered_refresh import refresh_warning

SETTING_NAMES = (
    "daily_csv_schedule", "daily_csv_status", "registered_refresh_schedule", "registered_refresh_status",
    "backup_schedule", "backup_status", "archive_schedule", "archive_status",
)
ALARM_WINDOW_MS = 3_600_000
MAX_WARNINGS = 12


def current(store, now_ms, zone, *, camera_online, login_kind, recovery_hold):
    items = []

    def add(message, section=None):
        item = {"message": message}
        if login_kind == "administrator" and section:
            item["link"] = "/admin/alarms" if section == "alarms" else f"/admin?section={section}"
        items.append(item)

    if recovery_hold:
        add("Recovery hold is active. Camera intake and scheduled jobs may be paused.", "system")
    else:
        cameras = states(store, now_ms, listener_online=camera_online)
        if not camera_online and any(state["status"] == "Listener off" and state["silence_minutes"] for state in cameras.values()):
            add("Camera intake is off. Monitored cameras cannot send events.", "axis-cameras")
        for camera, state in cameras.items():
            if state["overdue"]:
                interval = state["silence_minutes"]
                if state["contact_ms"] is None:
                    add(f"{camera} has sent no events since monitoring started.", "axis-cameras")
                else:
                    unit = "minute" if interval == 1 else "minutes"
                    add(f"{camera} has sent no events for at least {interval} {unit}.", "axis-cameras")

        with closing(store.connect()) as db:
            settings = {name: json.loads(value) for name, value in db.execute(
                "SELECT name,value FROM settings WHERE name IN (" + ",".join("?" for _ in SETTING_NAMES) + ")",
                SETTING_NAMES)}
            failed_delivery = db.execute("""SELECT 1 FROM alarm_runs WHERE result_ms>=?
                                             AND result IN ('failed','unconfirmed','partial') LIMIT 1""",
                                          (now_ms - ALARM_WINDOW_MS,)).fetchone()

        def get(name):
            return settings.get(name, {})

        now = datetime.fromtimestamp(now_ms / 1000, zone)
        if message := report_warning(get("daily_csv_schedule"), get("daily_csv_status"), zone, now):
            add(message, "csv-reports")
        if message := refresh_warning(get("registered_refresh_schedule"), get("registered_refresh_status")):
            add(message, "registered-vehicles")
        backup = get("backup_status")
        if backup.get("result") == "error":
            if backup.get("phase") == "interrupted":
                add("The last full backup was interrupted. Check Backups before retrying.", "backups")
            else:
                add("The last full backup failed. Check Backups.", "backups")
        if get("archive_schedule").get("enabled", True) and get("archive_status").get("result") == "error":
            add("The last archive failed. A scheduled backup may be waiting for it.", "archives")
        if failed_delivery:
            add("A relay or email delivery recently failed or was unconfirmed. Check Delivery Activity.", "alarms")

    if login_kind == "public" and items:
        return {"count": 1, "items": [{"message": "PlateLog needs attention. Sign in to see the warnings."}]}
    return {"count": len(items), "items": items[:MAX_WARNINGS]}


HEADER = """
<details class="live-warnings" data-live-warnings hidden>
  <summary aria-label="PlateLog warnings"><span aria-hidden="true">!</span><strong data-warning-count></strong></summary>
  <div class="warning-panel">
    <h2>PlateLog warnings</h2>
    <ul data-warning-list></ul>
  </div>
</details>"""

CSS = """
.clock-and-warnings { display:flex; align-items:center; gap:12px; min-width:0; }
.live-warnings { position:relative; color:#633800; }
.live-warnings[hidden] { display:none; }
.live-warnings summary { display:flex; gap:5px; align-items:center; cursor:pointer; list-style:none;
  box-sizing:border-box; min-height:34px; padding:4px 8px; border:1px solid #c38728;
  border-radius:6px; background:#fff2d6; font-size:.875rem; }
.live-warnings summary::-webkit-details-marker { display:none; }
.live-warnings summary > span { font-weight:800; }
.warning-panel { position:absolute; z-index:41; top:calc(100% + 6px); right:0; width:min(25rem, calc(100vw - 2rem));
  box-sizing:border-box; padding:12px 16px; color:#172a3c; background:#fff;
  border:1px solid #cbd7e1; border-radius:8px; box-shadow:0 6px 18px #16233720; }
.warning-panel h2 { margin:0 0 8px; font-size:1rem; }
.warning-panel ul { margin:0; padding-left:18px; font-size:.875rem; max-height:min(18rem,50vh); overflow:auto; }
.warning-panel li + li { margin-top:6px; }
.camera-table .camera-health-warning { color:#815000; font-weight:600; }
.camera-table .camera-health-date { white-space:nowrap; }
@media(max-width:800px) {
  .clock-and-warnings { gap:6px 10px; flex-wrap:wrap; }
  .live-warnings { position:static; }
  .plate-log-page header { position:relative; }
  .warning-panel { top:100%; left:0; right:auto; }
}
"""

JS = """
const updateLiveWarnings = (() => {
    const control = document.querySelector('[data-live-warnings]');
    if (!control) return () => {};
    const number = control.querySelector('[data-warning-count]');
    const summary = control.querySelector('summary');
    const list = control.querySelector('[data-warning-list]');
    let remote = {count: 0, items: []};
    const local = new Map();
    let pending = false;
    let rendered = '';

    function render() {
        const count = remote.count + local.size;
        const items = [...Array.from(local.values(), message => ({message})), ...remote.items];
        const signature = JSON.stringify([count, items]);
        if (signature === rendered) return;
        rendered = signature;
        control.hidden = count === 0;
        if (!count) {
            control.open = false;
            return;
        }
        number.textContent = String(count);
        summary.setAttribute('aria-label', `PlateLog warnings (${count})`);
        const rows = items.map(({message, link}) => {
            const row = document.createElement('li');
            if (link) {
                const anchor = document.createElement('a');
                anchor.href = link;
                anchor.textContent = message;
                row.append(anchor);
            } else {
                row.textContent = message;
            }
            return row;
        });
        if (remote.count > remote.items.length) {
            const row = document.createElement('li');
            row.textContent = 'More issues are available in Admin.';
            rows.push(row);
        }
        list.replaceChildren(...rows);
    }

    function setLocal(key, message = '') {
        if (message) local.set(key, message);
        else local.delete(key);
        render();
    }

    async function syncWarnings() {
        if (pending || document.hidden) return;
        pending = true;
        try {
            const response = await fetch('/register/warnings', {signal: AbortSignal.timeout(6000)});
            if (!response.ok) throw Error('Warnings unavailable');
            remote = await response.json();
            setLocal('warnings');
        } catch {
            setLocal('warnings', 'Could not refresh PlateLog warnings.');
        } finally {
            pending = false;
        }
    }

    void syncWarnings();
    window.setInterval(syncWarnings, 30000);
    document.addEventListener('visibilitychange', syncWarnings);
    return setLocal;
})();
"""
