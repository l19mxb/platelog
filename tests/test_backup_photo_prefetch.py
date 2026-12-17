"""Bounded concurrent photo reads must retain the exact ordered pack format."""

import hashlib
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from platelog import backup_photos


MAGIC = b"PLATELOG-PHOTOS\x00\x02\n"
FRAME = struct.Struct(">16sQ")


def reference_packs(records, max_photos, max_bytes):
    """Independent sequential reference for the unchanged wire format."""
    result = []
    content, count = MAGIC, 0
    for identity, image in records:
        frame = FRAME.pack(bytes.fromhex(identity), len(image)) + image
        if count and (count == max_photos or len(content) + len(frame) > max_bytes):
            result.append((content, count))
            content, count = MAGIC, 0
        if len(content) + len(frame) > max_bytes:
            raise ValueError("Fixture photo exceeds the requested pack.")
        content += frame
        count += 1
    if count:
        result.append((content, count))
    return result


class DelayedReader:
    def __init__(self, stream, release):
        self.stream = stream
        self.release = release
        self.waited = False

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def fileno(self):
        return self.stream.fileno()

    def read(self, amount=-1):
        if not self.waited:
            self.waited = True
            if not self.release.wait(5):
                raise AssertionError("The first source read prevented another source read from finishing.")
        return self.stream.read(amount)


class CallerThreadWriter:
    def __init__(self, stream, main_thread):
        self.stream = stream
        self.main_thread = main_thread

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def write(self, content):
        if threading.get_ident() != self.main_thread:
            raise AssertionError("Photo workers must not write ZIP frames.")
        return self.stream.write(content)


class BackupPhotoPrefetchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.images = self.root / "images"
        self.images.mkdir()
        self.database = self.root / "snapshot.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            for table in ("images", "archive_images"):
                db.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY,sha256 TEXT,byte_count INTEGER)")
        self.records = []

    def seed(self, count=24):
        with closing(sqlite3.connect(self.database)) as db, db:
            for number in range(count):
                identity = f"{number + 1:032x}"
                image = b"\xff\xd8" + bytes([number % 251]) * (65 + number * 3) + b"\xff\xd9"
                (self.images / (identity + ".jpg")).write_bytes(image)
                table = "images" if number % 2 else "archive_images"
                db.execute(f"INSERT INTO {table} VALUES (?,?,?)",
                           (identity, hashlib.sha256(image).hexdigest(), len(image)))
                self.records.append((identity, image))

    def manifest(self):
        return {"components": {"photo_packs": []}, "files": {},
                "counts": {"photos": len(self.records)}}

    def write(self, *, plain_file=None, progress=None, max_photos=3, max_bytes=1024,
              name="photos.zip", manifest=None):
        manifest = self.manifest() if manifest is None else manifest
        artifact = self.root / name
        with ZipFile(artifact, "x", compression=ZIP_STORED) as archive:
            backup_photos.write_packs(archive, self.database, self.images, manifest,
                                      progress or (lambda *_: None), plain_file or Path.stat,
                                      max_photos=max_photos, max_bytes=max_bytes)
        return artifact, manifest

    def assert_reference(self, artifact, manifest, max_photos, max_bytes):
        reference = reference_packs(self.records, max_photos, max_bytes)
        with ZipFile(artifact) as archive:
            self.assertEqual(archive.namelist(), [f"photos/{number:08d}.bin"
                                                for number in range(len(reference))])
            for number, (content, count) in enumerate(reference):
                member = f"photos/{number:08d}.bin"
                self.assertEqual(archive.read(member), content,
                                 "Prefetch must preserve every ordered UUID/length/JPEG frame byte")
                self.assertEqual(manifest["components"]["photo_packs"][number],
                                 {"member": member, "photos": count})
                self.assertEqual(manifest["files"][member], {
                    "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                    "role": "photo_pack"})
            backup_photos.read_packs(archive, self.database, manifest)

    def test_out_of_order_source_completion_keeps_identical_ordered_pack_bytes(self):
        self.seed()
        first = self.images / (self.records[0][0] + ".jpg")
        second = self.images / (self.records[1][0] + ".jpg")
        release, lock = threading.Event(), threading.Lock()
        checked, finished, read_threads = {}, [], set()
        original_open = Path.open
        original_zip_open = ZipFile.open
        main_thread = threading.get_ident()
        progress = []

        def plain(path):
            value = path.stat()
            with lock:
                checked[path] = checked.get(path, 0) + 1
                if checked[path] == 2:
                    finished.append(path)
                    if path == second:
                        release.set()
            return value

        def opened(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            if path.parent == self.images:
                with lock:
                    read_threads.add(threading.get_ident())
                if path == first:
                    return DelayedReader(stream, release)
            return stream

        def advanced(amount, completed):
            self.assertEqual(threading.get_ident(), main_thread,
                             "Progress callbacks and ZIP writes must stay on the caller thread")
            progress.append((amount, completed))

        def zip_open(archive, name, mode="r", *args, **kwargs):
            stream = original_zip_open(archive, name, mode, *args, **kwargs)
            return CallerThreadWriter(stream, main_thread) if mode == "w" else stream

        try:
            with patch.object(Path, "open", opened), patch.object(ZipFile, "open", zip_open):
                artifact, manifest = self.write(plain_file=plain, progress=advanced)
        finally:
            release.set()
        self.assertLess(finished.index(second), finished.index(first))
        self.assertGreaterEqual(len(read_threads), 2)
        self.assertLessEqual(len(read_threads), 8)
        self.assertNotIn(main_thread, read_threads)
        self.assertEqual(sum(amount for amount, _ in progress),
                         sum(len(image) for _, image in self.records))
        self.assertEqual(sum(completed for _, completed in progress), len(self.records))
        self.assert_reference(artifact, manifest, 3, 1024)

    def test_large_index_is_consumed_lazily_with_at_most_sixteen_pending_reads(self):
        self.seed(40)
        first = self.images / (self.records[0][0] + ".jpg")
        release, first_read, another_finished = threading.Event(), threading.Event(), threading.Event()
        original_open, original_rows = Path.open, backup_photos.rows
        lock = threading.Lock()
        state = {"consumed": 0, "error": None, "result": None}

        def lazy_rows(db):
            for row in original_rows(db):
                with lock:
                    state["consumed"] += 1
                    if not release.is_set() and state["consumed"] > 16:
                        raise AssertionError("The writer eagerly materialized more than sixteen pending photo rows.")
                yield row

        seen = {}

        def plain(path):
            value = path.stat()
            with lock:
                seen[path] = seen.get(path, 0) + 1
                if path != first and seen[path] == 2:
                    another_finished.set()
            return value

        def opened(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            if path == first:
                first_read.set()
                return DelayedReader(stream, release)
            return stream

        def run():
            try:
                state["result"] = self.write(plain_file=plain)
            except BaseException as error:
                state["error"] = error

        with patch.object(backup_photos, "rows", lazy_rows), patch.object(Path, "open", opened):
            worker = threading.Thread(target=run, name="photo-prefetch-bounds-fixture")
            worker.start()
            try:
                self.assertTrue(first_read.wait(5), "An eager index list prevents bounded reads from starting")
                self.assertTrue(another_finished.wait(5), "A second independent source read should finish")
                with lock:
                    self.assertLessEqual(state["consumed"], 16)
            finally:
                release.set()
                worker.join(10)
            self.assertFalse(worker.is_alive(), "The bounded writer failed to drain its worker pool")
        if state["error"] is not None:
            raise state["error"]
        artifact, manifest = state["result"]
        self.assert_reference(artifact, manifest, 3, 1024)

    def test_read_failure_cancels_pending_work_and_joins_all_source_workers(self):
        self.seed(40)
        first = self.images / (self.records[0][0] + ".jpg")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE archive_images SET sha256=? WHERE id=?", ("0" * 64, self.records[0][0]))
        release, another_started, cancelled = threading.Event(), threading.Event(), threading.Event()
        original_open = Path.open
        original_submit, original_cancel = ThreadPoolExecutor.submit, Future.cancel
        lock = threading.Lock()
        submitted, source_workers, errors = [], set(), []
        manifest = self.manifest()

        def opened(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            if path.parent == self.images:
                with lock:
                    source_workers.add(threading.current_thread())
                if path != first:
                    another_started.set()
                    return DelayedReader(stream, release)
            return stream

        def submit(executor, *args, **kwargs):
            future = original_submit(executor, *args, **kwargs)
            with lock:
                submitted.append(future)
            return future

        def cancel(future):
            result = original_cancel(future)
            if result:
                cancelled.set()
            return result

        def run():
            try:
                self.write(manifest=manifest)
            except BaseException as error:
                errors.append(error)

        with patch.object(Path, "open", opened), patch.object(ThreadPoolExecutor, "submit", submit), \
                patch.object(Future, "cancel", cancel):
            writer = threading.Thread(target=run, name="photo-prefetch-failure-fixture")
            writer.start()
            try:
                self.assertTrue(another_started.wait(5), "Other worker reads should be in flight")
                self.assertTrue(cancelled.wait(5), "Unstarted photo reads must be cancelled after failure")
            finally:
                release.set()
                writer.join(10)
            self.assertFalse(writer.is_alive(), "An error must close the executor before returning")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], backup_photos.PhotoPackError)
        self.assertTrue(any(future.cancelled() for future in submitted))
        self.assertLessEqual(len(submitted), 16)
        self.assertLessEqual(len(source_workers), 8)
        self.assertTrue(all(future.done() for future in submitted))
        self.assertTrue(all(not worker.is_alive() for worker in source_workers))
        self.assertEqual(manifest["components"]["photo_packs"], [])
        self.assertEqual(manifest["files"], {})
        # Keep errors/Futures alive while proving SQLite no longer holds the
        # snapshot open. Windows will reject this if the rows cursor survives.
        self.database.unlink()

    def test_byte_limited_packs_equal_the_sequential_reference(self):
        self.seed(17)
        bound = len(MAGIC) + FRAME.size + max(len(image) for _, image in self.records)
        artifact, manifest = self.write(max_photos=4096, max_bytes=bound)
        self.assert_reference(artifact, manifest, 4096, bound)

    def test_wrong_source_hash_never_produces_an_accepted_photo_inventory(self):
        self.seed(5)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE archive_images SET sha256=? WHERE id=?", ("0" * 64, self.records[2][0]))
        with self.assertRaises(backup_photos.PhotoPackError):
            self.write()

    def test_short_and_long_source_files_are_rejected(self):
        self.seed(5)
        identity, image = self.records[2]
        path = self.images / (identity + ".jpg")
        for label, changed in (("short", image[:-1]), ("long", image + b"x")):
            with self.subTest(label=label):
                path.write_bytes(changed)
                with self.assertRaises(backup_photos.PhotoPackError):
                    self.write(name=label + ".zip")
        path.write_bytes(image)

    def test_changed_source_metadata_before_open_is_rejected(self):
        self.seed(5)
        bad_path = self.images / (self.records[2][0] + ".jpg")

        def plain(path):
            value = path.stat()
            if path == bad_path:
                return SimpleNamespace(st_dev=value.st_dev, st_ino=value.st_ino,
                                       st_size=value.st_size, st_mtime_ns=value.st_mtime_ns + 1)
            return value

        with self.assertRaises(backup_photos.PhotoPackError):
            self.write(plain_file=plain)

    def test_changed_source_metadata_after_read_is_rejected(self):
        self.seed(5)
        bad_path = self.images / (self.records[2][0] + ".jpg")
        checked = {}
        lock = threading.Lock()

        def plain(path):
            value = path.stat()
            with lock:
                checked[path] = checked.get(path, 0) + 1
                changed = path == bad_path and checked[path] == 2
            if changed:
                return SimpleNamespace(st_dev=value.st_dev, st_ino=value.st_ino,
                                       st_size=value.st_size, st_mtime_ns=value.st_mtime_ns + 1)
            return value

        with self.assertRaises(backup_photos.PhotoPackError):
            self.write(plain_file=plain)

    def test_oversized_database_photo_is_rejected_before_source_file_is_read(self):
        self.seed(1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE archive_images SET byte_count=?", (3 * 1024 * 1024 + 1,))
        with patch.object(Path, "open", side_effect=AssertionError("An invalid photo was opened")):
            with self.assertRaises(backup_photos.PhotoPackError):
                self.write()

    def test_malformed_reader_closes_snapshot_with_error_traceback_retained(self):
        self.seed(5)
        artifact, manifest = self.write()
        with ZipFile(artifact) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        first = manifest["components"]["photo_packs"][0]["member"]
        content[first] = b"x" + content[first][1:]
        malformed = self.root / "malformed-reader.zip"
        with ZipFile(malformed, "x", compression=ZIP_STORED) as archive:
            for name, value in content.items():
                archive.writestr(name, value)
        errors, unraisable = [], []
        with patch.object(sys, "unraisablehook", unraisable.append):
            with ZipFile(malformed) as archive:
                try:
                    backup_photos.read_packs(archive, self.database, manifest)
                except backup_photos.PhotoPackError as error:
                    # Preserve the full traceback, including the reader's
                    # local generator and SQLite references, during unlink.
                    errors.append(error)
            self.assertEqual(len(errors), 1, "The malformed pack must remain rejected")
            self.assertIsNotNone(errors[0].__traceback__)
            self.database.unlink()
            self.assertEqual(unraisable, [], "Reader cleanup must not raise an unraisable SQLite error")


if __name__ == "__main__":
    unittest.main()
