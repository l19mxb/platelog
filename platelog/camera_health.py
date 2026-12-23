"""Keep camera contact evidence separate from capture timestamps."""

import json
from contextlib import closing

from .tester import TESTER_CAMERA

MAX_SILENCE_MINUTES = 1440
PREFIX = "camera_health:"


def load(value: str | None) -> dict:
    return json.loads(value) if value else {
        "silence_minutes": 0, "since_ms": None, "contact_ms": None, "passage_ms": None,
    }


def save(db, camera: str, state: dict) -> None:
    db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
               (PREFIX + camera, json.dumps(state)))


def configure(db, camera: str, minutes: int | None, now_ms: int, *, reenabled: bool) -> None:
    state = _read(db, camera)
    if minutes is None and not reenabled:
        return
    if minutes is not None and (type(minutes) is not int or not 0 <= minutes <= MAX_SILENCE_MINUTES):
        raise ValueError(f"Enter a camera warning interval from 0 to {MAX_SILENCE_MINUTES} minutes.")
    if reenabled or state["since_ms"] is None or (minutes is not None and minutes != state["silence_minutes"]):
        state["since_ms"] = now_ms
    if minutes is not None:
        state["silence_minutes"] = minutes
    save(db, camera, state)


def _read(db, camera: str) -> dict:
    row = db.execute("SELECT value FROM settings WHERE name=?", (PREFIX + camera,)).fetchone()
    state = load(row[0] if row else None)
    if state["contact_ms"] is None:
        # The pre-upgrade database has a per-camera hot packet index. Do not
        # scan the cold archive to initialize monitoring on a busy server.
        latest = db.execute("""SELECT received_ms FROM packets
                               WHERE camera=? ORDER BY received_ms DESC,id DESC LIMIT 1""", (camera,)).fetchone()
        if latest:
            state["contact_ms"] = latest[0]
            first_packet = db.execute("""SELECT current.received_ms FROM packets current
                                         WHERE current.camera=? AND current.rowid=(
                                             SELECT MIN(first.rowid) FROM packets first WHERE first.passage_id=current.passage_id)
                                         ORDER BY current.received_ms DESC,current.id DESC LIMIT 1""", (camera,)).fetchone()
            state["passage_ms"] = first_packet[0] if first_packet else None
    return state


def received(db, camera: str, now_ms: int, *, new_passage: bool) -> None:
    state = _read(db, camera)
    state["contact_ms"] = now_ms
    if new_passage:
        state["passage_ms"] = now_ms
    save(db, camera, state)


def states(store, now_ms: int, *, listener_online: bool) -> dict:
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        cameras = db.execute("SELECT id,mode FROM camera_settings WHERE id!=? ORDER BY id", (TESTER_CAMERA,)).fetchall()
        result = {}
        for camera, mode in cameras:
            state = _read(db, camera)
            minutes = state["silence_minutes"]
            reference = max(state["contact_ms"] or 0, state["since_ms"] or 0)
            overdue = bool(mode != "disabled" and listener_online and minutes and reference
                           and now_ms - reference >= minutes * 60_000)
            state["overdue"] = overdue
            state["status"] = (
                "Disabled" if mode == "disabled" else
                "Listener off" if not listener_online else
                "No recent events" if overdue else
                "Waiting for first event" if state["contact_ms"] is None else
                "Waiting for a new event" if minutes and state["contact_ms"] < reference else
                "Receiving events" if minutes else "Silence warning off"
            )
            result[camera] = state
    return result
