"""Imported vehicle status and linked cardholders; camera payloads cannot set these."""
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

def status_sql(alias: str) -> str:
    return f"""CASE WHEN EXISTS(SELECT 1 FROM registered_plates site WHERE site.plate_key={alias}.plate_key)
        THEN 'registered' WHEN EXISTS(SELECT 1 FROM vehicle_directory site WHERE site.plate_key={alias}.plate_key AND site.status='offboarded')
        THEN 'offboarded' ELSE 'unregistered' END"""

def details(db, key: str) -> dict:
    row = db.execute("SELECT status,cardholders FROM vehicle_directory WHERE plate_key=?", (key,)).fetchone()
    status = row["status"] if row else "unregistered"
    people = json.loads(row["cardholders"]) if row else []
    names = list(dict.fromkeys(person["name"] for person in people if person["name"]))
    psfs = list(dict.fromkeys(person["psf"] for person in people if person["psf"]))
    return {"site_status": status, "registered": status == "registered", "cardholders": people,
            "shared_vehicle": len({(p["name"], p["psf"]) for p in people}) > 1,
            "cardholder_name": "; ".join(names), "psf_number": "; ".join(psfs),
            "registration_conflict": any(p["authorised"] for p in people) and any(not p["authorised"] for p in people)}

def changes(db, plates: dict[str, str], replace: bool, *, apply: bool,
            expected_revision=None, imported=None) -> dict:
    saved = db.execute("SELECT value FROM settings WHERE name='registered_plates_revision'").fetchone()
    revision = saved[0] if saved else ""
    if expected_revision is not None and expected_revision != revision:
        raise RegistrationChanged("The vehicle directory changed. Preview the file again before importing.")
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
        generation = int(db.execute("SELECT value FROM settings WHERE name='registration_generation'").fetchone()[0]) + 1
        for table, state in (("registration_membership", "registered"), ("offboarded_membership", "offboarded")):
            old = {key for key,row in current.items() if row[1] == state}
            new = {key for key,row in target.items() if row[1] == state}
            db.executemany(f"UPDATE {table} SET removed_generation=? WHERE plate_key=? AND removed_generation IS NULL",
                           ((generation,key) for key in old-new))
            db.executemany(f"INSERT INTO {table} VALUES (?,?,NULL)", ((key,generation) for key in new-old))
        db.executemany("DELETE FROM vehicle_directory WHERE plate_key=?", ((key,) for key in removed))
        db.executemany("""INSERT INTO vehicle_directory VALUES (?,?,?,?) ON CONFLICT(plate_key) DO UPDATE SET
                          plate=excluded.plate,status=excluded.status,cardholders=excluded.cardholders""",
                       ((key,*incoming[key]) for key in added|updated))
        # Keep the legacy active-list table compatible with existing deployments.
        db.execute("DELETE FROM registered_plates WHERE plate_key NOT IN (SELECT plate_key FROM vehicle_directory WHERE status='registered')")
        db.execute("""INSERT INTO registered_plates SELECT plate_key,plate FROM vehicle_directory WHERE status='registered'
                      ON CONFLICT(plate_key) DO UPDATE SET plate=excluded.plate""")
        db.execute("UPDATE settings SET value=? WHERE name='registration_generation'", (str(generation),))
        db.execute("INSERT INTO settings VALUES ('registered_plates_revision',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (uuid4().hex,))
    return {"revision":revision,"total":len(target),"added":len(added),"removed":len(removed),"updated":len(updated),
            "registered":sum(row[1]=='registered' for row in target.values()),
            "offboarded":sum(row[1]=='offboarded' for row in target.values()),
            "existing":len(plates)-len(added),
            "sample":[{"plate":plates[key],"action":"Add" if key in added else "Update" if key in updated else "Keep",
                       "status":STATUS_LABELS[incoming[key][1]],
                       "cardholders":json.loads(incoming[key][2])} for key in list(plates)[:20]],
            "removed_sample":[current[key][0] for key in sorted(removed)[:20]]}
