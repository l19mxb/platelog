"""Complete, verified recovery ZIPs without pausing camera intake.

Archive writers are paused only while their exact files are copied. A shared
cross-process file lock defers physical JPEG cleanup until snapshot photos have
been read; normal SQLite/WAL writes and logical photo expiry may continue.
Backups contain secrets in plaintext and require restricted storage permissions.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, time as clock_time, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zoneinfo import ZoneInfo

from . import archives, backup_photos, backup_receipts
from .diagnostics import record_event


DEFAULT_SCHEDULE = {"enabled": False, "run_time": "03:00", "folder": "", "keep_count": 7, "interval_days": 30}
KIND = "platelog-full-recovery"
FORMAT = 2
MAX_MANIFEST_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 1_000_000
MAX_FORMAT2_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_FORMAT2_MEMBERS = 100_000
PHOTO_PACK_MAGIC = backup_photos.MAGIC
MAX_PHOTOS_PER_PACK = 4096
MAX_PHOTO_PACK_BYTES = 256 * 1024 * 1024
CHUNK = 1024 * 1024
RETRY_MS = 300_000
REQUIRED_ASSETS = {"package_zip", "python_installer", "installation", "certificate_config", "tls_certificate", "tls_private_key"}
OPTIONAL_ASSETS = {"tls_trust_bundle", "tls_public_certificate"}
_worker = Lock()
_protected_sids: dict[str, str] = {}


class BackupUnavailable(ValueError):
    """A complete backup cannot be safely created or restored."""


class _RecoveryInventory(list):
    """Small fixed-source list; photos stream from this frozen database."""
    database: Path
    images: Path
    photo_bytes: int


def _utc(now_ms=None):
    return datetime.fromtimestamp((time.time_ns() // 1_000_000 if now_ms is None else now_ms) / 1000,
                                  timezone.utc).isoformat(timespec="seconds")


def _plain(path: Path, *, directory=False):
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise BackupUnavailable("Backup paths cannot contain symbolic links or reparse points.")
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise BackupUnavailable("A required recovery folder or file has an unexpected type.")
        return info
    except OSError as error:
        raise BackupUnavailable("A required recovery folder or file is unavailable. Check service permissions and the saved recovery profile.") from error


def _path(value, *, exists=True, directory=False):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts or any(ord(c) < 32 for c in str(path)):
        raise BackupUnavailable("Use an absolute backup or recovery path.")
    if str(path).replace('/', '\\').startswith(('\\\\?\\', '\\\\.\\')):
        raise BackupUnavailable("Windows device paths are not supported for backups.")
    for parent in reversed(path.parents):
        _plain(parent, directory=True)
    if exists or path.exists() or path.is_symlink():
        _plain(path, directory=directory)
    return path


def backup_folder(value: str) -> Path:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise BackupUnavailable("Choose an existing absolute backup destination folder.")
    return _path(value, directory=True)


def _current_sid():
    raw = subprocess.check_output([str(Path(os.environ['SystemRoot']) / 'System32/whoami.exe'),
                                   '/user', '/fo', 'csv', '/nh'], timeout=10, text=True)
    sid = list(csv.reader(io.StringIO(raw.strip())))[0][-1]
    if not re.fullmatch(r'S-1-[0-9-]+', sid):
        raise BackupUnavailable("The backup runtime identity could not be verified.")
    return sid


def _validate_private_acl(control, entries, allowed, *, directory=True):
    """Check binary ACL facts; Windows' SDDL display aliases are not identities."""
    if (not control & 0x1000 or len(entries) != len(allowed) or
        any(kind != 0 or flags != (0x03 if directory else 0) or mask != 0x1f01ff or sid not in allowed
            for kind, flags, mask, sid in entries) or
        {entry[3] for entry in entries} != allowed):
        raise BackupUnavailable('The backup folder has unexpected access permissions. IT must secure it before use.')


def _windows_private_acl(path: Path, sid: str, *, replace: bool, directory=True):
    """Touch/read DACL only, then compare full SIDs and exact binary ACEs.

    SDDL may display the current Administrator as LA, a domain identity as DA,
    or another well-known alias. Those labels are not stable identity values.
    Reading the binary SID also avoids depending on localized account names.
    """
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    pointer = ctypes.c_void_p
    api.GetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
                                         pointer, pointer, pointer, pointer, ctypes.POINTER(pointer)]
    api.GetNamedSecurityInfoW.restype = wintypes.DWORD
    api.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
                                         pointer, pointer, pointer, pointer]
    api.SetNamedSecurityInfoW.restype = wintypes.DWORD
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                                                         ctypes.POINTER(pointer), ctypes.POINTER(wintypes.ULONG)]
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    api.GetSecurityDescriptorDacl.argtypes = [pointer, ctypes.POINTER(wintypes.BOOL),
                                             ctypes.POINTER(pointer), ctypes.POINTER(wintypes.BOOL)]
    api.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    api.GetSecurityDescriptorControl.argtypes = [pointer, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    api.GetSecurityDescriptorControl.restype = wintypes.BOOL
    api.GetAclInformation.argtypes = [pointer, pointer, wintypes.DWORD, wintypes.DWORD]
    api.GetAclInformation.restype = wintypes.BOOL
    api.GetAce.argtypes = [pointer, wintypes.DWORD, ctypes.POINTER(pointer)]
    api.GetAce.restype = wintypes.BOOL
    api.IsValidSid.argtypes = [pointer]
    api.IsValidSid.restype = wintypes.BOOL
    api.GetLengthSid.argtypes = [pointer]
    api.GetLengthSid.restype = wintypes.DWORD
    api.ConvertSidToStringSidW.argtypes = [pointer, ctypes.POINTER(wintypes.LPWSTR)]
    api.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer
    allowed = {'S-1-5-18', 'S-1-5-32-544', sid}
    if replace:
        descriptor = pointer()
        inheritance = 'OICI' if directory else ''
        encoded = 'D:P' + ''.join('(A;' + inheritance + ';FA;;;' + value + ')' for value in sorted(allowed))
        if not api.ConvertStringSecurityDescriptorToSecurityDescriptorW(encoded, 1, ctypes.byref(descriptor), None):
            raise BackupUnavailable('Private Windows backup permissions could not be constructed.')
        try:
            present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), pointer()
            if (not api.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted))
                    or not present.value or not dacl.value or
                    api.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, dacl, None)):
                raise BackupUnavailable('The backup destination cannot enforce private Windows permissions.')
        finally:
            kernel.LocalFree(descriptor)
    descriptor = pointer()
    if api.GetNamedSecurityInfoW(str(path), 1, 4, None, None, None, None, ctypes.byref(descriptor)):
        raise BackupUnavailable('Private Windows backup permissions could not be read back.')
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), pointer()
        if (not api.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)) or
            not api.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)) or
            not present.value or not dacl.value):
            raise BackupUnavailable('Private Windows backup permissions could not be verified.')

        class AclSizeInformation(ctypes.Structure):
            _fields_ = [('ace_count', wintypes.DWORD), ('bytes_used', wintypes.DWORD), ('bytes_free', wintypes.DWORD)]

        class AceHeader(ctypes.Structure):
            _fields_ = [('kind', wintypes.BYTE), ('flags', wintypes.BYTE), ('size', wintypes.WORD)]

        information = AclSizeInformation()
        if (not api.GetAclInformation(dacl, ctypes.byref(information), ctypes.sizeof(information), 2) or
            information.ace_count != len(allowed)):
            raise BackupUnavailable('The backup folder has unexpected access permissions. IT must secure it before use.')
        entries = []
        for index in range(information.ace_count):
            ace = pointer()
            if not api.GetAce(dacl, index, ctypes.byref(ace)) or not ace.value:
                raise BackupUnavailable('Private Windows backup permissions could not be verified.')
            header = ctypes.cast(ace, ctypes.POINTER(AceHeader)).contents
            # ACCESS_ALLOWED_ACE = 4-byte header, 4-byte mask, then SID bytes.
            # Reject other ACE layouts before interpreting their SID location.
            if header.kind != 0 or header.size < 16:
                raise BackupUnavailable('The backup folder has unexpected access permissions. IT must secure it before use.')
            sid_pointer = pointer(ace.value + 8)
            if not api.IsValidSid(sid_pointer) or api.GetLengthSid(sid_pointer) + 8 > header.size:
                raise BackupUnavailable('Private Windows backup permissions could not be verified.')
            encoded_sid = wintypes.LPWSTR()
            if not api.ConvertSidToStringSidW(sid_pointer, ctypes.byref(encoded_sid)):
                raise BackupUnavailable('Private Windows backup permissions could not be verified.')
            try:
                entries.append((header.kind, header.flags, wintypes.DWORD.from_address(ace.value + 4).value, encoded_sid.value))
            finally:
                kernel.LocalFree(ctypes.cast(encoded_sid, pointer))
        _validate_private_acl(control.value, entries, allowed, directory=directory)
    finally:
        kernel.LocalFree(descriptor)


def _private_directory(path: Path, *, fresh=False, storage=None):
    """Create/secure only an application-owned child, never the user's parent."""
    _path(path, exists=False, directory=True)
    existed = path.exists()
    path.mkdir(mode=0o700, exist_ok=True)
    if os.name == 'nt':
        sid = _current_sid()
        if storage is not None:
            from .recovery import RecoveryStorage, RecoveryError
            if not isinstance(storage, RecoveryStorage):
                raise BackupUnavailable('The registered backup storage identity is invalid.')
            try:
                sid = storage.sid_for(path) or sid
            except RecoveryError as error:
                raise BackupUnavailable(str(error)) from error
        _windows_private_acl(path, sid, replace=not existed or fresh)
        _protected_sids[str(path)] = sid
    else:
        path.chmod(0o700)
        info = path.stat()
        if info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise BackupUnavailable("The backup destination cannot enforce private permissions.")


@contextmanager
def _file_lock(root: Path, *, exclusive=True, job=False):
    path = root / ('.platelog-backup-job.lock' if job else '.platelog-full-backup.lock')
    _path(path, exists=False)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    acquired = False
    try:
        if not os.fstat(descriptor).st_size:
            os.write(descriptor, b'0')
        os.lseek(descriptor, 0, os.SEEK_SET)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK if exclusive else msvcrt.LK_NBRLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            pass
        yield acquired
    finally:
        os.close(descriptor)


@contextmanager
def photo_cleanup_permission(root: Path):
    """A busy or unreadable lock always defers unlink; database expiry is safe."""
    manager = _file_lock(Path(root), exclusive=False)
    try:
        permitted = manager.__enter__()
    except (OSError, BackupUnavailable):
        yield False
        return
    try:
        yield permitted
    finally:
        manager.__exit__(None, None, None)


def _save(store, name, value):
    with closing(store.connect()) as db, db:
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   (name, json.dumps(value, separators=(',', ':'))))


def _record_completed_backup(store, status, scheduled_attempt):
    with closing(store.connect()) as db, db:
        db.execute("INSERT INTO settings VALUES ('backup_status',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   (json.dumps(status, separators=(',', ':')),))
        if scheduled_attempt is not None:
            completed = {**scheduled_attempt, 'completed': True}
            db.execute("UPDATE settings SET value=? WHERE name='backup_last_attempt' AND value=?",
                       (json.dumps(completed, separators=(',', ':')),
                        json.dumps(scheduled_attempt, separators=(',', ':'))))


def backup_schedule(store):
    saved = store.setting('backup_schedule')
    # Schedules saved before intervals were added ran daily.
    return {**DEFAULT_SCHEDULE, 'interval_days': 1, **json.loads(saved)} if saved else DEFAULT_SCHEDULE.copy()


def backup_status(store):
    saved = store.setting('backup_status')
    return json.loads(saved) if saved else {'result': 'never', 'message': 'No full recovery backup has run yet.'}


def _no_overlap(store, folder: Path, profile=None, archive_paths=()):
    sources = [Path(store.database.parent), *(Path(value).parent for value in archive_paths)]
    if profile is not None:
        sources.extend([Path(profile.package_dir), Path(profile.configuration_dir)])
    for source in sources:
        if folder == source or folder.is_relative_to(source) or source.is_relative_to(folder):
            raise BackupUnavailable("Choose a backup destination separate from the data, configuration, package and archive folders.")


def _destination_storage(profile, folder):
    """A web destination may select a folder, never its filesystem identity."""
    storage = getattr(profile, 'backup_storage', None)
    if storage is not None:
        from .recovery import RecoveryStorage, RecoveryError
        if not isinstance(storage, RecoveryStorage):
            raise BackupUnavailable('The registered backup storage identity is invalid.')
        try:
            storage.sid_for(folder)
        except RecoveryError as error:
            raise BackupUnavailable(str(error)) from error
    return storage


def check_backup_folder(store, value, recovery_config=None):
    if recovery_config is not None:
        available = recovery_available(store, recovery_config)
        if not available['available']:
            raise BackupUnavailable(available['message'])
    folder = backup_folder(value)
    _no_overlap(store, folder, recovery_config)
    storage = _destination_storage(recovery_config, folder)
    probe = folder / ('.platelog-backup-check-' + uuid4().hex)
    try:
        _private_directory(probe, storage=storage)
        target = probe / 'probe.txt'
        with target.open('xb') as output:
            output.write(b'PlateLog private recovery backup check\n')
            output.flush()
            os.fsync(output.fileno())
        if target.read_bytes() != b'PlateLog private recovery backup check\n':
            raise BackupUnavailable("The backup folder test could not read its file correctly.")
        target.unlink()
        probe.rmdir()
    except OSError as error:
        raise BackupUnavailable("PlateLog cannot write, read and remove a private test file in the backup destination.") from error
    finally:
        if probe.exists():
            shutil.rmtree(probe)
    record_event(store.database.parent, 'backup.folder_test', 'backup', outcome='passed')


def save_backup_schedule(store, *, enabled, run_time, folder, keep_count, interval_days=None, recovery_config=None):
    if type(enabled) is not bool or type(keep_count) is not int or not 1 <= keep_count <= 365:
        raise BackupUnavailable("Keep between 1 and 365 completed backups.")
    if interval_days is None:
        interval_days = backup_schedule(store)['interval_days']
    if type(interval_days) is not int or not 1 <= interval_days <= 365:
        raise BackupUnavailable("Run full backups every 1 to 365 days.")
    if not isinstance(run_time, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', run_time):
        raise BackupUnavailable("Enter a full-backup time in HH:MM format.")
    if enabled or folder:
        destination = backup_folder(folder)
        _no_overlap(store, destination, recovery_config)
        _destination_storage(recovery_config, destination)
    config = dict(enabled=enabled, run_time=run_time, folder=folder, keep_count=keep_count,
                  interval_days=interval_days, revision=uuid4().hex)
    store.set_setting('backup_schedule', json.dumps(config), 'Full recovery backup schedule saved.')
    return config


def recovery_available(store, recovery_config):
    if recovery_config is None:
        return {'available': False, 'message': 'IT must configure the recovery profile and approved offline installation files first.'}
    try:
        from .recovery import RecoveryProfile
        if not isinstance(recovery_config, RecoveryProfile):
            raise ValueError
        if Path(recovery_config.data_dir) != store.database.parent:
            raise ValueError
        roles = [asset.role for asset in recovery_config.assets]
        if len(roles) != len(set(roles)) or not REQUIRED_ASSETS <= set(roles):
            raise ValueError
        if not all(Path(asset.path).is_file() for asset in recovery_config.assets):
            raise ValueError
        if not Path(recovery_config.path).is_file():
            raise ValueError
        if (not re.fullmatch(r'[a-f0-9]{64}', recovery_config.descriptor_sha256) or
            Path(recovery_config.path).stat().st_size > 65536 or
            _hash(Path(recovery_config.path)) != recovery_config.descriptor_sha256):
            return {'available': False, 'message': 'The recovery registration changed. Restart PlateLog with the validated registration before making a full backup.'}
    except (AttributeError, TypeError, ValueError, OSError):
        return {'available': False, 'message': 'The saved recovery profile or a required installation file is unavailable.'}
    return {'available': True, 'message': 'Recovery profile configured. Backups include credentials and TLS private keys; protect the destination.'}


def request_backup(store, recovery_config):
    available = recovery_available(store, recovery_config)
    if not available['available']:
        raise BackupUnavailable(available['message'])
    config = backup_schedule(store)
    _destination_storage(recovery_config, backup_folder(config['folder']))
    with _file_lock(store.database.parent, job=True) as available_job:
        if not available_job:
            raise BackupUnavailable('A full backup is already running.')
        _reconcile_interrupted_backup(store)
        return _queue_request(store, config)


def _queue_request(store, config):
    with closing(store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        saved = db.execute("SELECT value FROM settings WHERE name='backup_request'").fetchone()
        previous = json.loads(saved[0]) if saved else {}
        if previous.get('state') == 'queued':
            raise BackupUnavailable('A full backup is already queued or running.')
        request = {'id': uuid4().hex, 'state': 'queued', 'requested_at': _utc(),
                   'revision': config.get('revision', '')}
        db.execute("INSERT INTO settings VALUES ('backup_request',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   (json.dumps(request),))
        status = {'result': 'queued', 'message': 'Full recovery backup queued.', 'job_id': request['id'],
                  'requested_at': request['requested_at'], 'last_success': backup_status(store).get('last_success')}
        db.execute("INSERT INTO settings VALUES ('backup_status',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   (json.dumps(status),))
    return status


def _hash(path, *, progress=None):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
            if progress is not None:
                progress(len(chunk))
    return digest.hexdigest()


def _copy(source, target, expected=None):
    before = _plain(source)
    digest, count = hashlib.sha256(), 0
    with source.open('rb') as incoming, target.open('xb') as output:
        while chunk := incoming.read(CHUNK):
            output.write(chunk)
            digest.update(chunk)
            count += len(chunk)
        output.flush()
        os.fsync(output.fileno())
    after = _plain(source)
    if ((before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino)
            or count != before.st_size or expected is not None and digest.hexdigest() != expected):
        raise BackupUnavailable('A recovery source changed or failed its expected SHA-256 check. No completed backup was published.')
    return digest.hexdigest(), count


def _secret_references(db):
    names = {}
    for row in db.execute("SELECT secret_name,mode,action FROM alarm_rules WHERE secret_name!=''"):
        names[row[0]] = names.get(row[0], False) or row[1] == 'live' and row[2] in {'vapix', 'both'}
    saved = db.execute("SELECT value FROM settings WHERE name='smtp_settings'").fetchone()
    if saved:
        name = json.loads(saved[0]).get('secret_name')
        if name:
            names[name] = names.get(name, False) or db.execute("SELECT 1 FROM alarm_rules WHERE mode='live' AND action IN ('smtp','both') LIMIT 1").fetchone() is not None
    for name in names:
        if not re.fullmatch(r'PLATELOG_(?:AXIS_RELAY|SMTP)_PASSWORD_[A-Z0-9_]{1,48}', name):
            raise BackupUnavailable('A configured secret reference is outside the supported recovery allowlist.')
    return names


def _secret_values(db):
    from .vapix_credentials import resolve_vapix_password
    values, references = {}, []
    for name, required in sorted(_secret_references(db).items()):
        value = resolve_vapix_password(name, db=db) if name.startswith('PLATELOG_AXIS_RELAY_PASSWORD_') else os.environ.get(name)
        if required and not value or value and len(value.encode()) > 16384:
            raise BackupUnavailable('A configured runtime password is unavailable. IT must restore its secret source before a full backup can succeed.')
        if value:
            values[name] = value
        references.append({'name': name, 'present': bool(value), 'required': bool(required)})
    return {'schema_version': 1, 'values': values}, references


def _snapshot(store, profile, stage):
    """Capture one SQLite snapshot and exact raw quarters while archives pause."""
    inventory = _RecoveryInventory()
    components = {'database': 'data/platelog.sqlite3', 'images': [], 'archives': [],
                  'profile': 'runtime/profile.json', 'secrets': 'runtime/secrets.json',
                  'tester_credentials': None, 'assets': [], 'photo_packs': []}
    inventory.database = stage / 'database.sqlite3'
    inventory.images = store.images
    if not archives._lock.acquire(timeout=1):
        raise BackupUnavailable('Archiving is in progress; the full backup will need to be retried.')
    try:
        with archives._writer_lock(store.database.parent), closing(store.connect()) as source:
            source.execute('BEGIN')
            if source.execute('SELECT 1 FROM archive_pending LIMIT 1').fetchone():
                raise BackupUnavailable('An archive move needs recovery before a complete backup can be made.')
            catalogue = archives.validate_catalog(source, store.database.parent)
            _no_overlap(store, backup_folder(backup_schedule(store)['folder']), profile,
                        (item['path'] for item in catalogue))
            source_id = source.execute("SELECT value FROM settings WHERE name='archive_source_id'").fetchone()[0]
            if not re.fullmatch(r'[a-f0-9]{32}', source_id):
                raise BackupUnavailable('The recovery database identity is invalid.')
            photo_count, inventory.photo_bytes = backup_photos.summary(source)
            counters = {'passages': source.execute('SELECT count(*) FROM passages').fetchone()[0] +
                        source.execute('SELECT count(*) FROM archive_passages').fetchone()[0],
                        'photos': photo_count, 'archives': len(catalogue)}
            secret_values, components['secret_references'] = _secret_values(source)
            target = stage / 'database.sqlite3'
            with closing(sqlite3.connect(target)) as saved:
                source.backup(saved, pages=256, sleep=0.01)
                if saved.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or saved.execute('PRAGMA foreign_key_check').fetchone():
                    raise BackupUnavailable('The database recovery snapshot failed its integrity checks.')
            inventory.append((target, components['database'], 'database', None, None))
            for item in catalogue:
                member = 'archives/' + item['quarter'] + '.sqlite3'
                copied = stage / (item['quarter'] + '.sqlite3')
                digest, size = _copy(Path(item['path']), copied, item['sha256'])
                components['archives'].append({'quarter': item['quarter'], 'member': member,
                                               'original_path': item['path'], 'sha256': digest})
                inventory.append((copied, member, 'archive', digest, size))
    finally:
        archives._lock.release()
    return source_id, components, inventory, counters, secret_values


def _append_sources(profile, stage, components, inventory, secrets):
    roles = set()
    for asset in profile.assets:
        if asset.role in roles or asset.role not in REQUIRED_ASSETS | OPTIONAL_ASSETS:
            raise BackupUnavailable('The recovery profile contains an unsupported or duplicate asset role.')
        roles.add(asset.role)
        if not re.fullmatch(r'[a-f0-9]{64}', asset.sha256):
            raise BackupUnavailable('A recovery installation asset has no approved SHA-256.')
        source = _path(asset.path)
        copied = stage / ('asset-' + asset.role)
        digest, size = _copy(source, copied, asset.sha256)
        member = 'runtime/assets/' + asset.role + '.bin'
        components['assets'].append({'role': asset.role, 'member': member, 'original_path': str(source), 'sha256': digest})
        inventory.append((copied, member, asset.role, digest, size))
    if not REQUIRED_ASSETS <= roles:
        raise BackupUnavailable('The recovery profile is missing a required installation asset.')
    installed = json.loads((Path(profile.package_dir) / 'SOURCE-REVISION.json').read_text(encoding='utf-8-sig'))
    package = next(asset for asset in profile.assets if asset.role == 'package_zip')
    with ZipFile(stage / 'asset-package_zip') as bundle:
        revision = json.loads(bundle.read('SOURCE-REVISION.json'))
    if revision.get('commit') != installed.get('commit') or not re.fullmatch(r'[a-f0-9]{40}', str(installed.get('commit', ''))):
        raise BackupUnavailable('The recovery offline package does not match the installed application source.')
    original = _path(profile.path)
    copied = stage / 'profile.json'
    digest, size = _copy(original, copied, profile.descriptor_sha256)
    inventory.append((copied, components['profile'], 'profile', digest, size))
    secret_file = stage / 'secrets.json'
    with secret_file.open('x', encoding='utf-8') as output:
        json.dump(secrets, output, separators=(',', ':'))
    inventory.append((secret_file, components['secrets'], 'secrets', None, None))
    tester = Path(profile.data_dir) / 'tester-credentials.json'
    if not tester.is_file():
        raise BackupUnavailable('The permanent Tester pairing file is missing. A full backup cannot silently replace its credentials.')
    copied = stage / 'tester.json'
    digest, size = _copy(_path(tester), copied)
    _check_tester(json.loads(copied.read_text(encoding='utf-8')))
    components['tester_credentials'] = 'data/tester-credentials.json'
    inventory.append((copied, components['tester_credentials'], 'tester_credentials', digest, size))
    return installed['commit']


def _check_tester(config, expected_verifier=None):
    from .credentials import password_matches
    if (not isinstance(config, dict) or config.get('username') != 'platelog-tester' or
        not re.fullmatch(r'[A-Za-z0-9_-]{43}', str(config.get('password', ''))) or
        not re.fullmatch(r'[a-f0-9]{32}:[a-f0-9]{128}', str(config.get('verifier', ''))) or
        not password_matches(config['password'], config['verifier'])):
        raise BackupUnavailable('The permanent Tester pairing file is invalid.')
    if expected_verifier and config['verifier'] != expected_verifier:
        raise BackupUnavailable('The Tester pairing file does not match the database credential.')


def _safe_member(name):
    return (isinstance(name, str) and name and '\\' not in name and ':' not in name and
            not any(ord(char) < 32 for char in name) and not name.startswith('/') and
            all(part not in {'', '.', '..'} for part in name.split('/')) and str(PurePosixPath(name)) == name)


def _manifest(archive):
    names = archive.namelist()
    if len(names) > MAX_MEMBERS or len(names) != len(set(name.casefold() for name in names)) or not all(_safe_member(name) for name in names):
        raise BackupUnavailable('The recovery ZIP has unsafe, duplicate or excessive members.')
    for info in archive.infolist():
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) not in {0, stat.S_IFREG} or info.flag_bits & 1:
            raise BackupUnavailable('The recovery ZIP contains unsupported file types or encryption.')
    info = archive.getinfo('manifest.json')
    if info.file_size > MAX_MANIFEST_BYTES:
        raise BackupUnavailable('The recovery manifest exceeds the supported size.')
    manifest = json.loads(archive.read(info))
    if (manifest.get('kind') != KIND or type(manifest.get('format')) is not int or manifest.get('format') not in (1, FORMAT) or
        not re.fullmatch(r'[a-f0-9]{32}', str(manifest.get('backup_id', ''))) or
        not re.fullmatch(r'[a-f0-9]{32}', str(manifest.get('source_id', ''))) or
        not re.fullmatch(r'[a-f0-9]{40}', str(manifest.get('source_commit', '')))):
        raise BackupUnavailable('The file is not a supported full PlateLog recovery backup.')
    if manifest['format'] == 2 and (len(names) > MAX_FORMAT2_MEMBERS or info.file_size > MAX_FORMAT2_MANIFEST_BYTES):
        raise BackupUnavailable('The packed recovery inventory exceeds its supported bounds.')
    created = datetime.fromisoformat(manifest['created_utc'])
    if (created.tzinfo is None or created.utcoffset().total_seconds() != 0 or
        manifest.get('backup_name') != 'platelog-full-' + created.strftime('%Y%m%dT%H%M%SZ') + '-' + manifest['backup_id'] + '.zip' or
        manifest.get('plaintext_secrets') is not True):
        raise BackupUnavailable('The recovery identity, time or credential-storage declaration is invalid.')
    files = manifest.get('files')
    if not isinstance(files, dict) or set(files) != set(names) - {'manifest.json'}:
        raise BackupUnavailable('The recovery manifest does not cover every file exactly once.')
    for member, record in files.items():
        if (not isinstance(record, dict) or type(record.get('bytes')) is not int or record['bytes'] < 0 or
            not re.fullmatch(r'[a-f0-9]{64}', str(record.get('sha256', ''))) or
            archive.getinfo(member).file_size != record['bytes']):
            raise BackupUnavailable('A recovery member has an invalid length or digest.')
    _check_components(manifest)
    return manifest


def _check_components(manifest):
    components = manifest.get('components')
    if not isinstance(components, dict):
        raise BackupUnavailable('The recovery component inventory is missing.')
    counts = manifest.get('counts')
    if (not isinstance(counts, dict) or set(counts) != {'passages', 'photos', 'archives'} or
            any(type(value) is not int or value < 0 for value in counts.values())):
        raise BackupUnavailable('The recovery counts are invalid.')
    files = manifest['files']
    fixed = {'database': 'data/platelog.sqlite3', 'profile': 'runtime/profile.json',
             'secrets': 'runtime/secrets.json', 'tester_credentials': 'data/tester-credentials.json'}
    expected = set(fixed.values())
    for role, member in fixed.items():
        if components.get(role) != member or member not in files or files[member].get('role') != role:
            raise BackupUnavailable('A required recovery component is missing or has an invalid role.')
    roles = set()
    for item in components.get('assets', []):
        role = item.get('role')
        member = 'runtime/assets/' + str(role) + '.bin'
        if (role not in REQUIRED_ASSETS | OPTIONAL_ASSETS or role in roles or item.get('member') != member or
            member not in files or files[member].get('role') != role or files[member]['sha256'] != item.get('sha256')):
            raise BackupUnavailable('The recovery installation asset inventory is incomplete or invalid.')
        roles.add(role)
        expected.add(member)
    if not REQUIRED_ASSETS <= roles:
        raise BackupUnavailable('A required offline installation or TLS asset is missing.')
    for item in components.get('archives', []):
        quarter = item.get('quarter')
        member = 'archives/' + str(quarter) + '.sqlite3'
        if (not isinstance(quarter, str) or not re.fullmatch(r'[0-9]{4}-Q[1-4]', quarter) or
            item.get('member') != member or member not in files or files[member].get('role') != 'archive' or member in expected):
            raise BackupUnavailable('The recovery quarter inventory is invalid.')
        expected.add(member)
    if manifest['format'] == 1:
        for item in components.get('images', []):
            identity = item.get('id')
            member = 'data/images/' + str(identity) + '.jpg'
            if (not isinstance(identity, str) or not re.fullmatch(r'[a-f0-9]{32}', identity) or
                item.get('member') != member or member not in files or files[member].get('role') != 'photo' or member in expected):
                raise BackupUnavailable('The recovery photo inventory is invalid.')
            expected.add(member)
    else:
        packs = components.get('photo_packs')
        if components.get('images') != [] or not isinstance(packs, list):
            raise BackupUnavailable('The packed recovery photo inventory is invalid.')
        photo_count = 0
        for number, item in enumerate(packs):
            member = f'photos/{number:08d}.bin'
            if (not isinstance(item, dict) or item.get('member') != member or member not in files or
                    files[member].get('role') != 'photo_pack' or member in expected or
                    type(item.get('photos')) is not int or not 0 < item['photos'] <= MAX_PHOTOS_PER_PACK or
                    not len(PHOTO_PACK_MAGIC) < files[member]['bytes'] <= MAX_PHOTO_PACK_BYTES):
                raise BackupUnavailable('A recovery photo pack has invalid identity, count or size.')
            expected.add(member)
            photo_count += item['photos']
        if photo_count != manifest.get('counts', {}).get('photos'):
            raise BackupUnavailable('The recovery photo pack count is inconsistent.')
    if expected != set(files):
        raise BackupUnavailable('The recovery inventory contains unreferenced or missing members.')


def _check_snapshot(database, manifest):
    components = manifest['components']
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise BackupUnavailable('The recovered database fails its integrity checks.')
        row = db.execute("SELECT value FROM settings WHERE name='archive_source_id'").fetchone()
        if row is None or row[0] != manifest['source_id'] or db.execute('SELECT 1 FROM archive_pending LIMIT 1').fetchone():
            raise BackupUnavailable('The recovery database identity or archive state is invalid.')
        expected_archives = {row['quarter']: dict(row) for row in db.execute('SELECT * FROM archive_files')}
        included = {row['quarter']: row for row in components['archives']}
        if len(included) != len(components['archives']) or set(included) != set(expected_archives):
            raise BackupUnavailable('The recovery archive catalogue does not match its included files.')
        for quarter, row in included.items():
            expected = expected_archives[quarter]
            record = manifest['files'][row['member']]
            if (row['original_path'] != expected['path'] or row['sha256'] != expected['sha256'] or
                record['sha256'] != expected['sha256'] or record['bytes'] != expected['byte_count']):
                raise BackupUnavailable('A recovery quarter does not match the main database catalogue.')
        if manifest['format'] == 1:
            photos = {row[0]: (row[1], row[2]) for row in db.execute('SELECT id,sha256,byte_count FROM images UNION SELECT id,sha256,byte_count FROM archive_images')}
            included_photos = {row['id']: (row['sha256'], row['bytes']) for row in components['images']}
            if len(included_photos) != len(components['images']) or photos != included_photos:
                raise BackupUnavailable('The recovery photo inventory is incomplete or inconsistent.')
            for row in components['images']:
                record = manifest['files'][row['member']]
                if (record['sha256'], record['bytes']) != photos[row['id']]:
                    raise BackupUnavailable('A recovery photo does not match its retained database reference.')
        counts = {'passages': db.execute('SELECT count(*) FROM passages').fetchone()[0] +
                             db.execute('SELECT count(*) FROM archive_passages').fetchone()[0],
                  'photos': backup_photos.summary(db)[0], 'archives': len(included)}
        if (manifest.get('counts') != counts or any(type(value) is not int for value in manifest['counts'].values())):
            raise BackupUnavailable('The recovery counts differ from the database snapshot.')
        required = _secret_references(db)
        references = {item['name']: item for item in components.get('secret_references', [])}
        if len(references) != len(components.get('secret_references', [])) or set(required) != set(references):
            raise BackupUnavailable('The recovery secret-reference inventory is incomplete.')
        if any(type(references[name].get('present')) is not bool or references[name].get('required') is not required[name]
               or required[name] and not references[name]['present'] for name in required):
            raise BackupUnavailable('A required recovery credential is missing.')
        tester = db.execute("SELECT verifier FROM camera_settings WHERE id='platelog-tester'").fetchone()
        return tester[0] if tester else None


def _small_json(archive, member, maximum):
    if archive.getinfo(member).file_size > maximum:
        raise BackupUnavailable('A protected recovery configuration exceeds its size limit.')
    return json.loads(archive.read(member))


def validate_backup(path, *, progress=None):
    """Fully read and hash every member; no application code is run or imported."""
    path = _path(path)
    try:
        with ZipFile(path) as archive:
            manifest = _manifest(archive)
            with tempfile.TemporaryDirectory(prefix='platelog-recovery-verify-') as temporary:
                scratch = Path(temporary)
                _private_directory(scratch, fresh=True)
                database = scratch / 'database.sqlite3'
                for member, record in manifest['files'].items():
                    if manifest['format'] == 2 and record['role'] == 'photo_pack':
                        continue
                    digest, count = hashlib.sha256(), 0
                    output = database.open('xb') if member == manifest['components']['database'] else None
                    try:
                        with archive.open(member) as incoming:
                            while chunk := incoming.read(CHUNK):
                                digest.update(chunk)
                                count += len(chunk)
                                if output:
                                    output.write(chunk)
                                if progress is not None:
                                    progress(len(chunk))
                    finally:
                        if output:
                            output.close()
                    if count != record['bytes'] or digest.hexdigest() != record['sha256']:
                        raise BackupUnavailable('A recovery member failed its SHA-256 or length check.')
                expected_tester = _check_snapshot(database, manifest)
                secrets = _small_json(archive, manifest['components']['secrets'], 1024 * 1024)
                expected = {item['name'] for item in manifest['components']['secret_references'] if item['present']}
                if (secrets.get('schema_version') != 1 or not isinstance(secrets.get('values'), dict) or
                    set(secrets['values']) != expected or any(not isinstance(value, str) or not value for value in secrets['values'].values())):
                    raise BackupUnavailable('The protected recovery credentials do not match their references.')
                _check_tester(_small_json(archive, manifest['components']['tester_credentials'], 4096), expected_tester)
                _small_json(archive, manifest['components']['profile'], 65536)
                if manifest['format'] == 2:
                    backup_photos.read_packs(archive, database, manifest, progress=progress)
            return manifest
    except (OSError, KeyError, TypeError, ValueError, AttributeError, BadZipFile, sqlite3.Error) as error:
        if isinstance(error, BackupUnavailable):
            raise
        raise BackupUnavailable('The full recovery backup is unreadable, incomplete or corrupt.') from error


def extract_backup(path, destination):
    manifest = validate_backup(path)
    destination = _path(destination, exists=False, directory=True)
    if destination.exists():
        raise BackupUnavailable('Restore into a fresh private staging folder; existing files are never overwritten.')
    _private_directory(destination)
    try:
        with ZipFile(path) as archive:
            if _manifest(archive) != manifest:
                raise BackupUnavailable('The backup changed after validation.')
            for member in archive.namelist():
                if (member != 'manifest.json' and manifest['format'] == 2 and
                        manifest['files'][member]['role'] == 'photo_pack'):
                    continue
                target = destination.joinpath(*PurePosixPath(member).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                digest, count = hashlib.sha256(), 0
                with archive.open(member) as incoming, target.open('xb') as output:
                    while chunk := incoming.read(CHUNK):
                        output.write(chunk)
                        digest.update(chunk)
                        count += len(chunk)
                if member != 'manifest.json' and (digest.hexdigest() != manifest['files'][member]['sha256'] or count != manifest['files'][member]['bytes']):
                    raise BackupUnavailable('A recovery member changed during extraction.')
                if os.name != 'nt':
                    target.chmod(0o600)
            if manifest['format'] == 2:
                backup_photos.read_packs(archive, destination / manifest['components']['database'],
                                         manifest, destination=destination)
        return manifest
    except Exception:
        # Retain the private partial extraction for operator review; never accept it.
        raise BackupUnavailable('Recovery extraction did not complete. The original backup was not modified.')


def _write_zip(output_file, inventory, manifest, progress):
    with ZipFile(output_file, 'w', compression=ZIP_STORED, allowZip64=True) as archive:
        for source, member, role, expected, expected_size in inventory:
            before = _plain(source)
            digest, count = hashlib.sha256(), 0
            with source.open('rb') as incoming, archive.open(member, 'w', force_zip64=True) as output:
                while chunk := incoming.read(CHUNK):
                    output.write(chunk)
                    digest.update(chunk)
                    count += len(chunk)
                    progress(len(chunk), False)
            after = _plain(source)
            if ((before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino) or
                expected is not None and digest.hexdigest() != expected or expected_size is not None and count != expected_size):
                raise BackupUnavailable('A recovery source changed or a retained photo is missing or corrupt. No completed backup was published.')
            manifest['files'][member] = {'sha256': digest.hexdigest(), 'bytes': count, 'role': role}
            progress(0, True)
        if manifest['format'] == 2:
            try:
                backup_photos.write_packs(archive, inventory.database, inventory.images, manifest, progress, _plain,
                                          max_photos=MAX_PHOTOS_PER_PACK, max_bytes=MAX_PHOTO_PACK_BYTES)
            except backup_photos.PhotoPackError as error:
                raise BackupUnavailable(str(error)) from error
        encoded = json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode()
        if (len(encoded) > MAX_MANIFEST_BYTES or manifest['format'] == 2 and
                (len(encoded) > MAX_FORMAT2_MANIFEST_BYTES or len(manifest['files']) + 1 > MAX_FORMAT2_MEMBERS)):
            raise BackupUnavailable('The complete recovery manifest exceeds the supported size.')
        archive.writestr('manifest.json', encoded, compress_type=ZIP_DEFLATED)
    output_file.flush()
    os.fsync(output_file.fileno())


def _retention(folder, source_id, keep_count, *, receipt_root, completed_manifest, completed_sha256,
               completed_fingerprint):
    return backup_receipts.perform_retention(
        folder, source_id, keep_count, receipt_root, completed_manifest, completed_sha256,
        hash_file=_hash, ensure_private=_private_directory, plain_file=_plain,
        completed_fingerprint=completed_fingerprint,
        ensure_private_file=lambda path: _receipt_file_permissions(path, fresh=False),
        secure_new_file=lambda path: _receipt_file_permissions(path, fresh=True))


def _receipt_file_permissions(path, *, fresh):
    _plain(path)
    if os.name == 'nt':
        _windows_private_acl(path, _current_sid(), replace=fresh, directory=False)
    elif fresh:
        path.chmod(0o600)


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _scratch_identity(path, *, directory=False):
    info = _plain(path, directory=directory)
    if not info.st_ino or not directory and info.st_nlink != 1:
        raise BackupUnavailable('Temporary file ownership could not be confirmed.')
    return [info.st_dev, info.st_ino]


def _remove_backup_scratch(store, status):
    """Remove only recorded files for the job while the caller holds its lock."""
    scratch = status.get('scratch')
    job = status.get('job_id')
    if not isinstance(scratch, dict) or not isinstance(job, str) or not re.fullmatch(r'[a-f0-9]{32}', job):
        return False
    data_dir = store.database.parent
    try:
        if scratch.get('data_dir') != str(data_dir) or scratch.get('data_identity') != _scratch_identity(data_dir, directory=True):
            return False
    except BackupUnavailable:
        return False
    stage = data_dir / '.backup-staging' / job
    review = False
    try:
        if stage.exists() or stage.is_symlink():
            _path(stage, directory=True)
            if _scratch_identity(stage, directory=True) != scratch.get('stage'):
                raise BackupUnavailable('The temporary backup folder changed.')
            files = {path: _scratch_identity(path) for path in stage.iterdir()}
            allowed = {'secrets.json', 'profile.json', 'tester.json'}
            allowed.update('asset-' + role for role in REQUIRED_ASSETS | OPTIONAL_ASSETS)
            for path in files:
                if path.name not in allowed and not re.fullmatch(
                        r'(?:database|[0-9]{4}-Q[1-4])\.sqlite3(?:-journal|-wal|-shm)?', path.name):
                    raise BackupUnavailable('The temporary backup folder has unexpected contents.')
            for path, identity in files.items():
                if _scratch_identity(path) != identity:
                    raise BackupUnavailable('A temporary backup file changed.')
                path.unlink()
            stage.rmdir()
    except (OSError, BackupUnavailable):
        review = True
    if 'partial' in scratch:
        try:
            destination = backup_folder(backup_schedule(store)['folder'])
            source_id = store.setting('archive_source_id')
            if str(destination) != scratch.get('destination') or not re.fullmatch(r'[a-f0-9]{32}', source_id or ''):
                raise BackupUnavailable('The temporary backup destination changed.')
            temp = destination / ('platelog-full-' + source_id) / ('.partial-' + job + '.zip')
            if temp.exists() or temp.is_symlink():
                _path(temp)
                if _scratch_identity(temp) != scratch['partial']:
                    raise BackupUnavailable('The temporary backup ZIP changed.')
                temp.unlink()
        except (OSError, BackupUnavailable):
            review = True
    return not review


def _reconcile_interrupted_backup(store):
    saved = store.setting('backup_request')
    request = json.loads(saved) if saved else {}
    previous = backup_status(store)
    interrupted = previous.get('result') in {'running', 'verifying'} or (
        request.get('state') == 'running' and previous.get('result') not in {'written', 'error'})
    if interrupted:
        cleaned = _remove_backup_scratch(store, previous)
        message = 'The previous full backup was interrupted. Earlier verified backups were preserved.'
        if not cleaned:
            message += ' Temporary files may need IT review.'
        _save(store, 'backup_status', {'result': 'error', 'phase': 'interrupted', 'message': message,
                                      'started_at': previous.get('started_at'), 'completed_at': _utc(),
                                      'last_success': previous.get('last_success')})
        record_event(store.database.parent, 'backup.failed', 'backup', level='error', outcome='failed')
    elif previous.get('scratch'):
        if not _remove_backup_scratch(store, previous):
            previous['message'] = str(previous.get('message') or '') + ' Private temporary-file cleanup needs review.'
        previous.pop('scratch')
        _save(store, 'backup_status', previous)
    if request.get('state') == 'running':
        _save(store, 'backup_request', {**request, 'state': 'finished'})
    return interrupted


def backup_now(store, recovery_config, *, now_ms=None):
    with _file_lock(store.database.parent, job=True) as acquired:
        if not acquired:
            raise BackupUnavailable('Another full backup is already running.')
        _reconcile_interrupted_backup(store)
        return _perform_backup(store, recovery_config, now_ms=now_ms)


def _perform_backup(store, recovery_config, *, now_ms=None, scheduled_attempt=None):
    available = recovery_available(store, recovery_config)
    if not available['available']:
        raise BackupUnavailable(available['message'])
    from .recovery import load_profile, RecoveryError
    try:
        current_profile = load_profile(recovery_config.path, data_dir=store.database.parent,
                                       launch=dict(recovery_config.launch))
        if current_profile != recovery_config:
            raise BackupUnavailable('The recovery registration changed. Restart with its validated profile before making a full backup.')
    except RecoveryError as error:
        raise BackupUnavailable('A recovery installation asset or registration changed. IT must validate and restart the registered installation.') from error
    config = backup_schedule(store)
    destination = backup_folder(config['folder'])
    _no_overlap(store, destination, recovery_config)
    storage = _destination_storage(recovery_config, destination)
    job = uuid4().hex
    previous = backup_status(store)
    status = {'result': 'running', 'job_id': job,
              'started_at': _utc(now_ms), 'completed_bytes': 0, 'files_completed': 0,
              'last_success': previous.get('last_success')}
    last_progress = 0.0

    def save_progress():
        nonlocal last_progress
        status['progress_at'] = _utc()
        _save(store, 'backup_status', status)
        last_progress = time.monotonic()

    def begin_phase(phase, message, *, total=None):
        status.update(phase=phase, message=message, phase_completed_bytes=0 if total is not None else None,
                      phase_total_bytes=total)
        save_progress()

    def advance(size):
        status['phase_completed_bytes'] += size
        if time.monotonic() - last_progress > 0.5:
            save_progress()

    begin_phase('snapshot', 'Creating a complete recovery snapshot.')
    staging_parent = store.database.parent / '.backup-staging'
    stage = staging_parent / job
    try:
        _private_directory(staging_parent)
        stage.mkdir(mode=0o700)
        _private_directory(stage, fresh=True)
        status['scratch'] = {'stage': _scratch_identity(stage, directory=True),
                             'data_dir': str(store.database.parent),
                             'data_identity': _scratch_identity(store.database.parent, directory=True)}
        save_progress()
        with _file_lock(store.database.parent) as acquired:
            if not acquired:
                raise BackupUnavailable('Another full backup is already running.')
            source_id, components, inventory, counters, secrets = _snapshot(store, recovery_config, stage)
            source_commit = _append_sources(recovery_config, stage, components, inventory, secrets)
            folder = destination / ('platelog-full-' + source_id)
            _private_directory(folder, storage=storage)
            stamp = datetime.fromisoformat(status['started_at']).strftime('%Y%m%dT%H%M%SZ')
            backup_name = f'platelog-full-{stamp}-{job}.zip'
            target = folder / backup_name
            status.update(counters, backup_name=backup_name, total_files=len(inventory) + counters['photos'],
                          total_bytes=sum(_plain(item[0]).st_size for item in inventory) + inventory.photo_bytes)
            try:
                free_bytes = shutil.disk_usage(folder).free
            except OSError:
                # Some shares do not report free space. Use the normal write checks.
                pass
            else:
                if free_bytes < status['total_bytes']:
                    gb = 1_000_000_000
                    raise BackupUnavailable(f'The backup destination has {free_bytes / gb:,.2f} GB free. '
                                            f'This full backup needs at least {status["total_bytes"] / gb:,.2f} GB.')
            manifest = {'kind': KIND, 'format': FORMAT, 'backup_id': job, 'source_id': source_id,
                        'source_commit': source_commit, 'created_utc': status['started_at'], 'backup_name': backup_name,
                        'plaintext_secrets': True, 'components': components, 'files': {},
                        'excluded': ['diagnostic logs', 'generated reports', 'external registered-list source files',
                                     'Windows activation and OS credentials', 'CA signing private keys'],
                        'counts': counters}
            begin_phase('writing', 'Writing the recovery ZIP to the backup destination.', total=status['total_bytes'])

            def progress(size, completed):
                status['completed_bytes'] += size
                status['files_completed'] += int(completed)
                advance(size)

            temporary = folder / ('.partial-' + job + '.zip')
            with temporary.open('xb') as output:
                status['scratch'].update(partial=_scratch_identity(temporary), destination=str(destination))
                save_progress()
                _write_zip(output, inventory, manifest, progress)
        # Snapshot photos have been read; normal physical cleanup can now resume.
        status['result'] = 'verifying'
        begin_phase('validating', 'Verifying every recovery file before publishing the backup.',
                    total=sum(record['bytes'] for record in manifest['files'].values()))
        written_identity = _file_identity(_plain(temporary))
        checked = validate_backup(temporary, progress=advance)
        if checked != manifest or target.exists() or _file_identity(_plain(temporary)) != written_identity:
            raise BackupUnavailable('The completed recovery verification or destination identity differs.')
        temporary.rename(target)
        hash_identity = _file_identity(_plain(target))
        if hash_identity[:4] != written_identity[:4]:
            raise BackupUnavailable('The completed recovery file changed before its checksum.')
        begin_phase('checksumming', 'Calculating the complete ZIP checksum.', total=hash_identity[2])
        digest = _hash(target, progress=advance)
        if _file_identity(_plain(target)) != hash_identity:
            raise BackupUnavailable('The completed recovery file changed during its checksum.')
        backup_bytes = target.stat().st_size
        begin_phase('retention', 'Saving verified backup record and applying retention.')
        completion_message = 'Full recovery backup verified and saved.'
        try:
            retention = _retention(folder, source_id, config['keep_count'],
                                   receipt_root=store.database.parent / '.backup-receipts',
                                   completed_manifest=manifest, completed_sha256=digest,
                                   completed_fingerprint=dict(zip(('dev', 'ino', 'size', 'mtime_ns', 'ctime_ns'), hash_identity)))
            status['retention'] = retention
            if retention['invalid']:
                completion_message = 'Full recovery backup verified and saved. Changed older copies were preserved; review backup storage.'
        except Exception:
            completion_message = 'Full recovery backup verified and saved. Older-backup cleanup needs review.'
        if _file_identity(_plain(target)) != hash_identity:
            raise BackupUnavailable('The completed recovery file changed before success could be recorded.')
        completed = _utc()
        status.update(result='written', message=completion_message, progress_at=completed,
                      completed_at=completed, backup_bytes=backup_bytes, sha256=digest,
                      last_success={'completed_at': completed, 'backup_name': backup_name, 'sha256': digest,
                                    'bytes': backup_bytes, 'backup_bytes': backup_bytes, **counters})
        _record_completed_backup(store, status, scheduled_attempt)
        record_event(store.database.parent, 'backup.completed', 'backup', outcome='written',
                     passages=counters['passages'], photos=counters['photos'], files=len(inventory))
        return status
    except Exception as error:
        status.update(result='error', completed_at=_utc(),
                      message=str(error) if isinstance(error, BackupUnavailable) else 'Full backup failed. No incomplete backup was published; check the destination, free space and recovery profile.')
        _save(store, 'backup_status', status)
        record_event(store.database.parent, 'backup.failed', 'backup', level='error', error=error)
        return status
    finally:
        if status.get('scratch'):
            if not _remove_backup_scratch(store, status):
                status['message'] += ' Private temporary-file cleanup needs review.'
            status.pop('scratch')
            _save(store, 'backup_status', status)


def backup_due(store, display_zone, recovery_config, now=None):
    if not _worker.acquire(blocking=False):
        return None
    try:
        with _file_lock(store.database.parent, job=True) as acquired:
            if not acquired:
                return None
            return _backup_due_locked(store, display_zone, recovery_config, now)
    finally:
        _worker.release()


def _backup_due_locked(store, display_zone, recovery_config, now):
    # The OS job lock is the authority: a stale persisted running claim can be
    # recovered only after the old process has released that lock or died.
    if _reconcile_interrupted_backup(store):
        return None
    try:
        config = backup_schedule(store)
        current = (now or datetime.now(timezone.utc)).astimezone(
            ZoneInfo(store.setting('display_timezone')) if store.setting('display_timezone') else display_zone)
        now_ms = int(current.timestamp() * 1000)
        saved = store.setting('backup_request')
        request = json.loads(saved) if saved else {}
        queued = request.get('state') == 'queued'
        scheduled_attempt = None
        if not queued:
            if not config['enabled'] or current.time() < clock_time.fromisoformat(config['run_time']):
                return None
            day = current.date().isoformat()
            last = store.setting('backup_last_attempt')
            last = json.loads(last) if last else {}
            last_day = last.get('date', '')
            if last_day > day:
                return None
            previous = backup_status(store)
            revision = config.get('revision', '')
            if last_day and last.get('revision', '') == revision:
                last_ms = last.get('at_ms')
                completed = last.get('completed') is True or (
                    'completed' not in last and type(last_ms) is int and previous.get('result') == 'written'
                    and previous.get('started_at') == _utc(last_ms))
                if completed:
                    if (current.date() - date.fromisoformat(last_day)).days < config['interval_days']:
                        return None
                if last_day == day and type(last_ms) is int and now_ms - last_ms < RETRY_MS:
                    return None
            if not archives.scheduled_archive_complete(store, current):
                if previous.get('result') != 'waiting_for_archive':
                    _save(store, 'backup_status', {'result': 'waiting_for_archive',
                          'message': 'Scheduled backup is waiting for a successful archive. Check the Archives status.',
                          'last_success': previous.get('last_success')})
                return None
            scheduled_attempt = {'date': day, 'at_ms': now_ms, 'revision': revision, 'completed': False}
            _save(store, 'backup_last_attempt', scheduled_attempt)
        elif request.get('revision', '') != config.get('revision', ''):
            request['state'] = 'cancelled'
            _save(store, 'backup_request', request)
            _save(store, 'backup_status', {'result': 'error', 'message': 'Backup settings changed after the request. Request a new backup.'})
            return None
        if queued:
            request['state'] = 'running'
            _save(store, 'backup_request', request)
        try:
            return _perform_backup(store, recovery_config, now_ms=now_ms, scheduled_attempt=scheduled_attempt)
        except BackupUnavailable as error:
            status = {'result': 'error', 'message': str(error), 'last_success': backup_status(store).get('last_success')}
            _save(store, 'backup_status', status)
            return status
        finally:
            if queued:
                request['state'] = 'finished'
                _save(store, 'backup_request', request)
    finally:
        pass
