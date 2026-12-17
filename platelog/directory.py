"""Effective site authorisation and imported people; camera payloads cannot set these."""
import json
from uuid import uuid4

STATUS_LABELS = {"registered": "Site Registered", "offboarded": "Offboarded User", "unregistered": "Site Unregistered"}
# Blacklisting is independent of the imported directory, but can narrow its viewer.
REGISTRATION_FILTER_LABELS = {"": "All vehicles", **STATUS_LABELS, "blacklisted": "Blacklisted"}
REGISTRATION_FILTER_ERROR = "Choose All vehicles, Site Registered, Offboarded User, Site Unregistered or Blacklisted."
SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicle_directory (
    plate_key TEXT PRIMARY KEY, plate TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('registered','offboarded')),
    cardholders TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS directory_status ON vehicle_directory(status,plate_key);
CREATE TABLE IF NOT EXISTS offboarded_membership (
    plate_key TEXT NOT NULL, added_generation INTEGER NOT NULL, removed_generation INTEGER,
    PRIMARY KEY(plate_key,added_generation)
);
CREATE UNIQUE INDEX IF NOT EXISTS offboarded_active ON offboarded_membership(plate_key) WHERE removed_generation IS NULL;
CREATE INDEX IF NOT EXISTS offboarded_closed ON offboarded_membership(removed_generation) WHERE removed_generation IS NOT NULL;
"""

class RegistrationChanged(ValueError):
    """The imported directory changed after the preview."""

def registered_sql(key: str) -> str:
    """A trusted internal key expression, never user-supplied SQL."""
    return (f"(EXISTS(SELECT 1 FROM team_vehicle_plates team_authorisation WHERE team_authorisation.plate_key={key}) "
            f"OR EXISTS(SELECT 1 FROM registered_plates site WHERE site.plate_key={key}))")


def status_for_key_sql(key: str) -> str:
    return f"""CASE WHEN {registered_sql(key)}
        THEN 'registered' WHEN EXISTS(SELECT 1 FROM vehicle_directory site WHERE site.plate_key={key} AND site.status='offboarded')
        THEN 'offboarded' ELSE 'unregistered' END"""


def status_sql(alias: str) -> str:
    return status_for_key_sql(f"{alias}.plate_key")


def has_directory(db) -> bool:
    """Either imported records or assigned Team vehicles establish a known list."""
    return bool(db.execute("""SELECT EXISTS(SELECT 1 FROM vehicle_directory)
                              OR EXISTS(SELECT 1 FROM team_vehicle_plates)""").fetchone()[0])


def effective_memberships(db, directory=None) -> tuple[set[str], set[str]]:
    source = ({row["plate_key"]: row["status"] for row in db.execute("SELECT plate_key,status FROM vehicle_directory")}
              if directory is None else {key: row[1] for key, row in directory.items()})
    teams = {row[0] for row in db.execute("SELECT plate_key FROM team_vehicle_plates")}
    registered = {key for key, state in source.items() if state == "registered"} | teams
    offboarded = {key for key, state in source.items() if state == "offboarded"} - registered
    return registered, offboarded


def record_membership_transition(db, before, after, *, force: bool = False) -> None:
    """Preserve authorisation at each saved passage generation, including OCR corrections."""
    if before == after and not force:
        return
    generation = int(db.execute("SELECT value FROM settings WHERE name='registration_generation'").fetchone()[0]) + 1
    for table, old, new in (("registration_membership", before[0], after[0]),
                            ("offboarded_membership", before[1], after[1])):
        db.executemany(f"UPDATE {table} SET removed_generation=? WHERE plate_key=? AND removed_generation IS NULL",
                       ((generation, key) for key in old - new))
        db.executemany(f"INSERT INTO {table} VALUES (?,?,NULL)", ((key, generation) for key in new - old))
    db.execute("UPDATE settings SET value=? WHERE name='registration_generation'", (str(generation),))


def ensure_initial_authorisation(db) -> None:
    """Lazy forward policy boundary, only inside an existing mutation transaction.

    Existing Teams were presentation-only before this policy. Their old passage
    generations and snapshots must never gain retroactive authorisation.
    """
    saved = db.execute("SELECT value FROM settings WHERE name='team_authorisation_policy'").fetchone()
    if saved:
        if saved[0] != "1":
            raise ValueError("Unsupported Team vehicle authorisation policy.")
        return
    before = tuple({row[0] for row in db.execute(f"SELECT plate_key FROM {table} WHERE removed_generation IS NULL")}
                   for table in ("registration_membership", "offboarded_membership"))
    record_membership_transition(db, before, effective_memberships(db))
    db.execute("INSERT INTO settings VALUES ('team_authorisation_policy','1')")


def details(db, key: str) -> dict:
    row = db.execute("""SELECT source.status,source.cardholders,team.id AS team_id,team.name AS team_name
        FROM (SELECT ? AS plate_key) requested
        LEFT JOIN vehicle_directory source ON source.plate_key=requested.plate_key
        LEFT JOIN team_vehicle_plates member ON member.plate_key=requested.plate_key
        LEFT JOIN vehicle_teams team ON team.id=member.team_id""", (key,)).fetchone()
    imported_status = row["status"] or "unregistered"
    status = "registered" if row["team_id"] else imported_status
    people = json.loads(row["cardholders"]) if row["cardholders"] else []
    names = list(dict.fromkeys(person["name"] for person in people if person["name"]))
    psfs = list(dict.fromkeys(person["psf"] for person in people if person["psf"]))
    return {"site_status": status, "registered": status == "registered", "cardholders": people,
            "imported_site_status": imported_status, "team_vehicle": bool(row["team_id"]),
            "team_id": row["team_id"] or "", "team_name": row["team_name"] or "",
            "shared_vehicle": len({(p["name"], p["psf"]) for p in people}) > 1,
            "cardholder_name": "; ".join(names), "psf_number": "; ".join(psfs),
            "registration_conflict": any(p["authorised"] for p in people) and any(not p["authorised"] for p in people)}

def changes(db, plates: dict[str, str], replace: bool, *, apply: bool,
            expected_revision=None, imported=None) -> dict:
    saved = db.execute("SELECT value FROM settings WHERE name='registered_plates_revision'").fetchone()
    revision = saved[0] if saved else ""
    if expected_revision is not None and expected_revision != revision:
        raise RegistrationChanged("The vehicle directory changed. Preview the file again before importing.")
    if apply:
        ensure_initial_authorisation(db)
    current = {row["plate_key"]: (row["plate"], row["status"], row["cardholders"])
               for row in db.execute("SELECT * FROM vehicle_directory")}
    cardholder_format = imported is not None and imported.source_format == "cardholders"
    incoming = {}
    for key, plate in plates.items():
        if not replace and not cardholder_format and key in current:
            incoming[key] = current[key]
            continue
        people = imported.cardholders.get(key, []) if cardholder_format else []
        status = "offboarded" if cardholder_format and key in imported.offboarded else "registered"
        incoming[key] = (plate, status, json.dumps(sorted(people,key=lambda p:(p['psf'],p['name'],p['authorised'])),ensure_ascii=True,sort_keys=True))
    added = incoming.keys() - current.keys()
    removed = current.keys() - incoming.keys() if replace else set()
    updated = {key for key in incoming.keys() & current.keys() if incoming[key] != current[key]}
    target = {} if replace else current.copy()
    target.update(incoming)
    if len(target) > 50_000:
        raise ValueError("The vehicle directory can hold up to 50,000 plates.")
    if apply and (added or removed or updated):
        record_membership_transition(db, effective_memberships(db, current), effective_memberships(db, target), force=True)
        db.executemany("DELETE FROM vehicle_directory WHERE plate_key=?", ((key,) for key in removed))
        db.executemany("""INSERT INTO vehicle_directory VALUES (?,?,?,?) ON CONFLICT(plate_key) DO UPDATE SET
                          plate=excluded.plate,status=excluded.status,cardholders=excluded.cardholders""",
                       ((key,*incoming[key]) for key in added|updated))
        # Keep the legacy active-list table compatible with existing deployments.
        db.execute("DELETE FROM registered_plates WHERE plate_key NOT IN (SELECT plate_key FROM vehicle_directory WHERE status='registered')")
        db.execute("""INSERT INTO registered_plates SELECT plate_key,plate FROM vehicle_directory WHERE status='registered'
                      ON CONFLICT(plate_key) DO UPDATE SET plate=excluded.plate""")
        db.execute("INSERT INTO settings VALUES ('registered_plates_revision',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (uuid4().hex,))
    return {"revision":revision,"total":len(target),"added":len(added),"removed":len(removed),"updated":len(updated),
            "registered":sum(row[1]=='registered' for row in target.values()),
            "offboarded":sum(row[1]=='offboarded' for row in target.values()),
            "existing":len(plates)-len(added),
            "sample":[{"plate":plates[key],"action":"Add" if key in added else "Update" if key in updated else "Keep",
                       "status":STATUS_LABELS[incoming[key][1]],
                       "cardholders":json.loads(incoming[key][2])} for key in list(plates)[:20]],
            "removed_sample":[current[key][0] for key in sorted(removed)[:20]]}
