"""Registered standalone SMB identities stay confined to their exact UNC root."""
import json
import os
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from platelog import backups, recovery
import test_recovery as recovery_fixtures


STORAGE_ROOT = r'\\192.168.252.1\PlateLogBackups$\OnlyPlateLog'
STORAGE_SID = 'S-1-5-21-123456789-234567890-345678901-1017'


class UNCStorageTests(unittest.TestCase):
    def test_registered_identity_is_immutable_and_matches_case_insensitive_components(self):
        storage = recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID)
        self.assertEqual(storage.sid_for(STORAGE_ROOT), STORAGE_SID)
        self.assertEqual(storage.sid_for(STORAGE_ROOT.upper() + r'\platelog-full-synthetic'), STORAGE_SID)
        self.assertEqual(storage.sid_for('//192.168.252.1/PlateLogBackups$/OnlyPlateLog/child'), STORAGE_SID)
        with self.assertRaises(FrozenInstanceError):
            storage.sid = 'S-1-1-0'

    def test_registration_rejects_local_paths_and_ambiguous_unc_components(self):
        cases = ['relative', r'C:\backups', r'\\?\UNC\server\share', r'\\.\server\share',
                 r'\\server', r'\\server\share\..\other', r'\\server\share\.\child',
                 r'\\server\share\backup.\child', r'\\server\share\backup \child',
                 r'\\server\share\backup:stream', r'\\server\share\*', r'\\server\\share',
                 '\\\\server\\share\\bad\x00name', r' \\server\share', r'\\server\share\\']
        for value in cases:
            with self.subTest(value=value), self.assertRaises(recovery.RecoveryError):
                recovery.RecoveryStorage(value, STORAGE_SID)

    def test_registration_rejects_broad_service_builtin_and_malformed_sids(self):
        cases = ['S-1-1-0', 'S-1-5-11', 'S-1-5-19', 'S-1-5-18', 'S-1-5-32-544',
                 'S-1-5-21-123-234-345-500', 'S-1-5-21-123-234-345-501',
                 'S-1-5-21-123-234-345-999', 'S-1-5-21-123-234-345-0001017',
                 'S-1-5-21-4294967296-234-345-1017', 'S-1-5-21-123-234-345-1017-extra',
                 STORAGE_SID + ' ', 123, None]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(recovery.RecoveryError):
                recovery.RecoveryStorage(STORAGE_ROOT, value)

    def test_registered_root_cannot_authorise_another_share_sibling_or_traversal(self):
        storage = recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID)
        cases = [r'\\192.168.252.1\OtherShare\OnlyPlateLog',
                 r'\\other-server\PlateLogBackups$\OnlyPlateLog',
                 STORAGE_ROOT + 'Other', STORAGE_ROOT + r'\..\elsewhere',
                 STORAGE_ROOT + r'\folder.\file', STORAGE_ROOT + r'\folder:stream']
        for value in cases:
            with self.subTest(value=value), self.assertRaises(recovery.RecoveryError):
                storage.sid_for(value)

    def test_share_root_binding_is_valid_without_authorising_another_share(self):
        storage = recovery.RecoveryStorage('\\\\server\\share\\', STORAGE_SID)
        self.assertEqual(storage.sid_for(r'\\SERVER\SHARE\installation'), STORAGE_SID)
        with self.assertRaises(recovery.RecoveryError):
            storage.sid_for(r'\\server\share-other\installation')

    def test_local_staging_restore_and_local_destinations_do_not_receive_remote_identity(self):
        storage = recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID)
        for value in (r'C:\ProgramData\PlateLog\data\.backup-staging',
                      r'D:\Backups\platelog-full-id', '/local/restore'):
            with self.subTest(value=value):
                self.assertIsNone(storage.sid_for(value))

    def test_destination_selection_fails_closed_without_accepting_a_web_sid(self):
        storage = recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID)
        profile = SimpleNamespace(backup_storage=storage)
        self.assertIs(backups._destination_storage(profile, STORAGE_ROOT + r'\child'), storage)
        self.assertIsNone(backups._destination_storage(None, STORAGE_ROOT + r'\child'))
        with self.assertRaises(backups.BackupUnavailable):
            backups._destination_storage(profile, r'\\another-server\share\child')
        with self.assertRaises(backups.BackupUnavailable):
            backups._destination_storage(SimpleNamespace(backup_storage={'sid': STORAGE_SID}), STORAGE_ROOT)

    def test_acl_validation_rejects_runtime_sid_or_other_user_on_the_remote_folder(self):
        expected = {'S-1-5-18', 'S-1-5-32-544', STORAGE_SID}
        correct = [(0, 3, 0x1f01ff, sid) for sid in sorted(expected)]
        backups._validate_private_acl(0x1004, correct, expected)
        for unexpected in ('S-1-5-19', STORAGE_SID[:-1] + '8', 'S-1-1-0'):
            with self.subTest(sid=unexpected), self.assertRaises(backups.BackupUnavailable):
                backups._validate_private_acl(0x1004, correct + [(0, 3, 0x1f01ff, unexpected)], expected)
            wrong_identity = [(kind, flags, mask, unexpected if sid == STORAGE_SID else sid)
                              for kind, flags, mask, sid in correct]
            with self.subTest(replaced_sid=unexpected), self.assertRaises(backups.BackupUnavailable):
                backups._validate_private_acl(0x1004, wrong_identity, expected)

    @unittest.skipUnless(os.name == 'nt', 'Windows filesystem identity selection')
    def test_directory_creation_uses_remote_sid_only_for_registered_unc_path(self):
        storage = recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID)
        remote = MagicMock(spec=Path)
        remote.__str__.return_value = STORAGE_ROOT + r'\private-probe'
        remote.exists.return_value = False
        remote.mkdir.return_value = None
        local = MagicMock(spec=Path)
        local.__str__.return_value = r'C:\local\private-probe'
        local.exists.return_value = False
        with patch.object(backups, '_path'), patch.object(backups, '_current_sid', return_value='S-1-5-19'), \
                patch.object(backups, '_windows_private_acl') as acl:
            backups._private_directory(remote, storage=storage)
            self.assertEqual(acl.call_args.args[1], STORAGE_SID)
            backups._private_directory(local, storage=storage)
            self.assertEqual(acl.call_args.args[1], 'S-1-5-19')
            backups._private_directory(remote)
            self.assertEqual(acl.call_args.args[1], 'S-1-5-19')


class UNCProfileTests(unittest.TestCase):
    setUp = recovery_fixtures.RecoveryTests.setUp

    def test_old_profile_and_explicit_registration_bind_only_the_unc_account(self):
        old = recovery.load_profile(self.profile_path)
        self.assertIsNone(old.backup_storage)
        recovery.register_settings(self.settings, self.zip, self.installer, replace=True,
            backup_storage_root=STORAGE_ROOT, backup_storage_sid=STORAGE_SID)
        profile = recovery.load_profile(self.profile_path)
        self.assertEqual(profile.backup_storage, recovery.RecoveryStorage(STORAGE_ROOT, STORAGE_SID))
        self.assertNotEqual(profile.descriptor_sha256, old.descriptor_sha256)
        # No network password or account credential is part of this binding.
        self.assertEqual(set(json.loads(self.profile_path.read_text())['backup_storage']), {'root', 'sid'})

    def test_invalid_storage_metadata_or_partial_registration_cannot_replace_profile(self):
        original = self.profile_path.read_text()
        for storage in ({'root': STORAGE_ROOT}, {'root': STORAGE_ROOT, 'sid': 'S-1-1-0'},
                        {'root': r'C:\Backups', 'sid': STORAGE_SID},
                        {'root': STORAGE_ROOT, 'sid': STORAGE_SID, 'password': 'forbidden'}):
            with self.subTest(storage=storage):
                value = json.loads(original)
                value['backup_storage'] = storage
                self.profile_path.write_text(json.dumps(value))
                with self.assertRaises(recovery.RecoveryError):
                    recovery.load_profile(self.profile_path)
        self.profile_path.write_text(original)
        for options in ({'backup_storage_root': STORAGE_ROOT}, {'backup_storage_sid': STORAGE_SID}):
            with self.subTest(options=options), self.assertRaises(recovery.RecoveryError):
                recovery.register_settings(self.settings, self.zip, self.installer, replace=True, **options)
            self.assertEqual(self.profile_path.read_text(), original)


if __name__ == '__main__':
    unittest.main()
