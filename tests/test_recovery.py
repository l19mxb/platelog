"""Registered assets, launch binding and restore safety; synthetic content only."""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from platelog import recovery

PRODUCTION_INSTALLERS = dict(recovery.APPROVED_PYTHON_INSTALLERS)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='platelog-recovery-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.package = self.root / 'package'
        (self.package / 'app/platelog').mkdir(parents=True)
        self.application = self.package / 'app/platelog/__main__.py'
        self.application.write_bytes(b'# isolated synthetic application\n')
        self.data = self.root / 'data'
        self.data.mkdir()
        self.config = self.root / 'config'
        self.config.mkdir()
        self.cert = self.config / 'server.pem'
        self.key = self.config / 'server-key.pem'
        self.cert.write_bytes(b'synthetic certificate fixture')
        self.key.write_bytes(b'synthetic private-key fixture')
        self.installer = self.root / 'python-3.15.2-amd64.exe'
        self.installer.write_bytes(b'MZ synthetic installer fixture; never executed')
        self.pin = patch.object(recovery, 'APPROVED_PYTHON_INSTALLERS', {
            recovery.file_sha256(self.installer): 'python-3.15.2-amd64.exe'})
        self.pin.start()
        self.addCleanup(self.pin.stop)
        self.zip = self.root / 'PlateLog-IT-Pilot.zip'
        app_sha = recovery.file_sha256(self.application)
        members = {'app/platelog/__main__.py': self.application.read_bytes(),
                   'SOURCE-REVISION.json': json.dumps({'commit': 'a' * 40,
                       'application_files_sha256': {'app/platelog/__main__.py': app_sha}}).encode()}
        members['SHA256SUMS.txt'] = ''.join(f'{hashlib.sha256(value).hexdigest()}  {name}\n'
                                           for name, value in sorted(members.items())).encode()
        (self.package / 'SOURCE-REVISION.json').write_bytes(members['SOURCE-REVISION.json'])
        with ZipFile(self.zip, 'w') as package:
            for name, value in members.items():
                package.writestr(name, value)
        self.settings = self.config / 'installation.json'
        self.settings.write_text(json.dumps({'SchemaVersion': 1, 'PackageDirectory': str(self.package),
            'DataDirectory': str(self.data), 'ConfigurationDirectory': str(self.config),
            'ListenAddress': '127.0.0.1', 'SiteName': 'synthetic.example.internal', 'StaffPort': 443,
            'CameraPort': 8766, 'RuntimeSid': 'S-1-5-19'}))
        (self.config / 'certificate.json').write_text(json.dumps({'SchemaVersion': 1,
            'ServerName': 'synthetic.example.internal', 'CertificatePath': str(self.cert), 'PrivateKeyPath': str(self.key),
            'TrustBundlePath': ''}))
        self.profile_path = recovery.register_settings(self.settings, self.zip, self.installer)

    def test_profile_is_immutable_and_binds_complete_explicit_assets(self):
        profile = recovery.load_profile(self.profile_path, data_dir=self.data)
        self.assertEqual(profile.data_dir, self.data)
        self.assertEqual({asset.role for asset in profile.assets}, recovery.REQUIRED_ROLES)
        with self.assertRaises(FrozenInstanceError):
            profile.data_dir = self.root
        with self.assertRaises(TypeError):
            profile.launch['camera_port'] = 1234
        self.assertIsInstance(profile.launch['staff_aliases'], tuple)

    def test_different_data_or_effective_launch_is_rejected(self):
        profile = recovery.load_profile(self.profile_path)
        with self.assertRaisesRegex(recovery.RecoveryError, 'data directory'):
            recovery.load_profile(self.profile_path, data_dir=self.config)
        desired = dict(profile.launch)
        desired['camera_transport'] = 'https'
        with self.assertRaisesRegex(recovery.RecoveryError, 'launch'):
            recovery.load_profile(self.profile_path, launch=desired)

    def test_asset_changes_need_explicit_reregistration(self):
        self.cert.write_bytes(b'new synthetic certificate')
        with self.assertRaisesRegex(recovery.RecoveryError, 'changed'):
            recovery.load_profile(self.profile_path)
        with self.assertRaisesRegex(recovery.RecoveryError, 'already exists'):
            recovery.register_settings(self.settings, self.zip, self.installer)
        recovery.register_settings(self.settings, self.zip, self.installer, replace=True)
        self.assertEqual(next(a.sha256 for a in recovery.load_profile(self.profile_path).assets
                              if a.role == 'tls_certificate'), recovery.file_sha256(self.cert))

    def test_registered_package_must_match_installed_application(self):
        self.application.write_bytes(b'# different application\n')
        with self.assertRaisesRegex(recovery.RecoveryError, 'installed application'):
            recovery.load_profile(self.profile_path)

    def test_unapproved_python_installer_is_not_a_full_recovery_asset(self):
        with patch.object(recovery, 'APPROVED_PYTHON_INSTALLERS', PRODUCTION_INSTALLERS):
            with self.assertRaisesRegex(recovery.RecoveryError, 'official'):
                recovery.load_profile(self.profile_path)

    def test_official_installer_allowlist_preserves_old_recovery_and_selects_new_runtime_by_hash(self):
        expected = {
            '06e225a228191b0f4d1dcf6905fbb21bf9f6970d13a2ec63137ab9bee76f15aa': 'python-3.15.2-amd64.exe',
            'fe13ff24929b14629d05df373260205465162c847e940ecd00afe7a30b182403': 'python-3.15.3-amd64.exe',
        }
        self.assertEqual(PRODUCTION_INSTALLERS, expected)
        with patch.object(recovery, 'APPROVED_PYTHON_INSTALLERS', PRODUCTION_INSTALLERS):
            for digest, name in expected.items():
                self.assertEqual(recovery.approved_python_installer_name(digest), name)
            for value in ('0' * 64, 'python-3.15.3-amd64.exe', None, []):
                with self.subTest(value=value), self.assertRaisesRegex(recovery.RecoveryError, 'official'):
                    recovery.approved_python_installer_name(value)

    def _set_package_python_reference(self, reference):
        with ZipFile(self.zip) as package:
            members = {name: package.read(name) for name in package.namelist() if name != 'SHA256SUMS.txt'}
        revision = json.loads(members['SOURCE-REVISION.json'])
        revision['python_reference'] = reference
        members['SOURCE-REVISION.json'] = json.dumps(revision).encode()
        (self.package / 'SOURCE-REVISION.json').write_bytes(members['SOURCE-REVISION.json'])
        members['SHA256SUMS.txt'] = ''.join(f'{hashlib.sha256(value).hexdigest()}  {name}\n'
                                         for name, value in sorted(members.items())).encode()
        with ZipFile(self.zip, 'w') as package:
            for name, value in members.items():
                package.writestr(name, value)

    def test_new_package_rejects_old_runtime_media_before_replacing_registration(self):
        original_profile = self.profile_path.read_bytes()
        self._set_package_python_reference('3.15.3')
        with self.assertRaisesRegex(recovery.RecoveryError, 'does not match.*runtime'):
            recovery.register_settings(self.settings, self.zip, self.installer, replace=True)
        self.assertEqual(self.profile_path.read_bytes(), original_profile)

    def test_unknown_or_future_runtime_reference_does_not_gain_an_installer_fallback(self):
        original_profile = self.profile_path.read_bytes()
        for reference in ('3.16.0', '3.15.4', '', None, []):
            with self.subTest(reference=reference):
                self._set_package_python_reference(reference)
                with self.assertRaisesRegex(recovery.RecoveryError, 'unsupported Python runtime'):
                    recovery.register_settings(self.settings, self.zip, self.installer, replace=True)
                self.assertEqual(self.profile_path.read_bytes(), original_profile)

    def test_missing_asset_is_not_silently_omitted(self):
        self.installer.unlink()
        with self.assertRaisesRegex(recovery.RecoveryError, 'unavailable'):
            recovery.load_profile(self.profile_path)

    def test_recovery_paths_reject_parent_traversal_and_windows_device_names(self):
        values = [self.root / '..' / 'escape', 'relative/recovery.json']
        if os.name == 'nt':
            values.extend((r'\\?\C:\Windows', r'\\.\PhysicalDrive0'))
        for value in values:
            with self.subTest(value=str(value)), self.assertRaises(recovery.RecoveryError):
                recovery.plain_path(value, exists=False)

    def test_malformed_and_unknown_asset_roles_fail_without_private_path_output(self):
        original = self.profile_path.read_text()
        for role in ('arbitrary_machine_file', ['package_zip']):
            with self.subTest(role=role):
                value = json.loads(original)
                value['assets'][0]['role'] = role
                self.profile_path.write_text(json.dumps(value))
                with self.assertRaises(recovery.RecoveryError) as error:
                    recovery.load_profile(self.profile_path)
                self.assertNotIn(str(self.root), str(error.exception))

    def test_package_path_traversal_and_duplicate_members_are_rejected(self):
        for names in (('../escape',), ('duplicate', 'duplicate')):
            with self.subTest(names=names):
                bad = self.root / 'bad.zip'
                with ZipFile(bad, 'w') as package:
                    for name in names:
                        package.writestr(name, b'synthetic')
                with self.assertRaises(recovery.RecoveryError):
                    recovery.verify_package(bad, self.package)

    def test_environment_references_preserve_absent_inactive_and_require_live_both_channels(self):
        with closing(sqlite3.connect(':memory:')) as db, db:
            db.executescript('CREATE TABLE settings(name TEXT,value TEXT); CREATE TABLE alarm_rules(secret_name TEXT,mode TEXT,action TEXT);')
            relay = 'PLATELOG_AXIS_RELAY_PASSWORD_SYNTHETIC'
            smtp = 'PLATELOG_SMTP_PASSWORD_SYNTHETIC'
            db.execute('INSERT INTO alarm_rules VALUES (?,?,?)', (relay, 'log', 'both'))
            db.execute('INSERT INTO settings VALUES (?,?)', ('smtp_settings', json.dumps({'secret_name': smtp})))
            self.assertEqual(recovery.referenced_secrets(db), {relay: False, smtp: False})
            db.execute("UPDATE alarm_rules SET mode='live'")
            self.assertEqual(recovery.referenced_secrets(db), {relay: True, smtp: True})
            db.execute("UPDATE alarm_rules SET secret_name='PATH'")
            with self.assertRaises(recovery.RecoveryError):
                recovery.referenced_secrets(db)

    def test_hold_disables_camera_listener_and_injects_validated_profile_object(self):
        from platelog import __main__ as command
        profile = recovery.load_profile(self.profile_path)
        args = SimpleNamespace(command='pilot', data_dir=self.data, manage_web_port=False,
            port=443, camera_port=8766, camera_transport='off', recovery_hold=True,
            recovery_config=self.profile_path, host='127.0.0.1', allowed_host='synthetic.example.internal',
            tls_cert=self.cert, tls_key=self.key, staff_alias=[], timezone='Australia/Sydney', allow_http_admin=False)
        def close_async(coroutine):
            coroutine.close()
        with patch.object(command.socket, 'socket'), patch.object(command.uvicorn, 'Config'), \
                patch.object(command.uvicorn, 'Server'), patch.object(command.asyncio, 'run', side_effect=close_async), \
                patch('platelog.preview.make_preview') as preview:
            command.run_preview(args, self.data, recovery.ZoneInfo('Australia/Sydney'))
        values = preview.call_args.kwargs
        self.assertTrue(values['recovery_hold'])
        self.assertFalse(values['camera_online'])
        self.assertIsNone(values['camera_port'])
        self.assertIsInstance(values['recovery_config'], recovery.RecoveryProfile)

    def test_invalid_registration_keeps_staff_service_available_but_backup_unavailable(self):
        from platelog import __main__ as command
        args = SimpleNamespace(command='pilot', data_dir=self.data, manage_web_port=False,
            port=443, camera_port=8766, camera_transport='off', recovery_hold=False,
            recovery_config=self.profile_path, host='127.0.0.1', allowed_host='wrong.example.internal',
            tls_cert=self.cert, tls_key=self.key, staff_alias=[], timezone='Australia/Sydney', allow_http_admin=False)
        with patch.object(command.socket, 'socket'), patch.object(command.uvicorn, 'Config'), \
                patch.object(command.uvicorn, 'Server'), patch.object(command.asyncio, 'run', side_effect=lambda c: c.close()), \
                patch('platelog.preview.make_preview') as preview, patch.object(sys, 'stderr', io.StringIO()):
            command.run_preview(args, self.data, recovery.ZoneInfo('Australia/Sydney'))
        self.assertIsNone(preview.call_args.kwargs['recovery_config'])
        self.assertIn('launch', preview.call_args.kwargs['recovery_error'])

    def test_restore_cli_requires_independently_trusted_whole_archive_hash(self):
        from platelog import __main__ as command
        with patch.object(sys, 'argv', ['platelog', 'recovery-restore', '--backup', 'synthetic.zip', '--target-dir', 'fresh']), \
                patch.object(sys, 'stderr', io.StringIO()), self.assertRaises(SystemExit) as error:
            command.main()
        self.assertEqual(error.exception.code, 2)

    def test_full_backup_restores_archives_pairing_tls_and_claims_before_any_store_start(self):
        self._assert_full_backup_restore('python-3.15.2-amd64.exe')

    def test_new_runtime_full_backup_restores_matching_installer_without_losing_recovery_hold(self):
        self.installer = self.root / 'python-3.15.3-amd64.exe'
        self.installer.write_bytes(b'MZ synthetic patched installer fixture; never executed')
        approved = {**recovery.APPROVED_PYTHON_INSTALLERS,
                    recovery.file_sha256(self.installer): 'python-3.15.3-amd64.exe'}
        with patch.object(recovery, 'APPROVED_PYTHON_INSTALLERS', approved):
            self._set_package_python_reference('3.15.3')
            recovery.register_settings(self.settings, self.zip, self.installer, replace=True)
            self._assert_full_backup_restore('python-3.15.3-amd64.exe')

    def _assert_full_backup_restore(self, installer_name):
        import base64
        import time
        from PIL import Image
        from platelog import archives, backups
        from platelog.axis import parse_event
        from platelog.simulator import payload
        from platelog.store import Store
        from platelog.tester import tester_credentials

        store = Store(self.data)
        tester_credentials(self.data)
        store.save_camera('synthetic', 'none', '', '')
        now = int(time.time() * 1000)
        jpeg = io.BytesIO()
        Image.new('RGB', (24, 16), 'blue').save(jpeg, format='JPEG')
        passage_ids = []
        for counter, age in enumerate((120, 1), 1):
            body = payload(now - age * 86400000, counter, 'SYNTH' + str(counter), 'new')
            body['carID'] = 'synthetic-recovery-' + str(counter)
            body['ImageArray'] = [{'ImageFormat': 'jpg', 'BinaryImage': base64.b64encode(jpeg.getvalue()).decode()}]
            passage_ids.append(store.save('synthetic', parse_event('application/json', json.dumps(body).encode()))['passage_id'])
        custom = self.root / 'original-custom-archives'
        custom.mkdir()
        archives.save_archive_schedule(store, enabled=True, live_days=90, run_time='02:00', folder=str(custom))
        self.assertEqual(archives.archive_now(store, now_ms=now)['passages'], 1)
        store.set_setting('daily_csv_last_run', '{"date":"synthetic-claim"}', 'Synthetic protected claim')
        store.set_setting('registration_import_last_run', '{"date":"synthetic-claim"}', 'Synthetic protected claim')
        backup_folder = self.root / 'backup-output'
        backup_folder.mkdir()
        backups.save_backup_schedule(store, enabled=False, run_time='03:00', folder=str(backup_folder), keep_count=2)
        storage = recovery.RecoveryStorage(r'\\synthetic-server\backups$', 'S-1-5-21-123-234-345-1017')
        recovery.register_settings(self.settings, self.zip, self.installer, replace=True,
            backup_storage_root=storage.root, backup_storage_sid=storage.sid)
        profile = recovery.load_profile(self.profile_path)
        status = backups.backup_now(store, profile)
        self.assertEqual(status['result'], 'written', status['message'])
        archive = next(backup_folder.rglob('*.zip'))
        manifest = backups.validate_backup(archive)
        self.assertEqual(manifest['counts']['passages'], 2)
        target = self.root / 'restored'
        target.mkdir()
        shutil.copytree(self.package, target / 'package')
        before_pairing = (self.data / 'tester-credentials.json').read_bytes()
        # Store must not run during restore: it would migrate/reconcile and
        # create a new Tester identity if its original credential were missing.
        with patch('platelog.store.Store', side_effect=AssertionError('Store constructed during restore')):
            result = recovery.restore_backup(archive, target, expected_sha256=recovery.file_sha256(archive))
        self.assertEqual(result['result'], 'Restored')
        self.assertTrue(result['recovery_hold'])
        self.assertEqual((target / 'data/tester-credentials.json').read_bytes(), before_pairing)
        self.assertEqual((target / 'config/tls/server-key.pem').read_bytes(), self.key.read_bytes())
        installation = json.loads((target / 'config/installation.json').read_text())
        self.assertTrue(installation['RecoveryHold'])
        self.assertEqual(installation['RuntimeSid'], 'S-1-5-19')
        with closing(sqlite3.connect(target / 'data/platelog.sqlite3')) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute("SELECT value FROM settings WHERE name='daily_csv_last_run'").fetchone()[0], '{"date":"synthetic-claim"}')
            self.assertEqual(db.execute("SELECT value FROM settings WHERE name='registration_import_last_run'").fetchone()[0], '{"date":"synthetic-claim"}')
            quarter, path = db.execute('SELECT quarter,path FROM archive_files').fetchone()
            self.assertEqual(Path(path), target / 'data/archives' / ('platelog-' + quarter + '.sqlite3'))
            self.assertTrue(Path(path).is_file())
            schedule = json.loads(db.execute("SELECT value FROM settings WHERE name='archive_schedule'").fetchone()[0])
            self.assertEqual(Path(schedule['folder']), target / 'data/archives')
        restored = recovery.load_profile(target / 'config/recovery.json', data_dir=target / 'data')
        self.assertEqual(restored.package_dir, target / 'package')
        restored_installer = next(a for a in restored.assets if a.role == 'python_installer')
        self.assertEqual(restored_installer.path, target / 'recovery-media' / installer_name)
        self.assertEqual(restored_installer.path.read_bytes(), self.installer.read_bytes())
        restored_package = next(a for a in restored.assets if a.role == 'package_zip')
        package_name = ('PlateLog-Windows-Offline.zip' if installer_name == 'python-3.15.3-amd64.exe'
                        else 'PlateLog-IT-Pilot.zip')
        self.assertEqual(restored_package.path, target / 'recovery-media' / package_name)
        self.assertEqual(restored_package.path.read_bytes(), self.zip.read_bytes())
        self.assertIsNone(restored.backup_storage, 'Restore must not grant a previous machine storage SID access')
        notes = json.loads((target / 'config/recovery-notes.json').read_text())
        self.assertEqual(notes['original_backup_storage'], {'root': storage.root, 'sid': storage.sid})
        marker = target / 'config/certificate-setup.json'
        self.assertEqual(json.loads(marker.read_text()), {'Owner': 'PlateLog certificate setup', 'SchemaVersion': 1})
        sidecar = json.loads((target / 'config/certificate.json').read_text())
        self.assertIn('LifetimeDays', sidecar)
        self.assertEqual(sidecar['Names'], ['synthetic.example.internal'])
        if os.name == 'nt':
            self._native_renewal_recognises(target)
        with self.assertRaisesRegex(recovery.RecoveryError, 'overwritten'):
            recovery.restore_backup(archive, target, expected_sha256=recovery.file_sha256(archive))

    def _native_renewal_recognises(self, target):
        source = Path(__file__).resolve().parents[1] / 'deploy/pilot/CertificateSetup.ps1'
        if not source.is_file():
            source = Path(__file__).resolve().parents[2] / 'setup/CertificateSetup.ps1'
        before = {str(path.relative_to(target / 'config')): recovery.file_sha256(path)
                  for path in (target / 'config').rglob('*') if path.is_file()}
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        script = self.root / 'renewal-recognition.ps1'
        script.write_text("$ErrorActionPreference='Stop'\n. " + quote(source) + "\n" +
            "$root=" + quote(target / 'config') + "\n" +
            "$current=Get-Content -LiteralPath (Join-Path $root 'certificate.json') -Raw|ConvertFrom-Json\n" +
            "$null=$current.Names;$null=$current.LifetimeDays\n" +
            "function Test-PlateLogCertificate { throw 'SYNTHETIC_RENEWAL_VALIDATION_REACHED' }\n" +
            "function Probe {try {Set-PlateLogCertificateConfiguration -ConfigurationDirectory $root " +
            "-PythonPath 'unused' -Validator 'unused' -ServerName $current.ServerName " +
            "-RuntimeSid ([Security.Principal.SecurityIdentifier]::new('S-1-5-19')) -Mode ITManaged " +
            "-CertificatePath $current.CertificatePath -PrivateKeyPath $current.PrivateKeyPath " +
            "-Replace -NonInteractive|Out-Null;throw 'Unexpected completion'}catch{return $_.Exception.Message}}\n" +
            "$accepted=Probe\nif($accepted-ne'SYNTHETIC_RENEWAL_VALIDATION_REACHED'){throw ('Restored folder refused: '+$accepted)}\n" +
            "$marker=Join-Path $root 'certificate-setup.json';$parked=Join-Path $root 'certificate-setup.parked.json'\n" +
            "Move-Item -LiteralPath $marker -Destination $parked\n" +
            "try {$rejected=Probe;if($rejected-notlike'*unrecognised folder*'){throw ('Missing marker accepted: '+$rejected)}}" +
            "finally {Move-Item -LiteralPath $parked -Destination $marker}\n'Passed'", encoding='utf-8-sig')
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        result = subprocess.run([str(powershell), '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', str(script)],
                                capture_output=True, text=True, timeout=20, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Passed', result.stdout)
        after = {str(path.relative_to(target / 'config')): recovery.file_sha256(path)
                 for path in (target / 'config').rglob('*') if path.is_file()}
        self.assertEqual(after, before, 'Recognition check changed certificate/configuration bytes')

    def test_restore_rejects_untrusted_whole_hash_before_target_writes(self):
        from platelog import backups
        with patch.object(backups, 'extract_backup') as extract:
            with self.assertRaisesRegex(recovery.RecoveryError, 'trusted SHA-256'):
                recovery.restore_backup(self.zip, self.root / 'never-created', expected_sha256='0' * 64)
        extract.assert_not_called()
        self.assertFalse((self.root / 'never-created').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows native launcher')
    def test_native_launcher_restores_only_allowed_process_environment_after_child_failure(self):
        source = Path(__file__).resolve().parents[1] / 'deploy/windows-server'
        if not source.is_dir():
            source = Path(__file__).resolve().parents[1] / 'deploy/pilot'
        if not source.is_dir():
            source = Path(__file__).resolve().parents[2]
        script = self.root / 'launcher.ps1'
        launcher = source / 'Start-PlateLog.ps1'
        helpers = source / 'CertificateSetup.ps1'
        if not helpers.is_file():
            helpers = source / 'setup/CertificateSetup.ps1'
        (self.package / 'setup').mkdir()
        shutil.copyfile(helpers, self.package / 'setup/CertificateSetup.ps1')
        (self.package / '.venv/Scripts').mkdir(parents=True)
        shutil.copyfile(Path(os.environ['SystemRoot']) / 'System32/whoami.exe', self.package / '.venv/Scripts/python.exe')
        secrets = self.config / 'runtime-secrets.json'
        name = 'PLATELOG_SMTP_PASSWORD_SYNTHETIC'
        secrets.write_text(json.dumps({'schema_version': 1, 'values': {name: 'new synthetic value'}}))
        settings = json.loads(self.settings.read_text())
        settings['RuntimeSecretsPath'] = str(secrets)
        self.settings.write_text(json.dumps(settings))
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        # This regression covers the real post-preflight process-environment
        # block. Canonical identity/runtime/TLS preflight has separate coverage;
        # a synthetic whoami child cannot validly impersonate that deployment.
        text = launcher.read_text(encoding='utf-8-sig')
        boundary = '$previousSecrets = @{}'
        self.assertEqual(text.count(boundary), 1)
        execution = text[text.index(boundary):]
        (self.package / 'Start-PlateLog.ps1').write_text(
            "param([string]$SettingsPath)\n$ErrorActionPreference='Stop'\n. " +
            quote(self.package / 'setup/CertificateSetup.ps1') +
            "\n$settings=Get-Content -LiteralPath $SettingsPath -Raw|ConvertFrom-Json\n" +
            "$arguments=@('/unsupported-synthetic-argument')\n" + execution, encoding='utf-8-sig')
        script.write_text("$ErrorActionPreference='Stop'\n$env:" + name + "='prior synthetic value'\ntry { & " +
            quote(self.package / 'Start-PlateLog.ps1') + ' -SettingsPath ' + quote(self.settings) +
            " *> $null;throw 'Child unexpectedly succeeded' } catch {$failure=$_.Exception.Message}\n" +
            "if($failure-notlike'PlateLog exited with an error*'){throw ('Child was not reached: '+$failure)}\n" +
            "if($env:" + name + "-ne'prior synthetic value'){throw 'Environment was not restored'}\n" +
            "'Passed'", encoding='utf-8-sig')
        environment = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run([str(powershell), '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', str(script)],
            capture_output=True, text=True, timeout=20, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Passed', result.stdout)
        secrets.write_text(json.dumps({'schema_version': 1, 'values': {'PATH': 'unsupported synthetic value'}}))
        script.write_text("$ErrorActionPreference='Stop'\n$before=$env:PATH\ntry { & " +
            quote(self.package / 'Start-PlateLog.ps1') + ' -SettingsPath ' + quote(self.settings) +
            " *> $null;throw 'Unsupported variable was accepted' } catch {$failure=$_.Exception.Message}\n" +
            "if($failure-notlike'*unsupported variable*'){throw ('Unexpected failure: '+$failure)}\n" +
            "if($env:PATH-ne$before){throw 'Unrelated environment was changed'}\n'Passed'", encoding='utf-8-sig')
        result = subprocess.run([str(powershell), '-NoProfile', '-ExecutionPolicy', 'RemoteSigned', '-File', str(script)],
            capture_output=True, text=True, timeout=20, env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
