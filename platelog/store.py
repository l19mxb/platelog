"""Store camera packets and their evidence in one SQLite transaction."""

import hashlib
import json
import os
import re
import stat
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .alarms import ALARM_TRIGGERS, ALL_CAMERAS, MAX_LIVE_AGE_MS, MAX_LIVE_FUTURE_MS, SETTLE_MS, AlarmRule
from .audible import effective_settings as effective_sounds
from .axis import Event, plate_key
from .blacklist import BlacklistChanged, MAX_ENTRIES as BLACKLIST_LIMIT, validate_entry
from .camera_filters import CAMERA_MATCH_SQL, camera_match_args
from .ignored import IgnoredChanged, MAX_ENTRIES as IGNORED_LIMIT, validate_entry as validate_ignored_entry
from .email_alerts import DEFAULT_SMTP, DEFAULT_SUBJECT, parse_smtp_settings, smtp_ready
from .diagnostics import record_event
from .vehicle_import import PlateImport
from .vehicle_observations import packet_view
from .directory import (SCHEMA as DIRECTORY_SCHEMA, STATUS_LABELS, REGISTRATION_FILTER_LABELS,
                        REGISTRATION_FILTER_ERROR, RegistrationChanged,
                        changes as directory_changes, details as directory_details, status_sql,
                        status_for_key_sql, registered_sql, has_directory, ensure_initial_authorisation)
from .tester import TESTER_CAMERA, TesterDisabledError, tester_credentials
from . import archives, camera_health, post_accounts, team_vehicles

TRACK_WINDOW_MS = 60_000
DEFAULT_RETENTION = {"enabled": True, "passage_days": 360, "photo_days": 90}
LEGACY_RETENTION = {**DEFAULT_RETENTION, "enabled": False}
IMPORT_HISTORY_LIMIT = 30
DEFAULT_HISTORY_DAYS = 30


class CameraUnavailableError(ValueError):
    """The authenticated source was removed, disabled or changed before save."""


class CameraChangedError(ValueError):
    """The camera changed after an administrator opened its confirmation."""


ALARM_RULE_SCHEMA = f"""CREATE TABLE IF NOT EXISTS alarm_rules (
    camera TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('off', 'log', 'live')),
    plate_status TEXT NOT NULL CHECK (plate_status IN ('registered', 'unregistered', 'offboarded', 'blacklisted')),
    module TEXT NOT NULL,
    virtual_input INTEGER NOT NULL,
    pulse_seconds INTEGER NOT NULL,
    username TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    revision TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'vapix',
    email_recipients TEXT NOT NULL DEFAULT '',
    email_subject TEXT NOT NULL DEFAULT '{DEFAULT_SUBJECT}',
    pulse_kind TEXT NOT NULL DEFAULT 'virtual' CHECK (pulse_kind IN ('virtual', 'output')),
    include_tester INTEGER NOT NULL DEFAULT 0 CHECK (include_tester IN (0,1))
)"""

SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO settings (name, value)
    SELECT 'retention', '{json.dumps(DEFAULT_RETENTION)}'
    WHERE NOT EXISTS (SELECT 1 FROM sqlite_schema WHERE type='table' AND name='passages');
CREATE TABLE IF NOT EXISTS passages (
    id TEXT PRIMARY KEY,
    camera TEXT NOT NULL,
    profile TEXT NOT NULL,
    area TEXT NOT NULL,
    runtime_id TEXT NOT NULL,
    first_ms INTEGER NOT NULL,
    last_ms INTEGER NOT NULL,
    has_new INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0,
    closing_counter INTEGER,
    review INTEGER NOT NULL DEFAULT 0,
    history_plate_key TEXT NOT NULL DEFAULT '',
    registered_at_read INTEGER,
    registration_generation INTEGER
);
CREATE INDEX IF NOT EXISTS passage_track ON passages(camera, profile, area, runtime_id, first_ms);
CREATE INDEX IF NOT EXISTS passage_order ON passages(first_ms DESC, id DESC);
CREATE TABLE IF NOT EXISTS packets (
    id TEXT PRIMARY KEY,
    passage_id TEXT NOT NULL REFERENCES passages(id),
    camera TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    capture_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    counter INTEGER,
    plate TEXT NOT NULL,
    plate_key TEXT NOT NULL,
    direction TEXT NOT NULL,
    state TEXT NOT NULL,
    metadata TEXT NOT NULL,
    UNIQUE(camera, fingerprint)
);
CREATE INDEX IF NOT EXISTS packet_passage ON packets(passage_id, capture_ms DESC, counter DESC);
CREATE INDEX IF NOT EXISTS packet_plate ON packets(plate_key);
CREATE INDEX IF NOT EXISTS regstat_camera_receipt ON packets(camera, received_ms DESC, id DESC);
CREATE TABLE IF NOT EXISTS images (
    id TEXT PRIMARY KEY,
    packet_id TEXT NOT NULL REFERENCES packets(id),
    position INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    byte_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS image_packet ON images(packet_id, position);
CREATE TABLE IF NOT EXISTS camera_settings (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('disabled', 'none', 'basic')),
    username TEXT NOT NULL,
    verifier TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY,
    at_ms INTEGER NOT NULL,
    activity TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS expired_photos (passage_id TEXT PRIMARY KEY REFERENCES passages(id));
CREATE TABLE IF NOT EXISTS registered_plates (plate_key TEXT PRIMARY KEY, plate TEXT NOT NULL);
{DIRECTORY_SCHEMA}
CREATE TABLE IF NOT EXISTS blacklisted_plates (
    id TEXT PRIMARY KEY,
    plate_key TEXT NOT NULL UNIQUE,
    plate TEXT NOT NULL,
    reason TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ignored_plates (
    id TEXT PRIMARY KEY,
    plate_key TEXT NOT NULL UNIQUE,
    plate TEXT NOT NULL,
    reason TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registration_membership (
    plate_key TEXT NOT NULL,
    added_generation INTEGER NOT NULL,
    removed_generation INTEGER,
    PRIMARY KEY (plate_key, added_generation)
);
CREATE UNIQUE INDEX IF NOT EXISTS registration_active ON registration_membership(plate_key)
    WHERE removed_generation IS NULL;
CREATE INDEX IF NOT EXISTS registration_closed ON registration_membership(removed_generation)
    WHERE removed_generation IS NOT NULL;
CREATE TABLE IF NOT EXISTS registration_import_runs (
    id TEXT PRIMARY KEY,
    at_ms INTEGER NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    summary TEXT NOT NULL,
    error TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registration_import_rows (
    run_id TEXT NOT NULL REFERENCES registration_import_runs(id) ON DELETE CASCADE,
    source_row INTEGER NOT NULL,
    vehicle TEXT NOT NULL,
    PRIMARY KEY (run_id, source_row)
);
CREATE TABLE IF NOT EXISTS registration_import_skips (
    run_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    source_row INTEGER NOT NULL,
    entry_number INTEGER NOT NULL,
    entry TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, position),
    FOREIGN KEY (run_id, source_row) REFERENCES registration_import_rows(run_id, source_row) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS registration_import_duplicates (
    run_id TEXT NOT NULL REFERENCES registration_import_runs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    plate_key TEXT NOT NULL,
    plate TEXT NOT NULL,
    source_row INTEGER NOT NULL,
    entry_number INTEGER NOT NULL,
    name TEXT NOT NULL,
    psf TEXT NOT NULL,
    authorised INTEGER CHECK (authorised IN (0,1)),
    PRIMARY KEY (run_id, position)
);
CREATE INDEX IF NOT EXISTS import_duplicate_order ON registration_import_duplicates(run_id,plate_key,position);
{ALARM_RULE_SCHEMA};
CREATE TABLE IF NOT EXISTS alarm_runs (
    passage_id TEXT PRIMARY KEY REFERENCES passages(id) ON DELETE CASCADE,
    camera TEXT NOT NULL REFERENCES alarm_rules(camera),
    revision TEXT NOT NULL,
    due_ms INTEGER NOT NULL,
    plate TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT 'pending',
    result_ms INTEGER,
    detail TEXT NOT NULL DEFAULT '',
    deliveries TEXT NOT NULL DEFAULT '{{}}'
);
CREATE INDEX IF NOT EXISTS alarm_pending ON alarm_runs(due_ms) WHERE result='pending';
CREATE INDEX IF NOT EXISTS alarm_activity ON alarm_runs(result_ms DESC) WHERE result_ms IS NOT NULL;
COMMIT;
"""

PACKET_ORDER = "capture_ms DESC, counter DESC, received_ms DESC, rowid DESC"


def blacklisted_sql(key: str) -> str:
    """SQL for a trusted internal plate expression, never user-supplied SQL."""
    return f"EXISTS(SELECT 1 FROM blacklisted_plates active_blacklist WHERE active_blacklist.plate_key={key} AND active_blacklist.enabled=1)"


def ignored_sql(key: str) -> str:
    """Current exact Ignore match; an enabled blacklist always takes priority."""
    return (f"(EXISTS(SELECT 1 FROM ignored_plates active_ignore WHERE active_ignore.plate_key={key} "
            f"AND active_ignore.enabled=1) AND NOT {blacklisted_sql(key)})")


PASSAGE_MATCH = f"""FROM passages p WHERE p.first_ms BETWEEN ? AND ?
    AND {CAMERA_MATCH_SQL} AND (?='' OR EXISTS (
        SELECT 1 FROM packets r WHERE r.passage_id=p.id
        AND (r.plate_key=? OR (? AND instr(r.plate_key,?)>0))))
    AND (?='' OR ?={status_for_key_sql('p.history_plate_key')}
        OR (?='blacklisted' AND {blacklisted_sql('p.history_plate_key')}))
    AND (? OR NOT {ignored_sql('p.history_plate_key')})"""


def passage_match_args(plate: str, camera: str, partial_plate: bool, start_ms: int | None, end_ms: int | None,
                       registration: str = "", include_ignored: bool = False):
    if registration not in REGISTRATION_FILTER_LABELS:
        raise ValueError(REGISTRATION_FILTER_ERROR)
    if type(include_ignored) is not bool:
        raise ValueError("Choose whether to include ignored reads.")
    key = plate_key(plate)
    if plate and not key:
        return None
    return (start_ms if start_ms is not None else 0, end_ms - 1 if end_ms is not None else 253402300799999,
            *camera_match_args(camera), key, key, partial_plate, key, registration, registration, registration, include_ignored)
DEFAULT_REGISTER_ACCESS = {"required": False, "verifier": "", "revision": ""}


def vehicle_details(packets: list[sqlite3.Row]) -> dict[str, str | None]:
    details: dict[str, str | None] = dict.fromkeys(("make", "model", "colour"))
    for packet in packets:
        vehicle = json.loads(packet["metadata"]).get("vehicle_info")
        if not isinstance(vehicle, dict):
            continue
        values = {key.lower(): value for key, value in vehicle.items()}
        for field, keys in (("make", ("make",)), ("model", ("model",)), ("colour", ("colour", "color"))):
            if details[field] is not None:
                continue
            for key in keys:
                value = values.get(key)
                if isinstance(value, str):
                    value = " ".join(value.split())[:80]
                    if value and value.casefold() not in {"unknown", "none", "n/a", "-"}:
                        details[field] = value.capitalize() if field == "colour" and value.isupper() else value
                        break
        if all(details.values()):
            break
    return details


class Store:
    def __init__(self, directory: Path):
        self.images = directory / "images"
        self.images.mkdir(parents=True, exist_ok=True)
        self.database = directory / "platelog.sqlite3"
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            # A wildcard is a rule scope, not a camera credential. Rebuild the
            # legacy parent table atomically; check every retained FK before commit.
            # Normal connections always enforce foreign keys.
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("BEGIN IMMEDIATE")
            columns = {column["name"] for column in db.execute("PRAGMA table_info(alarm_rules)")}
            if "include_tester" not in columns:
                db.execute("ALTER TABLE alarm_rules ADD COLUMN include_tester INTEGER NOT NULL DEFAULT 0 CHECK (include_tester IN (0,1))")
            if "pulse_kind" not in columns:
                db.execute("ALTER TABLE alarm_rules ADD COLUMN pulse_kind TEXT NOT NULL DEFAULT 'virtual' CHECK (pulse_kind IN ('virtual','output'))")
            if "plate_status" not in columns:
                db.execute("""ALTER TABLE alarm_rules ADD COLUMN plate_status TEXT NOT NULL DEFAULT 'unregistered'
                              CHECK (plate_status IN ('registered', 'unregistered'))""")
            if "username" not in columns:
                db.execute("ALTER TABLE alarm_rules ADD COLUMN username TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE alarm_rules ADD COLUMN secret_name TEXT NOT NULL DEFAULT ''")
                if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='alarm_devices'").fetchone():
                    db.execute("""UPDATE alarm_rules AS r SET (username, secret_name)=(
                                     SELECT d.username,d.secret_name FROM alarm_devices d WHERE d.module=r.module)
                                  WHERE EXISTS (SELECT 1 FROM alarm_devices d WHERE d.module=r.module)""")
            if "action" not in columns:
                db.execute("ALTER TABLE alarm_rules ADD COLUMN action TEXT NOT NULL DEFAULT 'vapix'")
                db.execute("ALTER TABLE alarm_rules ADD COLUMN email_recipients TEXT NOT NULL DEFAULT ''")
                db.execute(f"ALTER TABLE alarm_rules ADD COLUMN email_subject TEXT NOT NULL DEFAULT '{DEFAULT_SUBJECT}'")
            alarm_sql = db.execute("SELECT sql FROM sqlite_schema WHERE name='alarm_rules'").fetchone()[0]
            if (db.execute("PRAGMA foreign_key_list(alarm_rules)").fetchone()
                    or any(status not in alarm_sql for status in ("offboarded", "blacklisted"))):
                # Preserve rule identities and extensions while widening only the
                # accepted trigger values. Do not reuse a stray upgrade table.
                objects = db.execute("""SELECT sql FROM sqlite_schema WHERE tbl_name='alarm_rules'
                                        AND type IN ('index','trigger') AND sql IS NOT NULL
                                        ORDER BY type,name""").fetchall()
                db.execute(ALARM_RULE_SCHEMA.replace("IF NOT EXISTS ", "", 1).replace("alarm_rules (", "alarm_rules_upgrade (", 1))
                names = [row["name"] for row in db.execute("PRAGMA table_info(alarm_rules_upgrade)")]
                original_names = {row["name"] for row in db.execute("PRAGMA table_info(alarm_rules)")}
                if original_names != set(names):
                    raise ValueError("Unexpected alarm rule columns; migration was not applied.")
                columns = ",".join(names)
                db.execute(f"INSERT INTO alarm_rules_upgrade (rowid,{columns}) SELECT rowid,{columns} FROM alarm_rules")
                db.execute("DROP TABLE alarm_rules")
                db.execute("ALTER TABLE alarm_rules_upgrade RENAME TO alarm_rules")
                for item in objects:
                    db.execute(item["sql"])
            run_columns = {column["name"] for column in db.execute("PRAGMA table_info(alarm_runs)")}
            if "deliveries" not in run_columns:
                db.execute("ALTER TABLE alarm_runs ADD COLUMN deliveries TEXT NOT NULL DEFAULT '{}'")
            passage_columns = {column["name"] for column in db.execute("PRAGMA table_info(passages)")}
            if "ignore_notification_held" not in passage_columns:
                db.execute("ALTER TABLE passages ADD COLUMN ignore_notification_held INTEGER NOT NULL DEFAULT 0 CHECK (ignore_notification_held IN (0,1))")
            if "history_plate_key" not in passage_columns:
                db.execute("ALTER TABLE passages ADD COLUMN history_plate_key TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE passages ADD COLUMN registered_at_read INTEGER")
                db.execute("ALTER TABLE passages ADD COLUMN registration_generation INTEGER")
                # The identity is recoverable; the old registration status is not.
                db.execute(f"""UPDATE passages SET history_plate_key=coalesce((SELECT plate_key FROM packets
                               WHERE passage_id=passages.id ORDER BY {PACKET_ORDER} LIMIT 1), '')""")
            db.execute("""CREATE INDEX IF NOT EXISTS passage_registration_history
                          ON passages(history_plate_key, registered_at_read, first_ms)""")
            created = db.execute("INSERT OR IGNORE INTO settings VALUES ('registration_generation','1')")
            if created.rowcount:
                db.execute("INSERT INTO registration_membership SELECT plate_key,1,NULL FROM registered_plates")
            db.execute("INSERT OR IGNORE INTO vehicle_directory SELECT plate_key,plate,'registered','[]' FROM registered_plates")
            if "site_status_at_read" not in passage_columns:
                db.execute("ALTER TABLE passages ADD COLUMN site_status_at_read TEXT")
                db.execute("""UPDATE passages SET site_status_at_read=CASE registered_at_read
                              WHEN 1 THEN 'registered' WHEN 0 THEN 'unregistered' ELSE NULL END""")
            db.execute("""CREATE INDEX IF NOT EXISTS passage_site_history
                          ON passages(history_plate_key,site_status_at_read,first_ms)""")
            archives.init_schema(db)
            post_accounts.initialize_schema(db)
            team_vehicles.initialize_schema(db)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("Foreign key validation failed during schema migration.")

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def setting(self, name: str) -> str | None:
        with closing(self.connect()) as db:
            value = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
        return value[0] if value else None

    def set_setting(self, name: str, value: str, activity: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))
            self._audit(db, activity)

    def change_admin_password(self, current: str, replacement: str) -> bool:
        with closing(self.connect()) as db, db:
            changed = db.execute("UPDATE settings SET value=? WHERE name='admin_password' AND value=?",
                                 (replacement, current))
            if not changed.rowcount:
                return False
            self._audit(db, "Administrator password changed")
            return True

    def initialize_admin_password(self, verifier: str) -> None:
        with closing(self.connect()) as db, db:
            inserted = db.execute("INSERT OR IGNORE INTO settings VALUES ('admin_password', ?)", (verifier,))
            if inserted.rowcount:
                self._audit(db, "Initial administrator password enabled")

    def register_access(self) -> dict:
        saved = self.setting("register_access")
        return json.loads(saved) if saved else DEFAULT_REGISTER_ACCESS.copy()

    def initialize_production_settings(self) -> None:
        """Initialize explicit production mode without resetting prior choices."""
        # Full recovery sets include the protected pairing file even while the
        # commissioning endpoint is disabled. Never print or replace its secret.
        tester_credentials(self.database.parent)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            access = json.dumps({"required": True, "verifier": "", "revision": uuid4().hex})
            db.execute("INSERT OR IGNORE INTO settings VALUES ('register_access',?)", (access,))
            db.execute("INSERT OR IGNORE INTO settings VALUES ('tester_enabled','false')")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('production_initialized','true')")

    @staticmethod
    def _tester_enabled(db: sqlite3.Connection) -> bool:
        saved = db.execute("SELECT value FROM settings WHERE name='tester_enabled'").fetchone()
        if saved is not None:
            return saved[0] == "true"
        # Existing installations keep their prior behaviour. A marked
        # production database with a missing/invalid gate fails closed.
        return db.execute("SELECT 1 FROM settings WHERE name='production_initialized'").fetchone() is None

    def tester_enabled(self) -> bool:
        with closing(self.connect()) as db:
            return self._tester_enabled(db)

    def set_tester_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("Choose whether the commissioning Tester is enabled.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO settings VALUES ('tester_enabled',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       (json.dumps(enabled),))
            if not enabled:
                db.execute("""UPDATE alarm_runs SET result='held',result_ms=?,detail='Commissioning Tester is disabled.'
                              WHERE result='pending' AND passage_id IN (SELECT id FROM passages WHERE camera=?)""",
                           (time.time_ns() // 1_000_000, TESTER_CAMERA))
            self._audit(db, f"Commissioning Tester {'enabled' if enabled else 'disabled'}")

    def set_register_access(self, required: bool, verifier: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT value FROM settings WHERE name='register_access'").fetchone()
            current = json.loads(saved[0]) if saved else DEFAULT_REGISTER_ACCESS
            verifier = verifier or current["verifier"]
            named = db.execute("SELECT count(*) FROM post_accounts").fetchone()[0]
            if required and named and not db.execute("SELECT 1 FROM post_accounts WHERE enabled=1 LIMIT 1").fetchone():
                raise ValueError("Enable a user account before requiring sign-in.")
            if required and not named and not verifier:
                raise ValueError("Set a staff password before requiring sign-in.")
            if (saved and current.get("revision") and (required, verifier) == (current["required"], current["verifier"])
                    and "staff_admin" not in current):
                return
            value = json.dumps({"required": required, "verifier": verifier, "revision": uuid4().hex})
            db.execute("INSERT INTO settings VALUES ('register_access', ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       (value,))
            self._audit(db, f"Plate log sign-in {'required' if required else 'optional'}.")

    def _audit(self, db: sqlite3.Connection, activity: str) -> None:
        db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)", (time.time_ns() // 1_000_000, activity))
        db.execute("DELETE FROM admin_audit WHERE id <= (SELECT max(id)-1000 FROM admin_audit)")

    def record_admin_activity(self, activity: str) -> None:
        with closing(self.connect()) as db, db:
            self._audit(db, activity)

    def retention(self) -> dict:
        saved = self.setting("retention")
        return json.loads(saved) if saved else LEGACY_RETENTION.copy()

    def last_received_ms(self) -> int | None:
        with closing(self.connect()) as db:
            # Preserve the last stored read when the final hot passage moves.
            # Bound each indexed source before combining them: sorting the full
            # union scans every retained packet on each staff clock poll.
            # One statement keeps both candidates in the same read snapshot.
            row = db.execute("""SELECT received_ms FROM (
                                SELECT * FROM (
                                    SELECT rowid AS arrival,received_ms FROM packets
                                    ORDER BY rowid DESC LIMIT 1)
                                UNION ALL SELECT * FROM (
                                    SELECT source_rowid AS arrival,received_ms FROM archive_packets
                                    ORDER BY source_rowid DESC LIMIT 1))
                                ORDER BY arrival DESC LIMIT 1""").fetchone()
            return row[0] if row else None

    def cameras(self) -> list[sqlite3.Row | dict[str, str]]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT id, mode, username FROM camera_settings WHERE id!=? ORDER BY id", (TESTER_CAMERA,)).fetchall()
            tester_mode = "basic" if self._tester_enabled(db) else "disabled"
        return [*rows, {"id": TESTER_CAMERA, "mode": tester_mode, "username": TESTER_CAMERA}]

    def camera(self, camera_id: str) -> sqlite3.Row | dict[str, str] | None:
        if camera_id == TESTER_CAMERA:
            if not self.tester_enabled():
                return {"mode": "disabled", "username": TESTER_CAMERA, "verifier": "", "revision": ""}
            credential = tester_credentials(self.database.parent)
            return {"mode": "basic", "username": credential["username"], "verifier": credential["verifier"], "revision": ""}
        with closing(self.connect()) as db:
            return db.execute("""SELECT mode,username,verifier,coalesce(
                                    (SELECT value FROM settings WHERE name=?),'') AS revision
                                 FROM camera_settings WHERE id=?""",
                              ("camera_revision:" + camera_id, camera_id)).fetchone()

    def save_camera(self, camera_id: str, mode: str, username: str, verifier: str, *,
                    silence_minutes: int | None = None) -> None:
        if camera_id == TESTER_CAMERA:
            raise ValueError("Tester is a built-in camera. It stays enabled and cannot be deleted or reconfigured. Download its paired sender instead.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT mode, username, verifier FROM camera_settings WHERE id=?", (camera_id,)).fetchone()
            if mode == "basic":
                verifier = verifier or (current["verifier"] if current and current["username"] == username else "")
                if not verifier:
                    raise ValueError("Set a password for this camera username.")
            elif current:
                username, verifier = current["username"], current["verifier"]
            db.execute("""INSERT INTO camera_settings VALUES (?, ?, ?, ?)
                          ON CONFLICT(id) DO UPDATE SET mode=excluded.mode, username=excluded.username,
                          verifier=excluded.verifier""", (camera_id, mode, username, verifier))
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       ("camera_revision:" + camera_id, uuid4().hex))
            camera_health.configure(db, camera_id, silence_minutes, time.time_ns() // 1_000_000,
                                    reenabled=mode != "disabled" and (current is None or current["mode"] == "disabled"))
            self._audit(db, f"Camera {camera_id} configured ({mode})")

    def remove_camera(self, camera_id: str, *, expected_revision: str) -> dict:
        """Remove source credentials while retaining evidence and inert rule history."""
        if camera_id == TESTER_CAMERA:
            raise ValueError("Tester is a built-in camera and cannot be removed. Use its commissioning enable switch instead.")
        if not isinstance(camera_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", camera_id):
            raise ValueError("Choose a configured Axis camera to remove.")
        if not isinstance(expected_revision, str):
            raise CameraChangedError("Reload the camera confirmation before removing it.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM camera_settings WHERE id=?", (camera_id,)).fetchone():
                raise CameraChangedError("This camera has already been removed. Reload the cameras page.")
            current = db.execute("SELECT value FROM settings WHERE name=?", ("camera_revision:" + camera_id,)).fetchone()
            if (current[0] if current else "") != expected_revision:
                raise CameraChangedError("This camera changed after the confirmation was opened. Reload and check its details.")
            now_ms = time.time_ns() // 1_000_000
            # Preserve activity foreign keys and an Off override: re-adding this
            # ID must not silently activate an All cameras rule.
            rule = db.execute("UPDATE alarm_rules SET mode='off',revision=? WHERE camera=?",
                              (uuid4().hex, camera_id))
            source = "(camera=? OR passage_id IN (SELECT id FROM passages WHERE camera=?))"
            dispatching = db.execute(f"SELECT count(*) FROM alarm_runs WHERE result='dispatching' AND {source}",
                                     (camera_id, camera_id)).fetchone()[0]
            pending = db.execute(f"""UPDATE alarm_runs SET result='held',result_ms=?,detail='Source camera removed.'
                                     WHERE result='pending' AND {source}""", (now_ms, camera_id, camera_id))
            db.execute("DELETE FROM camera_settings WHERE id=?", (camera_id,))
            # Re-adding a camera must not inherit a previously public kiosk URL.
            db.execute("DELETE FROM settings WHERE name=?", ("regstat:" + camera_id,))
            db.execute("DELETE FROM settings WHERE name=?", (camera_health.PREFIX + camera_id,))
            # Reject authenticated requests still reading their bodies. A later
            # configuration of this ID receives a different revision.
            db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       ("camera_revision:" + camera_id, uuid4().hex))
            self._audit(db, f"Camera {camera_id} removed; historical passages and photos retained; "
                           f"{pending.rowcount} pending alarm actions held")
            return {"removed": True, "rule_disabled": bool(rule.rowcount),
                    "pending_held": pending.rowcount, "dispatching": dispatching}

    def passage_cameras(self, *, include_archives: bool = False) -> set[str]:
        if type(include_archives) is not bool:
            raise ValueError("Choose whether to search archives.")
        with closing(self.connect()) as db:
            # Filter choices are catalogue metadata, not a search result. A
            # missing old quarter must not prevent a recent-only search.
            query = "SELECT DISTINCT camera FROM passages"
            if include_archives:
                query += " UNION SELECT DISTINCT camera FROM archive_passages"
            return {row[0] for row in db.execute(query)}

    def monitoring_cameras(self) -> set[str]:
        """Discover configured and historical IDs without exposing credentials.

        This catalogue also includes cameras that have not sent their first read.
        Reading archive catalogue IDs does not open historical evidence files.
        """
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT id FROM camera_settings
                                 UNION SELECT camera FROM passages
                                 UNION SELECT camera FROM archive_passages""")
            return {TESTER_CAMERA, *(row[0] for row in rows)}

    def alarm_overview(self) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        with closing(self.connect()) as db:
            rules = db.execute("SELECT * FROM alarm_rules ORDER BY camera").fetchall()
            recent = db.execute("""SELECT a.passage_id, p.camera, a.camera AS rule_camera,
                                         a.plate, a.result, a.result_ms, a.detail, a.deliveries
                                  FROM alarm_runs a JOIN passages p ON p.id=a.passage_id
                                  WHERE a.result_ms IS NOT NULL ORDER BY a.result_ms DESC, a.rowid DESC LIMIT 12""").fetchall()
        return rules, recent

    def smtp_settings(self) -> dict:
        saved = self.setting("smtp_settings")
        return json.loads(saved) if saved else DEFAULT_SMTP.copy()

    def save_smtp_settings(self, config: dict) -> None:
        config = parse_smtp_settings(config)
        value = json.dumps(config, sort_keys=True)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT value FROM settings WHERE name='smtp_settings'").fetchone()
            if previous and json.loads(previous[0]) == config:
                return
            db.execute("INSERT INTO settings VALUES ('smtp_settings', ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (value,))
            db.execute("""UPDATE alarm_runs SET result='held', result_ms=?, detail='SMTP settings changed.'
                          WHERE result='pending' AND camera IN (SELECT camera FROM alarm_rules WHERE action IN ('smtp','both'))""",
                       (time.time_ns() // 1_000_000,))
            self._audit(db, "SMTP settings saved")

    def save_alarm_rule(self, camera: str, rule: AlarmRule, *, original_camera: str | None = None,
                        password: str | None = None) -> None:
        from dataclasses import replace
        from .vapix_credentials import (new_reference, protect_vapix_password, resolve_vapix_password,
                                        setting_name, validate_vapix_password)

        if password is not None:
            validate_vapix_password(password)
        if type(rule.include_tester) is not bool or (rule.include_tester and camera not in {ALL_CAMERAS, TESTER_CAMERA}):
            raise ValueError("Include Tester is available only for All cameras.")
        if rule.pulse_kind not in {"virtual", "output"}:
            raise ValueError("Choose a supported Axis pulse kind.")
        include_tester = rule.include_tester or camera == TESTER_CAMERA
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if camera not in {ALL_CAMERAS, TESTER_CAMERA} and not db.execute("SELECT 1 FROM camera_settings WHERE id=?", (camera,)).fetchone():
                raise ValueError("Choose a configured Axis source camera.")
            if original_camera is not None:
                if not db.execute("SELECT 1 FROM alarm_rules WHERE camera=?", (original_camera,)).fetchone():
                    raise ValueError("The original alarm rule no longer exists. Reload the rules page.")
                if original_camera != camera and db.execute("SELECT 1 FROM alarm_rules WHERE camera=?", (camera,)).fetchone():
                    raise ValueError("That camera already has a rule. Edit its existing rule instead.")
            if rule.action != "smtp":
                if password:
                    reference = new_reference()
                    encrypted = protect_vapix_password(reference, password)
                    db.execute("INSERT INTO settings VALUES (?,?)", (setting_name(reference), encrypted))
                    rule = replace(rule, secret_name=reference)
                elif password is not None and not rule.secret_name:
                    previous = db.execute("SELECT secret_name FROM alarm_rules WHERE camera=?",
                                          (original_camera if original_camera is not None else camera,)).fetchone()
                    if previous:
                        rule = replace(rule, secret_name=previous[0])
            values = (rule.mode, rule.trigger, rule.module, rule.virtual_input, rule.pulse_seconds,
                      rule.username, rule.secret_name, rule.action, rule.email_recipients, rule.email_subject,
                      rule.pulse_kind, int(include_tester))
            if rule.mode == "live" and rule.action != "smtp" and not (
                    rule.module and rule.username and resolve_vapix_password(rule.secret_name, db=db)):
                raise ValueError("Live mode needs a timed HTTPS command, an Axis username and an available password.")
            smtp = db.execute("SELECT value FROM settings WHERE name='smtp_settings'").fetchone()
            if rule.mode == "live" and rule.action != "vapix" and not (rule.email_recipients and smtp and smtp_ready(json.loads(smtp[0]))):
                raise ValueError("Live email needs recipients and SMTP settings configured for the PlateLog service.")
            current = db.execute("""SELECT mode, plate_status, module, virtual_input, pulse_seconds, username, secret_name,
                                         action, email_recipients, email_subject, pulse_kind, include_tester
                                  FROM alarm_rules WHERE camera=?""", (camera,)).fetchone()
            if current is not None and tuple(current) == values:
                return
            db.execute("""INSERT INTO alarm_rules
                          (camera, mode, plate_status, module, virtual_input, pulse_seconds, username, secret_name,
                           action, email_recipients, email_subject, pulse_kind, include_tester, revision)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(camera) DO UPDATE SET mode=excluded.mode, plate_status=excluded.plate_status, module=excluded.module,
                          virtual_input=excluded.virtual_input, pulse_seconds=excluded.pulse_seconds,
                          username=excluded.username, secret_name=excluded.secret_name,
                          action=excluded.action, email_recipients=excluded.email_recipients, email_subject=excluded.email_subject,
                          pulse_kind=excluded.pulse_kind, include_tester=excluded.include_tester,
                          revision=excluded.revision""",
                       (camera, *values, uuid4().hex))
            db.execute("""UPDATE alarm_runs SET result='held', result_ms=?, detail='Alarm rule changed.'
                          WHERE result='pending' AND (camera=? OR
                            (camera=? AND passage_id IN (SELECT id FROM passages WHERE camera=?)))""",
                       (time.time_ns() // 1_000_000, camera, ALL_CAMERAS, camera))
            if original_camera is not None and original_camera != camera:
                db.execute("""UPDATE alarm_runs SET result='held',result_ms=?,detail='Alarm rule source changed.'
                              WHERE camera=? AND result='pending'""", (time.time_ns() // 1_000_000, original_camera))
                # Keep activity attached to the same logical rule while changing
                # its source. Create the new parent before moving FK references.
                db.execute("UPDATE alarm_runs SET camera=? WHERE camera=?", (camera, original_camera))
                db.execute("DELETE FROM alarm_rules WHERE camera=?", (original_camera,))
            scope = {ALL_CAMERAS: "All cameras", TESTER_CAMERA: "Tester only"}.get(camera, camera)
            change = f" (source changed from {original_camera})" if original_camera is not None and original_camera != camera else ""
            self._audit(db, f"Alarm rule for {scope} saved ({rule.mode}; Tester {'included' if include_tester else 'excluded'}){change}")

    def claim_alarm(self, now_ms: int) -> dict | None:
        due = "result='pending' AND due_ms<=?"
        with closing(self.connect()) as db, db:
            if not db.execute(f"SELECT 1 FROM alarm_runs WHERE {due} LIMIT 1", (now_ms,)).fetchone():
                return None
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(f"""SELECT a.*, r.mode, r.plate_status, r.module, r.virtual_input, r.pulse_seconds, r.username, r.secret_name,
                                     r.action, r.email_recipients, r.email_subject, r.pulse_kind, r.include_tester,
                                     r.revision AS rule_revision, c.mode AS source_mode, p.review, p.camera AS source_camera,
                                     p.ignore_notification_held
                                  FROM (SELECT * FROM alarm_runs WHERE {due} ORDER BY due_ms, rowid LIMIT 1) a
                                  JOIN alarm_rules r ON r.camera=a.camera JOIN passages p ON p.id=a.passage_id
                                  LEFT JOIN camera_settings c ON c.id=p.camera""", (now_ms,)).fetchone()
            if run is None:
                return None
            latest = db.execute(f"""SELECT plate, capture_ms, received_ms, {status_sql('p')} AS site_status,
                                    {ignored_sql('p.plate_key')} AS ignored,
                                    {blacklisted_sql('p.plate_key')} AS blacklisted,
                                    {registered_sql('p.plate_key')} AS registered FROM packets p WHERE passage_id=?
                                    ORDER BY {PACKET_ORDER} LIMIT 1""", (run["passage_id"],)).fetchone()
            smtp = db.execute("SELECT value FROM settings WHERE name='smtp_settings'").fetchone()
            smtp_config = json.loads(smtp[0]) if smtp else DEFAULT_SMTP.copy()
            tester = run["source_camera"] == TESTER_CAMERA
            overridden = run["camera"] == ALL_CAMERAS and db.execute(
                "SELECT 1 FROM alarm_rules WHERE camera=?", (run["source_camera"],)).fetchone()
            trigger_matches = (bool(latest["blacklisted"]) if run["plate_status"] == "blacklisted"
                               else not latest["blacklisted"] and latest["site_status"] == run["plate_status"])
            if tester and not self._tester_enabled(db):
                result, detail = "held", "Commissioning Tester is disabled."
            elif tester and not (run["camera"] in {ALL_CAMERAS, TESTER_CAMERA} and run["include_tester"]):
                result, detail = "held", "Tester is not included in this alarm rule."
            elif (run["revision"] != run["rule_revision"] or run["mode"] == "off" or overridden
                  or (not tester and run["source_mode"] not in {"basic", "none"})):
                result, detail = "held", "Alarm rule or source camera is disabled or changed."
            elif latest["ignored"] or run["ignore_notification_held"]:
                result, detail = "ignored", "The effective registration is ignored; no device or email action was requested."
            elif run["plate_status"] != "blacklisted" and not has_directory(db):
                result, detail = "held", "Load a registered vehicle list before evaluating alarms."
            elif run["review"]:
                result, detail = "held", "The camera packets could not be matched to one passage."
            elif not trigger_matches:
                result = "blacklisted" if latest["blacklisted"] else latest["site_status"]
                label = "Blacklisted" if latest["blacklisted"] else STATUS_LABELS[result]
                detail = label + ": rule trigger does not match."
            elif run["mode"] == "log":
                result = "logged"
                action = {"vapix": "VAPIX", "smtp": "Email", "both": "VAPIX and email"}[run["action"]]
                detail = f'{ALARM_TRIGGERS[run["plate_status"]]} plate matched. {action} would be requested in Live mode.'
            elif run["action"] != "smtp" and not (run["username"] and run["secret_name"]):
                result, detail = "held", "Set the Axis username and password variable for this rule."
            elif run["action"] != "vapix" and not (run["email_recipients"] and smtp_ready(smtp_config)):
                result, detail = "held", "Configure SMTP and recipients for this rule."
            elif not -MAX_LIVE_FUTURE_MS <= now_ms - latest["capture_ms"] <= MAX_LIVE_AGE_MS:
                result, detail = "held", "The plate capture is outside the live alarm window."
            else:
                result, detail = "dispatching", "Alarm delivery was claimed. Acceptance has not been confirmed."
            db.execute("UPDATE alarm_runs SET plate=?, result=?, result_ms=?, detail=? WHERE passage_id=?",
                       (latest["plate"], result, now_ms, detail, run["passage_id"]))
            if result == "ignored":
                db.execute("UPDATE passages SET ignore_notification_held=1 WHERE id=?", (run["passage_id"],))
            return {**dict(run), "rule_camera": run["camera"], "camera": run["source_camera"],
                    "plate": latest["plate"], "capture_ms": latest["capture_ms"],
                    "received_ms": latest["received_ms"], "smtp_config": smtp_config, "result": result,
                    **directory_details(db, plate_key(latest["plate"]))}

    def record_alarm_delivery(self, passage: str, action: str, result: str, detail: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT deliveries FROM alarm_runs WHERE passage_id=? AND result='dispatching'", (passage,)).fetchone()
            if row:
                deliveries = json.loads(row[0])
                deliveries[action] = {"result": result, "detail": detail}
                db.execute("UPDATE alarm_runs SET deliveries=? WHERE passage_id=?", (json.dumps(deliveries), passage))

    def finish_alarm(self, passage: str, result: str, detail: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("""UPDATE alarm_runs SET result=?, detail=?
                          WHERE passage_id=? AND result='dispatching'""", (result, detail, passage))

    def registered_count(self) -> int:
        with closing(self.connect()) as db:
            return db.execute("SELECT count(*) FROM registered_plates").fetchone()[0]

    def directory_counts(self) -> dict:
        with closing(self.connect()) as db:
            counts = dict(db.execute("SELECT status,count(*) FROM vehicle_directory GROUP BY status"))
        return {"registered": counts.get("registered", 0), "offboarded": counts.get("offboarded", 0),
                "total": sum(counts.values())}

    def blacklist_entries(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM blacklisted_plates ORDER BY plate_key")]

    def ignored_entries(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM ignored_plates ORDER BY plate_key")]

    @staticmethod
    def _hold_ignored_notifications(db: sqlite3.Connection) -> None:
        # Retained rows may reappear after a list edit, but editing the list is
        # not a new camera read and must never replay sound or delivery work.
        db.execute(f"""UPDATE passages SET ignore_notification_held=1
                       WHERE history_plate_key IN (SELECT plate_key FROM ignored_plates WHERE enabled=1)
                         AND {ignored_sql('passages.history_plate_key')}""")

    def save_ignored_entry(self, plate: str, reason: str, enabled: bool, *,
                           entry_id: str = "", expected_revision: str = "") -> str:
        plate, key, reason = validate_ignored_entry(plate, reason)
        if type(enabled) is not bool:
            raise ValueError("Choose whether this Ignore entry is enabled.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM ignored_plates WHERE id=?", (entry_id,)).fetchone() if entry_id else None
            if entry_id and (not existing or existing["revision"] != expected_revision):
                raise IgnoredChanged("This entry changed or was removed. Reload Ignored reads before editing it.")
            if not entry_id and expected_revision:
                raise IgnoredChanged("Reload Ignored reads before adding an entry.")
            duplicate = db.execute("SELECT id FROM ignored_plates WHERE plate_key=?", (key,)).fetchone()
            if duplicate and duplicate["id"] != entry_id:
                raise ValueError("This registration is already on the Ignore list. Edit its existing entry.")
            if not existing and db.execute("SELECT count(*) FROM ignored_plates").fetchone()[0] >= IGNORED_LIMIT:
                raise ValueError(f"The Ignore list is limited to {IGNORED_LIMIT:,} entries. Remove an unused entry first.")
            self._hold_ignored_notifications(db)
            identity = entry_id or uuid4().hex
            db.execute("""INSERT INTO ignored_plates VALUES (?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET plate_key=excluded.plate_key,plate=excluded.plate,
                          reason=excluded.reason,enabled=excluded.enabled,revision=excluded.revision""",
                       (identity, key, plate, reason, int(enabled), uuid4().hex))
            self._hold_ignored_notifications(db)
            self._audit(db, f"Ignored registration {plate} {'updated' if existing else 'added'}")
        return identity

    def change_ignored_entry(self, entry_id: str, revision: str, action: str) -> None:
        if action not in {"enable", "disable", "remove"}:
            raise ValueError("Choose Enable, Disable or Remove for this Ignore entry.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM ignored_plates WHERE id=? AND revision=?", (entry_id, revision)).fetchone()
            if not row:
                raise IgnoredChanged("This entry changed or was removed. Reload Ignored reads before changing it.")
            self._hold_ignored_notifications(db)
            if action == "remove":
                db.execute("DELETE FROM ignored_plates WHERE id=?", (entry_id,))
            else:
                db.execute("UPDATE ignored_plates SET enabled=?,revision=? WHERE id=?",
                           (int(action == "enable"), uuid4().hex, entry_id))
            self._hold_ignored_notifications(db)
            self._audit(db, f"Ignored registration {row['plate']} { {'enable':'enabled','disable':'disabled','remove':'removed'}[action]}")

    def save_blacklist_entry(self, plate: str, reason: str, enabled: bool, *,
                             entry_id: str = "", revision: str = "") -> str:
        plate, key, reason = validate_entry(plate, reason)
        if type(enabled) is not bool:
            raise ValueError("Choose whether this blacklist entry is enabled.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM blacklisted_plates WHERE id=?", (entry_id,)).fetchone() if entry_id else None
            if entry_id and (not existing or existing["revision"] != revision):
                raise BlacklistChanged("This entry changed or was removed. Reload Blacklisted vehicles before editing it.")
            if not entry_id and revision:
                raise BlacklistChanged("Reload Blacklisted vehicles before adding an entry.")
            duplicate = db.execute("SELECT id FROM blacklisted_plates WHERE plate_key=?", (key,)).fetchone()
            if duplicate and duplicate["id"] != entry_id:
                raise ValueError("This vehicle is already on the blacklist. Edit its existing entry.")
            if not existing and db.execute("SELECT count(*) FROM blacklisted_plates").fetchone()[0] >= BLACKLIST_LIMIT:
                raise ValueError(f"The blacklist is limited to {BLACKLIST_LIMIT:,} entries. Remove an unused entry first.")
            identity = entry_id or uuid4().hex
            db.execute("""INSERT INTO blacklisted_plates VALUES (?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET plate_key=excluded.plate_key,plate=excluded.plate,
                          reason=excluded.reason,enabled=excluded.enabled,revision=excluded.revision""",
                       (identity, key, plate, reason, int(enabled), uuid4().hex))
            self._audit(db, f"Blacklisted vehicle {plate} {'updated' if existing else 'added'}")
        return identity

    def change_blacklist_entry(self, entry_id: str, revision: str, action: str) -> None:
        if action not in {"enable", "disable", "remove"}:
            raise ValueError("Choose Enable, Disable or Remove for this blacklist entry.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM blacklisted_plates WHERE id=? AND revision=?", (entry_id, revision)).fetchone()
            if not row:
                raise BlacklistChanged("This entry changed or was removed. Reload Blacklisted vehicles before changing it.")
            if action == "remove":
                db.execute("DELETE FROM blacklisted_plates WHERE id=?", (entry_id,))
            else:
                db.execute("UPDATE blacklisted_plates SET enabled=?,revision=? WHERE id=?",
                           (int(action == "enable"), uuid4().hex, entry_id))
            self._audit(db, f"Blacklisted vehicle {row['plate']} { {'enable':'enabled','disable':'disabled','remove':'removed'}[action]}")

    def tester_registration_sample(self) -> dict:
        """A bounded snapshot of the imported list for an Admin-paired tester."""
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            total = db.execute("SELECT count(*) FROM (SELECT plate_key FROM registered_plates UNION SELECT plate_key FROM team_vehicle_plates)").fetchone()[0]
            plates = [row[0] for row in db.execute("SELECT upper(plate_key) FROM (SELECT plate_key FROM registered_plates UNION SELECT plate_key FROM team_vehicle_plates) ORDER BY random() LIMIT 100")]
        return {"total": total, "plates": plates}

    def tester_scenario_samples(self) -> dict:
        """Bounded plate-only pools; no cardholder names or PSF IDs leave in a tester download."""
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            queries = {"registered": "SELECT plate_key FROM registered_plates UNION SELECT plate_key FROM team_vehicle_plates",
                       "offboarded": "SELECT plate_key FROM vehicle_directory WHERE status='offboarded' AND plate_key NOT IN (SELECT plate_key FROM team_vehicle_plates)"}
            pools = {state: {"total": db.execute(f"SELECT count(*) FROM ({query})").fetchone()[0],
                             "plates": [row[0] for row in db.execute(f"SELECT upper(plate_key) FROM ({query}) ORDER BY random() LIMIT 100")]}
                     for state, query in queries.items()}
            absent = []
            while len(absent) < 100:
                candidate = "TST" + uuid4().hex[:8].upper()
                if candidate not in absent and not db.execute("SELECT 1 FROM vehicle_directory WHERE plate_key=? UNION ALL SELECT 1 FROM team_vehicle_plates WHERE plate_key=?", (candidate.lower(), candidate.lower())).fetchone():
                    absent.append(candidate)
        return {**pools, "unregistered": {"total": len(absent), "plates": absent}}

    def unregistered_history_days(self) -> int:
        return int(self.setting("unregistered_history_days") or DEFAULT_HISTORY_DAYS)

    def set_unregistered_history_days(self, days: int) -> None:
        if type(days) is not int or not 1 <= days <= 3650:
            raise ValueError("Enter a history window from 1 to 3650 days.")
        self.set_setting("unregistered_history_days", str(days), f"Unregistered passage history set to {days} days")

    def audible_settings(self) -> dict[str, bool]:
        saved = self.setting("audible_alerts")
        return effective_sounds(json.loads(saved) if saved else None)

    def audible_events(self, since: int | None, camera: str = "", *, now_ms: int | None = None) -> dict:
        now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            saved = db.execute("SELECT value FROM settings WHERE name='audible_alerts'").fetchone()
            settings = effective_sounds(json.loads(saved[0]) if saved else None)
            has_list = has_directory(db)
            rows = []
            if since is not None and any(settings.values()):
                rows = db.execute(f"""SELECT p.id,
                    (SELECT received_ms FROM packets WHERE passage_id=p.id ORDER BY rowid LIMIT 1) AS first_received,
                    {status_sql('latest')} AS site_status,
                    CASE WHEN EXISTS (SELECT 1 FROM blacklisted_plates WHERE plate_key=latest.plate_key AND enabled=1)
                         THEN 'blacklisted'
                         WHEN {registered_sql('latest.plate_key')}
                         THEN 'registered' ELSE 'unregistered' END AS kind
                    FROM passages p JOIN packets latest ON latest.id=(
                        SELECT id FROM packets WHERE passage_id=p.id ORDER BY {PACKET_ORDER} LIMIT 1)
                    WHERE p.first_ms BETWEEN ? AND ? AND latest.capture_ms BETWEEN ? AND ?
                      AND p.review=0 AND {CAMERA_MATCH_SQL}
                      AND NOT {ignored_sql('latest.plate_key')}
                      AND p.ignore_notification_held=0
                      AND first_received>? AND first_received<=?
                      AND (SELECT max(received_ms) FROM packets WHERE passage_id=p.id)<=?
                    ORDER BY first_received DESC, p.rowid DESC LIMIT 20""",
                    (now - MAX_LIVE_AGE_MS, now + MAX_LIVE_FUTURE_MS,
                     now - MAX_LIVE_AGE_MS, now + MAX_LIVE_FUTURE_MS, *camera_match_args(camera),
                     max(since, now - MAX_LIVE_AGE_MS), now, now - SETTLE_MS)).fetchall()
        events = [{"id": row["id"], "received_ms": row["first_received"], "kind": row["kind"],
                   **({"offboarded": True} if row["site_status"] == "offboarded" and row["kind"] != "blacklisted" else {})}
                  for row in reversed(rows) if settings[row["kind"]] and (has_list or row["kind"] == "blacklisted")]
        return {"server_ms": now, "settings": settings, "has_registered_list": has_list, "events": events}

    def registration_import(self, plates: dict[str, str], replace: bool,
                            expected_revision: str | None = None, *, imported: PlateImport | None = None,
                            source: str = "Manual upload", new_only: bool = False) -> dict:
        """Preview changes or apply them atomically against the reviewed revision."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN" if expected_revision is None else "BEGIN IMMEDIATE")
            applying = expected_revision is not None
            if new_only:
                saved = db.execute("SELECT value FROM settings WHERE name='registered_plates_revision'").fetchone()
                if applying and expected_revision != (saved[0] if saved else ""):
                    raise RegistrationChanged("The vehicle directory changed. Preview the vehicle again before adding it.")
                if replace or len(plates) != 1:
                    raise ValueError("Add one new vehicle at a time. Use Import list for multiple vehicles.")
                if db.execute("SELECT 1 FROM vehicle_directory WHERE plate_key=?", (next(iter(plates)),)).fetchone():
                    raise ValueError("This registration is already in the current directory. Review its linked records there; use Import list to update an existing vehicle.")
            result = self._registration_changes(db, plates, replace, apply=applying, expected_revision=expected_revision, imported=imported)
            if applying and (result["added"] or result["removed"] or result["updated"]):
                mode = "replaced" if replace else "imported"
                self._audit(db, f"Vehicle directory {mode}: {result['added']} added, {result['removed']} removed, {result['updated']} updated")
            if applying and imported is not None:
                result["import_run"] = self._record_registration_import(
                    db, "manual", source, "replace" if replace else "add", imported, result)
            return result

    def _record_registration_import(self, db: sqlite3.Connection, kind: str, source: str, mode: str,
                                    imported: PlateImport | None, result: dict, error: str = "") -> str:
        run_id = uuid4().hex
        summary = {key: result.get(key, 0) for key in ("added", "removed", "total")}
        summary["import_report"] = imported.report() if imported is not None else {}
        db.execute("INSERT INTO registration_import_runs VALUES (?,?,?,?,?,?,?)",
                   (run_id, time.time_ns() // 1_000_000, kind, source, mode, json.dumps(summary), error))
        if imported is not None:
            db.executemany("INSERT INTO registration_import_rows VALUES (?,?,?)",
                           ((run_id, row, value) for row, value in imported.source_rows.items()))
            db.executemany("INSERT INTO registration_import_skips VALUES (?,?,?,?,?,?)",
                           ((run_id, position, item["row"], item["entry_number"], item["entry"], item["reason"])
                            for position, item in enumerate(imported.skipped, 1)))
            duplicates = ((key, item) for key, rows in imported.duplicate_groups().items() for item in rows)
            db.executemany("INSERT INTO registration_import_duplicates VALUES (?,?,?,?,?,?,?,?,?)",
                           ((run_id, position, key, item["plate"], item["row"], item["entry_number"],
                             item["name"], item["psf"], item["authorised"])
                            for position, (key, item) in enumerate(duplicates, 1)))
        db.execute("""DELETE FROM registration_import_runs WHERE id NOT IN (
                          SELECT id FROM registration_import_runs ORDER BY rowid DESC LIMIT ?)""", (IMPORT_HISTORY_LIMIT,))
        return run_id

    def record_registration_failure(self, source: str, mode: str, error: str,
                                    imported: PlateImport | None = None) -> str:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            total = db.execute("SELECT count(*) FROM registered_plates").fetchone()[0]
            run_id = self._record_registration_import(db, "manual", source, mode, imported, {"total": total}, error)
            self._audit(db, "Registered list upload rejected; current list kept")
            return run_id

    def registration_import_history(self) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT * FROM registration_import_runs ORDER BY rowid DESC").fetchall()
        return [{**dict(row), "summary": json.loads(row["summary"])} for row in rows]

    def registration_import_page(self, run_id: str, page: int = 1, size: int = 50) -> tuple[dict, list, int, int]:
        size = min(100, max(1, size))
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            run = db.execute("SELECT * FROM registration_import_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise LookupError("This import is no longer in the retained history.")
            count = db.execute("SELECT count(*) FROM registration_import_skips WHERE run_id=?", (run_id,)).fetchone()[0]
            pages = max(1, (count + size - 1) // size)
            page = max(1, min(page, pages))
            rows = db.execute("""SELECT s.source_row,s.entry_number,substr(s.entry,1,240) AS entry,s.reason,
                                    substr(r.vehicle,1,240) AS vehicle,
                                    length(s.entry)>240 AS entry_shortened,length(r.vehicle)>240 AS vehicle_shortened
                                 FROM registration_import_skips s
                                 JOIN registration_import_rows r ON r.run_id=s.run_id AND r.source_row=s.source_row
                                 WHERE s.run_id=? ORDER BY s.position LIMIT ? OFFSET ?""",
                              (run_id, size, (page - 1) * size)).fetchall()
        return {**dict(run), "summary": json.loads(run["summary"])}, rows, page, pages

    def registration_skipped_rows(self, run_id: str) -> list:
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM registration_import_runs WHERE id=?", (run_id,)).fetchone():
                raise LookupError("This import is no longer in the retained history.")
            return db.execute("""SELECT r.source_row,r.vehicle,
                                    group_concat('Entry ' || s.entry_number || ': ' || s.entry, char(10)) AS entries,
                                    group_concat('Entry ' || s.entry_number || ': ' || s.reason, char(10)) AS reasons
                                 FROM registration_import_rows r JOIN registration_import_skips s
                                   ON s.run_id=r.run_id AND s.source_row=r.source_row
                                 WHERE r.run_id=? GROUP BY r.source_row ORDER BY r.source_row""", (run_id,)).fetchall()

    def registration_duplicate_page(self, run_id: str, page: int = 1, size: int = 50) -> tuple[dict, list, int, int, int, int]:
        """Bound review output by source occurrences, including the first row in each duplicate group."""
        size = min(100, max(1, size))
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            run = db.execute("SELECT * FROM registration_import_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise LookupError("This import is no longer in the retained history.")
            count, groups = db.execute("SELECT count(*),count(DISTINCT plate_key) FROM registration_import_duplicates WHERE run_id=?", (run_id,)).fetchone()
            pages = max(1, (count + size - 1) // size)
            page = max(1, min(page, pages))
            rows = db.execute("""SELECT plate,name,psf,authorised,source_row,entry_number FROM registration_import_duplicates
                                 WHERE run_id=? ORDER BY plate_key,position LIMIT ? OFFSET ?""",
                              (run_id, size, (page - 1) * size)).fetchall()
        return {**dict(run), "summary": json.loads(run["summary"])}, rows, page, pages, count, groups

    def _registration_changes(self, db: sqlite3.Connection, plates: dict[str, str], replace: bool,
                              *, apply: bool, expected_revision: str | None = None,
                              imported: PlateImport | None = None) -> dict:
        return directory_changes(db, plates, replace, apply=apply, expected_revision=expected_revision, imported=imported)

    def save_registered_refresh_schedule(self, config: dict, configured_at: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM settings WHERE name='registered_refresh_schedule'").fetchone()
            if row:
                current = json.loads(row[0])
                if all(current[key] == value for key, value in config.items()):
                    return
            schedule = json.dumps({**config, "revision": uuid4().hex, "configured_at": configured_at})
            db.execute("""INSERT INTO settings VALUES ('registered_refresh_schedule',?)
                          ON CONFLICT(name) DO UPDATE SET value=excluded.value""", (schedule,))
            activity = "Scheduled registered list refresh enabled" if config["enabled"] else "Scheduled registered list refresh disabled"
            self._audit(db, activity)

    def finish_registered_refresh(self, revision: str, day: str, attempted_at: str,
                                  plates: dict[str, str] | None, error: str = "", *,
                                  import_report: dict | None = None, imported: PlateImport | None = None) -> dict | None:
        """Commit the replacement and its status together if the schedule is still current."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            schedule = db.execute("SELECT value FROM settings WHERE name='registered_refresh_schedule'").fetchone()
            if not schedule or json.loads(schedule[0])["revision"] != revision:
                return
            saved = db.execute("SELECT value FROM settings WHERE name='registered_refresh_status'").fetchone()
            status = json.loads(saved[0]) if saved else {}
            attempt = status.get("last_attempt", {})
            if attempt.get("revision") == revision and attempt.get("day", "") >= day:
                return
            total = db.execute("SELECT count(*) FROM vehicle_directory").fetchone()[0]
            review_required = False
            if plates:
                reduction = total - len(plates)
                skipped = imported.skipped_entries if imported is not None else 0
                entries = len(plates) + skipped + (imported.duplicates if imported is not None else 0)
                if reduction >= 5 and reduction * 5 >= total:
                    error = f"The new list has {len(plates):,} registrations, down from {total:,}."
                elif skipped >= 3 and skipped * 10 > entries:
                    error = f"The CSV has {skipped:,} invalid or empty registration entries out of {entries:,}."
                if error:
                    error += " Check the source file. If the change is intentional, preview and apply it under Import list."
                    review_required = True
                    plates = None
            latest = {"revision": revision, "day": day, "attempted_at": attempted_at, "error": error}
            if review_required:
                latest["review_required"] = True
            if plates:
                result = self._registration_changes(db, plates, True, apply=True, imported=imported)
                latest.update({key: result[key] for key in ("added", "removed", "total")})
                if import_report is not None:
                    latest["import_report"] = import_report
                status["last_success"] = latest
                activity = f"Scheduled registered list refreshed: {result['added']} added, {result['removed']} removed"
                if import_report and import_report["skipped_entries"]:
                    activity += f", {import_report['skipped_entries']} registration entries skipped"
            else:
                activity = f"Scheduled registered list refresh failed: {error}"
            latest["import_run"] = self._record_registration_import(
                db, "scheduled", json.loads(schedule[0])["source"], "replace", imported,
                latest if plates else {"total": total}, error)
            status["last_attempt"] = latest
            db.execute("""INSERT INTO settings VALUES ('registered_refresh_status',?)
                          ON CONFLICT(name) DO UPDATE SET value=excluded.value""", (json.dumps(status),))
            self._audit(db, activity)
            return latest

    def passage_activity(self, start_ms: int, end_ms: int, camera: str) -> list[sqlite3.Row]:
        """Read each passage's effective plate and current directory/blacklist matches in one snapshot."""
        with closing(self.connect()) as db:
            return db.execute(f"""
                SELECT p.first_ms, latest.plate_key, {registered_sql('latest.plate_key')} AS registered,
                       {status_sql('latest')} AS site_status,
                       EXISTS(SELECT 1 FROM blacklisted_plates b
                              WHERE b.plate_key=latest.plate_key AND b.enabled=1) AS blacklisted
                FROM passages p
                JOIN packets latest ON latest.rowid=(
                    SELECT rowid FROM packets WHERE passage_id=p.id ORDER BY {PACKET_ORDER} LIMIT 1
                )
                WHERE p.first_ms>=? AND p.first_ms<? AND {CAMERA_MATCH_SQL}
                  AND NOT {ignored_sql('latest.plate_key')}
                ORDER BY p.first_ms, p.id
            """, (start_ms, end_ms, *camera_match_args(camera))).fetchall()

    def admin_overview(self) -> tuple[dict, list[sqlite3.Row]]:
        with closing(self.connect()) as db:
            counts = db.execute("""SELECT (SELECT count(*) FROM passages) AS passages,
                                (SELECT count(*) FROM packets) AS packets,
                                count(*) AS photos, coalesce(sum(byte_count),0) AS photo_bytes FROM images""").fetchone()
            audit = db.execute("SELECT at_ms,activity FROM admin_audit ORDER BY id DESC LIMIT 10").fetchall()
        return dict(counts), audit

    def apply_retention(self, now_ms: int | None = None, *, confirmed_limits: tuple[int, int] | None = None) -> tuple[int, int]:
        now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT value FROM settings WHERE name='retention'").fetchone()
            config = json.loads(saved[0]) if saved else LEGACY_RETENTION
            manual = confirmed_limits is not None
            if manual and confirmed_limits != (config["passage_days"], config["photo_days"]):
                raise ValueError("Retention limits changed. Review the saved limits before purging.")
            if not config["enabled"] and not manual:
                return 0, 0
            passage_before = now - config["passage_days"] * 86_400_000
            photo_before = now - config["photo_days"] * 86_400_000
            adopted = archives.archive_adopted(db)
            db.execute("""INSERT OR IGNORE INTO expired_photos
                          SELECT DISTINCT packets.passage_id FROM images JOIN packets ON packets.id=images.packet_id
                          JOIN passages ON passages.id=packets.passage_id WHERE packets.capture_ms<? AND (? OR passages.last_ms>=?)""",
                       (photo_before, adopted, passage_before))
            photos = db.execute("""DELETE FROM images WHERE packet_id IN (
                                SELECT packets.id FROM packets JOIN passages ON passages.id=packets.passage_id
                                WHERE packets.capture_ms<? OR (NOT ? AND passages.last_ms<?))""",
                                (photo_before, adopted, passage_before)).rowcount
            db.execute("""INSERT OR IGNORE INTO archive_expired_photos(passage_id,source_rowid,quarter)
                          SELECT p.id,p.source_rowid,p.quarter FROM archive_passages p WHERE EXISTS(
                              SELECT 1 FROM archive_images i WHERE i.passage_id=p.id AND i.capture_ms<?)""", (photo_before,))
            photos += db.execute("DELETE FROM archive_images WHERE capture_ms<?", (photo_before,)).rowcount
            passages = 0
            if not adopted:
                # Legacy deletion applies only before adoption. Pausing or losing
                # an archive never turns preservation back into destructive purge.
                db.execute("DELETE FROM expired_photos WHERE passage_id IN (SELECT id FROM passages WHERE last_ms<?)", (passage_before,))
                db.execute("DELETE FROM packets WHERE passage_id IN (SELECT id FROM passages WHERE last_ms<?)", (passage_before,))
                passages = db.execute("DELETE FROM passages WHERE last_ms<?", (passage_before,)).rowcount
                generation = int(db.execute("SELECT value FROM settings WHERE name='registration_generation'").fetchone()[0])
                oldest = db.execute("SELECT min(registration_generation) FROM passages").fetchone()[0]
                db.execute("DELETE FROM registration_membership WHERE removed_generation<=?", (oldest if oldest is not None else generation,))
                db.execute("DELETE FROM offboarded_membership WHERE removed_generation<=?", (oldest if oldest is not None else generation,))
            db.execute("INSERT INTO settings VALUES ('retention_last_run',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (str(now),))
            if manual or photos or passages:
                action = "Manual purge" if manual else "Retention"
                self._audit(db, f"{action} removed {passages} passages and {photos} photos")
        self.reconcile()
        record_event(self.database.parent, "retention.completed", "retention", passages=passages, photos=photos)
        return passages, photos

    def _passage(self, db: sqlite3.Connection, camera: str, event: Event) -> tuple[str, bool]:
        matches = []
        archived_match = False
        if event.runtime_id:
            candidates = db.execute(
                """SELECT * FROM passages WHERE camera=? AND profile=? AND area=? AND runtime_id=?
                   AND first_ms BETWEEN ? AND ?""",
                (camera, event.profile, event.area, event.runtime_id,
                 event.capture_ms - TRACK_WINDOW_MS, event.capture_ms + TRACK_WINDOW_MS),
            )
            for row in candidates:
                if event.state == "new":
                    fits = not row["has_new"] and event.capture_ms <= row["first_ms"]
                elif row["closed"]:
                    # Lost can repeat the initial frame timestamp. A lower packet
                    # counter can still identify a delayed update on that track.
                    closing_counter = row["closing_counter"]
                    if row["first_ms"] <= event.capture_ms <= row["last_ms"]:
                        fits = True
                    elif event.counter is not None and closing_counter is not None:
                        first_counter = db.execute(
                            "SELECT min(counter) FROM packets WHERE passage_id=? AND state='new'", (row["id"],),
                        ).fetchone()[0]
                        fits = (event.capture_ms > row["last_ms"] and first_counter is not None and
                                first_counter <= event.counter < closing_counter)
                    else:
                        fits = False
                else:
                    fits = not row["has_new"] or row["first_ms"] <= event.capture_ms
                if fits:
                    matches.append(row["id"])
            # Verified cold evidence is immutable. A distinct, very late packet
            # near an archived track remains separate and explicitly uncertain;
            # it cannot invent a historical directory status or replay an action.
            archived_match = db.execute("""SELECT 1 FROM archive_passages a
                                           WHERE camera=? AND profile=? AND area=? AND runtime_id=?
                                             AND first_ms BETWEEN ? AND ? AND NOT EXISTS(
                                                 SELECT 1 FROM main.passages h WHERE h.id=a.id) LIMIT 1""",
                                        (camera, event.profile, event.area, event.runtime_id,
                                         event.capture_ms - TRACK_WINDOW_MS,
                                         event.capture_ms + TRACK_WINDOW_MS)).fetchone() is not None

        if len(matches) == 1 and not archived_match:
            return matches[0], False
        passage = uuid4().hex
        db.execute(
            """INSERT INTO passages(rowid,id,camera,profile,area,runtime_id,first_ms,last_ms,review)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (archives.next_rowid(db, 'passages'), passage, camera, event.profile, event.area, event.runtime_id, event.capture_ms,
             event.capture_ms, int(len(matches) > 1 or archived_match)),
        )
        return passage, True

    def save(self, camera: str, event: Event, *, camera_revision: str | None = None) -> dict:
        if camera_revision is not None and not isinstance(camera_revision, str):
            raise CameraUnavailableError("The camera configuration is no longer available.")
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if camera == TESTER_CAMERA and not self._tester_enabled(db):
                    raise TesterDisabledError("Commissioning Tester is disabled.")
                track_contact = False
                if camera != TESTER_CAMERA:
                    revision = db.execute("SELECT value FROM settings WHERE name=?", ("camera_revision:" + camera,)).fetchone()
                    source = db.execute("SELECT mode FROM camera_settings WHERE id=?", (camera,)).fetchone()
                    if ((revision is not None and source is None) or (camera_revision is not None and
                            (source is None or source["mode"] == "disabled" or camera_revision != (revision[0] if revision else "")))):
                        raise CameraUnavailableError("The camera was removed, disabled or changed before the event could be stored.")
                    track_contact = source is not None and source["mode"] != "disabled"
                received_ms = time.time_ns() // 1_000_000
                found = db.execute(
                    "SELECT id, passage_id FROM packets WHERE camera=? AND fingerprint=?",
                    (camera, event.fingerprint),
                ).fetchone()
                if found is None:
                    found = archives.archived_packet(db, camera, event.fingerprint)
                if found:
                    # An authenticated repeat POST is contact evidence. Direct
                    # Store replays still leave the entire snapshot untouched.
                    if track_contact and camera_revision is not None:
                        camera_health.received(db, camera, received_ms, new_passage=False)
                    return {"packet_id": found["id"], "passage_id": found["passage_id"], "duplicate": True}
                passage, new_passage = self._passage(db, camera, event)
                if track_contact:
                    camera_health.received(db, camera, received_ms, new_passage=new_passage)
                prior = db.execute(f"""SELECT p.ignore_notification_held,
                                           (SELECT plate_key FROM packets WHERE passage_id=p.id
                                            ORDER BY {PACKET_ORDER} LIMIT 1) AS plate_key
                                        FROM passages p WHERE p.id=?""", (passage,)).fetchone()
                packet = uuid4().hex
                db.execute(
                    """INSERT INTO packets(rowid,id,passage_id,camera,fingerprint,capture_ms,received_ms,
                                            counter,plate,plate_key,direction,state,metadata)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (archives.next_rowid(db, 'packets'), packet, passage, camera, event.fingerprint, event.capture_ms, received_ms,
                     event.counter, event.plate, plate_key(event.plate),
                     event.direction, event.state, event.metadata),
                )
                for position, data in enumerate(event.images):
                    image_id = uuid4().hex
                    path = self.images / f"{image_id}.jpg"
                    with path.open("xb") as image_file:
                        image_file.write(data)
                        image_file.flush()
                        os.fsync(image_file.fileno())
                    db.execute("INSERT INTO images VALUES (?,?,?,?,?)",
                               (image_id, packet, position, hashlib.sha256(data).hexdigest(), len(data)))
                if event.images and os.name == "posix":
                    directory = os.open(self.images, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                db.execute(
                    """UPDATE passages SET first_ms=min(first_ms,?), last_ms=max(last_ms,?),
                       has_new=max(has_new,?), closed=max(closed,?),
                       closing_counter=coalesce(?, closing_counter) WHERE id=?""",
                    (event.capture_ms, event.capture_ms, int(event.state == "new"),
                     int(event.state == "lost"), event.counter if event.state == "lost" else None, passage),
                )
                self._snapshot_registration(db, passage, new_passage)
                effective = db.execute(f"""SELECT id,capture_ms,plate_key,{ignored_sql('effective.plate_key')} AS ignored
                                            FROM packets effective WHERE passage_id=? ORDER BY {PACKET_ORDER} LIMIT 1""",
                                       (passage,)).fetchone()
                correction = not new_passage and prior["plate_key"] != effective["plate_key"]
                # A settings change alone cannot release held notifications.
                # The same old track's Update/Lost is not a new vehicle pass;
                # only a new effective canonical OCR correction releases a hold.
                if effective["id"] == packet:
                    db.execute("UPDATE passages SET ignore_notification_held=? WHERE id=?",
                               (int(effective["ignored"] or (prior["ignore_notification_held"] and not correction)), passage))
                due_ms = received_ms + SETTLE_MS
                if new_passage:
                    # Select exactly one rule. A camera-specific rule overrides
                    # the wildcard even when Off or its trigger does not match.
                    rule = db.execute("""SELECT camera,revision,mode,include_tester FROM alarm_rules
                                         WHERE camera IN (?,?) ORDER BY camera=? DESC LIMIT 1""",
                                      (camera, ALL_CAMERAS, camera)).fetchone()
                    if rule and rule["mode"] != "off" and (camera != TESTER_CAMERA or rule["include_tester"]):
                        db.execute("""INSERT INTO alarm_runs (passage_id, camera, revision, due_ms, plate)
                                      VALUES (?,?,?,?,?)""",
                                   (passage, rule["camera"], rule["revision"], due_ms, event.plate))
                else:
                    db.execute("UPDATE alarm_runs SET due_ms=? WHERE passage_id=? AND result='pending'",
                               (due_ms, passage))
                    if (effective["id"] == packet and correction and prior["ignore_notification_held"] and not effective["ignored"]
                            and -MAX_LIVE_FUTURE_MS <= received_ms - effective["capture_ms"] <= MAX_LIVE_AGE_MS):
                        # An ignored decision never attempted delivery. A fresh
                        # effective correction may settle again; dispatched,
                        # logged, held and unconfirmed runs are never retried.
                        db.execute("""UPDATE alarm_runs SET result='pending',due_ms=?,result_ms=NULL,detail=''
                                      WHERE passage_id=? AND result='ignored' AND deliveries='{}'""",
                                   (due_ms, passage))
            return {"packet_id": packet, "passage_id": passage, "duplicate": False}
        except TesterDisabledError:
            raise
        except (OSError, sqlite3.Error):
            # Reconciliation takes a writer lock and checks committed references before deleting.
            # If storage is still unavailable, the original error takes precedence.
            try:
                self.reconcile()
            except (OSError, sqlite3.Error, archives.ArchiveUnavailable):
                pass
            raise

    def _snapshot_registration(self, db: sqlite3.Connection, passage: str, new_passage: bool) -> None:
        ensure_initial_authorisation(db)
        row = db.execute(f"""SELECT p.registration_generation,p.review,latest.plate_key FROM passages p
                             JOIN packets latest ON latest.rowid=(SELECT rowid FROM packets WHERE passage_id=p.id
                                                                  ORDER BY {PACKET_ORDER} LIMIT 1)
                             WHERE p.id=?""", (passage,)).fetchone()
        generation = row["registration_generation"]
        if new_passage and has_directory(db):
            generation = int(db.execute("SELECT value FROM settings WHERE name='registration_generation'").fetchone()[0])
        registered = None
        if generation is not None and not row["review"]:
            registered = int(db.execute("""SELECT 1 FROM registration_membership WHERE plate_key=?
                                          AND added_generation<=? AND (removed_generation IS NULL OR removed_generation>?) LIMIT 1""",
                                       (row["plate_key"], generation, generation)).fetchone() is not None)
        status = None
        if registered is not None:
            offboarded = db.execute("""SELECT 1 FROM offboarded_membership WHERE plate_key=? AND added_generation<=?
                                      AND (removed_generation IS NULL OR removed_generation>?) LIMIT 1""",
                                   (row["plate_key"], generation, generation)).fetchone()
            status = "registered" if registered else "offboarded" if offboarded else "unregistered"
        db.execute("UPDATE passages SET history_plate_key=?,registered_at_read=?,registration_generation=?,site_status_at_read=? WHERE id=?",
                   (row["plate_key"], registered, generation, status, passage))

    def reconcile(self) -> None:
        # Full backups pin physical snapshot photos with a cross-process lock.
        # Database expiry may continue; defer unlink until the snapshot is read.
        from .backups import photo_cleanup_permission
        with photo_cleanup_permission(self.database.parent) as permitted:
            if not permitted:
                return
            self._reconcile_unpinned()

    def _reconcile_unpinned(self) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Published catalogue references commit with hot deletion; pending
            # archive copies still have their original hot references. Therefore
            # unavailable raw quarters cannot make a referenced JPG an orphan.
            # Build the complete ID set before deleting any file, and never hash
            # raw archives while holding the live writer lock.
            references = archives.referenced_images(db)
            for path in self.images.glob("*.jpg"):
                if len(path.stem) != 32 or any(char not in "0123456789abcdef" for char in path.stem):
                    continue
                if path.stem not in references:
                    path.unlink()

    def _summary(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict:
        archived = db.execute("SELECT quarter FROM main.archive_passages WHERE id=? AND NOT EXISTS "
                              "(SELECT 1 FROM main.passages WHERE id=?)", (row["id"], row["id"])).fetchone()
        # The read context has already validated the selected passage's quarter.
        # Join its indexed source tables directly: joining two UNION views makes
        # SQLite materialize the entire image catalogue for every displayed row.
        packet_table = "main.archive_packets" if archived else "main.packets"
        image_table = "main.archive_images" if archived else "main.images"
        arrival = "source_rowid" if archived else "rowid"
        order = PACKET_ORDER.replace("rowid", arrival)
        packets = db.execute(
            f"SELECT plate,direction,metadata FROM {packet_table} WHERE passage_id=? ORDER BY {order}",
            (row["id"],),
        ).fetchall()
        photos = db.execute(
            f"""SELECT image.id FROM {packet_table} packet JOIN {image_table} image ON image.packet_id=packet.id
                WHERE packet.passage_id=? ORDER BY packet.capture_ms DESC,packet.counter DESC,
                packet.received_ms DESC,packet.{arrival} DESC,image.position""",
            (row["id"],),
        ).fetchall()
        direction = next((packet["direction"] for packet in packets if packet["direction"] != "unknown"), "unknown")
        vehicle_view = next((view for packet in packets if (view := packet_view(packet["metadata"])) != "unknown"), "unknown")
        blacklist = db.execute("SELECT reason FROM blacklisted_plates WHERE plate_key=? AND enabled=1",
                               (plate_key(packets[0]["plate"]),)).fetchone()
        ignored = None if blacklist else db.execute(
            "SELECT reason FROM ignored_plates WHERE plate_key=? AND enabled=1", (plate_key(packets[0]["plate"]),)).fetchone()
        received = db.execute(f"SELECT received_ms FROM {packet_table} WHERE passage_id=? ORDER BY {arrival} LIMIT 1", (row["id"],)).fetchone()[0]
        return {"id": row["id"], "camera": row["camera"], "capture_ms": row["first_ms"],
                "archived": archived is not None, "archive_quarter": archived["quarter"] if archived else None,
                "server_received_ms": received,
                "plate": packets[0]["plate"], "direction": direction, "vehicle_view": vehicle_view,
                "blacklisted": blacklist is not None, "blacklist_reason": blacklist["reason"] if blacklist else "",
                "ignored": ignored is not None, "ignored_reason": ignored["reason"] if ignored else "",
                "registered_at_read": bool(row["registered_at_read"]) if row["registered_at_read"] is not None else None,
                "site_status_at_read": row["site_status_at_read"],
                "closed": bool(row["closed"]), "review": bool(row["review"]),
                "packets": len(packets), "images": len(photos), "photo_id": photos[0]["id"] if photos else None,
                "photo_expired": not photos and db.execute("SELECT 1 FROM expired_photos WHERE passage_id=?", (row["id"],)).fetchone() is not None,
                **vehicle_details(packets), **directory_details(db, plate_key(packets[0]["plate"]))}

    def passages(self, plate: str, camera: str, limit: int, *, partial_plate: bool = False,
                 start_ms: int | None = None, end_ms: int | None = None,
                 registration: str = "", include_ignored: bool = False,
                 include_archives: bool = False) -> list[dict]:
        args = passage_match_args(plate, camera, partial_plate, start_ms, end_ms, registration, include_ignored)
        if args is None:
            return []
        with archives.read_connection(self, include_archives=include_archives,
                                      start_ms=start_ms, end_ms=end_ms) as db:
            return self._matching_passages(db, args, limit)

    def passage_page(self, plate: str, camera: str, page: int, size: int, *,
                     start_ms: int | None = None, end_ms: int | None = None,
                     registration: str = "", include_ignored: bool = False,
                     include_archives: bool = False) -> tuple[list[dict], int, int]:
        args = passage_match_args(plate, camera, True, start_ms, end_ms, registration, include_ignored)
        if args is None:
            return [], 0, 1
        days = self.unregistered_history_days()
        history_start = max(0, start_ms - days * 86_400_000) if start_ms is not None else None
        with archives.read_connection(self, include_archives=include_archives,
                                      start_ms=history_start, end_ms=end_ms) as db:
            total = db.execute(f"SELECT COUNT(*) {PASSAGE_MATCH}", args).fetchone()[0]
            last = max(1, (total + size - 1) // size)
            page = min(page, last)
            rows = self._matching_passages(db, args, size, (page - 1) * size)
            if rows:
                keys = [plate_key(row["plate"]) for row in rows]
                for row, key in zip(rows, keys):
                    row["registered"] = row["site_status"] == "registered"
                    lower, upper = row["capture_ms"] - days * 86_400_000, row["capture_ms"]
                    # Live remains hot-only, but its configured previous-visit
                    # window may extend beyond the hot cutoff. Published compact
                    # catalogue counts need no raw-quarter I/O and use this same
                    # directory/Ignore snapshot. Archive reads already have a
                    # deduplicated view and have verified their lookback quarters.
                    sources = ('passages',) if include_archives else ('main.passages', 'main.archive_passages')
                    expressions = []
                    parameters = []
                    for status in ("site_status_at_read='unregistered'", 'registered_at_read IS NULL'):
                        pieces = []
                        for source in sources:
                            dedup = (' AND NOT EXISTS(SELECT 1 FROM main.passages current WHERE current.id=h.id)'
                                     if source == 'main.archive_passages' else '')
                            pieces.append(f"(SELECT count(*) FROM {source} h WHERE history_plate_key=? AND {status} "
                                          f"AND first_ms>=? AND first_ms<=? AND NOT {ignored_sql('h.history_plate_key')}{dedup})")
                            parameters.extend((key, lower, upper))
                        expressions.append('+'.join(pieces))
                    counts = db.execute(f'SELECT {expressions[0]} AS unregistered,{expressions[1]} AS unknown', parameters).fetchone()
                    # The column shows earlier visits, so remove this passage's own contribution.
                    row.update(history_days=days,
                               unregistered_passes=counts["unregistered"] - int(not row["ignored"] and row["site_status_at_read"] == "unregistered"),
                               history_unknown=counts["unknown"] - int(not row["ignored"] and row["registered_at_read"] is None))
            return rows, total, page

    def export_passages(self, plate: str, camera: str, limit: int, *,
                        start_ms: int | None = None, end_ms: int | None = None,
                        registration: str = "", include_ignored: bool = False,
                        include_archives: bool = False) -> list[dict] | None:
        """Return a complete report snapshot, or None if it would exceed the limit."""
        args = passage_match_args(plate, camera, True, start_ms, end_ms, registration, include_ignored)
        if args is None:
            return []
        with archives.read_connection(self, include_archives=include_archives,
                                      start_ms=start_ms, end_ms=end_ms) as db:
            rows = self._passage_rows(db, args, limit + 1)
            if len(rows) > limit:
                return None
            return [self._summary(db, row) for row in rows]

    def _matching_passages(self, db: sqlite3.Connection, args: tuple, limit: int, offset: int = 0) -> list[dict]:
        return [self._summary(db, row) for row in self._passage_rows(db, args, limit, offset)]

    def _passage_rows(self, db: sqlite3.Connection, args: tuple, limit: int, offset: int = 0) -> list[sqlite3.Row]:
        return db.execute(f"SELECT p.* {PASSAGE_MATCH} ORDER BY p.first_ms DESC, p.id DESC LIMIT ? OFFSET ?",
                          (*args, limit, offset)).fetchall()

    def report_passages(self, start_ms: int, end_ms: int, *, include_ignored: bool = False,
                        include_archives: bool = True):
        if type(include_ignored) is not bool:
            raise ValueError("Choose whether to include ignored reads.")
        with archives.read_connection(self, include_archives=include_archives,
                                      start_ms=start_ms, end_ms=end_ms) as db:
            rows = db.execute(f"""SELECT p.* FROM passages p WHERE first_ms>=? AND first_ms<?
                                  AND (? OR NOT {ignored_sql('p.history_plate_key')}) ORDER BY first_ms, id""",
                              (start_ms, end_ms, include_ignored))
            for row in rows:
                yield self._summary(db, row)

    def detail(self, passage: str, *, include_archives: bool = True) -> dict | None:
        with archives.read_connection(self, include_archives=include_archives,
                                      quarter_selector=lambda db: self._vehicle_quarters(db, passage)) as db:
            row = db.execute("SELECT * FROM passages WHERE id=?", (passage,)).fetchone()
            if row is None:
                return None
            return self._detail(db, row)

    @staticmethod
    def _vehicle_quarters(db: sqlite3.Connection, passage: str, *, history: bool = False) -> set[str]:
        """Select required evidence files inside the read context's snapshot.

        Current canonical identity is cached on each passage. Reading that hot
        catalogue does not require unrelated raw evidence to be available.
        """
        selected = db.execute("SELECT history_plate_key FROM main.passages WHERE id=?", (passage,)).fetchone()
        quarters = set()
        if selected is None:
            selected = db.execute("SELECT history_plate_key,quarter FROM main.archive_passages WHERE id=?", (passage,)).fetchone()
            if selected is None:
                return quarters
            quarters.add(selected['quarter'])
        if history:
            quarters.update(row[0] for row in db.execute(
                "SELECT DISTINCT quarter FROM main.archive_passages a WHERE history_plate_key=? "
                "AND NOT EXISTS(SELECT 1 FROM main.passages h WHERE h.id=a.id)", (selected['history_plate_key'],)))
        return quarters

    @staticmethod
    def _arrival_rows_sql() -> str:
        # Arrival anchors are global catalogue metadata, independent of which
        # vehicle's raw quarters this operation needs to verify.
        return """SELECT rowid AS arrival,id FROM main.passages UNION ALL
                  SELECT source_rowid AS arrival,id FROM main.archive_passages a
                  WHERE NOT EXISTS(SELECT 1 FROM main.passages h WHERE h.id=a.id)"""

    def _detail(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict:
        history = []
        cold = db.execute("SELECT 1 FROM main.passages WHERE id=?", (row["id"],)).fetchone() is None
        packet_table = "main.archive_packets" if cold else "main.packets"
        image_table = "main.archive_images" if cold else "main.images"
        order = PACKET_ORDER.replace("rowid", "source_rowid") if cold else PACKET_ORDER
        packets = db.execute(
            f"""SELECT id,capture_ms,received_ms,counter,plate,direction,state FROM {packet_table}
                WHERE passage_id=? ORDER BY {order}""", (row["id"],),
        )
        for packet in packets:
            images = db.execute(
                f"SELECT id,sha256,byte_count FROM {image_table} WHERE packet_id=? ORDER BY position",
                (packet["id"],),
            )
            history.append({**dict(packet), "images": [dict(image) for image in images]})
        return {**self._summary(db, row), "history": history}

    def vehicle_history(self, passage_id: str, page: int = 1, *, all_history: bool = False,
                        anchor: str | None = None, include_archives: bool = True) -> dict | None:
        """Exact effective-registration history, bounded to 25 rows per page.

        The latest 100 visible passages are the default. The arrival high-water
        token excludes later passages, including backdated arrivals. Its sentinel
        ID detects rowid reuse after retention. Corrections, list changes and
        retention may still change retained membership; this is not a frozen DB.
        """
        if type(page) is not int or type(all_history) is not bool:
            raise ValueError("Choose a valid vehicle history page and view.")
        supplied_anchor = anchor not in (None, "")
        with archives.read_connection(self, include_archives=include_archives,
                                      quarter_selector=lambda db: self._vehicle_quarters(db, passage_id, history=True)) as db:
            selected = db.execute(f"""SELECT p.*,p.rowid AS arrival_rowid,
                                            p.history_plate_key AS plate_key,
                                            {ignored_sql('p.history_plate_key')} AS ignored
                                       FROM passages p
                                       WHERE p.id=?""", (passage_id,)).fetchone()
            if selected is None:
                return None
            parsed_anchor = re.fullmatch(r"([1-9][0-9]{0,18}):([a-f0-9]{32})", anchor) if isinstance(anchor, str) else None
            if supplied_anchor and (not parsed_anchor or int(parsed_anchor[1]) > 9_223_372_036_854_775_807):
                raise ValueError("Refresh vehicle history; its page anchor is invalid.")
            selected_detail = self._detail(db, selected)
            anchor_reset = False
            if supplied_anchor:
                anchor_rowid = int(parsed_anchor[1])
                sentinel = db.execute("SELECT id FROM (" + self._arrival_rows_sql() + ") WHERE arrival=?", (anchor_rowid,)).fetchone()
                if sentinel is None or sentinel["id"] != parsed_anchor[2]:
                    anchor_reset = True
            if not supplied_anchor or anchor_reset:
                newest = db.execute("SELECT arrival,id FROM (" + self._arrival_rows_sql() + ") ORDER BY arrival DESC LIMIT 1").fetchone()
                anchor_rowid = newest["arrival"]
                anchor = f"{anchor_rowid}:{newest['id']}"
                if anchor_reset:
                    page = 1
            match = f"""FROM passages p WHERE p.history_plate_key=? AND p.rowid<=?
                         AND NOT {ignored_sql('p.history_plate_key')}"""
            args = (selected["plate_key"], anchor_rowid)
            available = db.execute("SELECT count(*) " + match, args).fetchone()[0]
            total = available if all_history else min(100, available)
            pages = max(1, (total + 24) // 25)
            page = max(1, min(page, pages))
            offset = (page - 1) * 25
            limit = min(25, total - offset)
            records = db.execute("SELECT p.* " + match + " ORDER BY p.first_ms DESC,p.id DESC LIMIT ? OFFSET ?",
                                 (*args, limit, offset)).fetchall()
            rows = [{**self._summary(db, row), "selected": row["id"] == passage_id} for row in records]
            selected_page = None
            if not selected["ignored"] and selected["arrival_rowid"] <= anchor_rowid:
                ahead = db.execute("SELECT count(*) " + match +
                                   " AND (p.first_ms>? OR (p.first_ms=? AND p.id>?))",
                                   (*args, selected["first_ms"], selected["first_ms"], passage_id)).fetchone()[0]
                if ahead < total:
                    selected_page = ahead // 25 + 1
            return {"rows": rows, "total": total, "available": available,
                    "page": page, "pages": pages, "all_history": all_history,
                    "anchor": anchor, "anchor_reset": anchor_reset,
                    "plate": selected_detail["plate"], "plate_key": selected["plate_key"],
                    "selected_detail": selected_detail,
                    "selected_in_history": selected_page is not None, "selected_page": selected_page}

    def image_path(self, image_id: str) -> Path | None:
        cold_time = None
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone():
                archived = db.execute("SELECT p.first_ms FROM archive_images i JOIN archive_passages p "
                                      "ON p.id=i.passage_id WHERE i.id=?", (image_id,)).fetchone()
                if archived is None:
                    return None
                cold_time = archived[0]
        if cold_time is not None:
            with archives.read_connection(self, start_ms=cold_time, end_ms=cold_time + 1) as db:
                if not db.execute("SELECT 1 FROM images WHERE id=?", (image_id,)).fetchone():
                    return None
        path = self.images / f"{image_id}.jpg"
        return path if path.is_file() else None

    def image_is_ignored(self, image_id: str) -> bool:
        """Allow the caller to apply its Admin-only gate to ignored evidence."""
        query = f"""SELECT {ignored_sql('p.history_plate_key')} AS ignored
                       FROM images i JOIN packets packet ON packet.id=i.packet_id
                       JOIN passages p ON p.id=packet.passage_id WHERE i.id=?"""
        with closing(self.connect()) as db:
            row = db.execute(query, (image_id,)).fetchone()
            if row is not None:
                return bool(row['ignored'])
            cold = db.execute("SELECT p.first_ms FROM archive_images i JOIN archive_passages p "
                              "ON p.id=i.passage_id WHERE i.id=?", (image_id,)).fetchone()
        if cold is None:
            return False
        with archives.read_connection(self, start_ms=cold[0], end_ms=cold[0] + 1) as db:
            row = db.execute(query, (image_id,)).fetchone()
            return bool(row and row["ignored"])

    def image_paths(self, image_ids) -> dict[str, Path]:
        """Authorise a bounded export's image IDs using one database connection.

        Canonical IDs make each path one filename under the configured image
        directory. Missing files, links/reparse points and unknown IDs are omitted.
        A later retention deletion is handled by the thumbnail reader as missing.
        """
        ids = set()
        for value in image_ids:
            if not isinstance(value, str) or len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
                continue
            ids.add(value)
            if len(ids) > 10_000:
                raise ValueError("Image lookup is limited to 10,000 unique export photos.")
        if not ids:
            return {}
        known = []
        ordered = sorted(ids)
        cold_ids = []
        cold_times = []
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            for offset in range(0, len(ordered), 900):
                chunk = ordered[offset:offset + 900]
                known.extend(row[0] for row in db.execute(
                    "SELECT id FROM images WHERE id IN (" + ",".join("?" for _ in chunk) + ")", chunk))
                cold = db.execute("SELECT i.id,p.first_ms FROM archive_images i JOIN archive_passages p "
                                  "ON p.id=i.passage_id WHERE i.id IN ("
                                  + ",".join("?" for _ in chunk) + ")", chunk).fetchall()
                cold_ids.extend(row['id'] for row in cold)
                cold_times.extend(row['first_ms'] for row in cold)
        if cold_times:
            with archives.read_connection(self, start_ms=min(cold_times), end_ms=max(cold_times) + 1) as db:
                for offset in range(0, len(cold_ids), 900):
                    chunk = cold_ids[offset:offset + 900]
                    known.extend(row[0] for row in db.execute(
                        "SELECT id FROM images WHERE id IN (" + ",".join("?" for _ in chunk) + ")", chunk))
        result = {}
        for image_id in known:
            path = self.images / f"{image_id}.jpg"
            try:
                info = path.lstat()
            except OSError:
                continue
            # One stat per path; do not follow a substituted photo symlink.
            if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
                result[image_id] = path
        return result
