"""Show and stage offline update packages without granting the web app elevation."""

from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .admin_ui import field
from .recovery import RecoveryError, plain_path
from .updates import MAX_UPDATE_ZIP_BYTES, inspect_update, read_release


PACKAGE_NAME = "PlateLog-Windows-Offline.zip"
STAGING_DIR = "update-staging"
HEX = r"[0-9a-f]{64}"
COMMIT = r"[0-9a-f]{40}"
STATES = {"preparing": "Preparing", "applying": "Applying", "succeeded": "Update complete",
          "rolled_back": "Rolled back", "failed": "Update failed", "attention": "Action needed"}


def release_for(profile, data_dir: Path) -> dict | None:
    if os.name != "nt" or profile is None:
        return None
    try:
        if profile.data_dir != data_dir.resolve():
            return None
        release = read_release(profile.package_dir)
    except (OSError, ValueError):
        return None
    return release if release.get("distribution") == "windows-server" else None


def staging_directory(data_dir: Path, *, create: bool = False) -> Path:
    path = plain_path(data_dir) / STAGING_DIR
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    return plain_path(path)


def _json_record(path: Path, maximum=32768) -> dict:
    try:
        with plain_path(path, file=True).open("rb") as source:
            content = source.read(maximum + 1)
        if len(content) <= maximum:
            value = json.loads(content.decode("utf-8-sig"))
            if isinstance(value, dict) and value.get("schema_version") == 1:
                return value
    except (OSError, ValueError):
        pass
    return {}


def staged_update(data_dir: Path, current_commit: str) -> dict:
    try:
        directory = staging_directory(data_dir)
        record = _json_record(directory / "staged.json")
        if not (record.get("current_commit") == current_commit and record.get("status") == "ready"
                and re.fullmatch(HEX, str(record.get("sha256", "")))
                and re.fullmatch(COMMIT, str(record.get("target_commit", "")))):
            return {}
        stat = plain_path(directory / PACKAGE_NAME, file=True).stat()
        if (stat.st_size, stat.st_mtime_ns) == (record.get("bytes"), record.get("mtime_ns")):
            return record
    except (OSError, RecoveryError):
        pass
    return {}


def stage_package(upload: Path, digest: str, current: dict, folder: Path) -> dict:
    inspection = inspect_update(upload, digest, current)
    if inspection["status"] != "ready":
        return inspection
    stat = upload.stat()
    metadata = {"schema_version": 1, "status": "ready", "current_commit": inspection["current_commit"],
                "target_commit": inspection["target_commit"], "target_version": inspection.get("target_version"),
                "sha256": digest, "bytes": stat.st_size,
                "mtime_ns": stat.st_mtime_ns, "staged_at": datetime.now(timezone.utc).isoformat()}
    temporary_record = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, prefix=".stage-record-", delete=False) as temp:
            temporary_record = Path(temp.name)
            json.dump(metadata, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(upload, folder / PACKAGE_NAME)
        os.replace(temporary_record, folder / "staged.json")
    finally:
        if temporary_record:
            temporary_record.unlink(missing_ok=True)
    return inspection


def _revision(value) -> str:
    return value[:12] if isinstance(value, str) and re.fullmatch(COMMIT, value) else "Unknown"


def _version(version, commit) -> str:
    return escape(version) if isinstance(version, str) and len(version) <= 32 else _revision(commit)


def _status_time(value) -> str:
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).strftime("%d %b %Y %H:%M UTC")
        except (ValueError, OverflowError):
            pass
    return "—"


def _windows_command(profile) -> str:
    script = str(profile.package_dir / "Update-PlateLog.ps1").replace("'", "''")
    settings = str(profile.configuration_dir / "installation.json").replace("'", "''")
    return (f"& '{script}' -SettingsPath '{settings}' "
            "-UseStaged -ExpectedSha256 '<SHA-256 from the approved release channel>'")


def updates_panel(store, csrf: str, profile, release: dict, latest_backup: str, *, recovery_hold=False) -> str:
    data_dir = store.database.parent
    current = release.get("commit")
    staged = staged_update(data_dir, current)
    status = _json_record(profile.configuration_dir / "update-status.json")
    history = status.get("history")
    entries = history[:20] if isinstance(history, list) else []
    state = status.get("state")
    last = STATES.get(state, "No update run recorded") if isinstance(state, str) else "No update run recorded"
    rows = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("state"), str) and entry["state"] in STATES:
            rows.append(f'<tr><td>{_status_time(entry.get("at_utc"))}</td><td>{STATES[entry["state"]]}</td>'
                        f'<td><code>{_revision(entry.get("from_commit"))}</code></td>'
                        f'<td><code>{_revision(entry.get("to_commit"))}</code></td></tr>')
    upload = field("update-package", "Offline update ZIP", '<input type="file" name="package" accept=".zip,application/zip" required>',
                   "Choose the approved Windows Server update ZIP transferred offline by IT.")
    checksum = field("update-checksum", "Approved SHA-256 checksum", '<input name="sha256" type="text" pattern="[a-fA-F0-9]{64}" maxlength="64" required spellcheck="false" autocomplete="off">',
                   "Enter the checksum obtained separately from the ZIP through your approved release channel.")
    stage_controls = ('<p class="notice">Finish recovery hold on the server before staging an update.</p>' if recovery_hold else f'''
        <form class="form-grid" method="post" action="/admin/updates/stage" data-update-stage
              data-max-bytes="{MAX_UPDATE_ZIP_BYTES}">
            <input type="hidden" name="csrf" value="{escape(csrf)}">{upload}{checksum}
            <div class="form-actions"><button type="submit">Check and stage update</button></div>
            <p class="form-note" data-update-result role="status" aria-live="polite"></p>
        </form>''')
    staged_details = ''
    current_version = _version(release.get("release_version"), current)
    if staged and not recovery_hold:
        digest = staged["sha256"]
        target_version = _version(staged.get("target_version"), staged["target_commit"])
        staged_details = f'''<section><h3>Staged update</h3>
            <p>Direct update from <code>{current_version}</code> to <code>{target_version}</code> is supported.</p>
            <p>Target revision <code>{escape(staged["target_commit"])}</code></p>
            <p>SHA-256 <code>{digest}</code></p>
            <p>Enter the independently approved SHA-256 in the command. Run it on the PlateLog host in Windows PowerShell as Administrator during a maintenance window.</p>
            <pre class="update-command" tabindex="0">{escape(_windows_command(profile))}</pre></section>'''
    history_table = f'''<table><thead><tr><th scope="col">Date</th><th scope="col">Result</th>
            <th scope="col">From</th><th scope="col">To</th></tr></thead><tbody>{''.join(rows)}</tbody></table>''' if rows else ''
    last_checked = _status_time(status.get("at_utc"))
    show_log = isinstance(state, str) and state in ("rolled_back", "failed", "attention")
    log_note = '<p>Review the elevated updater log on the server for details.</p>' if show_log else ''
    return f'''<section><h3>Installed release</h3>
        <p><code>{current_version}</code> · Revision <code>{escape(str(current or "Unknown"))}</code></p>
        <p>Latest verified recovery backup <strong>{escape(latest_backup)}</strong></p></section>
        <section><h3>Stage an offline update</h3>
        <p>PlateLog checks the ZIP and compatibility before staging it. Applying an update uses Windows administrator access.</p>
        {stage_controls}</section>{staged_details}
        <section><h3>Update history</h3><p>{last}{f' · {last_checked}' if last_checked != '—' else ''}</p>{log_note}{history_table}</section>'''
