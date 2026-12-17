"""Retention recognises private prior-validation receipts, not arbitrary ZIPs."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platelog import backup_receipts as receipts


SOURCE = 'a' * 32
COMMIT = 'b' * 40


class BackupReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='platelog-backup-receipts-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'backups'
        self.folder.mkdir()
        self.receipts = self.root / 'private' / 'receipts'
        self.receipts.parent.mkdir()
        self.hash_calls = []
        self.validate = Mock(side_effect=AssertionError('Previously validated copies must not be reparsed.'))

    @staticmethod
    def ensure_private(path):
        path.mkdir(mode=0o700, exist_ok=True)
        if os.name != 'nt':
            path.chmod(0o700)

    @staticmethod
    def plain_file(path):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise ValueError('Not a plain file')
        return info

    def hash_file(self, path):
        self.hash_calls.append(path.name)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def artifact(self, number, *, offset=None, source=SOURCE):
        created = datetime(2026, 12, 17, tzinfo=timezone.utc) + timedelta(seconds=number if offset is None else offset)
        identity = f'{number:032x}'
        name = 'platelog-full-' + created.strftime('%Y%m%dT%H%M%SZ') + '-' + identity + '.zip'
        path = self.folder / name
        # This layer consumes a caller-verified manifest; it does not parse ZIPs.
        content = ('Previously fully validated synthetic ZIP ' + str(number)).encode()
        path.write_bytes(content)
        manifest = dict(kind='platelog-full-recovery', format=2, backup_id=identity,
                        source_id=source, source_commit=COMMIT,
                        created_utc=created.isoformat(timespec='seconds'), backup_name=name)
        return path, manifest, hashlib.sha256(content).hexdigest()

    def apply(self, artifact, keep=7, **kwargs):
        _, manifest, digest = artifact
        options = dict(hash_file=self.hash_file, ensure_private=self.ensure_private,
                       plain_file=self.plain_file, validate=self.validate)
        options.update(kwargs)
        return receipts.perform_retention(self.folder, SOURCE, keep, self.receipts,
                                          manifest, digest, **options)

    def catalogue(self):
        paths = list(self.receipts.glob('*.json'))
        self.assertEqual(len(paths), 1)
        return paths[0]

    def test_new_verified_copy_registers_without_rereading_its_bytes(self):
        item = self.artifact(1)
        result = self.apply(item)
        self.assertEqual(result, dict(registered=1, retained=1, deleted=0, invalid=0))
        self.assertEqual(self.hash_calls, [])
        self.validate.assert_not_called()
        data = json.loads(self.catalogue().read_bytes())
        self.assertEqual(data['source_id'], SOURCE)
        self.assertEqual(data['records'][0]['sha256'], item[2])
        self.assertEqual(data['records'][0]['fingerprint']['size'], item[0].stat().st_size)

    def test_hash_bound_completion_fingerprint_is_accepted(self):
        item = self.artifact(1)
        fingerprint = receipts._fingerprint(item[0].stat())
        result = self.apply(item, completed_fingerprint=fingerprint)
        self.assertEqual(result['retained'], 1)
        self.assertEqual(self.hash_calls, [])
        self.assertEqual(json.loads(self.catalogue().read_bytes())['records'][0]['fingerprint'], fingerprint)

    def test_completion_changed_before_admission_keeps_old_zip_and_receipt_unchanged(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        catalogue = self.catalogue()
        previous = catalogue.read_bytes()
        fingerprint = receipts._fingerprint(second[0].stat())
        second[0].write_bytes(b'Changed after the caller completed its whole-file digest')
        with self.assertRaises(receipts.ReceiptError):
            self.apply(second, keep=1, completed_fingerprint=fingerprint)
        self.assertEqual(catalogue.read_bytes(), previous)
        self.assertTrue(first[0].exists())
        self.assertEqual(self.hash_calls, [])

    def test_invalid_completion_fingerprints_fail_before_receipt_creation(self):
        item = self.artifact(1)
        fingerprint = receipts._fingerprint(item[0].stat())
        malformed = [tuple(fingerprint.values()), {}, {**fingerprint, 'extra': 0},
                     {**fingerprint, 'size': -1}, {**fingerprint, 'ino': True},
                     {**fingerprint, 'mtime_ns': '123'}, {**fingerprint, 'ctime_ns': 1.5}]
        for value in malformed:
            with self.subTest(value=value), self.assertRaises(receipts.ReceiptError):
                self.apply(item, completed_fingerprint=value)
            self.assertFalse(self.receipts.exists())
        wrong = {**fingerprint, 'ino': fingerprint['ino'] + 1}
        with self.assertRaises(receipts.ReceiptError):
            self.apply(item, completed_fingerprint=wrong)
        self.assertFalse(self.receipts.exists())

    def test_completion_mutation_during_local_receipt_setup_is_not_registered(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        catalogue = self.catalogue()
        previous = catalogue.read_bytes()
        fingerprint = receipts._fingerprint(second[0].stat())
        def ensure(path):
            self.ensure_private(path)
            second[0].write_bytes(b'Changed while local receipt admission was preparing')
        with self.assertRaises(receipts.ReceiptError):
            self.apply(second, keep=1, ensure_private=ensure, completed_fingerprint=fingerprint)
        self.assertEqual(catalogue.read_bytes(), previous)
        self.assertTrue(first[0].exists())

    def test_only_retiring_copy_is_hashed_not_all_seven_retained(self):
        items = [self.artifact(i) for i in range(1, 9)]
        for item in items:
            result = self.apply(item)
        self.assertEqual(result['deleted'], 1)
        self.assertEqual(result['retained'], 7)
        self.assertEqual(self.hash_calls, [items[0][0].name])
        self.assertFalse(items[0][0].exists())
        self.assertTrue(all(item[0].exists() for item in items[1:]))
        self.validate.assert_not_called()

    def test_unknown_future_legacy_and_unrelated_files_are_not_counted_or_deleted(self):
        unknown = self.artifact(99)
        unrelated = self.folder / 'unrelated.zip'
        unrelated.write_bytes(b'Not a PlateLog backup')
        first, second = self.artifact(1), self.artifact(2)
        first[1]['format'] = 1
        self.apply(first)
        result = self.apply(second, keep=1)
        self.assertEqual(result['retained'], 1)
        self.assertEqual(self.hash_calls, [first[0].name])
        self.assertTrue(unknown[0].exists())
        self.assertEqual(unrelated.read_bytes(), b'Not a PlateLog backup')

    def test_changed_and_missing_known_files_stop_counting_without_being_deleted(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        self.apply(second)
        first[0].write_bytes(b'Changed after its last verification')
        second[0].unlink()
        third = self.artifact(3)
        result = self.apply(third, keep=1)
        self.assertEqual(result['invalid'], 2)
        self.assertEqual(result['deleted'], 0)
        self.assertTrue(first[0].exists())
        self.assertEqual(self.hash_calls, [])

    def test_digest_mismatch_is_preserved_and_excluded_without_deleting_another_good_copy(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        result = self.apply(second, keep=1, hash_file=lambda path: '0' * 64)
        self.assertEqual(result['invalid'], 1)
        self.assertEqual(result['deleted'], 0)
        self.assertEqual(result['retained'], 1)
        self.assertTrue(first[0].exists())
        self.assertTrue(second[0].exists())

    def test_retiring_file_changed_during_hash_is_not_unlinked(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        def mutate(path):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            path.write_bytes(b'Replaced while the whole-file hash was completing')
            return digest
        result = self.apply(second, keep=1, hash_file=mutate)
        self.assertEqual(result['deleted'], 0)
        self.assertTrue(first[0].exists())

    def test_retiring_file_changed_during_final_identity_callback_is_not_unlinked(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        after_hash = [False]
        def digest(path):
            after_hash[0] = True
            return self.hash_file(path)
        def plain(path):
            info = self.plain_file(path)
            if path == first[0] and after_hash[0]:
                path.write_bytes(b'Final-check replacement')
            return info
        result = self.apply(second, keep=1, hash_file=digest, plain_file=plain)
        self.assertEqual(result['deleted'], 0)
        self.assertTrue(first[0].exists())

    def test_new_completion_changed_during_retirement_stops_without_removing_old_copy(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        def mutate_new(path):
            digest = self.hash_file(path)
            second[0].write_bytes(b'The newest backup changed unexpectedly')
            return digest
        with self.assertRaises(receipts.ReceiptError):
            self.apply(second, keep=1, hash_file=mutate_new)
        self.assertTrue(first[0].exists())

    def test_new_completion_is_protected_when_clock_moves_backwards(self):
        first = self.artifact(1, offset=100)
        self.apply(first)
        newest = self.artifact(2, offset=0)
        result = self.apply(newest, keep=1)
        self.assertEqual(result['deleted'], 1)
        self.assertFalse(first[0].exists())
        self.assertTrue(newest[0].exists())

    def test_partial_or_tampered_receipt_does_not_overwrite_catalogue_or_remove_files(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        path = self.catalogue()
        for damaged in (b'{"format":1', path.read_bytes().replace(first[2].encode(), b'0' * 64)):
            path.write_bytes(damaged)
            with self.assertRaises(receipts.ReceiptError):
                self.apply(second, keep=1)
            self.assertEqual(path.read_bytes(), damaged)
            self.assertTrue(first[0].exists())
            self.assertTrue(second[0].exists())

    def test_widened_existing_file_acl_is_rejected_before_read_write_or_retirement(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        path = self.catalogue()
        original = path.read_bytes()
        admission = Mock(side_effect=ValueError('Synthetic widened existing DACL'))
        secure_new = Mock()
        with self.assertRaises(ValueError):
            self.apply(second, keep=1, ensure_private_file=admission, secure_new_file=secure_new)
        admission.assert_called_once_with(path)
        secure_new.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.hash_calls, [])
        self.assertTrue(first[0].exists())
        self.assertTrue(second[0].exists())

    def test_only_exclusive_new_temporary_is_secured_and_published_file_is_admitted(self):
        item = self.artifact(1)
        secured, admitted = [], []
        def secure(path):
            self.assertTrue(path.name.startswith('.receipt-'))
            self.assertEqual(path.suffix, '.tmp')
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertIsInstance(json.loads(path.read_bytes()), dict)
            secured.append(path)
        def admit(path):
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_nlink, 1)
            admitted.append(path)
        self.apply(item, secure_new_file=secure, ensure_private_file=admit)
        catalogue = self.catalogue()
        self.assertTrue(secured)
        self.assertTrue(all(path != catalogue for path in secured))
        self.assertIn(catalogue, admitted)
        self.assertTrue(all(not path.exists() for path in secured))

    def test_new_file_acl_admission_failure_prevents_publication(self):
        item = self.artifact(1)
        admission = Mock(side_effect=ValueError('New receipt private DACL not verified'))
        with self.assertRaises(ValueError):
            self.apply(item, ensure_private_file=admission)
        self.assertEqual(list(self.receipts.iterdir()), [])
        self.assertTrue(item[0].exists())

    def test_duplicate_json_keys_are_not_silently_accepted(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        path = self.catalogue()
        original = path.read_bytes()
        damaged = original.replace(b'"format":1', b'"format":1,"format":1', 1)
        self.assertNotEqual(damaged, original)
        path.write_bytes(damaged)
        with self.assertRaises(receipts.ReceiptError):
            self.apply(second, keep=1)
        self.assertEqual(path.read_bytes(), damaged)
        self.assertTrue(first[0].exists())

    def test_valid_checksummed_catalogue_cannot_be_rebound_to_another_destination(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        path = self.catalogue()
        data = json.loads(path.read_bytes())
        data['destination'] += '-different'
        data.pop('sha256')
        data['sha256'] = hashlib.sha256(receipts._encode(data)).hexdigest()
        path.write_bytes(receipts._encode(data))
        with self.assertRaises(receipts.ReceiptError):
            self.apply(second, keep=1)
        self.assertTrue(first[0].exists())

    def test_source_binding_cannot_reuse_receipts(self):
        first = self.artifact(1)
        self.apply(first)
        other = self.artifact(2, source='c' * 32)
        with self.assertRaises(receipts.ReceiptError):
            receipts.perform_retention(self.folder, 'c' * 32, 1, self.receipts, other[1], other[2],
                                       hash_file=self.hash_file, ensure_private=self.ensure_private,
                                       plain_file=self.plain_file)
        self.assertTrue(first[0].exists())

    def test_conflicting_completed_identity_does_not_replace_a_prior_receipt(self):
        first = self.artifact(1)
        self.apply(first)
        original = self.catalogue().read_bytes()
        with self.assertRaises(receipts.ReceiptError):
            self.apply((first[0], first[1], '0' * 64))
        self.assertEqual(self.catalogue().read_bytes(), original)

    def test_unsafe_manifest_name_fails_before_receipt_creation(self):
        item = self.artifact(1)
        item[1]['backup_name'] = '../outside.zip'
        with self.assertRaises(receipts.ReceiptError):
            self.apply(item)
        self.assertEqual(list(self.receipts.glob('*.json')), [])

    def test_catalogue_limit_fails_closed(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        original = self.catalogue().read_bytes()
        with patch.object(receipts, 'MAX_ENTRIES', 1), self.assertRaises(receipts.ReceiptError):
            self.apply(second)
        self.assertEqual(self.catalogue().read_bytes(), original)
        self.assertTrue(first[0].exists())

    def test_atomic_receipt_update_failure_preserves_prior_catalogue_and_files(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        original = self.catalogue().read_bytes()
        with patch.object(receipts.os, 'replace', side_effect=OSError('Synthetic atomic replacement failure')):
            with self.assertRaises(OSError):
                self.apply(second, keep=1)
        self.assertEqual(self.catalogue().read_bytes(), original)
        self.assertTrue(first[0].exists())
        self.assertTrue(second[0].exists())
        self.assertEqual(list(self.receipts.glob('*.tmp')), [])

    def test_new_catalogue_creation_never_overwrites_a_racing_file(self):
        item = self.artifact(1)
        original_link = os.link
        def race(source, destination):
            destination.write_bytes(b'Another writer appeared')
            return original_link(source, destination)
        with patch.object(receipts.os, 'link', side_effect=race), self.assertRaises(FileExistsError):
            self.apply(item)
        self.assertEqual(self.catalogue().read_bytes(), b'Another writer appeared')
        self.assertTrue(item[0].exists())
        self.assertEqual(list(self.receipts.glob('*.tmp')), [])

    def test_shared_receipt_location_is_rejected(self):
        item = self.artifact(1)
        with self.assertRaises(receipts.ReceiptError):
            receipts.perform_retention(self.folder, SOURCE, 1, self.folder / 'receipts', item[1], item[2],
                                       hash_file=self.hash_file, ensure_private=self.ensure_private,
                                       plain_file=self.plain_file)

    def test_reparse_parent_is_rejected_before_receipts_are_created(self):
        item = self.artifact(1)
        original = Path.lstat
        def reparse(candidate, *args, **kwargs):
            if candidate == self.receipts.parent:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400)
            return original(candidate, *args, **kwargs)
        with patch.object(Path, 'lstat', reparse), self.assertRaises(receipts.ReceiptError):
            self.apply(item)
        self.assertFalse(self.receipts.exists())
        self.assertTrue(item[0].exists())

    def test_symlink_or_native_reparse_catalogue_cannot_redirect_writes(self):
        first, second = self.artifact(1), self.artifact(2)
        self.apply(first)
        path = self.catalogue()
        if os.name != 'nt':
            other = self.root / 'unrelated.json'
            other.write_bytes(b'Unrelated local file')
            path.unlink()
            path.symlink_to(other)
            with self.assertRaises(receipts.ReceiptError):
                self.apply(second, keep=1)
            self.assertEqual(other.read_bytes(), b'Unrelated local file')
        else:
            original, raw = Path.lstat, path.read_bytes()
            def reparse(candidate, *args, **kwargs):
                if candidate == path:
                    return SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_file_attributes=0x400)
                return original(candidate, *args, **kwargs)
            with patch.object(Path, 'lstat', reparse), self.assertRaises(receipts.ReceiptError):
                self.apply(second, keep=1)
            self.assertEqual(path.read_bytes(), raw)
        self.assertTrue(first[0].exists())


if __name__ == '__main__':
    unittest.main()
