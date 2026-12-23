"""Receive a recovery ZIP on a destination server without running the restore."""

from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from .backups import BackupUnavailable, _file_lock, _manifest, _path, _plain, _private_directory, _scratch_identity


MAX_UPLOAD_BYTES = 16 * 1024**4
MIN_FREE_AFTER_UPLOAD = 2_000_000_000
MAX_METADATA_BYTES = 64 * 1024**2
_ZIP_NAME = re.compile(r"platelog-full-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{32}\.zip")
_SHA256 = re.compile(r"[a-fA-F0-9]{64}")
_COMMIT = re.compile(r"[a-f0-9]{40}")
_UPLOAD_ID = re.compile(r"[a-f0-9]{32}")


class RestoreUploadError(ValueError):
    """The uploaded recovery file could not be accepted."""


class RestoreInboxBusy(RestoreUploadError):
    """The destination cannot currently accept or change a recovery file."""


def _sha_value(value):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise RestoreUploadError("Enter the separately recorded 64-character SHA-256 for the backup ZIP.")
    return value.lower()


def _folder(data_dir):
    folder = _path(Path(data_dir) / ".restore-inbox", exists=False, directory=True)
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) != 3:
            raise RestoreInboxBusy("The restore inbox must be on a fixed local drive.")
    return folder


def _file_info(path):
    info = _plain(path)
    if info.st_nlink != 1:
        raise RestoreInboxBusy("The restore inbox contains a linked file. Ask IT to inspect it.")
    return {key: getattr(info, key) for key in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns')}


class _MetadataReader:
    """Bound the central directory read before ZipFile allocates its buffer."""

    def __init__(self, stream, size):
        self.stream = stream
        self.size = size

    def read(self, amount=-1):
        requested = self.size - self.stream.tell() if amount < 0 else amount
        if requested > MAX_METADATA_BYTES:
            raise RestoreUploadError("This ZIP's metadata is too large for browser staging. Use Windows Setup directly.")
        return self.stream.read(amount)

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def tell(self):
        return self.stream.tell()

    def seekable(self):
        return self.stream.seekable()


class _MetadataZip(ZipFile):
    def read(self, name, pwd=None):
        # Bound decompression even if the archive misstates the member size.
        with self.open(name, pwd=pwd) as source:
            result = source.read(MAX_METADATA_BYTES + 1)
        if len(result) > MAX_METADATA_BYTES:
            raise RestoreUploadError("This ZIP's manifest is too large for browser staging. Use Windows Setup directly.")
        return result


def _read_manifest(path, size):
    try:
        with path.open("rb") as source, _MetadataZip(_MetadataReader(source, size)) as archive:
            if archive.getinfo("manifest.json").file_size > MAX_METADATA_BYTES:
                raise RestoreUploadError("This ZIP's manifest is too large for browser staging. Use Windows Setup directly.")
            return _manifest(archive)
    except RestoreUploadError:
        raise
    except (BadZipFile, OSError, KeyError, TypeError, ValueError, AttributeError,
            OverflowError, NotImplementedError, ZlibError) as error:
        raise RestoreUploadError("The file is not a supported full PlateLog recovery ZIP.") from error


class _Upload:
    def __init__(self, folder, size, expected_sha256):
        self.folder = folder
        self.pending = folder / ".incoming"
        self.size = size
        self.expected_sha256 = expected_sha256
        self.received = 0
        self.digest = sha256()
        self.files = []
        self.output = None
        self.created = False

    def start(self):
        self.pending.mkdir(mode=0o700)
        self.created = True
        _private_directory(self.pending, fresh=True)
        self.path = self.pending / ".partial.zip"
        self.output = self.path.open("xb")
        self.files.append(self.path)
        self.marker = self.pending / ".upload.json"
        record = {"id": uuid4().hex, "directory": _scratch_identity(self.pending, directory=True),
                  "partial": _scratch_identity(self.path)}
        with self.marker.open("x", encoding="utf-8") as marker:
            self.files.append(self.marker)
            json.dump(record, marker, separators=(",", ":"))
            marker.flush()
            os.fsync(marker.fileno())

    def write(self, block):
        if self.received + len(block) > self.size:
            raise RestoreUploadError("The upload exceeds its declared size.")
        if self.output.write(block) != len(block):
            raise OSError("Short restore inbox write")
        self.digest.update(block)
        self.received += len(block)

    def finish(self):
        if self.received != self.size:
            raise RestoreUploadError("The incomplete upload did not match its declared size.")
        if not compare_digest(self.digest.hexdigest(), self.expected_sha256):
            raise RestoreUploadError("The backup ZIP does not match the separately recorded SHA-256.")
        self.output.flush()
        os.fsync(self.output.fileno())
        self.output.close()
        identity = _file_info(self.path)
        if identity['st_size'] != self.size:
            raise RestoreInboxBusy("The uploaded file changed while writing.")
        manifest = _read_manifest(self.path, self.size)
        if _file_info(self.path) != identity:
            raise RestoreInboxBusy("The uploaded file changed while inspecting its metadata.")
        ready = self.folder / "ready"
        name = manifest['backup_name']
        target = self.pending / name
        self.path.rename(target)
        self.files.append(target)
        metadata = {
            'backup_name': name, 'sha256': self.expected_sha256, 'bytes': self.size,
            'source_commit': manifest['source_commit'], 'created_utc': manifest['created_utc'],
            'format': manifest['format'],
        }
        receipt = self.pending / "receipt.json"
        with receipt.open("x", encoding="utf-8") as output:
            self.files.append(receipt)
            json.dump({**metadata, 'identity': _file_info(target)}, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        if ready.exists() or ready.is_symlink():
            raise RestoreInboxBusy("Discard the staged backup before uploading another one.")
        self.marker.unlink()
        self.pending.rename(ready)
        self.created = False
        return {**metadata, 'path': str(ready / name)}

    def close(self):
        if self.output is not None:
            self.output.close()
        if self.created:
            _path(self.pending, directory=True)
            for path in self.files:
                if path.exists() or path.is_symlink():
                    _file_info(path)
                    path.unlink()
            self.pending.rmdir()


@contextmanager
def open_upload(data_dir, expected_size, expected_sha256):
    """Hold an exclusive inbox slot while the caller streams and verifies the ZIP."""
    digest = _sha_value(expected_sha256)
    if type(expected_size) is not int or not 0 < expected_size <= MAX_UPLOAD_BYTES:
        raise RestoreUploadError("Choose a non-empty backup ZIP within the browser upload limit.")
    try:
        folder = _folder(data_dir)
        _private_directory(folder)
        with _file_lock(folder, job=True) as acquired:
            if not acquired:
                raise RestoreInboxBusy("Another restore inbox operation is in progress.")
            ready = folder / "ready"
            if ready.exists() or ready.is_symlink():
                raise RestoreInboxBusy("Discard the staged backup before uploading another one.")
            upload = _Upload(folder, expected_size, digest)
            if upload.pending.exists() or upload.pending.is_symlink():
                raise RestoreInboxBusy("An interrupted upload remains in the restore inbox. Check Backups to discard it or ask IT to inspect it.")
            if shutil.disk_usage(folder).free < expected_size + MIN_FREE_AFTER_UPLOAD:
                raise RestoreInboxBusy("This drive cannot hold the backup ZIP and leave 2 GB free. Free space or use Windows Setup with a local backup file.")
            try:
                upload.start()
                yield upload
            finally:
                upload.close()
    except (OSError, BackupUnavailable) as error:
        raise RestoreInboxBusy("PlateLog could not read or write the private restore inbox. Check available space and access.") from error


def _interrupted_upload(folder):
    pending = folder / ".incoming"
    if not pending.exists() and not pending.is_symlink():
        return None
    try:
        _path(pending, directory=True)
        if {item.name for item in pending.iterdir()} != {".upload.json", ".partial.zip"}:
            return {"state": "review"}
        marker = pending / ".upload.json"
        marker_identity = _file_info(marker)
        with marker.open("rb") as incoming:
            raw = incoming.read(257)
        if len(raw) > 256 or _file_info(marker) != marker_identity:
            return {"state": "review"}
        metadata = json.loads(raw)
        if (not isinstance(metadata, dict) or set(metadata) != {"id", "directory", "partial"}
                or not isinstance(metadata["id"], str) or not _UPLOAD_ID.fullmatch(metadata["id"])
                or metadata["directory"] != _scratch_identity(pending, directory=True)
                or metadata["partial"] != _scratch_identity(pending / ".partial.zip")):
            return {"state": "review"}
        return {"state": "interrupted", "id": metadata["id"]}
    except (OSError, ValueError):
        return {"state": "review"}


def interrupted_upload(data_dir):
    """Identify a stopped partial upload, with no paths in the returned status."""
    try:
        folder = _folder(data_dir)
        pending = folder / ".incoming"
        if not (pending.exists() or pending.is_symlink()):
            return None
        _private_directory(folder)
        with _file_lock(folder, job=True) as acquired:
            return _interrupted_upload(folder) if acquired else None
    except (OSError, BackupUnavailable):
        return {"state": "review"}


def discard_interrupted(data_dir, upload_id):
    """Discard only the interrupted partial identified by the confirmed token."""
    if not isinstance(upload_id, str) or not _UPLOAD_ID.fullmatch(upload_id):
        raise RestoreUploadError("Reload Backups before discarding the interrupted upload.")
    try:
        folder = _folder(data_dir)
        if not folder.exists():
            return False
        _private_directory(folder)
        with _file_lock(folder, job=True) as acquired:
            if not acquired:
                raise RestoreInboxBusy("Another restore inbox operation is in progress.")
            interrupted = _interrupted_upload(folder)
            if interrupted is None:
                return False
            if interrupted.get("id") != upload_id:
                raise RestoreInboxBusy("The interrupted upload has changed or needs IT review.")
            pending = folder / ".incoming"
            (pending / ".partial.zip").unlink()
            (pending / ".upload.json").unlink()
            pending.rmdir()
            return True
    except (OSError, BackupUnavailable) as error:
        raise RestoreInboxBusy("PlateLog could not discard the interrupted upload. Ask IT to inspect the inbox.") from error


def _staged_receipt(folder):
    ready = folder / "ready"
    if not ready.exists() and not ready.is_symlink():
        return None
    _path(ready, directory=True)
    _private_directory(ready)
    receipt = ready / "receipt.json"
    identity = _file_info(receipt)
    try:
        with receipt.open("rb") as incoming:
            data = incoming.read(4097)
        if len(data) > 4096 or _file_info(receipt) != identity:
            raise ValueError
        metadata = json.loads(data)
        name = metadata['backup_name']
        digest = metadata['sha256']
        if (not isinstance(name, str) or not _ZIP_NAME.fullmatch(name) or _sha_value(digest) != digest or
                not isinstance(metadata['source_commit'], str) or not _COMMIT.fullmatch(metadata['source_commit']) or
                not isinstance(metadata['created_utc'], str) or len(metadata['created_utc']) > 40 or
                type(metadata['format']) is not int or metadata['format'] not in (1, 2) or
                type(metadata['bytes']) is not int or not 0 < metadata['bytes'] <= MAX_UPLOAD_BYTES):
            raise ValueError
        path = ready / name
        persisted = _file_info(path)
        if persisted != metadata['identity'] or persisted['st_size'] != metadata['bytes']:
            raise ValueError
        return {**{key: metadata[key] for key in ('backup_name', 'sha256', 'bytes', 'source_commit', 'created_utc', 'format')},
                'path': str(path)}
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise RestoreInboxBusy("The staged backup or its receipt has changed. Ask IT to inspect the inbox.") from error


def staged_restore(data_dir):
    """Return the inbox receipt, not recovery contents. Does not rehash the ZIP."""
    try:
        folder = _folder(data_dir)
        if not folder.exists():
            return None
        _private_directory(folder)
        return _staged_receipt(folder)
    except (OSError, BackupUnavailable) as error:
        raise RestoreInboxBusy("PlateLog could not read the private restore inbox.") from error


def discard_staged(data_dir, expected_sha256):
    """Remove the verified inbox copy only after explicit matching confirmation."""
    digest = _sha_value(expected_sha256)
    try:
        folder = _folder(data_dir)
        if not folder.exists():
            return False
        _private_directory(folder)
        with _file_lock(folder, job=True) as acquired:
            if not acquired:
                raise RestoreInboxBusy("Another restore inbox operation is in progress.")
            staged = _staged_receipt(folder)
            if staged is None:
                return False
            if not compare_digest(staged['sha256'], digest):
                raise RestoreInboxBusy("The staged backup has changed. Reload before discarding it.")
            ready = folder / "ready"
            Path(staged['path']).unlink()
            (ready / "receipt.json").unlink()
            ready.rmdir()
            return True
    except (OSError, BackupUnavailable) as error:
        raise RestoreInboxBusy("PlateLog could not discard the staged backup. Close any program using it and retry.") from error
