"""Write the previous local calendar day's passages as a scheduled CSV."""

import csv
import json
import os
import stat
import tempfile
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from threading import Lock
from uuid import uuid4
from zoneinfo import ZoneInfo

from .store import Store
from .archives import ArchiveUnavailable
from .diagnostics import record_event
from .directory import STATUS_LABELS
from .report_identity import team_report_identity


DEFAULT_SCHEDULE = {"enabled": False, "run_time": "00:05", "folder": "", "include_ignored": False}
REPORT_CATCHUP_DAYS = 7
REPORT_WARNING_GRACE = timedelta(minutes=10)
HEADERS = ("Plate", "Device capture time", "Server received time", "Camera", "Direction", "Make", "Model", "Colour",
           "Event count", "Photo count", "Passage ID", "Site status", "Status at read", "Name", "PSF #",
           "Ignored", "Ignore reason", "View")
_export_lock = Lock()
_schedule_lock = Lock()
_folder_check_lock = Lock()


def report_schedule(store: Store) -> dict:
    saved = store.setting("daily_csv_schedule")
    return {**DEFAULT_SCHEDULE, **json.loads(saved)} if saved else DEFAULT_SCHEDULE.copy()


def save_report_schedule(store: Store, *, enabled: bool, run_time: str, folder: str,
                         include_ignored: bool, now: datetime | None = None) -> None:
    config = {"enabled": enabled, "run_time": run_time, "folder": folder, "include_ignored": include_ignored}
    with _schedule_lock:
        current = report_schedule(store)
        if all(current[key] == value for key, value in config.items()):
            return
        # Editing time or ignored-read filtering at the same active destination
        # keeps its report calendar. Enabling a new destination starts a new one.
        if enabled and current["enabled"] and folder == current["folder"] and current.get("revision"):
            config.update(revision=current["revision"], configured_at=current["configured_at"])
        else:
            config.update(revision=uuid4().hex, configured_at=(now or datetime.now(timezone.utc)).isoformat())
        activity = "Daily CSV schedule enabled" if enabled else "Daily CSV schedule disabled"
        store.set_setting("daily_csv_schedule", json.dumps(config), activity)


def _report_target(schedule: dict, day: date) -> Path:
    return report_folder(schedule["folder"]) / f"platelog-{day.isoformat()}.csv"


def _report_progress(schedule: dict, status: dict, current: datetime) -> tuple[dict, date, date]:
    cutoff = time.fromisoformat(schedule["run_time"])
    due = datetime.combine(current.date(), cutoff, current.tzinfo)
    latest = current.date() - timedelta(days=1 if current >= due else 2)
    if status.get("date") and status.get("file") and schedule.get("revision", "") == status.get("revision", ""):
        last_day = date.fromisoformat(status["date"])
        if Path(status["file"]) == _report_target(schedule, last_day):
            next_day = last_day + timedelta(days=1) if status.get("result") in {"written", "exists"} else last_day
            return status, next_day, latest

    configured = schedule.get("configured_at")
    first = (datetime.fromisoformat(configured).astimezone(current.tzinfo).date() - timedelta(days=1)
             if configured else current.date() - timedelta(days=1))
    return {}, first, latest


def report_warning(schedule: dict, status: dict, zone: timezone | ZoneInfo, now: datetime) -> str | None:
    if not schedule.get("enabled"):
        return None
    current = now.astimezone(zone)
    last, pending, latest = _report_progress(schedule, status, current)
    if last.get("result") == "error":
        return f"Scheduled day report for {pending.isoformat()} failed."
    if pending <= latest:
        due = datetime.combine(pending + timedelta(days=1), time.fromisoformat(schedule["run_time"]), zone)
        if current >= due + REPORT_WARNING_GRACE:
            return f"Scheduled day reports are overdue from {pending.isoformat()}."
    if last.get("missed_from"):
        return f"Older scheduled day reports may be missing from {last['missed_from']}. Check Reports."
    return None


def report_folder(value: str) -> Path:
    if len(value) > 1024:
        raise ValueError("Use a destination folder of at most 1024 characters.")
    if any(ord(character) < 32 for character in value) or value.replace("/", "\\").startswith(("\\\\.\\", "\\\\?\\")):
        raise ValueError("Enter an absolute report folder on the server, or a UNC share on Windows.")
    folder = Path(value)
    if not folder.is_absolute():
        raise ValueError("Enter an absolute report folder on the server, or a UNC share on Windows.")
    return folder


def check_report_folder(value: str) -> None:
    """Test the destination with the service's own file permissions."""
    folder = report_folder(value)
    if not _folder_check_lock.acquire(blocking=False):
        raise ValueError("A destination folder test is already running. Try again shortly.")
    try:
        _check_folder_access(folder)
    finally:
        _folder_check_lock.release()


def _check_folder_access(folder: Path) -> None:
    try:
        if not stat.S_ISDIR(folder.stat().st_mode):
            raise ValueError("The destination is a file. Choose an existing folder.")
    except (FileNotFoundError, NotADirectoryError) as error:
        raise ValueError("The destination folder does not exist on the PlateLog server.") from error
    except OSError as error:
        raise ValueError(f"PlateLog could not access the destination folder. {error.strerror or error}.") from error

    probe = None
    sample = b"PlateLog destination folder check\n"
    action = "create or write a test file"
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=folder, prefix=".platelog-check-", suffix=".tmp", delete=False) as output:
            probe = Path(output.name)
            output.write(sample)
            output.flush()
            os.fsync(output.fileno())
        action = "read the test file back"
        with probe.open("rb") as input_file:
            if input_file.read(len(sample) + 1) != sample:
                raise ValueError("The test file contents did not match what PlateLog wrote.")
    except OSError as error:
        raise ValueError(f"PlateLog could not {action} in the destination folder. {error.strerror or error}.") from error
    finally:
        if probe is not None:
            try:
                probe.unlink(missing_ok=True)
            except OSError as error:
                raise ValueError(f"PlateLog could not remove its test file {probe.name}. {error.strerror or error}.") from error


def csv_text(value: str | None) -> str:
    text = value or ""
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + text
    return text


def write_report(store: Store, target: Path, start: datetime, end: datetime, *, include_ignored: bool = False) -> int:
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    count = 0
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=target.parent,
                                         prefix=".platelog-", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            writer = csv.writer(output)
            writer.writerow(HEADERS)
            with closing(store.report_passages(start_ms, end_ms, include_ignored=include_ignored)) as passages:
                for row in passages:
                    captured = datetime.fromtimestamp(row["capture_ms"] / 1000, start.tzinfo)
                    received = datetime.fromtimestamp(row["server_received_ms"] / 1000, start.tzinfo)
                    name, psf = team_report_identity(row)
                    writer.writerow((csv_text(row["plate"]), captured.isoformat(timespec="seconds"),
                                     received.isoformat(timespec="seconds"),
                                     csv_text(row["camera"]), row["direction"], csv_text(row["make"]),
                                     csv_text(row["model"]), csv_text(row["colour"]), row["packets"],
                                     row["images"], row["id"], STATUS_LABELS.get(row.get("site_status"), "Site Unregistered"),
                                     STATUS_LABELS.get(row.get("site_status_at_read"), "Unknown"),
                                     csv_text(name), csv_text(psf),
                                     "Yes" if row.get("ignored") else "No", csv_text(row.get("ignored_reason")),
                                     csv_text((row.get("vehicle_view") or "unknown").title())))
                    count += 1
            output.flush()
            os.fsync(output.fileno())
        if os.name == "nt":
            temporary.rename(target)  # Windows rename fails if the report exists.
        else:
            os.link(temporary, target)  # Atomically publish without replacing an existing report.
        return count
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_due_report(store: Store, display_zone: timezone | ZoneInfo, now: datetime | None = None) -> None:
    # A web listener restart can leave its previous export thread finishing a network write.
    if not _export_lock.acquire(blocking=False):
        return
    try:
        _export_due_report(store, display_zone, now)
    finally:
        _export_lock.release()


def _export_due_report(store: Store, display_zone: timezone | ZoneInfo, now: datetime | None) -> None:
    schedule = report_schedule(store)
    if not schedule["enabled"]:
        return
    saved_zone = store.setting("display_timezone")
    zone = ZoneInfo(saved_zone) if saved_zone else display_zone
    current = (now or datetime.now(timezone.utc)).astimezone(zone)
    saved = store.setting("daily_csv_status")
    previous = json.loads(saved) if saved else {}
    last, pending, latest = _report_progress(schedule, previous, current)
    if pending > latest:
        return
    day = max(pending, latest - timedelta(days=REPORT_CATCHUP_DAYS - 1))
    target = _report_target(schedule, day)
    status = {"file": str(target), "date": day.isoformat(), "attempted_at": current.isoformat(timespec="seconds"),
              "revision": schedule.get("revision", "")}
    if last.get("missed_from") or day > pending:
        status["missed_from"] = last.get("missed_from") or pending.isoformat()

    def record_existing_report():
        # Validate the expected headers without reading an existing report's
        # data or claiming it was created by the current run.
        info = target.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            status.update(result="error", message="An existing report path is not a regular file. It was kept.")
            return
        with target.open("rb") as existing:
            first_line = existing.readline(1024).rstrip(b"\r\n")
        headers = b",".join(header.encode("utf-8") for header in HEADERS)
        if first_line.removeprefix(b"\xef\xbb\xbf") == headers:
            status.update(result="exists", message="A report file with the expected headers already exists for this date.")
        else:
            status.update(result="error", message="An existing file has unexpected headers. It was kept. Check the report folder.")

    try:
        try:
            record_existing_report()
        except FileNotFoundError:
            start = datetime.combine(day, time.min, zone)
            end = datetime.combine(day + timedelta(days=1), time.min, zone)
            try:
                count = write_report(store, target, start, end, include_ignored=schedule["include_ignored"] is True)
            except FileExistsError:
                record_existing_report()
                count = None
            if count is not None:
                unit = "passage" if count == 1 else "passages"
                status.update(result="written", message=f"Wrote {count:,} {unit}.")
    except (OSError, ArchiveUnavailable) as exc:
        record_event(store.database.parent, "csv.failed", "csv", level="error", error=exc)
        status.update(result="error", message=(exc.strerror or str(exc)) if isinstance(exc, OSError) else str(exc))
    activity = f"Daily CSV for {day} · {status['message']}"
    if status["result"] == "error" and all(last.get(key) == status[key] for key in ("file", "result", "message")):
        return
    with _schedule_lock:
        if report_schedule(store) == schedule:
            store.set_setting("daily_csv_status", json.dumps(status), activity)
            record_event(store.database.parent, "csv.completed", "csv", outcome=status["result"])
