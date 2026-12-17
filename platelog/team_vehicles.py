"""Manual Teams grant authorisation independently of imported vehicle records.

The caller renders these labels separately from imported owner and PSF fields.
Membership transitions preserve historical site status without rewriting passages.
"""

import re
import sqlite3
import unicodedata
from contextlib import closing
from uuid import uuid4

from .axis import plate_key
from .blacklist import validate_entry as validate_registration
from .directory import effective_memberships, ensure_initial_authorisation, record_membership_transition


MAX_NAME = 100
MAX_TEAMS = 500
MAX_TEAM_PLATES = 5_000
MAX_TOTAL_PLATES = 50_000
MAX_INPUT_BYTES = 256 * 1024
PREVIEW_PLATES = 5
_IDENTITY = re.compile(r"[0-9a-f]{32}\Z")


class TeamChanged(ValueError):
    """A stale form cannot overwrite or remove a newer team association."""


class TeamConflict(ValueError):
    """A registration is already associated with another team."""

    def __init__(self, plate: str, team_id: str, team_name: str):
        self.plate, self.team_id, self.team_name = plate, team_id, team_name
        super().__init__(f"Vehicle registration {plate} already belongs to team {team_name}. "
                         "Remove it from that team before assigning it to another team.")


def initialize_schema(db: sqlite3.Connection) -> None:
    """Add our own tables/index only; the caller owns the transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS vehicle_teams (
        id TEXT PRIMARY KEY NOT NULL,
        name_key TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        revision TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_vehicle_plates (
        plate_key TEXT PRIMARY KEY NOT NULL,
        plate TEXT NOT NULL CHECK(length(plate) BETWEEN 1 AND 32
            AND plate NOT GLOB '*[^A-Z0-9]*' AND plate_key=lower(plate)),
        team_id TEXT NOT NULL REFERENCES vehicle_teams(id) ON DELETE CASCADE
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS team_vehicle_members ON team_vehicle_plates(team_id,plate_key)")


def normalize_name(value: str) -> tuple[str, str]:
    if (not isinstance(value, str) or len(value) > MAX_NAME * 4
            or any(unicodedata.category(char).startswith("C") for char in value)):
        raise ValueError(f"Use 1–{MAX_NAME} characters for the team name, without control characters.")
    display = " ".join(unicodedata.normalize("NFKC", value).split())
    key = unicodedata.normalize("NFKC", display.casefold())
    if not 1 <= len(display) <= MAX_NAME or len(key) > MAX_NAME:
        raise ValueError(f"Use 1–{MAX_NAME} characters for the team name.")
    return key, display


def parse_plates(value: str) -> dict[str, str]:
    """Comma or line separated plates; spaces within a plate are removed."""
    if not isinstance(value, str):
        raise ValueError("Enter registrations separated by commas or new lines.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise ValueError("Enter registrations using letters and numbers.") from exc
    if size > MAX_INPUT_BYTES:
        raise ValueError("The registration list can contain up to 256 KiB of text.")
    result = {}
    for number, entry in enumerate(re.split(r"[,\r\n]", value), 1):
        if not entry.strip():
            continue
        try:
            plate, key, _ = validate_registration(entry, "")
        except ValueError as exc:
            raise ValueError(f"Registration entry {number}: {exc}") from exc
        result[key] = plate
        if len(result) > MAX_TEAM_PLATES:
            raise ValueError(f"One team can contain up to {MAX_TEAM_PLATES:,} registrations.")
    if not result:
        raise ValueError("Add at least one vehicle registration.")
    return result


def _identity(value: str) -> None:
    if not isinstance(value, str) or not _IDENTITY.fullmatch(value):
        raise ValueError("Choose a valid team.")


def _checked_team(db, team_id: str, revision: str):
    _identity(team_id)
    row = db.execute("SELECT id,name,revision FROM vehicle_teams WHERE id=?", (team_id,)).fetchone()
    if row is None or not isinstance(revision, str) or row["revision"] != revision:
        raise TeamChanged("This team changed or was removed. Reload Team vehicles before editing it.")
    return row


def _full_team(db, team_id: str) -> dict:
    row = db.execute("SELECT id,name,revision FROM vehicle_teams WHERE id=?", (team_id,)).fetchone()
    if row is None:
        raise LookupError("Team not found.")
    plates = [item[0] for item in db.execute("SELECT plate FROM team_vehicle_plates WHERE team_id=? "
                                           "ORDER BY plate_key LIMIT ?", (team_id, MAX_TEAM_PLATES + 1))]
    if len(plates) > MAX_TEAM_PLATES:
        raise ValueError("This team exceeds the supported registration limit.")
    return {**dict(row), "plate_count": len(plates), "plates": plates}


def get_team(store, team_id: str) -> dict:
    _identity(team_id)
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        return _full_team(db, team_id)


def list_teams(store) -> list[dict]:
    """Return at most five preview registrations per team, never every member."""
    with closing(store.connect()) as db:
        rows = db.execute("""SELECT t.id,t.name,t.revision,
            (SELECT count(*) FROM team_vehicle_plates p WHERE p.team_id=t.id) AS plate_count,
            coalesce((SELECT group_concat(plate,',') FROM
                (SELECT plate FROM team_vehicle_plates p WHERE p.team_id=t.id
                 ORDER BY plate_key LIMIT ?)), '') AS preview
            FROM vehicle_teams t ORDER BY t.name_key,t.id LIMIT ?""", (PREVIEW_PLATES, MAX_TEAMS + 1)).fetchall()
    if len(rows) > MAX_TEAMS:
        raise ValueError("The number of teams exceeds the supported limit.")
    return [{"id": row["id"], "name": row["name"], "revision": row["revision"],
             "plate_count": row["plate_count"], "preview_plates": row["preview"].split(",") if row["preview"] else []}
            for row in rows]


def save_team(store, name: str, plate_text: str, *, team_id: str = "", expected_revision: str = "") -> dict:
    name_key, display = normalize_name(name)
    plates = parse_plates(plate_text)
    if not isinstance(team_id, str) or not isinstance(expected_revision, str):
        raise ValueError("Choose a valid team and revision.")
    if team_id:
        _identity(team_id)
    elif expected_revision:
        raise TeamChanged("Reload Team vehicles before adding a team.")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = _checked_team(db, team_id, expected_revision) if team_id else None
        same_name = db.execute("SELECT id FROM vehicle_teams WHERE name_key=?", (name_key,)).fetchone()
        if same_name and same_name["id"] != team_id:
            raise ValueError("A team with this name already exists. Edit that team or choose another name.")
        if current is None and db.execute("SELECT count(*) FROM vehicle_teams").fetchone()[0] >= MAX_TEAMS:
            raise ValueError(f"Team vehicles can contain up to {MAX_TEAMS:,} teams.")
        ordered = sorted(plates)
        for offset in range(0, len(ordered), 500):
            batch = ordered[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            conflict = db.execute(f"""SELECT p.plate,t.id,t.name FROM team_vehicle_plates p
                JOIN vehicle_teams t ON t.id=p.team_id
                WHERE p.plate_key IN ({placeholders}) AND p.team_id<>?
                ORDER BY p.plate_key LIMIT 1""", (*batch, team_id)).fetchone()
            if conflict:
                raise TeamConflict(conflict["plate"], conflict["id"], conflict["name"])
        existing = {row[0] for row in db.execute("SELECT plate_key FROM team_vehicle_plates WHERE team_id=?", (team_id,))}
        total = db.execute("SELECT count(*) FROM team_vehicle_plates").fetchone()[0] - len(existing) + len(plates)
        if total > MAX_TOTAL_PLATES:
            raise ValueError(f"Team vehicles can contain up to {MAX_TOTAL_PLATES:,} registrations in total.")
        ensure_initial_authorisation(db)
        if current is not None and current["name"] == display and set(plates) == existing:
            return _full_team(db, team_id)
        before = effective_memberships(db)
        revision = uuid4().hex
        if current is None:
            team_id = uuid4().hex
            db.execute("INSERT INTO vehicle_teams(id,name_key,name,revision) VALUES (?,?,?,?)",
                       (team_id, name_key, display, revision))
        else:
            db.execute("UPDATE vehicle_teams SET name_key=?,name=?,revision=? WHERE id=?",
                       (name_key, display, revision, team_id))
        db.executemany("DELETE FROM team_vehicle_plates WHERE team_id=? AND plate_key=?",
                       ((team_id, key) for key in existing - plates.keys()))
        db.executemany("INSERT INTO team_vehicle_plates(plate_key,plate,team_id) VALUES (?,?,?)",
                       ((key, plates[key], team_id) for key in plates.keys() - existing))
        record_membership_transition(db, before, effective_memberships(db))
        store._audit(db, "Team vehicle group created" if current is None else "Team vehicle group updated")
        return _full_team(db, team_id)


def remove_plate(store, team_id: str, revision: str, plate: str) -> dict:
    if not isinstance(plate, str):
        raise ValueError("Choose a valid vehicle registration.")
    _, key, _ = validate_registration(plate, "")
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _checked_team(db, team_id, revision)
        ensure_initial_authorisation(db)
        before = effective_memberships(db)
        removed = db.execute("DELETE FROM team_vehicle_plates WHERE team_id=? AND plate_key=?", (team_id, key))
        if not removed.rowcount:
            raise TeamChanged("This registration is no longer in the selected team. Reload Team vehicles.")
        db.execute("UPDATE vehicle_teams SET revision=? WHERE id=?", (uuid4().hex, team_id))
        record_membership_transition(db, before, effective_memberships(db))
        store._audit(db, "Registration removed from team vehicle group")
        return _full_team(db, team_id)


def delete_team(store, team_id: str, revision: str) -> None:
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _checked_team(db, team_id, revision)
        ensure_initial_authorisation(db)
        before = effective_memberships(db)
        db.execute("DELETE FROM vehicle_teams WHERE id=?", (team_id,))
        record_membership_transition(db, before, effective_memberships(db))
        store._audit(db, "Team vehicle group deleted")


def teams_for_keys(db, keys) -> dict[str, dict]:
    """Batch-read labels without changing imported owner, PSF or status data."""
    if isinstance(keys, (str, bytes)):
        raise ValueError("Supply a list of vehicle registration keys.")
    try:
        values = iter(keys)
    except TypeError as exc:
        raise ValueError("Supply a list of vehicle registration keys.") from exc
    normalized = set()
    for number, value in enumerate(values, 1):
        if number > MAX_TOTAL_PLATES or not isinstance(value, str) or len(value) > 128:
            raise ValueError("The team lookup exceeds its supported registration limit.")
        key = plate_key(value)
        if key:
            normalized.add(key)
    ordered, result = sorted(normalized), {}
    for offset in range(0, len(ordered), 500):
        batch = ordered[offset:offset + 500]
        placeholders = ",".join("?" for _ in batch)
        for row in db.execute(f"""SELECT p.plate_key,t.id,t.name FROM team_vehicle_plates p
                JOIN vehicle_teams t ON t.id=p.team_id WHERE p.plate_key IN ({placeholders})""", batch):
            result[row["plate_key"]] = {"id": row["id"], "name": row["name"]}
    return result


def team_for_plate(db, plate: str) -> dict | None:
    return teams_for_keys(db, [plate]).get(plate_key(plate))
