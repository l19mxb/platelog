"""The browser inbox stages a recovery ZIP without changing live data."""

from hashlib import sha256
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from platelog import backups, recovery, restore_inbox
from platelog.store import Store
from platelog.tester import tester_credentials
from test_backups import COMMIT, NOW, recovery_fixture


class RestoreInboxTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.data = self.root / "destination"
        self.data.mkdir()
        self.marker = self.data / "live.txt"
        self.marker.write_text("Live installation remains intact.", encoding="utf-8")

    def make_recovery_zip(self):
        source = self.root / "source"
        source.mkdir()
        store = Store(source / "data")
        tester_credentials(store.database.parent)
        registration, pin = recovery_fixture(source, store)
        backups_dir = self.root / "original-backups"
        backups_dir.mkdir()
        with patch.object(recovery, "APPROVED_PYTHON_INSTALLERS", {pin: "python-3.15.2-amd64.exe"}):
            profile = recovery.load_profile(registration, data_dir=store.database.parent)
            backups.save_backup_schedule(store, enabled=False, run_time="03:00", folder=str(backups_dir), keep_count=7)
            result = backups.backup_now(store, profile, now_ms=NOW)
        self.assertEqual(result["result"], "written", result)
        zip_path = next(backups_dir.glob(f"*/{result['backup_name']}"))
        return zip_path, result["sha256"]

    def test_streams_a_full_zip_and_requires_the_matching_receipt_to_discard(self):
        zip_path, digest = self.make_recovery_zip()
        upload_size = zip_path.stat().st_size
        self.assertIsNone(restore_inbox.staged_restore(self.data))
        with restore_inbox.open_upload(self.data, upload_size, digest.upper()) as upload:
            with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "operation is in progress"):
                with restore_inbox.open_upload(self.data, upload_size, digest):
                    self.fail("Opened a second upload slot")
            with zip_path.open("rb") as original:
                while block := original.read(2048):
                    upload.write(block)
            self.assertIsNone(restore_inbox.staged_restore(self.data))
            result = upload.finish()
        self.assertEqual(restore_inbox.staged_restore(self.data), result)
        self.assertEqual(result["sha256"], digest)
        self.assertEqual(result["source_commit"], COMMIT)
        self.assertEqual(Path(result["path"]).read_bytes(), zip_path.read_bytes())
        with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "Discard the staged backup"):
            with restore_inbox.open_upload(self.data, upload_size, digest):
                self.fail("Overwrote a staged backup")
        with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "backup has changed"):
            restore_inbox.discard_staged(self.data, '0' * 64)
        self.assertTrue(restore_inbox.discard_staged(self.data, digest))
        self.assertIsNone(restore_inbox.staged_restore(self.data))
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "Live installation remains intact.")
        self.assertTrue(zip_path.is_file())

    def test_rejects_truncated_oversized_mismatched_and_non_recovery_uploads(self):
        content = b"not a recovery archive"
        digest = sha256(content).hexdigest()
        for size, expected, message in (
            (len(content) + 1, digest, "incomplete upload"),
            (len(content) - 1, digest, "exceeds its declared size"),
            (len(content), '0' * 64, "separately recorded SHA-256"),
            (len(content), digest, "not a supported full PlateLog recovery ZIP"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(restore_inbox.RestoreUploadError, message):
                    with restore_inbox.open_upload(self.data, size, expected) as upload:
                        upload.write(content)
                        upload.finish()
                self.assertFalse((self.data / ".restore-inbox" / ".incoming").exists())
                self.assertIsNone(restore_inbox.staged_restore(self.data))

    def test_low_capacity_checks_before_opening_and_disconnect_cleans_partial(self):
        with patch.object(restore_inbox.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "cannot hold the backup"):
                with restore_inbox.open_upload(self.data, 30, '0' * 64):
                    self.fail("Created an upload despite low space")
        self.assertFalse((self.data / ".restore-inbox" / ".incoming").exists())
        with self.assertRaisesRegex(RuntimeError, "disconnect"):
            with restore_inbox.open_upload(self.data, 30, '0' * 64) as upload:
                upload.write(b"partial")
                raise RuntimeError("disconnect")
        self.assertFalse((self.data / ".restore-inbox" / ".incoming").exists())

    def test_interrupted_upload_discard_is_locked_and_requires_current_id(self):
        with patch.object(restore_inbox._Upload, "close"):
            with restore_inbox.open_upload(self.data, 30, '0' * 64) as upload:
                upload.write(b"partial")
                upload.output.close()
                self.assertIsNone(restore_inbox.interrupted_upload(self.data))
                with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "operation is in progress"):
                    restore_inbox.discard_interrupted(self.data, "0" * 32)
        interrupted = restore_inbox.interrupted_upload(self.data)
        self.assertEqual(interrupted["state"], "interrupted")
        with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "has changed"):
            restore_inbox.discard_interrupted(self.data, "0" * 32)
        self.assertTrue(restore_inbox.discard_interrupted(self.data, interrupted["id"]))
        self.assertIsNone(restore_inbox.interrupted_upload(self.data))
        with restore_inbox.open_upload(self.data, 30, '0' * 64):
            self.assertIsNone(restore_inbox.interrupted_upload(self.data))
        self.assertTrue(self.marker.is_file())

    def test_replaced_partial_remains_for_review(self):
        with patch.object(restore_inbox._Upload, "close"):
            with restore_inbox.open_upload(self.data, 30, '0' * 64) as upload:
                upload.write(b"partial")
                upload.output.close()
        interrupted = restore_inbox.interrupted_upload(self.data)
        partial = self.data / ".restore-inbox" / ".incoming" / ".partial.zip"
        replacement = self.root / "replacement.zip"
        replacement.write_bytes(b"preserve")
        replacement.replace(partial)
        self.assertEqual(restore_inbox.interrupted_upload(self.data), {"state": "review"})
        with self.assertRaisesRegex(restore_inbox.RestoreInboxBusy, "needs IT review"):
            restore_inbox.discard_interrupted(self.data, interrupted["id"])
        self.assertEqual(partial.read_bytes(), b"preserve")

    def test_refuses_overlarge_zip_metadata_without_publishing(self):
        source = self.root / "oversized-manifest.zip"
        with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", ' ' * 1024)
        content = source.read_bytes()
        with patch.object(restore_inbox, "MAX_METADATA_BYTES", 512):
            with self.assertRaisesRegex(restore_inbox.RestoreUploadError, "manifest is too large"):
                with restore_inbox.open_upload(self.data, len(content), sha256(content).hexdigest()) as upload:
                    upload.write(content)
                    upload.finish()
        self.assertIsNone(restore_inbox.staged_restore(self.data))


if __name__ == "__main__":
    unittest.main()
