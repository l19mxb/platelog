"""Camera-scoped REGSTAT displays; no camera credentials or archive reads."""

from contextlib import closing
from html import escape
import json
import re
import time
from urllib.parse import quote
from uuid import uuid4

from .admin_ui import field, help_tip
from .audible import CHIME_FACTORY_JS, effective_settings as effective_sounds
from .directory import details as directory_details
from .store import PACKET_ORDER, SETTLE_MS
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
        saved_sound = db.execute("SELECT value FROM settings WHERE name='audible_alerts'").fetchone()
        try:
            sound_value = json.loads(saved_sound[0]) if saved_sound else None
            sound_settings = effective_sounds(sound_value) if sound_value is None or isinstance(sound_value, dict) else dict.fromkeys(("registered", "unregistered", "blacklisted"), False)
        except (ValueError, TypeError):
            sound_settings = dict.fromkeys(("registered", "unregistered", "blacklisted"), False)
        result = {"camera": camera, "server_now_ms": now, "settings_revision": config["revision"],
                  "hold_seconds": config["hold_seconds"], "flash": config["flash"], "sound": config["sound"],
                  "audible_settings": sound_settings,
                  "has_registered_list": db.execute("SELECT 1 FROM vehicle_directory LIMIT 1").fetchone() is not None,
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
        from .team_vehicles import team_for_plate
        team = team_for_plate(db, recognition["plate"])
        result["state"] = "vehicle"
        result["vehicle"] = {
            "id": packet["passage_id"], "plate": recognition["plate"], "status": state,
            "label": STATUS_LABELS[state], "received_ms": packet["received_ms"],
            "name": f'Team vehicle: {team["name"]}' if team else "Shared vehicle" if person["shared_vehicle"] else person["cardholder_name"] or "Unknown",
            "psf": "" if team else psf or "—", "shared_vehicle": person["shared_vehicle"],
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
    sound = (f'<label class="enable"><input type="checkbox" name="sound" value="yes"{checkbox("sound")}>Sound alerts</label>'
             + help_tip("regstat-sound", "REGSTAT sound", "Use the same success chime, alert and blacklist whoop-whoop as PlateLog. The categories enabled in Admin → Audible alerts also apply here; Offboarded Users use the Site Unregistered alert. A kiosk browser may require an initial click on Enable sound."))
    hold = field("regstat-hold", "Show each read for (seconds)",
                 f'<input name="hold_seconds" type="number" min="5" max="300" value="{settings["hold_seconds"]}" required>',
                 "Clear the registration, Name and PSF and return to a blank dark screen after this many seconds without a fresh read. Connection faults remain visible.")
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
:root{font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#edf3fa;background:#000;color-scheme:dark}
*{box-sizing:border-box}body{margin:0}main{height:100dvh;min-height:240px;padding:clamp(6px,1vmin,16px);display:grid;grid-template-rows:auto auto minmax(0,1fr) auto;gap:clamp(6px,1vmin,12px)}
.screen-heading{min-width:0;display:flex;justify-content:space-between;align-items:center;gap:16px}.brand{font-size:clamp(.8rem,1.6vmin,1.125rem);font-weight:750}.screen-heading h1{margin:0;font-size:inherit}.camera{font-size:clamp(.75rem,1.5vmin,1rem);color:#a9b8ca;overflow-wrap:anywhere;text-align:right}
.person{min-width:0;display:grid;grid-template-columns:minmax(0,3fr) minmax(0,1fr);gap:clamp(12px,3vw,48px);text-align:center}.person p{margin:0;min-width:0;font-size:clamp(1rem,2.4vmin,1.8rem);line-height:1.15;overflow-wrap:anywhere}.person p>span:last-child{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}.person .label{display:block;color:#9cacbf;font-size:.6em;letter-spacing:.06em;margin-bottom:3px}
.regstat-box{width:100%;min-width:0;min-height:0;container-type:size;border-radius:clamp(6px,1vmin,14px);display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;background:#141b23;color:#edf3fa;padding:clamp(10px,2vmin,24px);gap:clamp(12px,3vmin,48px);border:2px solid #3b4b5e;transition:background-color .12s ease,color .12s ease;overflow:hidden}
.regstat-box.registered{background:#08783c;color:#fff;border-color:#16884b}.regstat-box.alert{background:#c51b2c;color:#fff;border-color:#e12b3d}.regstat-box.flashing{animation:red-attention 1.2s ease-in-out infinite}
.plate{font-family:ui-monospace,Consolas,monospace;font-size:min(17cqw,44cqh);font-weight:850;letter-spacing:.025em;line-height:1.05;white-space:nowrap;max-width:100%;margin:0}.plate.short{font-size:min(21cqw,46cqh)}.plate.medium{font-size:min(11.5cqw,42cqh)}.plate.long{font-size:min(7.6cqw,40cqh)}.plate.extra-long{font-size:min(4cqw,20cqh);white-space:normal;overflow-wrap:anywhere}.state{font-size:min(6.25cqw,14cqh);font-weight:800;line-height:1.12;margin:0;max-width:100%;overflow-wrap:anywhere}
.footer{min-width:0;display:flex;justify-content:center;align-items:center;gap:12px;flex-wrap:wrap;font-size:clamp(.7rem,1.4vmin,.9rem);color:#9cacbf;text-align:center}.footer button,.footer a{font:inherit;padding:6px 12px;border:1px solid #53677f;border-radius:6px;background:#162331;color:#edf3fa;text-decoration:none}.footer button:focus-visible,.footer a:focus-visible{outline:3px solid #d7e7ff;outline-offset:3px}[hidden]{display:none!important}
.idle .screen-heading,.idle .person{visibility:hidden}.idle .regstat-box{background:transparent;border-color:transparent;color:transparent;box-shadow:none}.idle .plate{visibility:hidden}.idle .state{opacity:0}.idle #connection-status,.idle #sound-status{display:none}.idle .footer{justify-content:flex-end}.fault .person{visibility:hidden}
@keyframes red-attention{0%,100%{box-shadow:inset 0 0 0 0 rgba(255,255,255,0)}50%{box-shadow:inset 0 0 0 clamp(8px,1.5vmin,20px) rgba(255,255,255,.8)}}
@media(prefers-reduced-motion:reduce){.regstat-box,.regstat-box.flashing{transition:none;animation:none}}
@media(max-height:550px){main{gap:4px;padding:6px}.brand,.camera{font-size:.7rem}.person p{font-size:.85rem}.person .label{margin-bottom:1px}.footer{font-size:.65rem}.footer button,.footer a{padding:3px 7px}.regstat-box{gap:8px}}
"""


SCRIPT = r"""
(() => {
  const cfg=JSON.parse(document.querySelector('#regstat-config').textContent);
  const kiosk=document.querySelector('#regstat-screen');
  const box=document.querySelector('#regstat-box'), plate=document.querySelector('#vehicle-registration');
  const status=document.querySelector('#registration-status'), person=document.querySelector('#person-name'), psf=document.querySelector('#person-psf');
  const connection=document.querySelector('#connection-status'), audioButton=document.querySelector('#enable-sound'), audioState=document.querySelector('#sound-status'), login=document.querySelector('#sign-in');
  let current=null, currentExpires=0, currentStableAt=0, next=null, pending=false, stopped=false, controller=null, audio=null;
  let soundSettings={registered:false,unregistered:false,blacklisted:false}, hasRegisteredList=false, audioAttempted=false;
  const playing=new Map(), heard=new Map();
  const tones=__PLATELOG_CHIME_FACTORY__((()=>audio),playing);
  const supportsAudio=Boolean(window.AudioContext||window.webkitAudioContext);
  const labels={registered:'Site Registered',unregistered:'Site Unregistered',blacklisted:'Blacklisted',offboarded:'Offboarded User'};
  function stopSounds(kind) {
    for(const [voice,voiceKind] of playing){if(kind&&voiceKind!==kind)continue;try{voice.stop();}catch{}playing.delete(voice);}
  }
  function neutral(label='Waiting for vehicle') {
    stopSounds();current=null;currentExpires=0;currentStableAt=0;
    kiosk.className='regstat-screen '+(label==='Waiting for vehicle'?'idle':'fault');
    box.className='regstat-box';plate.className='plate';plate.textContent='—';status.textContent=label;person.textContent='—';psf.textContent='—';
  }
  function anySound(){return cfg.sound&&Object.keys(soundSettings).some(kind=>soundSettings[kind]&&(hasRegisteredList||kind==='blacklisted'));}
  function syncSound() {
    const enabled=anySound();
    audioButton.hidden=!enabled||!supportsAudio||audio?.state==='running';
    audioState.textContent=!cfg.sound?'Sound off':!enabled?'Sound disabled in Admin or awaiting a vehicle list':
      !supportsAudio?'Sound unavailable in this browser':audio?.state==='running'?'Sound ready':'Sound needs an initial click';
  }
  function tone() {
    if(stopped||document.hidden||!cfg.sound||!current||audio?.state!=='running'||heard.has(current.id)||performance.now()>=currentExpires||performance.now()<currentStableAt)return;
    const kind=tones.kindForStatus(current.status);
    if(!kind||!soundSettings[kind]||(!hasRegisteredList&&kind!=='blacklisted'))return;
    try{tones.chime(kind);heard.set(current.id,true);if(heard.size>256)heard.delete(heard.keys().next().value);}
    catch{stopSounds();audioState.textContent='Sound unavailable. Check the browser audio settings.';}
  }
  async function unlockSound(){
    if(!anySound()||stopped)return;
    try{const Audio=window.AudioContext||window.webkitAudioContext;if(!Audio)return;audio ||= new Audio();await audio.resume();syncSound();tone();}
    catch{syncSound();}
  }
  audioButton.addEventListener('click',unlockSound);
  for(const event of ['pointerdown','keydown'])document.addEventListener(event,()=>{if(audio?.state!=='running')void unlockSound();});
  function apply(data) {
    if(data.camera!==cfg.camera||!Number.isFinite(data.server_now_ms)||typeof data.settings_revision!=='string'||!/^[a-f0-9]{32}$/.test(data.settings_revision)||!Number.isInteger(data.hold_seconds)||data.hold_seconds<5||data.hold_seconds>300||typeof data.flash!=='boolean'||typeof data.sound!=='boolean'||typeof data.has_registered_list!=='boolean'||!data.audible_settings||['registered','unregistered','blacklisted'].some(kind=>typeof data.audible_settings[kind]!=='boolean'))throw Error('Invalid status');
    cfg.flash=data.flash;cfg.sound=data.sound;hasRegisteredList=data.has_registered_list;
    soundSettings=Object.fromEntries(['registered','unregistered','blacklisted'].map(kind=>[kind,data.audible_settings[kind]]));
    for(const kind of ['registered','unregistered','blacklisted'])if(!cfg.sound||!soundSettings[kind]||(!hasRegisteredList&&kind!=='blacklisted'))stopSounds(kind);
    syncSound();login.hidden=true;connection.textContent='Live · monitoring '+cfg.camera;
    if(anySound()&&!audioAttempted){audioAttempted=true;void unlockSound();}
    if(!cfg.sound)audioAttempted=false;
    if(data.state==='waiting'){neutral();return;}const vehicle=data.vehicle;
    if(data.state!=='vehicle'||!vehicle||!Object.hasOwn(labels,vehicle.status)||typeof vehicle.plate!=='string'||typeof vehicle.name!=='string'||typeof vehicle.psf!=='string'||!Number.isFinite(vehicle.received_ms)||!/^[a-f0-9]{32}$/.test(vehicle.id))throw Error('Invalid vehicle');
    const remaining=data.hold_seconds*1000-(data.server_now_ms-vehicle.received_ms);if(remaining<=0||remaining>data.hold_seconds*1000){neutral();return;}
    current=vehicle;currentExpires=performance.now()+remaining;
    currentStableAt=performance.now()+Math.max(0,cfg.settle_ms-(data.server_now_ms-vehicle.received_ms));
    kiosk.className='regstat-screen vehicle';person.textContent=vehicle.name;psf.textContent=vehicle.psf;plate.textContent=vehicle.plate;status.textContent=labels[vehicle.status];
    const length=[...vehicle.plate].length;plate.className='plate '+(length<=6?'short':length<=8?'':length<=12?'medium':length<=18?'long':'extra-long');
    const red=vehicle.status!=='registered';box.className='regstat-box '+(red?'alert':'registered')+(red&&cfg.flash?' flashing':'');tone();
  }
  async function poll(){if(stopped||pending)return;clearTimeout(next);if(document.hidden){next=setTimeout(poll,1000);return;}pending=true;controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),4000);
    try{const response=await fetch(cfg.api,{cache:'no-store',credentials:'same-origin',signal:controller.signal});if(!response.ok){neutral(response.status===401||response.status===403?'Sign in required':'Screen unavailable');login.hidden=!(response.status===401||response.status===403);connection.textContent='Waiting for access to '+cfg.camera;return;}apply(await response.json());}
    catch{neutral('Connection lost');connection.textContent='Reconnecting to '+cfg.camera+'…';}finally{clearTimeout(timeout);pending=false;controller=null;if(!stopped)next=setTimeout(poll,1000);}}
  const expiry=setInterval(()=>{if(current&&performance.now()>=currentExpires)neutral();else tone();},250);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stopSounds();else if(!pending){clearTimeout(next);void poll();}});
  window.addEventListener('pagehide',()=>{stopped=true;clearTimeout(next);clearInterval(expiry);controller?.abort();stopSounds();});
  syncSound();void poll();
})();
""".replace("__PLATELOG_CHIME_FACTORY__", CHIME_FACTORY_JS)


def render_page(camera, settings):
    _camera(camera)
    config = {"camera": camera, "api": "/api/regstat/" + quote(camera, safe=""),
              "flash": settings["flash"], "sound": settings["sound"], "settle_ms": SETTLE_MS}
    encoded = json.dumps(config, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    login = "/login?next=" + quote(screen_url(camera), safe="")
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
      <meta name="robots" content="noindex,nofollow"><title>REGSTAT · {escape(camera)} | PlateLog</title>
      <link rel="stylesheet" href="/regstat.css"><script defer src="/regstat.js"></script></head>
      <body><main id="regstat-screen" class="regstat-screen idle"><header class="screen-heading"><h1 class="brand">PlateLog · REGSTAT</h1><span class="camera">Monitoring {escape(camera)}</span></header>
      <section class="person" aria-label="Vehicle details"><p><span class="label">Name</span><span id="person-name">—</span></p>
      <p><span class="label">PSF</span><span id="person-psf">—</span></p></section>
      <section id="regstat-box" class="regstat-box" role="status" aria-live="polite" aria-atomic="true">
      <p class="plate" id="vehicle-registration">—</p><p class="state" id="registration-status">Waiting for vehicle</p></section>
      <footer class="footer"><span id="connection-status">Connecting to {escape(camera)}…</span><button id="enable-sound" type="button" hidden>Enable sound</button>
      <span id="sound-status"></span><a id="sign-in" href="{escape(login)}" hidden>Sign in</a></footer></main>
      <script id="regstat-config" type="application/json">{encoded}</script></body></html>'''
