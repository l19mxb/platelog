"""Camera-scoped REGSTAT displays; no camera credentials or archive reads."""

from contextlib import closing
from html import escape
import json
import re
import time
from urllib.parse import quote
from uuid import uuid4

from .admin_ui import field, help_tip
from .directory import details as directory_details
from .store import PACKET_ORDER
from .tester import TESTER_CAMERA


CAMERA_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
DEFAULT_SETTINGS = {"enabled": False, "require_login": False, "flash": False,
                    "sound": False, "hold_seconds": 30, "revision": ""}
STATUS_LABELS = {"registered": "Site Registered", "unregistered": "Site Unregistered",
                 "blacklisted": "Blacklisted", "offboarded": "Offboarded User"}
NO_STORE_HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache",
                    "X-Content-Type-Options": "nosniff"}


class RegstatUnavailable(ValueError):
    """No enabled kiosk is available for this exact configured camera."""


class RegstatChanged(ValueError):
    """Another administrator changed this camera's kiosk settings."""


def _camera(camera):
    if not isinstance(camera, str) or not CAMERA_PATTERN.fullmatch(camera):
        raise RegstatUnavailable("Choose a configured camera for REGSTAT.")
    return camera


def setting_key(camera):
    return "regstat:" + _camera(camera)


def screen_url(camera):
    return "/REGSTAT/" + quote(_camera(camera), safe="")


def _decode(raw):
    if not raw:
        return DEFAULT_SETTINGS.copy()
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            return DEFAULT_SETTINGS.copy()
        if any(type(value.get(key)) is not bool for key in ("enabled", "require_login", "flash", "sound")):
            return DEFAULT_SETTINGS.copy()
        if type(value.get("hold_seconds")) is not int or not 5 <= value["hold_seconds"] <= 300:
            return DEFAULT_SETTINGS.copy()
        if not isinstance(value.get("revision"), str) or not re.fullmatch(r"[a-f0-9]{32}", value["revision"]):
            return DEFAULT_SETTINGS.copy()
        return {key: value[key] for key in DEFAULT_SETTINGS}
    except (ValueError, TypeError):
        return DEFAULT_SETTINGS.copy()


def _settings(db, camera):
    row = db.execute("SELECT value FROM settings WHERE name=?", (setting_key(camera),)).fetchone()
    return _decode(row[0] if row else None)


def _source_available(db, camera):
    if camera == TESTER_CAMERA:
        row = db.execute("SELECT value FROM settings WHERE name='tester_enabled'").fetchone()
        if row is not None:
            return row[0] == "true"
        return db.execute("SELECT 1 FROM settings WHERE name='production_initialized'").fetchone() is None
    row = db.execute("SELECT mode FROM camera_settings WHERE id=?", (camera,)).fetchone()
    return bool(row and row["mode"] in {"basic", "none"})


def load_settings(store, camera):
    """Admin-readable settings; absent or invalid saved settings disable the kiosk."""
    _camera(camera)
    with closing(store.connect()) as db:
        return _settings(db, camera)


def save_settings(store, camera, *, enabled, require_login, flash, sound, hold_seconds,
                  expected_revision=None, expected_source_revision=None):
    """Save one configured camera's kiosk settings within one audited transaction."""
    _camera(camera)
    flags = {"enabled": enabled, "require_login": require_login, "flash": flash, "sound": sound}
    if any(type(value) is not bool for value in flags.values()):
        raise ValueError("Choose whether REGSTAT, sign-in, flashing and sound are enabled.")
    if type(hold_seconds) is not int or not 5 <= hold_seconds <= 300:
        raise ValueError("Show each read for between 5 and 300 seconds.")
    if expected_revision is not None and not isinstance(expected_revision, str):
        raise RegstatChanged("Reload the camera settings before saving REGSTAT.")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if camera != TESTER_CAMERA and not db.execute("SELECT 1 FROM camera_settings WHERE id=?", (camera,)).fetchone():
            raise RegstatUnavailable("Save the camera before configuring its REGSTAT screen.")
        if camera != TESTER_CAMERA and expected_source_revision is not None:
            source_revision = db.execute("SELECT value FROM settings WHERE name=?", ("camera_revision:" + camera,)).fetchone()
            if not isinstance(expected_source_revision, str) or expected_source_revision != (source_revision[0] if source_revision else ""):
                raise RegstatChanged("This camera changed. Reload its settings before saving REGSTAT.")
        current = _settings(db, camera)
        if expected_revision is not None and expected_revision != current["revision"]:
            raise RegstatChanged("REGSTAT settings changed. Reload the camera and try again.")
        value = {**flags, "hold_seconds": hold_seconds}
        if all(current[key] == val for key, val in value.items()):
            return current
        value["revision"] = uuid4().hex
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   (setting_key(camera), json.dumps(value, sort_keys=True)))
        store._audit(db, f"REGSTAT for camera {camera} {'enabled' if enabled else 'disabled'}; "
                        f"sign-in {'required' if require_login else 'optional'}")
        return value


def available_settings(store, camera):
    """Return kiosk policy only for an enabled kiosk and an available camera."""
    try:
        _camera(camera)
    except RegstatUnavailable:
        return None
    with closing(store.connect()) as db:
        config = _settings(db, camera)
        return config if config["enabled"] and _source_available(db, camera) else None


def latest_status(store, camera, *, now_ms=None, expected_revision=None):
    """Return only this camera's fresh latest recognition and limited person text.

    Callers enforce the independent require_login policy before calling this.
    Passing the policy revision prevents a concurrent Admin change from relaxing
    that authorization decision. All reads use one SQLite snapshot. The bounded
    camera/receipt index prevents a quiet camera scanning the global history.
    """
    _camera(camera)
    now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if type(now) is not int or now < 0:
        raise ValueError("Use a valid server time for REGSTAT.")
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        config = _settings(db, camera)
        if (not config["enabled"] or not _source_available(db, camera)
                or expected_revision is not None and expected_revision != config["revision"]):
            raise RegstatUnavailable("This REGSTAT screen is unavailable. Check its camera settings.")
        result = {"camera": camera, "server_now_ms": now, "settings_revision": config["revision"],
                  "hold_seconds": config["hold_seconds"], "flash": config["flash"], "sound": config["sound"],
                  "state": "waiting", "vehicle": None}
        packet = db.execute("""SELECT passage_id,received_ms FROM packets INDEXED BY regstat_camera_receipt
                               WHERE camera=? AND received_ms>? AND received_ms<=?
                               ORDER BY received_ms DESC,id DESC LIMIT 1""",
                            (camera, now - config["hold_seconds"] * 1000, now)).fetchone()
        if packet is None:
            return result
        recognition = db.execute(f"SELECT plate,plate_key FROM packets WHERE passage_id=? ORDER BY {PACKET_ORDER} LIMIT 1",
                                 (packet["passage_id"],)).fetchone()
        if recognition is None:
            return result
        key = recognition["plate_key"]
        blacklisted = db.execute("SELECT 1 FROM blacklisted_plates WHERE plate_key=? AND enabled=1", (key,)).fetchone()
        if not blacklisted and db.execute("SELECT 1 FROM ignored_plates WHERE plate_key=? AND enabled=1", (key,)).fetchone():
            # An ignored latest read clears the screen; do not revive the older
            # vehicle's green panel while a different read is at the camera.
            return result
        person = directory_details(db, key)
        state = "blacklisted" if blacklisted else person["site_status"]
        psfs = list(dict.fromkeys(item["psf"] for item in person["cardholders"] if item["psf"]))
        psf = "; ".join(psfs[:3]) + (f" (+{len(psfs) - 3} more)" if len(psfs) > 3 else "")
        result["state"] = "vehicle"
        result["vehicle"] = {
            "id": packet["passage_id"], "plate": recognition["plate"], "status": state,
            "label": STATUS_LABELS[state], "received_ms": packet["received_ms"],
            "name": "Shared vehicle" if person["shared_vehicle"] else person["cardholder_name"] or "Unknown",
            "psf": psf or "—", "shared_vehicle": person["shared_vehicle"],
        }
        return result


def admin_controls(camera, csrf, settings, *, source_revision=""):
    """A separate form: its controls must never join the camera credential form."""
    _camera(camera)
    checkbox = lambda name: " checked" if settings[name] else ""
    link = screen_url(camera)
    enabled = (f'<label class="enable"><input type="checkbox" name="enabled" value="yes"{checkbox("enabled")}>Enable REGSTAT</label>'
               + help_tip("regstat-enabled", "REGSTAT", "Show only this camera’s latest read on a large gatehouse display. Green means Site Registered; red identifies Site Unregistered, Blacklisted or Offboarded User. Disabled cameras cannot show a live screen."))
    login = (f'<label class="enable"><input type="checkbox" name="require_login" value="yes"{checkbox("require_login")}>Require sign-in for this screen</label>'
             + help_tip("regstat-login", "REGSTAT sign-in", "This screen has its own sign-in choice. When off, anyone who can reach this URL can view the camera’s latest registration, Name and PSF. It does not open Admin or change Plate log sign-in."))
    flash = f'<label class="enable"><input type="checkbox" name="flash" value="yes"{checkbox("flash")}>Flash red alerts</label>'
    sound = (f'<label class="enable"><input type="checkbox" name="sound" value="yes"{checkbox("sound")}>Sound red alerts</label>'
             + help_tip("regstat-sound", "REGSTAT sound", "Play one short alert for each new red-status vehicle. A kiosk browser may require an initial click on Enable sound. The operator does not need to refresh for new reads."))
    hold = field("regstat-hold", "Show each read for (seconds)",
                 f'<input name="hold_seconds" type="number" min="5" max="300" value="{settings["hold_seconds"]}" required>',
                 "Return to a neutral waiting screen after this many seconds without a fresh read. This prevents a previous vehicle’s green status staying on screen.")
    endpoint = (f'<a href="{escape(link)}" target="_blank" rel="noopener">Open REGSTAT for {escape(camera)}</a>'
                if settings["enabled"] else '<span class="muted">Enable and save to open this camera’s REGSTAT link.</span>')
    return f'''<section id="regstat-settings"><h3>REGSTAT kiosk</h3>
        <p>A dedicated full-screen registration status display for this camera.</p>
        <form class="form-grid" method="post" action="/admin/regstat">
        <input type="hidden" name="csrf" value="{escape(csrf)}"><input type="hidden" name="camera" value="{escape(camera)}">
        <input type="hidden" name="camera_revision" value="{escape(source_revision)}">
        <input type="hidden" name="revision" value="{escape(settings["revision"])}">
        <div class="field field-wide">{enabled}</div><div class="field field-wide">{login}</div>
        <div class="field">{flash}</div><div class="field">{sound}</div>{hold}
        <div class="form-actions"><button type="submit">Save REGSTAT settings</button>{endpoint}</div></form></section>'''


CSS = """
:root{font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#172638;background:#edf2f6;color-scheme:light}
*{box-sizing:border-box}body{margin:0;min-height:100dvh}main{min-height:100dvh;padding:clamp(14px,2vw,32px);display:flex;flex-direction:column;align-items:center;gap:clamp(12px,2vh,24px)}
.screen-heading{width:min(100%,80rem);display:flex;justify-content:space-between;align-items:center;gap:16px}.brand{font-size:clamp(1rem,2vw,1.5rem);font-weight:750}.camera{font-size:clamp(.9rem,1.7vw,1.25rem);color:#42566b;overflow-wrap:anywhere;text-align:right}
.person{width:min(100%,80rem);display:flex;justify-content:center;gap:clamp(22px,5vw,80px);text-align:center;flex-wrap:wrap}.person p{margin:0;max-width:100%;font-size:clamp(1rem,2vw,1.65rem);overflow-wrap:anywhere}.person .label{display:block;color:#52657a;font-size:.8em;margin-bottom:4px}
.regstat-box{width:min(100%,calc(100dvh - 17rem),80rem);aspect-ratio:1;container-type:inline-size;border-radius:clamp(12px,2vw,28px);display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;background:#dce5ed;color:#203448;padding:clamp(12px,3vw,40px);gap:clamp(12px,3vh,40px);border:2px solid #c0cedb;transition:background-color .15s ease,color .15s ease}
.regstat-box.registered{background:#086c38;color:#fff;border-color:#07572e}.regstat-box.alert{background:#b51e28;color:#fff;border-color:#8b1720}.regstat-box.flashing{animation:red-attention 2s ease-in-out infinite}.plate{font-family:ui-monospace,Consolas,monospace;font-size:clamp(1.25rem,16cqw,11.5rem);font-weight:800;letter-spacing:.035em;line-height:1.12;white-space:nowrap;max-width:100%;margin:0}.plate.short{font-size:clamp(1.25rem,20cqw,13rem)}.plate.medium{font-size:clamp(1rem,10.5cqw,8rem)}.plate.long{font-size:clamp(.8rem,7cqw,6rem)}.plate.extra-long{font-size:clamp(.6rem,3cqw,2rem);white-space:normal;overflow-wrap:anywhere}.state{font-size:clamp(1rem,6cqw,3rem);font-weight:700;line-height:1.25;margin:0;overflow-wrap:anywhere}.footer{width:min(100%,80rem);display:flex;justify-content:center;align-items:center;gap:12px;flex-wrap:wrap;font-size:.95rem;color:#42566b;text-align:center}.footer button,.footer a{font:inherit;padding:10px 16px;border:1px solid #8196aa;border-radius:6px;background:white;color:#174b71;text-decoration:none}.footer a[hidden],button[hidden],[hidden]{display:none!important}.screen-heading h1{margin:0;font-size:inherit}
@keyframes red-attention{0%,100%{box-shadow:0 0 0 0 rgba(181,30,40,.05)}50%{box-shadow:0 0 0 12px rgba(181,30,40,.3)}}
@media(prefers-reduced-motion:reduce){.regstat-box,.regstat-box.flashing{transition:none;animation:none}}
@media(max-height:550px){main{gap:8px;padding:10px}.regstat-box{width:min(100%,calc(100dvh - 10rem))}.person p{font-size:1rem}.footer{font-size:.8rem}.footer button,.footer a{padding:6px 12px}}
"""


SCRIPT = r"""
(() => {
  const cfg=JSON.parse(document.querySelector('#regstat-config').textContent);
  const box=document.querySelector('#regstat-box'), plate=document.querySelector('#vehicle-registration');
  const status=document.querySelector('#registration-status'), person=document.querySelector('#person-name'), psf=document.querySelector('#person-psf');
  const connection=document.querySelector('#connection-status'), audioButton=document.querySelector('#enable-sound'), audioState=document.querySelector('#sound-status'), login=document.querySelector('#sign-in');
  let current=null, currentExpires=0, next=null, pending=false, stopped=false, controller=null, audio=null, sounded=null;
  const supportsAudio=Boolean(window.AudioContext||window.webkitAudioContext);
  const labels={registered:'Site Registered',unregistered:'Site Unregistered',blacklisted:'Blacklisted',offboarded:'Offboarded User'};
  function neutral(label='Waiting for vehicle') { current=null; currentExpires=0; box.className='regstat-box';plate.className='plate';plate.textContent='—';status.textContent=label;person.textContent='—';psf.textContent='—'; }
  function syncSound() { audioButton.hidden=!cfg.sound || !supportsAudio || audio?.state==='running';audioState.textContent=cfg.sound ? (!supportsAudio?'Sound unavailable in this browser':audio?.state==='running'?'Sound ready':'Sound needs an initial click') : 'Sound off'; }
  function tone() { if(!cfg.sound || !current || current.status==='registered' || audio?.state!=='running' || sounded===current.id)return;
    sounded=current.id;for(const offset of [0,.22]){const oscillator=audio.createOscillator(),gain=audio.createGain(),at=audio.currentTime+offset;oscillator.type='sine';oscillator.frequency.setValueAtTime(880,at);oscillator.frequency.exponentialRampToValueAtTime(660,at+.15);gain.gain.setValueAtTime(.001,at);gain.gain.exponentialRampToValueAtTime(.2,at+.012);gain.gain.exponentialRampToValueAtTime(.001,at+.18);oscillator.connect(gain);gain.connect(audio.destination);oscillator.start(at);oscillator.stop(at+.19);}}
  async function unlockSound(){if(!cfg.sound)return;try{const Audio=window.AudioContext||window.webkitAudioContext;if(!Audio)return;audio ||= new Audio();await audio.resume();syncSound();tone();}catch{syncSound();}}
  audioButton.addEventListener('click',unlockSound);document.addEventListener('pointerdown',()=>{if(cfg.sound&&audio?.state!=='running')void unlockSound();});
  function apply(data) { if(data.camera!==cfg.camera || !Number.isFinite(data.server_now_ms) || typeof data.settings_revision!=='string' || !/^[a-f0-9]{32}$/.test(data.settings_revision) || !Number.isInteger(data.hold_seconds) || data.hold_seconds<5 || data.hold_seconds>300 || typeof data.flash!=='boolean' || typeof data.sound!=='boolean')throw Error('Invalid status');
    cfg.flash=data.flash;cfg.sound=data.sound;syncSound();login.hidden=true;connection.textContent='Live · monitoring '+cfg.camera;
    if(data.state==='waiting'){neutral();return;}const vehicle=data.vehicle;
    if(data.state!=='vehicle'||!vehicle||!Object.hasOwn(labels,vehicle.status)||typeof vehicle.plate!=='string'||typeof vehicle.name!=='string'||typeof vehicle.psf!=='string'||!Number.isFinite(vehicle.received_ms)||!/^[a-f0-9]{32}$/.test(vehicle.id))throw Error('Invalid vehicle');
    const remaining=data.hold_seconds*1000-(data.server_now_ms-vehicle.received_ms);if(remaining<=0||remaining>data.hold_seconds*1000){neutral();return;}
    current=vehicle;currentExpires=performance.now()+remaining;person.textContent=vehicle.name;psf.textContent=vehicle.psf;plate.textContent=vehicle.plate;status.textContent=labels[vehicle.status];
    const length=[...vehicle.plate].length;plate.className='plate '+(length<=6?'short':length<=8?'':length<=12?'medium':length<=18?'long':'extra-long');
    const red=vehicle.status!=='registered';box.className='regstat-box '+(red?'alert':'registered')+(red&&cfg.flash?' flashing':'');tone();
  }
  async function poll(){if(stopped||pending)return;clearTimeout(next);if(document.hidden){next=setTimeout(poll,1000);return;}pending=true;controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),4000);
    try{const response=await fetch(cfg.api,{cache:'no-store',credentials:'same-origin',signal:controller.signal});if(!response.ok){neutral(response.status===401||response.status===403?'Sign in required':'Screen unavailable');login.hidden=!(response.status===401||response.status===403);connection.textContent='Waiting for access to '+cfg.camera;return;}apply(await response.json());}
    catch{neutral('Connection lost');connection.textContent='Reconnecting to '+cfg.camera+'…';}finally{clearTimeout(timeout);pending=false;controller=null;if(!stopped)next=setTimeout(poll,1000);}}
  const expiry=setInterval(()=>{if(current&&performance.now()>=currentExpires)neutral();},250);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!pending){clearTimeout(next);void poll();}});
  window.addEventListener('pagehide',()=>{stopped=true;clearTimeout(next);clearInterval(expiry);controller?.abort();});
  syncSound();if(cfg.sound)void unlockSound();void poll();
})();
"""


def render_page(camera, settings):
    _camera(camera)
    config = {"camera": camera, "api": "/api/regstat/" + quote(camera, safe=""),
              "flash": settings["flash"], "sound": settings["sound"]}
    encoded = json.dumps(config, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    login = "/login?next=" + quote(screen_url(camera), safe="")
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
      <meta name="robots" content="noindex,nofollow"><title>REGSTAT · {escape(camera)} | PlateLog</title>
      <link rel="stylesheet" href="/regstat.css"><script defer src="/regstat.js"></script></head>
      <body><main><header class="screen-heading"><h1 class="brand">PlateLog · REGSTAT</h1><span class="camera">Monitoring {escape(camera)}</span></header>
      <section class="person" aria-label="Vehicle details"><p><span class="label">Name</span><span id="person-name">—</span></p>
      <p><span class="label">PSF</span><span id="person-psf">—</span></p></section>
      <section id="regstat-box" class="regstat-box" role="status" aria-live="polite" aria-atomic="true">
      <p class="plate" id="vehicle-registration">—</p><p class="state" id="registration-status">Waiting for vehicle</p></section>
      <footer class="footer"><span id="connection-status">Connecting to {escape(camera)}…</span><button id="enable-sound" type="button" hidden>Enable sound</button>
      <span id="sound-status"></span><a id="sign-in" href="{escape(login)}" hidden>Sign in</a></footer></main>
      <script id="regstat-config" type="application/json">{encoded}</script></body></html>'''
