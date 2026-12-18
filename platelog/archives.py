"""Verified, resumable quarterly archives with a compact searchable catalogue.

Raw evidence is committed to a local SQLite file and read back before the hot
transaction publishes its catalogue and removes the original rows. An interrupted
copy therefore leaves either the original hot rows, or a verified catalogue and
archive, never a cross-database transaction on which correctness depends.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, time as clock_time, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4
from zoneinfo import ZoneInfo

from .diagnostics import record_event


DEFAULT_SCHEDULE = {"enabled": True, "live_days": 90, "run_time": "02:00", "folder": ""}
DAY_MS = 86_400_000
BATCH_SIZE = 500
RETRY_MS = 300_000
READ_LOCK_TIMEOUT = 1.0
PROGRESS_INTERVAL = 1.0
_lock = RLock()
_verified: dict[str, tuple] = {}
RAW_TABLES = ("passages", "packets", "images", "expired_photos", "alarm_runs")
SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_files (
    quarter TEXT PRIMARY KEY, path TEXT NOT NULL, source_id TEXT NOT NULL,
    sha256 TEXT NOT NULL, byte_count INTEGER NOT NULL,
    passage_count INTEGER NOT NULL, packet_count INTEGER NOT NULL, image_count INTEGER NOT NULL,
    min_ms INTEGER NOT NULL, max_ms INTEGER NOT NULL, verified_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_watermarks (table_name TEXT PRIMARY KEY, last_rowid INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS archive_expired_photos (
    passage_id TEXT PRIMARY KEY, source_rowid INTEGER NOT NULL, quarter TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_pending (
    quarter TEXT PRIMARY KEY, path TEXT NOT NULL, source_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_receipts (
    id TEXT PRIMARY KEY, quarter TEXT NOT NULL, passage_ids TEXT NOT NULL, sha256 TEXT NOT NULL
);
"""


class ArchiveUnavailable(ValueError):
    """An archive cannot safely participate; callers must not return partial data."""


def _columns(db: sqlite3.Connection, table: str) -> list[tuple[str, str]]:
    return [(row[1], row[2] or "BLOB") for row in db.execute(f'PRAGMA main.table_info("{table}")')]


def _quoted(columns) -> str:
    return ",".join('"' + name.replace('"', '""') + '"' for name in columns)


def init_schema(db: sqlite3.Connection) -> None:
    """Add only archive tables/markers; never change existing data or settings."""
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)
    for table in ("passages", "packets", "images"):
        columns = _columns(db, table)
        definitions = [f'"{name}" {kind}' + (" PRIMARY KEY" if name == "id" else "")
                       for name, kind in columns]
        definitions += ["source_rowid INTEGER NOT NULL" + (" UNIQUE" if table != "images" else ""),
                        "quarter TEXT NOT NULL"]
        if table == "images":
            definitions += ["passage_id TEXT NOT NULL", "capture_ms INTEGER NOT NULL"]
        db.execute(f'CREATE TABLE IF NOT EXISTS "archive_{table}" ({",".join(definitions)})')
        expected = [name for name, _ in columns] + ["source_rowid", "quarter"]
        if table == "images":
            expected += ["passage_id", "capture_ms"]
        actual = [row[1] for row in db.execute(f'PRAGMA table_info("archive_{table}")')]
        if actual != expected:
            raise ArchiveUnavailable("The archive catalogue schema needs a supported upgrade.")
    db.execute("CREATE INDEX IF NOT EXISTS archive_passage_order ON archive_passages(first_ms DESC,id DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_passage_history ON archive_passages(history_plate_key,site_status_at_read,first_ms)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_passage_quarter ON archive_passages(quarter)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_passage_track ON archive_passages(camera,profile,area,runtime_id,first_ms)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_packet_passage ON archive_packets(passage_id,capture_ms DESC,counter DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_packet_plate ON archive_packets(plate_key)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS archive_packet_key ON archive_packets(camera,fingerprint)")
    db.execute("CREATE INDEX IF NOT EXISTS archive_image_packet ON archive_images(packet_id,position)")
    db.execute("INSERT OR IGNORE INTO settings VALUES ('archive_adopted','1')")
    db.execute("INSERT OR IGNORE INTO settings VALUES ('archive_source_id',?)", (uuid4().hex,))


def archive_adopted(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM settings WHERE name='archive_adopted' AND value='1'").fetchone() is not None


def next_rowid(db: sqlite3.Connection, table: str) -> int:
    if table not in {"passages", "packets"}:
        raise ValueError("Only passage and packet arrival IDs use an archive watermark.")
    saved = db.execute("SELECT last_rowid FROM archive_watermarks WHERE table_name=?", (table,)).fetchone()
    highest = max(saved[0] if saved else 0,
                  db.execute(f'SELECT coalesce(max(rowid),0) FROM main."{table}"').fetchone()[0],
                  db.execute(f'SELECT coalesce(max(source_rowid),0) FROM "archive_{table}"').fetchone()[0])
    if highest >= 9_223_372_036_854_775_807:
        raise ArchiveUnavailable("The arrival sequence has reached its supported limit.")
    result = highest + 1
    db.execute("INSERT INTO archive_watermarks VALUES (?,?) ON CONFLICT(table_name) DO UPDATE SET last_rowid=excluded.last_rowid",
               (table, result))
    return result


def archived_packet(db: sqlite3.Connection, camera: str, fingerprint: str):
    return db.execute("SELECT id,passage_id FROM archive_packets WHERE camera=? AND fingerprint=?",
                      (camera, fingerprint)).fetchone()


def referenced_images(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT id FROM main.images UNION SELECT id FROM archive_images")}


def _archive_schedule(saved: str | None) -> dict:
    try:
        result = {**DEFAULT_SCHEDULE, **(json.loads(saved) if saved else {})}
    except (TypeError, ValueError) as error:
        raise ArchiveUnavailable("The archive settings cannot be read.") from error
    if (type(result["enabled"]) is not bool or type(result["live_days"]) is not int or
        not 1 <= result["live_days"] <= 3650 or not isinstance(result["run_time"], str) or
        not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", result["run_time"]) or
        not isinstance(result["folder"], str)):
        raise ArchiveUnavailable("The archive settings are invalid. Review them in Admin.")
    return result


def archive_schedule(store) -> dict:
    return _archive_schedule(store.setting("archive_schedule"))


def _scheduled_attempt_succeeded(attempt: dict, saved_status: str | None) -> bool:
    if "completed" in attempt:
        return attempt["completed"] is True
    # Older versions recorded only the claim and a general archive status.
    # Match the exact attempt time so yesterday's status cannot satisfy today.
    at_ms = attempt.get("at_ms")
    if not saved_status or type(at_ms) is not int or at_ms < 0:
        return False
    status = json.loads(saved_status)
    attempted_at = datetime.fromtimestamp(at_ms / 1000, timezone.utc).isoformat(timespec="seconds")
    return (status.get("result") == "written" and
            status.get("attempted_at") == status.get("last_success") == attempted_at)


def scheduled_archive_complete(store, current: datetime) -> bool:
    """Check the scheduled archive's completion for the given site-local day."""
    with closing(store.connect()) as db:
        settings = dict(db.execute("SELECT name,value FROM settings WHERE name IN "
                                   "('archive_schedule','archive_last_attempt','archive_status')"))
    config = _archive_schedule(settings.get("archive_schedule"))
    if not config["enabled"]:
        return True
    attempt = json.loads(settings.get("archive_last_attempt") or "{}")
    return (attempt.get("date") == current.date().isoformat() and
            attempt.get("revision", "") == config.get("revision", "") and
            _scheduled_attempt_succeeded(attempt, settings.get("archive_status")))


def _plain(path: Path, *, directory: bool) -> os.stat_result:
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ArchiveUnavailable("Archive paths must not contain symbolic links or reparse points.")
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise ArchiveUnavailable("The archive path is not a regular " + ("folder." if directory else "file."))
        return info
    except OSError as error:
        raise ArchiveUnavailable("An archive folder or file is unavailable. Check its original local path and service permissions.") from error


def archive_folder(value: str, default_root: Path) -> Path:
    if not isinstance(value, str) or len(value) > 1024 or any(ord(char) < 32 for char in value):
        raise ValueError("Enter a local archive folder of at most 1024 characters.")
    if value.replace("/", "\\").startswith("\\\\"):
        raise ValueError("Archives require an absolute local folder; UNC and device paths are not supported.")
    folder = Path(value) if value else Path(default_root)
    if not folder.is_absolute() or ".." in folder.parts:
        raise ValueError("Enter an absolute local archive folder.")
    if os.name == "nt":
        if not re.fullmatch(r"[A-Za-z]:", folder.drive):
            raise ValueError("Archives require a local fixed drive.")
        if ctypes.windll.kernel32.GetDriveTypeW(str(folder.anchor)) != 3:
            raise ValueError("Archives require a local fixed drive, not a mapped or removable drive.")
    for parent in reversed((folder, *folder.parents)):
        if parent.exists() or parent.is_symlink():
            _plain(parent, directory=True)
    return folder


def _existing_folder(path: Path) -> Path:
    folder = archive_folder(str(path), path)
    _plain(folder, directory=True)
    return folder


def _probe(folder: Path) -> None:
    _existing_folder(folder)
    probe = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".platelog-archive-check-", delete=False) as output:
            probe = Path(output.name)
            output.write(b"PlateLog archive permission test\n")
            output.flush()
            os.fsync(output.fileno())
        if probe.read_bytes() != b"PlateLog archive permission test\n":
            raise ArchiveUnavailable("The archive folder test file could not be read back correctly.")
    except OSError as error:
        raise ArchiveUnavailable("PlateLog cannot write, read and remove a test file in this local archive folder.") from error
    finally:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError as error:
                raise ArchiveUnavailable("PlateLog could not remove its archive folder test file.") from error


def check_archive_folder(store, value: str) -> None:
    folder = archive_folder(value, store.database.parent / "archives")
    if not value:
        folder.mkdir(exist_ok=True)
    _probe(folder)
    record_event(store.database.parent, "archive.folder_test", "archive", outcome="passed")


def save_archive_schedule(store, *, enabled: bool, live_days: int, run_time: str, folder: str) -> dict:
    if type(enabled) is not bool or type(live_days) is not int or not 1 <= live_days <= 3650:
        raise ValueError("Choose whether nightly archiving is enabled and keep 1 to 3650 days online.")
    if not isinstance(run_time, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", run_time):
        raise ValueError("Enter an archive run time in HH:MM format.")
    destination = archive_folder(folder, store.database.parent / "archives")
    if folder:
        _existing_folder(destination)
    config = dict(enabled=enabled, live_days=live_days, run_time=run_time, folder=folder, revision=uuid4().hex)
    store.set_setting("archive_schedule", json.dumps(config),
                      f"Nightly archives {'enabled' if enabled else 'paused'}; keep {live_days} days online. Existing archives retained.")
    return config


def archive_status(store) -> dict:
    saved = store.setting("archive_status")
    return json.loads(saved) if saved else {"result": "never", "message": "No archive has run yet.",
                                          "passages": 0, "packets": 0, "photos": 0, "files": 0, "quarter_count": 0}


class _ArchiveProgress:
    """Publish actual work without adding an audit row for every hash chunk."""

    def __init__(self, store, status, scheduled_claim=None):
        self.store, self.status = store, status
        self.scheduled_claim = scheduled_claim
        self.last_written = time.monotonic()

    def report(self, phase, label, completed, total, unit, *, force=False, failed_phase=None):
        previous = self.status.get("progress", {})
        if total is not None and completed > total:
            total = None  # A file/workload changed; no reliable percentage exists.
        progress = dict(phase=phase, label=label, completed=completed, total=total, unit=unit)
        if failed_phase is not None:
            progress["failed_phase"] = failed_phase
        self.status.update(progress=progress, message=label)
        now = time.monotonic()
        if not force and phase == previous.get("phase") and now - self.last_written < PROGRESS_INTERVAL:
            return
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT INTO settings VALUES ('archive_status',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                       (json.dumps(self.status, separators=(",", ":")),))
            if self.scheduled_claim is not None and self.status["result"] == "written":
                completed = {**json.loads(self.scheduled_claim), "completed": True}
                db.execute("UPDATE settings SET value=? WHERE name='archive_last_attempt' AND value=?",
                           (json.dumps(completed), self.scheduled_claim))
        self.last_written = now


def quarter_for(capture_ms: int) -> str:
    date = datetime.fromtimestamp(capture_ms / 1000, timezone.utc)
    return f"{date.year:04d}-Q{(date.month - 1) // 3 + 1}"


def _identity(path: Path) -> tuple:
    info = _plain(path, directory=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _digest(path: Path, *, progress=None) -> str:
    digest = hashlib.sha256()
    completed = 0
    total = path.stat().st_size if progress is not None else None
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            completed += len(chunk)
            if progress is not None:
                progress(completed, total)
    return digest.hexdigest()


def _open_raw(path: Path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def _verify_file(path: Path, source_id: str, quarter: str, expected_sha: str | None = None, *, progress=None) -> tuple[str, tuple]:
    _existing_folder(path.parent)
    before = _identity(path)
    if progress is not None:
        progress(0, before[2])
    if expected_sha is not None and _verified.get(str(path)) == (before, expected_sha, source_id, quarter):
        if progress is not None:
            progress(before[2], before[2])
        return expected_sha, before
    try:
        with closing(_open_raw(path)) as raw:
            if raw.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ArchiveUnavailable("An archive failed its SQLite integrity check.")
            info = dict(raw.execute("SELECT name,value FROM archive_info"))
            if info.get("source_id") != source_id or info.get("quarter") != quarter or info.get("format") != "1":
                raise ArchiveUnavailable("An archive belongs to a different database, quarter or format.")
        digest = _digest(path, progress=progress)
        after = _identity(path)
        if after != before or expected_sha is not None and digest != expected_sha:
            raise ArchiveUnavailable("An archive changed or failed its recorded SHA-256 check. No events were removed.")
    except (OSError, sqlite3.Error) as error:
        raise ArchiveUnavailable("An archive is unavailable or corrupt. Restore its original verified file before continuing.") from error
    _verified[str(path)] = (after, digest, source_id, quarter)
    return digest, after


def validate_catalog(db: sqlite3.Connection, root: Path, *, start_ms=None, end_ms=None, quarters=None, progress=None) -> list[dict]:
    # Each original path is authoritative. A destination change never makes old
    # evidence silently disappear or causes an implicit relocation.
    if quarters is not None and (not isinstance(quarters, (set, frozenset)) or
                                 any(not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-Q[1-4]", value) for value in quarters)):
        raise ArchiveUnavailable("The requested archive quarter scope is invalid.")
    selected = tuple(sorted(quarters)) if quarters is not None else ()
    scope = "1" if quarters is None else ("quarter IN (" + ",".join("?" for _ in selected) + ")" if selected else "0")
    if db.execute(f"""SELECT 1 FROM archive_passages p WHERE (? IS NULL OR first_ms>=?) AND (? IS NULL OR first_ms<?)
                     AND {scope} AND NOT EXISTS(SELECT 1 FROM archive_files f WHERE f.quarter=p.quarter) LIMIT 1""",
                  (start_ms, start_ms, end_ms, end_ms, *selected)).fetchone():
        raise ArchiveUnavailable("Archived events have no verified file catalogue. Restore the matching database and archive files.")
    rows = db.execute(f"SELECT * FROM archive_files WHERE (? IS NULL OR max_ms>=?) AND (? IS NULL OR min_ms<?) AND {scope} ORDER BY quarter",
                      (start_ms, start_ms, end_ms, end_ms, *selected)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        if not re.fullmatch(r"[0-9]{4}-Q[1-4]", item["quarter"]):
            raise ArchiveUnavailable("The archive catalogue has an invalid quarter.")
        path = Path(item["path"])
        archive_folder(str(path.parent), root / "archives")
        if not path.is_absolute() or path.name != f"platelog-{item['quarter']}.sqlite3":
            raise ArchiveUnavailable("An archive has an invalid catalogued local path.")
        result.append(item)
    sizes = [_plain(Path(item["path"]), directory=False).st_size for item in result] if progress is not None else []
    total = sum(sizes)
    completed = 0
    if progress is not None:
        progress(0, total, 0, len(result))
    for index, item in enumerate(result):
        def verified_bytes(done, file_total):
            # The final identity/SHA check still rejects a changed file. Until
            # then, do not invent a percentage from an out-of-date file size.
            known_total = total if file_total == sizes[index] and done <= file_total else None
            progress(completed + done, known_total, index, len(result))
        _, identity = _verify_file(Path(item["path"]), item["source_id"], item["quarter"], item["sha256"],
                                   progress=verified_bytes if progress is not None else None)
        completed += identity[2]
        if progress is not None:
            progress(completed, total if completed <= total else None, index + 1, len(result))
    return result


@contextmanager
def _read_lock(include_archives: bool):
    if not include_archives:
        yield
        return
    # RLock keeps nested reads in this thread safe without making another
    # request wait for an entire initial migration or backfill.
    if not _lock.acquire(timeout=READ_LOCK_TIMEOUT):
        raise ArchiveUnavailable("Archiving is in progress; try again shortly.")
    try:
        yield
    finally:
        _lock.release()


@contextmanager
def read_connection(store, *, include_archives=True, start_ms=None, end_ms=None, quarter_selector=None):
    """One snapshot; compact hot indexes avoid SQLite's attached-database limit."""
    if type(include_archives) is not bool:
        raise ValueError("Choose whether archived events are included.")
    with _read_lock(include_archives), closing(store.connect()) as db:
        db.execute("BEGIN")
        if include_archives:
            # Trusted Store callbacks determine the needed quarters from the
            # same snapshot as their selected passage/effective OCR identity.
            selected = quarter_selector(db) if quarter_selector is not None else None
            catalogue = validate_catalog(db, store.database.parent, start_ms=start_ms, end_ms=end_ms, quarters=selected)
            if not catalogue:
                # Even an empty UNION view can make SQLite materialise correlated
                # searches and lose the hot tables' indexes. No cold quarter is
                # needed here, so retain the original indexed main-table plan.
                yield db
                return
            quarters = ",".join("'" + item["quarter"] + "'" for item in catalogue)
            scope = f"a.quarter IN ({quarters})" if quarters else "0"
            for table in ("passages", "packets", "images"):
                names = [name for name, _ in _columns(db, table)]
                columns = _quoted(names)
                db.execute(f'CREATE TEMP VIEW "{table}" AS '
                           f'SELECT rowid AS rowid,{columns} FROM main."{table}" UNION ALL '
                           f'SELECT source_rowid AS rowid,{columns} FROM main."archive_{table}" a '
                           f'WHERE {scope} AND NOT EXISTS(SELECT 1 FROM main."{table}" h WHERE h.id=a.id)')
            db.execute(f"""CREATE TEMP VIEW expired_photos AS
                          SELECT rowid AS rowid,passage_id FROM main.expired_photos UNION ALL
                          SELECT source_rowid AS rowid,passage_id FROM main.archive_expired_photos a
                          WHERE {scope} AND NOT EXISTS(SELECT 1 FROM main.expired_photos h WHERE h.passage_id=a.passage_id)""")
        yield db


@contextmanager
def _writer_lock(root: Path):
    path = root / ".platelog-archive.lock"
    if path.exists() or path.is_symlink():
        _plain(path, directory=False)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"0")
        os.lseek(descriptor, 0, os.SEEK_SET)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ArchiveUnavailable("Another archive operation is already running.") from error
        yield
    finally:
        os.close(descriptor)


def _snapshot(db, ids: list[str]) -> dict:
    placeholders = ",".join("?" for _ in ids)
    result = {}
    for table in RAW_TABLES:
        columns = _columns(db, table)
        if not columns:
            continue
        if table == "passages":
            where = f"id IN ({placeholders})"
        elif table == "images":
            where = f"packet_id IN(SELECT id FROM main.packets WHERE passage_id IN ({placeholders}))"
        else:
            where = f"passage_id IN ({placeholders})"
        result[table] = {"columns": columns,
                         "rows": [tuple(row) for row in db.execute(f'SELECT rowid,* FROM main."{table}" WHERE {where} ORDER BY rowid', ids)]}
    return result


def _raw_schema(raw, snapshot, source_id, quarter):
    raw.execute("CREATE TABLE IF NOT EXISTS archive_info(name TEXT PRIMARY KEY,value TEXT NOT NULL)")
    existing = dict(raw.execute("SELECT name,value FROM archive_info"))
    if existing and any(existing.get(key) != value for key, value in
                        (("source_id", source_id), ("quarter", quarter), ("format", "1"))):
        raise ArchiveUnavailable("An existing archive has an unexpected identity. The live events were kept.")
    for key, value in (("source_id", source_id), ("quarter", quarter), ("format", "1")):
        raw.execute("INSERT OR IGNORE INTO archive_info VALUES (?,?)", (key, value))
    for table, values in snapshot.items():
        primary = "id" if table in {"passages", "packets", "images"} else "passage_id"
        definitions = [f'"{name}" {kind}' + (" PRIMARY KEY" if name == primary else "")
                       for name, kind in values["columns"]]
        raw.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({",".join(definitions)},_source_rowid INTEGER NOT NULL)')
        expected = [name for name, _ in values["columns"]] + ["_source_rowid"]
        if [row[1] for row in raw.execute(f'PRAGMA table_info("{table}")')] != expected:
            raise ArchiveUnavailable("An existing archive has an incompatible evidence schema.")


def _copy_raw(path, source_id, quarter, snapshot, ids):
    # An uncommitted previous copy is safe to replace: the authoritative hot
    # snapshot remains present until catalogue publication commits.
    with closing(sqlite3.connect(path, timeout=5)) as raw, raw:
        raw.execute("PRAGMA journal_mode=DELETE")
        raw.execute("PRAGMA synchronous=FULL")
        _raw_schema(raw, snapshot, source_id, quarter)
        placeholders = ",".join("?" for _ in ids)
        if "images" in snapshot:
            raw.execute(f"DELETE FROM images WHERE packet_id IN(SELECT id FROM packets WHERE passage_id IN ({placeholders}))", ids)
        for table in ("expired_photos", "alarm_runs", "packets", "passages"):
            if table in snapshot:
                raw.execute(f'DELETE FROM "{table}" WHERE {"id" if table == "passages" else "passage_id"} IN ({placeholders})', ids)
        for table, values in snapshot.items():
            columns = [name for name, _ in values["columns"]]
            explicit_rowid = table in {"passages", "packets"}
            names = (["rowid"] if explicit_rowid else []) + columns + ["_source_rowid"]
            rows = [((row[0],) if explicit_rowid else ()) + row[1:] + (row[0],) for row in values["rows"]]
            raw.executemany(f'INSERT INTO "{table}" ({_quoted(names)}) VALUES ({",".join("?" for _ in names)})', rows)
    with path.open("r+b") as evidence:
        os.fsync(evidence.fileno())


def _verify_snapshot(path, snapshot, ids):
    with closing(_open_raw(path)) as raw:
        placeholders = ",".join("?" for _ in ids)
        for table, values in snapshot.items():
            columns = _quoted(name for name, _ in values["columns"])
            if table == "passages":
                where = f"id IN ({placeholders})"
            elif table == "images":
                where = f"packet_id IN(SELECT id FROM packets WHERE passage_id IN ({placeholders}))"
            else:
                where = f"passage_id IN ({placeholders})"
            rows = [tuple(row) for row in raw.execute(f'SELECT _source_rowid,{columns} FROM "{table}" WHERE {where} ORDER BY _source_rowid', ids)]
            if rows != values["rows"]:
                raise ArchiveUnavailable("The copied archive evidence did not match the live events. No events were removed.")
            if table in {"passages", "packets"} and raw.execute(f'SELECT 1 FROM "{table}" WHERE rowid!=_source_rowid LIMIT 1').fetchone():
                raise ArchiveUnavailable("The archive did not preserve original arrival IDs.")


def _logical_digest(snapshot):
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _raw_snapshot(raw, ids):
    placeholders = ",".join("?" for _ in ids)
    result = {}
    for table in RAW_TABLES:
        columns = [(row[1], row[2] or "BLOB") for row in raw.execute(f'PRAGMA table_info("{table}")')
                   if row[1] != "_source_rowid"]
        if not columns:
            continue
        if table == "passages":
            where = f"id IN ({placeholders})"
        elif table == "images":
            where = f"packet_id IN(SELECT id FROM packets WHERE passage_id IN ({placeholders}))"
        else:
            where = f"passage_id IN ({placeholders})"
        rows = [tuple(row) for row in raw.execute(
            f'SELECT _source_rowid,{_quoted(name for name, _ in columns)} FROM "{table}" WHERE {where} ORDER BY _source_rowid', ids)]
        result[table] = {"columns": columns, "rows": rows}
    return result


def _check_recovery_identities(store, raw):
    """An interrupted copy can only contain hot or already published identities.

    A newer quarter file paired with an older main backup must not be silently
    adopted. Photos are deliberately excluded: their references expire normally.
    """
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        for table in ("passages", "packets"):
            if not raw.execute(f'PRAGMA table_info("{table}")').fetchone():
                continue  # A repaired, provably empty first file has no rows yet.
            source = raw.execute(f'SELECT id,_source_rowid FROM "{table}"')
            while rows := source.fetchmany(BATCH_SIZE):
                ids = [row[0] for row in rows]
                placeholders = ",".join("?" for _ in ids)
                known = dict(db.execute(
                    f'SELECT id,rowid FROM main."{table}" WHERE id IN ({placeholders}) UNION '
                    f'SELECT id,source_rowid FROM main."archive_{table}" WHERE id IN ({placeholders})', (*ids, *ids)))
                if any(known.get(row[0]) != row[1] for row in rows):
                    raise ArchiveUnavailable("The main database and archive contain different event identities. Restore a matching backup set; no archive file was replaced.")


def _recover_pending(store, *, progress=None, verification_progress=None):
    """Validate every previously committed logical batch before adopting a new
    whole-file digest after an interrupted append. An orphan is never searchable.
    """
    with closing(store.connect()) as db:
        pending = [dict(row) for row in db.execute("SELECT * FROM archive_pending ORDER BY quarter")]
    if progress is not None:
        progress(0, len(pending))
    for index, item in enumerate(pending):
        path = Path(item["path"])
        _existing_folder(path.parent)
        with closing(store.connect()) as db:
            catalogue = db.execute("SELECT * FROM archive_files WHERE quarter=?", (item["quarter"],)).fetchone()
            receipts = db.execute("SELECT * FROM archive_receipts WHERE quarter=? ORDER BY id", (item["quarter"],)).fetchall()
        if path.exists():
            _plain(path, directory=False)
            # SQLite may need a writable connection to roll back its own hot
            # journal after process termination. Never remove journal files.
            with closing(sqlite3.connect(path, timeout=5)) as recovering, recovering:
                if recovering.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ArchiveUnavailable("An interrupted archive failed its SQLite integrity check.")
                if catalogue is None and not receipts:
                    tables = dict(recovering.execute("SELECT name,type FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"))
                    info = dict(recovering.execute("SELECT name,value FROM archive_info")) if tables.get("archive_info") == "table" else {}
                    if not info:
                        # The first copy can stop before its identity transaction
                        # commits. Reinitialise only a provably empty file owned
                        # by this pending intent; never adopt nonempty evidence.
                        if (any(name not in {*RAW_TABLES, "archive_info"} or kind != "table" for name, kind in tables.items()) or
                            any(recovering.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone()
                                for table in RAW_TABLES if table in tables)):
                            raise ArchiveUnavailable("An interrupted first archive has unexpected evidence. The live events were kept.")
                        recovering.execute("CREATE TABLE IF NOT EXISTS archive_info(name TEXT PRIMARY KEY,value TEXT NOT NULL)")
                        recovering.executemany("INSERT INTO archive_info VALUES (?,?)",
                                               (("source_id", item["source_id"]), ("quarter", item["quarter"]), ("format", "1")))
            digest, identity = _verify_file(path, item["source_id"], item["quarter"], progress=verification_progress)
            with closing(_open_raw(path)) as raw:
                _check_recovery_identities(store, raw)
                for receipt in receipts:
                    if _logical_digest(_raw_snapshot(raw, json.loads(receipt["passage_ids"]))) != receipt["sha256"]:
                        raise ArchiveUnavailable("An interrupted archive failed its committed evidence checks. Restore the verified archive; live events were kept.")
            if _identity(path) != identity:
                raise ArchiveUnavailable("An archive changed during recovery. No live events were removed.")
        elif catalogue is not None or receipts:
            raise ArchiveUnavailable("A previously committed archive is missing at its original local path.")
        else:
            digest, identity = None, None
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if catalogue is not None:
                db.execute("UPDATE archive_files SET sha256=?,byte_count=? WHERE quarter=?",
                           (digest, identity[2], item["quarter"]))
            # Keep the first-file recovery authority until catalogue publication.
            # An existing uncatalogued file without this intent is a mismatched
            # restore/conflict, not a normal interrupted move.
            if catalogue is not None or identity is None:
                db.execute("DELETE FROM archive_pending WHERE quarter=?", (item["quarter"],))
        if progress is not None:
            progress(index + 1, len(pending))


def _index_batch(db, snapshot, quarter):
    packet_passages = {}
    for table in ("passages", "packets", "images"):
        values = snapshot[table]
        columns = [name for name, _ in values["columns"]]
        names = columns + ["source_rowid", "quarter"]
        if table == "images":
            names += ["passage_id", "capture_ms"]
        for original in values["rows"]:
            content = list(original[1:])
            entry = dict(zip(columns, content))
            if table == "packets":
                packet_passages[entry["id"]] = (entry["passage_id"], entry["capture_ms"])
                metadata = json.loads(entry["metadata"])
                content[columns.index("metadata")] = json.dumps({"vehicle_info": metadata.get("vehicle_info")}, separators=(",", ":"))
            values_to_insert = content + [original[0], quarter]
            if table == "images":
                values_to_insert += list(packet_passages[entry["packet_id"]])
            db.execute(f'INSERT INTO "archive_{table}" ({_quoted(names)}) VALUES ({",".join("?" for _ in names)})', values_to_insert)
    for row in snapshot.get("expired_photos", {}).get("rows", []):
        db.execute("INSERT INTO archive_expired_photos VALUES (?,?,?)", (row[1], row[0], quarter))
    for table in ("passages", "packets"):
        highest = max((row[0] for row in snapshot[table]["rows"]), default=0)
        db.execute("INSERT INTO archive_watermarks VALUES (?,?) ON CONFLICT(table_name) DO UPDATE SET last_rowid=max(last_rowid,excluded.last_rowid)",
                   (table, highest))


def _after_raw_commit(path: Path) -> None:
    """Fault-injection seam: a crash here must leave all hot evidence intact."""


def _move_batch(store, destination, ids, quarter, now_ms, *, verification_progress=None):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        snapshot = _snapshot(db, ids)
        source_id = db.execute("SELECT value FROM settings WHERE name='archive_source_id'").fetchone()[0]
        catalogue = db.execute("SELECT * FROM archive_files WHERE quarter=?", (quarter,)).fetchone()
        pending = db.execute("SELECT * FROM archive_pending WHERE quarter=?", (quarter,)).fetchone()
        if db.execute("SELECT 1 FROM archive_passages WHERE id IN (" + ",".join("?" for _ in ids) + ") LIMIT 1", ids).fetchone():
            raise ArchiveUnavailable("Live and archive identities overlap unexpectedly. The live events were kept.")
        path = Path(catalogue["path"]) if catalogue else destination / f"platelog-{quarter}.sqlite3"
        if catalogue:
            _verify_file(path, source_id, quarter, catalogue["sha256"])
        elif path.exists() or path.is_symlink():
            if pending is None or pending["path"] != str(path) or pending["source_id"] != source_id:
                raise ArchiveUnavailable("An uncatalogued archive already exists without matching recovery intent. Restore the matching main database and archive files; no archive file was replaced.")
            _verify_file(path, source_id, quarter)
    _existing_folder(path.parent)
    # Persist an intent before changing an existing quarterly file. Recovery can
    # distinguish an interrupted legitimate append from an unexplained mismatch.
    with closing(store.connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO archive_pending VALUES (?,?,?)", (quarter, str(path), source_id))
    _copy_raw(path, source_id, quarter, snapshot, ids)
    _after_raw_commit(path)
    _verify_snapshot(path, snapshot, ids)
    # Full-file hashing is intentionally outside the hot write transaction.
    digest, identity = _verify_file(path, source_id, quarter, progress=verification_progress)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if _snapshot(db, ids) != snapshot or _identity(path) != identity:
            raise ArchiveUnavailable("Events changed while being archived. They remain live; retry the archive.")
        _index_batch(db, snapshot, quarter)
        counts = db.execute("SELECT count(*),min(first_ms),max(first_ms) FROM archive_passages WHERE quarter=?", (quarter,)).fetchone()
        packets = db.execute("SELECT count(*) FROM archive_packets WHERE quarter=?", (quarter,)).fetchone()[0]
        photos = db.execute("SELECT count(*) FROM archive_images WHERE quarter=?", (quarter,)).fetchone()[0]
        db.execute("""INSERT INTO archive_files VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(quarter) DO UPDATE SET
                      sha256=excluded.sha256,byte_count=excluded.byte_count,passage_count=excluded.passage_count,
                      packet_count=excluded.packet_count,image_count=excluded.image_count,min_ms=excluded.min_ms,
                      max_ms=excluded.max_ms,verified_ms=excluded.verified_ms""",
                   (quarter, str(path), source_id, digest, identity[2], counts[0], packets, photos, counts[1], counts[2], now_ms))
        db.execute("INSERT INTO archive_receipts VALUES (?,?,?,?)",
                   (uuid4().hex, quarter, json.dumps(ids), _logical_digest(snapshot)))
        placeholders = ",".join("?" for _ in ids)
        db.execute(f"DELETE FROM images WHERE packet_id IN(SELECT id FROM packets WHERE passage_id IN ({placeholders}))", ids)
        db.execute(f"DELETE FROM expired_photos WHERE passage_id IN ({placeholders})", ids)
        db.execute(f"DELETE FROM alarm_runs WHERE passage_id IN ({placeholders})", ids)
        db.execute(f"DELETE FROM packets WHERE passage_id IN ({placeholders})", ids)
        db.execute(f"DELETE FROM passages WHERE id IN ({placeholders})", ids)
        db.execute("DELETE FROM archive_pending WHERE quarter=?", (quarter,))
    return len(ids), len(snapshot["packets"]["rows"]), len(snapshot["images"]["rows"]), quarter


def archive_now(store, *, now_ms=None, scheduled_claim=None) -> dict:
    now_ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if type(now_ms) is not int or now_ms < 0:
        raise ValueError("Use a valid archive time.")
    previous = archive_status(store)
    status = {"result": "error", "message": "The archive did not complete.",
              "attempted_at": datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(timespec="seconds"),
              "passages": 0, "packets": 0, "photos": 0, "files": 0, "quarter_count": 0,
              "last_success": previous.get("last_success")}
    progress = None
    with _lock, _writer_lock(store.database.parent):
        try:
            status.update(result="running", message="Preparing archive verification.",
                          progress=dict(phase="preparing", label="Preparing archive verification.",
                                        completed=0, total=None, unit="steps"))
            store.set_setting("archive_status", json.dumps(status), "Quarterly archive started.")
            progress = _ArchiveProgress(store, status, scheduled_claim)
            config = archive_schedule(store)
            destination = archive_folder(config["folder"], store.database.parent / "archives")
            if not config["folder"]:
                destination.mkdir(exist_ok=True)
            _probe(destination)
            progress.report("recovering", "Checking interrupted archive files.", 0, None, "files")
            _recover_pending(store,
                progress=lambda done, total: progress.report("recovering", "Checking interrupted archive files.", done, total, "files"),
                verification_progress=lambda done, total: progress.report("verifying", "Verifying interrupted archive data.", done, total, "bytes"))
            progress.report("verifying", "Checking the archive file catalogue.", 0, None, "bytes")
            with closing(store.connect()) as db:
                validate_catalog(db, store.database.parent,
                    progress=lambda done, total, files_done, files_total: progress.report(
                        "verifying", f"Verifying archived files ({files_done} of {files_total} checked).", done, total, "bytes"))
            cutoff = now_ms - config["live_days"] * DAY_MS
            def eligible_count():
                with closing(store.connect()) as db:
                    return db.execute("""SELECT count(*) FROM passages p WHERE first_ms<? AND last_ms<?
                        AND NOT EXISTS(SELECT 1 FROM alarm_runs a WHERE a.passage_id=p.id AND result IN ('pending','dispatching','dispatched'))""",
                        (cutoff, cutoff)).fetchone()[0]
            progress.report("archiving", "Archiving eligible older passages.", 0, eligible_count(), "passages")
            quarters = set()
            while True:
                with closing(store.connect()) as db:
                    rows = db.execute("""SELECT id,first_ms FROM passages p WHERE first_ms<? AND last_ms<?
                                         AND NOT EXISTS(SELECT 1 FROM alarm_runs a WHERE a.passage_id=p.id AND result IN ('pending','dispatching','dispatched'))
                                         ORDER BY first_ms,id LIMIT ?""", (cutoff, cutoff, BATCH_SIZE)).fetchall()
                if not rows:
                    break
                quarter = quarter_for(rows[0]["first_ms"])
                ids = [row["id"] for row in rows if quarter_for(row["first_ms"]) == quarter]
                moved, packets, photos, quarter = _move_batch(store, destination, ids, quarter, now_ms,
                    verification_progress=lambda done, total: progress.report(
                        "verifying", "Verifying copied archive data.", done, total, "bytes"))
                status["passages"] += moved
                status["packets"] += packets
                status["photos"] += photos
                quarters.add(quarter)
                status["files"] = len(quarters)
                progress.report("archiving", "Archiving eligible older passages.", status["passages"],
                                status["passages"] + eligible_count(), "passages", force=True)
            with closing(store.connect()) as db:
                status["quarter_count"] = db.execute("SELECT count(*) FROM archive_files").fetchone()[0]
            status.update(result="written", message=f"Archived {status['passages']:,} passages. Existing archives retained.",
                          last_success=datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat(timespec="seconds"))
        except (ArchiveUnavailable, OSError, sqlite3.Error, ValueError) as error:
            status["result"] = "error"
            status["message"] = str(error) if isinstance(error, ArchiveUnavailable) else "Archive failed; unverified live events were kept. Check the local folder, disk space and permissions."
        status["completed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        current = status.get("progress", {})
        if progress is not None:
            if status["result"] == "written":
                progress.report("complete", status["message"], 1, 1, "steps", force=True)
            else:
                progress.report("error", status["message"], current.get("completed", 0), current.get("total"),
                                current.get("unit", "steps"), force=True, failed_phase=current.get("phase"))
        store.set_setting("archive_status", json.dumps(status), "Quarterly archive: " + status["message"])
        record_event(store.database.parent,
                     "archive.completed" if status["result"] == "written" else "archive.failed", "archive",
                     outcome=status["result"], passages=status["passages"], packets=status["packets"],
                     photos=status["photos"], files=status["files"])
    return status


def archive_due(store, display_zone, now=None) -> dict | None:
    config = archive_schedule(store)
    if not config["enabled"]:
        return None
    saved_zone = store.setting("display_timezone")
    zone = ZoneInfo(saved_zone) if saved_zone else display_zone
    current = (now or datetime.now(timezone.utc)).astimezone(zone)
    if current.time() < clock_time.fromisoformat(config["run_time"]):
        return None
    now_ms = int(current.timestamp() * 1000)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT value FROM settings WHERE name='archive_last_attempt'").fetchone()
        previous = json.loads(last[0]) if last else {}
        # A backward clock change must not repeat a later attempted day. A failed
        # job retries at most every five minutes; a successful day stays claimed
        # unless an administrator explicitly saves a new schedule revision.
        if previous.get("date", "") > current.date().isoformat():
            return None
        if (previous.get("date") == current.date().isoformat() and
            previous.get("revision", "") == config.get("revision", "")):
            saved_status = db.execute("SELECT value FROM settings WHERE name='archive_status'").fetchone()
            if (_scheduled_attempt_succeeded(previous, saved_status[0] if saved_status else None)
                    or now_ms - previous.get("at_ms", now_ms) < RETRY_MS):
                return None
        claim = json.dumps({"date": current.date().isoformat(), "revision": config.get("revision", ""),
                            "at_ms": now_ms, "completed": False})
        db.execute("INSERT INTO settings VALUES ('archive_last_attempt',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (claim,))
    return archive_now(store, now_ms=now_ms, scheduled_claim=claim)
