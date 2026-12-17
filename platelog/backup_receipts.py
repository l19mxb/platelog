"""Local receipts for backups that have already passed complete validation.

Unchanged file metadata permits counting a previously verified backup. It is not
fresh cryptographic proof of media integrity. Retiring a copy requires its whole
SHA-256 to match the protected receipt; restores must still validate everything.
The caller holds the installation's cross-process backup-job lock throughout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4


MAX_ENTRIES = 4096
MAX_CATALOGUE_BYTES = 4 * 1024 * 1024
_lock = RLock()
_HEX32 = re.compile(r'[a-f0-9]{32}')
_HEX40 = re.compile(r'[a-f0-9]{40}')
_HEX64 = re.compile(r'[a-f0-9]{64}')
_FINGERPRINT = ('dev', 'ino', 'size', 'mtime_ns', 'ctime_ns')


class ReceiptError(ValueError):
    """Retention could not safely use its local verification receipts."""


def _encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReceiptError('The local backup receipt catalogue has duplicate fields.')
        result[key] = value
    return result


def _plain(path, *, directory=False):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise ReceiptError('Backup receipts require plain files and directories.')
    return info


def _directory(value, *, exists=True):
    path = Path(value)
    if (not path.is_absolute() or path == Path(path.anchor) or '..' in path.parts
            or any(ord(c) < 32 for c in str(path))
            or str(path).replace('/', '\\').startswith(('\\\\?\\', '\\\\.\\'))):
        raise ReceiptError('Use dedicated absolute backup and local receipt folders.')
    for parent in reversed(path.parents):
        _plain(parent, directory=True)
    if exists or path.exists() or path.is_symlink():
        _plain(path, directory=True)
    return path


def _local(path):
    if str(path).replace('/', '\\').startswith('\\\\'):
        raise ReceiptError('Verification receipts must remain on local storage.')
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
            raise ReceiptError('Verification receipts require a fixed local volume.')


def _fingerprint(info):
    return dict(zip(_FINGERPRINT, (info.st_dev, info.st_ino, info.st_size,
                                  info.st_mtime_ns, info.st_ctime_ns)))


def _file(path, plain_file):
    checked = plain_file(path)
    actual = _plain(path)
    if _fingerprint(checked) != _fingerprint(actual):
        raise ReceiptError('A backup file changed during its identity check.')
    return actual


def _identity(manifest, source_id):
    try:
        backup_id = manifest['backup_id']
        commit = manifest['source_commit']
        created = datetime.fromisoformat(manifest['created_utc'])
        if (manifest['kind'] != 'platelog-full-recovery'
                or type(manifest['format']) is not int or manifest['format'] not in (1, 2)
                or manifest['source_id'] != source_id
                or not isinstance(backup_id, str) or not _HEX32.fullmatch(backup_id)
                or not isinstance(commit, str) or not _HEX40.fullmatch(commit)
                or created.tzinfo is None or created.utcoffset().total_seconds() != 0):
            raise ValueError
        expected = 'platelog-full-' + created.strftime('%Y%m%dT%H%M%SZ') + '-' + backup_id + '.zip'
        if manifest['backup_name'] != expected:
            raise ValueError
        return dict(name=expected, backup_id=backup_id, source_commit=commit,
                    created_utc=created.astimezone(timezone.utc).isoformat(timespec='seconds'))
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise ReceiptError('The completed backup identity is invalid.') from error


def _raw(path, ensure_private_file=None):
    before = _plain(path)
    if before.st_nlink != 1:
        raise ReceiptError('The local backup receipt file cannot have additional links.')
    if ensure_private_file is not None:
        # Admission only: the callback must not repair an existing file's DACL.
        ensure_private_file(path)
        if _fingerprint(_plain(path)) != _fingerprint(before):
            raise ReceiptError('The local backup receipt changed during private-file admission.')
    if before.st_size > MAX_CATALOGUE_BYTES:
        raise ReceiptError('The local backup receipt catalogue is too large.')
    if os.name != 'nt' and (stat.S_IMODE(before.st_mode) & 0o077 or before.st_uid != os.geteuid()):
        raise ReceiptError('The local backup receipt file is not private.')
    with path.open('rb') as incoming:
        raw = incoming.read(MAX_CATALOGUE_BYTES + 1)
    after = _plain(path)
    if len(raw) > MAX_CATALOGUE_BYTES or _fingerprint(before) != _fingerprint(after):
        raise ReceiptError('The local backup receipt catalogue changed while reading.')
    return raw, (_fingerprint(after), hashlib.sha256(raw).hexdigest())


def _load(path, destination, source_id, ensure_private_file=None):
    try:
        raw, token = _raw(path, ensure_private_file)
    except FileNotFoundError:
        return {}, None
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or set(data) != {'format', 'destination', 'source_id', 'records', 'sha256'}:
            raise ValueError
        digest = data.pop('sha256')
        if not isinstance(digest, str) or not _HEX64.fullmatch(digest) or hashlib.sha256(_encode(data)).hexdigest() != digest:
            raise ValueError
        if (type(data['format']) is not int or data['format'] != 1 or data['destination'] != destination
                or data['source_id'] != source_id or not isinstance(data['records'], list)
                or len(data['records']) > MAX_ENTRIES):
            raise ValueError
        records, ids = {}, set()
        for record in data['records']:
            if (not isinstance(record, dict) or set(record) != {
                    'name', 'backup_id', 'source_commit', 'created_utc', 'sha256', 'fingerprint'}):
                raise ValueError
            identity = _identity({'kind': 'platelog-full-recovery', 'format': 2,
                                  'source_id': source_id, 'backup_name': record['name'], **record}, source_id)
            if any(record[key] != value for key, value in identity.items()):
                raise ValueError
            if (record['name'] in records or record['backup_id'] in ids
                    or not isinstance(record['sha256'], str) or not _HEX64.fullmatch(record['sha256'])
                    or not isinstance(record['fingerprint'], dict) or set(record['fingerprint']) != set(_FINGERPRINT)
                    or any(type(value) is not int or value < 0 for value in record['fingerprint'].values())):
                raise ValueError
            records[record['name']] = record
            ids.add(record['backup_id'])
        return records, token
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        raise ReceiptError('The local backup receipt catalogue is invalid; no copies were removed.') from error


def _write(path, destination, source_id, records, token, ensure_private_file=None, secure_new_file=None):
    if len(records) > MAX_ENTRIES:
        raise ReceiptError('The local backup receipt catalogue has too many entries.')
    data = dict(format=1, destination=destination, source_id=source_id,
                records=sorted(records.values(), key=lambda item: item['name']))
    data['sha256'] = hashlib.sha256(_encode(data)).hexdigest()
    raw = _encode(data)
    if len(raw) > MAX_CATALOGUE_BYTES:
        raise ReceiptError('The local backup receipt catalogue is too large.')
    temporary = path.parent / ('.receipt-' + uuid4().hex + '.tmp')
    _directory(path.parent)
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        if secure_new_file is not None:
            # This exact exclusive-create temporary belongs to this operation.
            # Existing catalogue files are never passed to the repair callback.
            _plain(temporary)
            secure_new_file(temporary)
        if _raw(temporary, ensure_private_file)[0] != raw:
            raise ReceiptError('The new local backup receipt changed before publication.')
        if token is None:
            # Link creation is atomic and cannot replace a newly appeared file.
            os.link(temporary, path)
        else:
            _, current = _raw(path, ensure_private_file)
            if current != token:
                raise ReceiptError('The local backup receipt catalogue changed; retention stopped.')
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return _raw(path, ensure_private_file)[1]


def perform_retention(folder, source_id, keep_count, receipt_root, completed_manifest,
                      completed_sha256, *, hash_file, ensure_private, plain_file, validate=None,
                      ensure_private_file=None, secure_new_file=None, completed_fingerprint=None):
    """Register one newly verified ZIP and retire only recognised old copies.

    ``completed_manifest`` and ``completed_sha256`` must come from the caller's
    just-completed full validation and whole-file digest. ``validate`` is accepted
    for caller compatibility but is deliberately not used: matching a retiring
    file's whole digest proves equality with its previously validated bytes.
    Unknown ZIPs never count and are never deleted. Metadata checks of retained
    copies are only cached last-verified identity checks, not a fresh scrub.
    ``ensure_private_file`` admits existing files without changing permissions;
    ``secure_new_file`` may secure only this operation's newly created temporary.
    Production callers pass ``completed_fingerprint`` captured around their
    whole-file digest, so a later replacement cannot gain a verification receipt.
    """
    if (not isinstance(source_id, str) or not _HEX32.fullmatch(source_id)
            or type(keep_count) is not int or not 1 <= keep_count <= 365
            or not isinstance(completed_sha256, str) or not _HEX64.fullmatch(completed_sha256)):
        raise ReceiptError('The completed backup receipt parameters are invalid.')
    if completed_fingerprint is not None and (
            type(completed_fingerprint) is not dict or set(completed_fingerprint) != set(_FINGERPRINT)
            or any(type(value) is not int or value < 0 for value in completed_fingerprint.values())):
        raise ReceiptError('The completed backup verification fingerprint is invalid.')
    with _lock:
        folder = _directory(folder)
        completed = _identity(completed_manifest, source_id)
        completed_path = folder / completed['name']
        actual_fingerprint = _fingerprint(_file(completed_path, plain_file))
        if completed_fingerprint is not None and actual_fingerprint != completed_fingerprint:
            raise ReceiptError('The completed backup changed after its verified whole-file digest.')
        completed.update(sha256=completed_sha256, fingerprint=actual_fingerprint)
        root = _directory(receipt_root, exists=False)
        _local(root)
        if root == folder or root.is_relative_to(folder) or folder.is_relative_to(root):
            raise ReceiptError('Keep local verification receipts separate from the backup destination.')
        ensure_private(root)
        root = _directory(root)
        destination = os.path.normcase(str(folder.resolve(strict=True)))
        catalogue = root / (hashlib.sha256(destination.encode('utf-8')).hexdigest() + '.json')
        records, token = _load(catalogue, destination, source_id, ensure_private_file)
        previous = records.get(completed['name'])
        if previous is not None and previous != completed:
            raise ReceiptError('A completed backup conflicts with its earlier verification receipt.')
        if any(record['backup_id'] == completed['backup_id'] and name != completed['name']
               for name, record in records.items()):
            raise ReceiptError('A completed backup reuses an earlier backup identity.')
        eligible, invalid = {}, 0
        for name, record in records.items():
            try:
                if _fingerprint(_file(folder / name, plain_file)) != record['fingerprint']:
                    raise ReceiptError('A previously verified backup changed.')
                eligible[name] = record
            except (OSError, ValueError):
                invalid += 1
        eligible[completed['name']] = completed
        if _fingerprint(_file(completed_path, plain_file)) != completed['fingerprint']:
            raise ReceiptError('The completed backup changed before receipt registration.')
        token = _write(catalogue, destination, source_id, eligible, token,
                       ensure_private_file, secure_new_file)
        deleted = 0
        for record in sorted(eligible.values(), key=lambda item: (item['created_utc'], item['name'])):
            if len(eligible) <= keep_count:
                break
            if record['name'] == completed['name']:
                continue  # Also protect this completion when the clock went backwards.
            candidate = folder / record['name']
            if _fingerprint(_file(completed_path, plain_file)) != completed['fingerprint']:
                raise ReceiptError('The new verified backup changed; retention stopped.')
            try:
                before = _fingerprint(_file(candidate, plain_file))
                if before != record['fingerprint'] or hash_file(candidate) != record['sha256']:
                    raise ReceiptError('A retiring backup no longer matches its verification receipt.')
                if _fingerprint(_file(candidate, plain_file)) != before:
                    raise ReceiptError('A retiring backup changed during verification.')
            except (OSError, ValueError):
                invalid += 1
            else:
                if _fingerprint(_file(completed_path, plain_file)) != completed['fingerprint']:
                    raise ReceiptError('The new verified backup changed; retention stopped.')
                try:
                    # Check again immediately before unlink, after the new-copy guard.
                    if _fingerprint(_file(candidate, plain_file)) != before:
                        raise ReceiptError('A retiring backup changed before removal.')
                    candidate.unlink()
                    deleted += 1
                except (OSError, ValueError):
                    invalid += 1
            eligible.pop(record['name'])
        _write(catalogue, destination, source_id, eligible, token,
               ensure_private_file, secure_new_file)
        return dict(registered=1, retained=len(eligible), deleted=deleted, invalid=invalid)
