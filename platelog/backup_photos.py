"""Bounded photo packs, checked against the frozen recovery database.

Each pack has a magic/version prefix, followed by UUID/length frames and their
exact JPEG bytes. There are no embedded paths, links or extraction instructions.
The database is the photo index; a JSON entry per retained image is unnecessary.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import struct
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

MAGIC = b'PLATELOG-PHOTOS\x00\x02\n'
HEADER = struct.Struct('>16sQ')
MAX_PHOTO_BYTES = 3 * 1024 * 1024
CHUNK = 1024 * 1024
READ_WORKERS = 8
READ_PENDING = 16
PHOTO_QUERY = ('SELECT id,sha256,byte_count FROM main.images UNION '
               'SELECT id,sha256,byte_count FROM main.archive_images ORDER BY id')


class PhotoPackError(ValueError):
    pass


def rows(db):
    previous = None
    with closing(db.execute(PHOTO_QUERY)) as cursor:
        for identity, digest, size in cursor:
            if (not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{32}', identity)
                    or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
                    or type(size) is not int or not 0 < size <= MAX_PHOTO_BYTES
                    or previous is not None and identity <= previous):
                raise PhotoPackError('The retained photo index has an invalid or conflicting reference.')
            previous = identity
            yield identity, digest, size


def summary(db):
    return db.execute('SELECT count(*),coalesce(sum(byte_count),0) FROM (' + PHOTO_QUERY + ')').fetchone()


def _verified_photo(images, reference, plain_file):
    """Read one bounded, immutable payload; no SQLite, ZIP or progress work."""
    identity, expected, photo_size = reference
    path = images / (identity + '.jpg')
    before = plain_file(path)
    with path.open('rb') as incoming:
        opened = os.fstat(incoming.fileno())
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns):
            raise PhotoPackError('A retained photo changed before its recovery copy.')
        data = incoming.read(photo_size)
        if incoming.read(1):
            raise PhotoPackError('A retained photo has an unexpected length.')
    after = plain_file(path)
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or len(data) != photo_size or hashlib.sha256(data).hexdigest() != expected):
        raise PhotoPackError('A recovery source changed or a retained photo is missing or corrupt.')
    return data


def write_packs(archive, database, images, manifest, progress, plain_file, *, max_photos, max_bytes):
    if max_photos < 1 or max_bytes <= len(MAGIC) + HEADER.size:
        raise PhotoPackError('Photo pack bounds are invalid.')
    packs = manifest['components']['photo_packs']
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        source = iter(rows(db))
        pending = deque()
        pool = ThreadPoolExecutor(max_workers=READ_WORKERS, thread_name_prefix='platelog-backup-read')
        completed = 0
        def fill():
            # This cursor stays on its SQLite connection's owning thread.
            while len(pending) < READ_PENDING:
                reference = next(source, None)
                if reference is None:
                    break
                pending.append((reference, pool.submit(_verified_photo, images, reference, plain_file)))
        try:
            fill()
            while pending:
                member = f'photos/{len(packs):08d}.bin'
                count, size, digest = 0, 0, hashlib.sha256()
                with archive.open(member, 'w', force_zip64=True) as output:
                    def emit(data):
                        nonlocal size
                        output.write(data)
                        digest.update(data)
                        size += len(data)
                    emit(MAGIC)
                    while pending and count < max_photos:
                        reference, future = pending[0]
                        identity, _, photo_size = reference
                        if size + HEADER.size + photo_size > max_bytes:
                            if not count:
                                raise PhotoPackError('A photo exceeds the bounded recovery pack size.')
                            break
                        data = future.result()
                        emit(HEADER.pack(bytes.fromhex(identity), photo_size))
                        with memoryview(data) as view:
                            for offset in range(0, photo_size, CHUNK):
                                piece = view[offset:offset + CHUNK]
                                try:
                                    emit(piece)
                                    progress(len(piece), False)
                                finally:
                                    piece.release()
                                del piece
                        count += 1
                        completed += 1
                        progress(0, True)
                        pending.popleft()
                        # Release the current verified buffer before refilling,
                        # so all outstanding bodies fit the 16-photo window.
                        del data, future, view
                        fill()
                packs.append({'member': member, 'photos': count})
                manifest['files'][member] = {'sha256': digest.hexdigest(), 'bytes': size, 'role': 'photo_pack'}
            if completed != manifest['counts']['photos']:
                raise PhotoPackError('The recovery photo count differs from its database snapshot.')
        finally:
            try:
                for _, future in pending:
                    future.cancel()
                pool.shutdown(wait=True, cancel_futures=True)
            finally:
                source.close()


def read_packs(archive, database, manifest, *, destination=None, progress=None):
    """Hash each photo and pack once, optionally creating canonical fresh JPEGs."""
    output_folder = Path(destination) / 'data/images' if destination is not None else None
    if output_folder is not None:
        output_folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db, closing(rows(db)) as expected:
        photo = next(expected, None)
        completed = 0
        for pack in manifest['components']['photo_packs']:
            record = manifest['files'][pack['member']]
            digest, size = hashlib.sha256(), 0
            with archive.open(pack['member']) as incoming:
                def read_exact(amount):
                    nonlocal size
                    # Callers only request a small header or a bounded chunk.
                    result = bytearray()
                    while len(result) < amount:
                        chunk = incoming.read(amount - len(result))
                        if not chunk:
                            raise PhotoPackError('A recovery photo pack is truncated.')
                        result.extend(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                        if size > record['bytes']:
                            raise PhotoPackError('A recovery photo pack exceeds its declared length.')
                        if progress is not None:
                            progress(len(chunk))
                    return bytes(result)
                if read_exact(len(MAGIC)) != MAGIC:
                    raise PhotoPackError('The recovery photo pack version is unsupported.')
                for _ in range(pack['photos']):
                    identity, photo_size = HEADER.unpack(read_exact(HEADER.size))
                    if (photo is None or identity.hex() != photo[0] or photo_size != photo[2]
                            or not 0 < photo_size <= MAX_PHOTO_BYTES):
                        raise PhotoPackError('A recovery photo pack differs from its database photo index.')
                    target = output_folder / (photo[0] + '.jpg') if output_folder is not None else None
                    output = target.open('xb') if target is not None else None
                    actual, remaining = hashlib.sha256(), photo_size
                    try:
                        while remaining:
                            chunk = read_exact(min(CHUNK, remaining))
                            actual.update(chunk)
                            if output is not None:
                                output.write(chunk)
                            remaining -= len(chunk)
                    finally:
                        if output is not None:
                            output.close()
                    if actual.hexdigest() != photo[1]:
                        raise PhotoPackError('A recovery photo failed its database SHA-256 check.')
                    if target is not None and os.name != 'nt':
                        target.chmod(0o600)
                    photo = next(expected, None)
                    completed += 1
                if incoming.read(1):
                    raise PhotoPackError('A recovery photo pack contains unexpected trailing bytes.')
            if size != record['bytes'] or digest.hexdigest() != record['sha256']:
                raise PhotoPackError('A recovery photo pack failed its SHA-256 or length check.')
        if photo is not None or completed != manifest['counts']['photos']:
            raise PhotoPackError('The recovery photo inventory is incomplete or inconsistent.')
