"""Matched recovery snapshots while intake, archiving and photo expiry continue."""

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from platelog import archives, backups, recovery, post_accounts
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import tester_credentials


NOW = int(datetime(2026, 12, 11, 12, tzinfo=timezone.utc).timestamp() * 1000)
DAY = 86_400_000
COMMIT = 'a' * 40


def recovery_fixture(root, store):
    """Synthetic installer pin is patched by tests only, never production code."""
    package = root / 'package'
    config = root / 'config'
    media = root / 'media'
    for folder in (package / 'app', config, media):
        folder.mkdir(parents=True)
    application = b'# Synthetic recovery fixture only\n'
    app_name = 'app/fixture.py'
    (package / app_name).write_bytes(application)
    digest = hashlib.sha256(application).hexdigest()
    revision = json.dumps({'commit': COMMIT, 'application_files_sha256': {app_name: digest}}).encode()
    (package / 'SOURCE-REVISION.json').write_bytes(revision)
    members = {'SOURCE-REVISION.json': revision, app_name: application}
    offline = media / 'PlateLog-IT-Pilot.zip'
    with ZipFile(offline, 'w') as archive:
        for name, content in members.items():
            archive.writestr(name, content)
        archive.writestr('SHA256SUMS.txt', ''.join(hashlib.sha256(content).hexdigest() + '  ' + name + '\n' for name, content in members.items()))
    installer = media / 'python-synthetic.exe'
    installer.write_bytes(b'SYNTHETIC - NEVER EXECUTED\n')
    cert, key = config / 'server.pem', config / 'server-key.pem'
    cert.write_bytes(b'SYNTHETIC CERTIFICATE ASSET\n')
    key.write_bytes(b'SYNTHETIC PRIVATE KEY ASSET\n')
    installation, certificate = config / 'installation.json', config / 'certificate.json'
    installation.write_text(json.dumps({'SchemaVersion': 1, 'DataDirectory': str(store.database.parent),
                                       'PackageDirectory': str(package), 'ConfigurationDirectory': str(config),
                                       'SiteName': 'platelog.example.invalid'}), encoding='utf-8')
    certificate.write_text(json.dumps({'SchemaVersion': 1, 'ServerName': 'platelog.example.invalid',
                                      'CertificatePath': str(cert), 'PrivateKeyPath': str(key)}), encoding='utf-8')
    paths = {'package_zip': offline, 'python_installer': installer, 'installation': installation,
             'certificate_config': certificate, 'tls_certificate': cert, 'tls_private_key': key}
    launch = {'host': '127.0.0.1', 'allowed_host': 'platelog.example.invalid', 'staff_aliases': [],
              'timezone': 'Australia/Sydney', 'staff_port': 443, 'camera_transport': 'https', 'camera_port': 8766}
    registration = config / 'recovery.json'
    registration.write_text(json.dumps({'format': 1, 'data_dir': str(store.database.parent), 'package_dir': str(package),
                                       'configuration_dir': str(config), 'launch': launch,
                                       'assets': [{'role': role, 'path': str(path), 'sha256': backups._hash(path)}
                                                  for role, path in paths.items()]}), encoding='utf-8')
    return registration, backups._hash(installer)


class BackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / 'data')
        self.store.save_camera('entry', 'none', '', '')
        tester_credentials(self.store.database.parent)
        registration, pin = recovery_fixture(self.root, self.store)
        self.installer_pin = patch.object(recovery, 'APPROVED_PYTHON_INSTALLERS', {pin: 'python-3.15.2-amd64.exe'})
        self.installer_pin.start()
        self.addCleanup(self.installer_pin.stop)
        self.profile = recovery.load_profile(registration, data_dir=self.store.database.parent)
        self.destination = self.root / 'backups'
        self.destination.mkdir()
        backups.save_backup_schedule(self.store, enabled=False, run_time='03:00', folder=str(self.destination), keep_count=7)
        self.counter = 0

    def event(self, age=0, image=True, plate='SYNTH001'):
        self.counter += 1
        body = payload(NOW - age * DAY, self.counter, plate, 'new')
        body['carID'] = 'synthetic-' + str(self.counter)
        if image:
            jpeg = (Path(__file__).parents[1] / 'platelog/fixtures/entry.jpg').read_bytes()
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(jpeg).decode()}]
        return self.store.save('entry', parse_event('application/json', json.dumps(body).encode()))

    def artifact(self, result):
        identity = self.store.setting('archive_source_id')
        return self.destination / ('platelog-full-' + identity) / result['backup_name']

    def run_backup(self, offset=0):
        result = backups.backup_now(self.store, self.profile, now_ms=NOW + offset)
        self.assertEqual(result['result'], 'written', result)
        return result

    def test_complete_roundtrip_preserves_hot_archives_photos_pairing_assets_and_rows(self):
        with closing(self.store.connect()) as db, db:
            post_accounts.initialize_schema(db)
        account = post_accounts.create_account(self.store, "Synthetic Shared Post", "Synthetic recovery account password!")
        post_accounts.record_activity(self.store, account, "sign_in", "success", "192.0.2.75")
        with closing(self.store.connect()) as db:
            account_rows = db.execute("SELECT * FROM post_accounts ORDER BY id").fetchall()
            activity_rows = db.execute("SELECT * FROM account_activity ORDER BY id").fetchall()
        self.event(200)
        self.event(100)
        self.event()
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)['passages'], 2)
        result = self.run_backup()
        artifact = self.artifact(result)
        manifest = backups.validate_backup(artifact)
        self.assertEqual(manifest['counts'], {'passages': 3, 'photos': 3, 'archives': 2})
        self.assertEqual(result['sha256'], backups._hash(artifact))
        self.assertEqual(result['backup_bytes'], artifact.stat().st_size)
        restored = self.root / 'restored'
        self.assertEqual(backups.extract_backup(artifact, restored), manifest)
        with closing(sqlite3.connect(restored / 'data/platelog.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM archive_passages').fetchone()[0], 2)
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute("SELECT * FROM post_accounts ORDER BY id").fetchall(), [tuple(row) for row in account_rows])
            self.assertEqual(db.execute("SELECT * FROM account_activity ORDER BY id").fetchall(), [tuple(row) for row in activity_rows])
        self.assertEqual((restored / 'data/tester-credentials.json').read_bytes(),
                         (self.store.database.parent / 'tester-credentials.json').read_bytes())
        self.assertTrue(result['last_success']['sha256'])
        with self.assertRaises(backups.BackupUnavailable):
            backups.extract_backup(artifact, restored)

    def test_queued_request_is_quick_persistent_and_recovers_after_worker_crash(self):
        self.event()
        with patch.object(backups, '_perform_backup') as execute:
            queued = backups.request_backup(self.store, self.profile)
            self.assertEqual(queued['result'], 'queued')
            execute.assert_not_called()
        with self.assertRaises(backups.BackupUnavailable):
            backups.request_backup(self.store, self.profile)
        result = backups.backup_due(self.store, ZoneInfo('Australia/Sydney'), self.profile)
        self.assertEqual(result['result'], 'written', result)
        request = json.loads(self.store.setting('backup_request'))
        request['state'] = 'running'
        backups._save(self.store, 'backup_request', request)
        previous = backups.backup_status(self.store)['last_success']
        backups._save(self.store, 'backup_status', {'result': 'running', 'last_success': previous})
        self.assertIsNone(backups.backup_due(self.store, ZoneInfo('Australia/Sydney'), self.profile))
        self.assertEqual(json.loads(self.store.setting('backup_request'))['state'], 'finished')
        self.assertEqual(backups.backup_status(self.store)['last_success'], previous)
        self.assertEqual(backups.request_backup(self.store, self.profile)['result'], 'queued')

    def test_interrupted_backup_discards_owned_scratch_and_retries_without_touching_verified_copy(self):
        first = self.run_backup()
        verified = self.artifact(first)
        job = 'a' * 32
        data_dir = self.store.database.parent
        scratch = data_dir / '.backup-staging' / job
        scratch.mkdir(parents=True)
        (scratch / 'database.sqlite3').write_bytes(b'snapshot')
        partial = verified.parent / ('.partial-' + job + '.zip')
        partial.write_bytes(b'incomplete')
        status = {'result': 'verifying', 'job_id': job, 'last_success': first['last_success'],
                  'scratch': {'stage': backups._scratch_identity(scratch, directory=True),
                              'partial': backups._scratch_identity(partial),
                              'data_dir': str(data_dir), 'data_identity': backups._scratch_identity(data_dir, directory=True),
                              'destination': str(self.destination)}}
        backups._save(self.store, 'backup_status', status)
        with backups._file_lock(data_dir, job=True) as active:
            self.assertTrue(active)
            self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile))
            self.assertTrue(partial.exists())
        self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile))
        self.assertFalse(scratch.exists())
        self.assertFalse(partial.exists())
        interrupted = backups.backup_status(self.store)
        self.assertEqual(interrupted['phase'], 'interrupted')
        self.assertEqual(interrupted['last_success'], first['last_success'])
        self.assertEqual(backups._hash(verified), first['sha256'])
        self.assertEqual(backups.request_backup(self.store, self.profile)['result'], 'queued')
        retried = backups.backup_due(self.store, timezone.utc, self.profile)
        self.assertEqual(retried['result'], 'written')
        self.assertNotEqual(retried['job_id'], job)
        self.assertTrue(verified.is_file())

    def test_interrupted_backup_preserves_replaced_zip_and_unexpected_scratch_file(self):
        first = self.run_backup()
        verified = self.artifact(first)
        job = 'c' * 32
        data_dir = self.store.database.parent
        scratch = data_dir / '.backup-staging' / job
        scratch.mkdir(parents=True)
        unrelated = scratch / 'unrelated.txt'
        unrelated.write_bytes(b'keep me')
        partial = verified.parent / ('.partial-' + job + '.zip')
        partial.write_bytes(b'incomplete')
        status = {'result': 'running', 'job_id': job, 'last_success': first['last_success'],
                  'scratch': {'stage': backups._scratch_identity(scratch, directory=True),
                              'partial': backups._scratch_identity(partial),
                              'data_dir': str(data_dir), 'data_identity': backups._scratch_identity(data_dir, directory=True),
                              'destination': str(self.destination)}}
        backups._save(self.store, 'backup_status', status)
        partial.rename(partial.with_suffix('.retained'))
        partial.write_bytes(b'someone else')
        self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile))
        self.assertEqual(unrelated.read_bytes(), b'keep me')
        self.assertEqual(partial.read_bytes(), b'someone else')
        self.assertEqual(backups._hash(verified), first['sha256'])
        self.assertIn('IT review', backups.backup_status(self.store)['message'])

    def test_concurrent_intake_expiry_and_archiving_do_not_change_backup_snapshot(self):
        self.event(200)
        self.event()
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)['passages'], 1)
        original = backups._write_zip
        def concurrent(temporary, inventory, manifest, progress):
            self.event(0, plate='AFTERSNAPSHOT')
            self.assertEqual(self.store.apply_retention(NOW + 400 * DAY), (0, 3))
            with closing(sqlite3.connect(inventory.database)) as frozen:
                photo_ids = [row[0] for row in frozen.execute('SELECT id FROM images UNION SELECT id FROM archive_images')]
            self.assertEqual(len(photo_ids), 2)
            self.assertTrue(all((inventory.images / (identity + '.jpg')).exists() for identity in photo_ids))
            done, errors = threading.Event(), []
            def archive_new():
                try:
                    self.assertEqual(archives.archive_now(self.store, now_ms=NOW + 400 * DAY)['result'], 'written')
                except Exception as error:
                    errors.append(error)
                finally:
                    done.set()
            worker = threading.Thread(target=archive_new)
            worker.start()
            self.assertTrue(done.wait(3), 'Archive mutex was held through photo ZIP I/O')
            worker.join(1)
            self.assertEqual(errors, [])
            return original(temporary, inventory, manifest, progress)
        with patch.object(backups, '_write_zip', side_effect=concurrent):
            result = self.run_backup()
        manifest = backups.validate_backup(self.artifact(result))
        self.assertEqual(manifest['counts'], {'passages': 2, 'photos': 2, 'archives': 1})
        self.store.reconcile()
        self.assertEqual(len(list(self.store.images.glob('*.jpg'))), 0)

    def test_missing_photo_quarter_or_tester_never_publishes_partial_success(self):
        saved = self.event()
        photo = self.store.detail(saved['passage_id'])['photo_id']
        path = self.store.images / (photo + '.jpg')
        original = path.read_bytes()
        path.unlink()
        result = backups.backup_now(self.store, self.profile)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(list(self.destination.rglob('*.zip')), [])
        path.write_bytes(original)
        paired = self.store.database.parent / 'tester-credentials.json'
        paired.rename(paired.with_suffix('.unavailable'))
        result = backups.backup_now(self.store, self.profile)
        self.assertEqual(result['result'], 'error')
        self.assertIn('pairing', result['message'])
        self.assertEqual(list(self.destination.rglob('*.zip')), [])

    def test_disk_failure_keeps_previous_verified_success_and_no_partial_file(self):
        self.event()
        previous = self.run_backup()
        with patch.object(backups, '_write_zip', side_effect=OSError('Synthetic disk full')):
            result = backups.backup_now(self.store, self.profile)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(result['last_success'], previous['last_success'])
        self.assertEqual(len(list(self.destination.rglob('*.zip'))), 1)
        self.assertFalse(list(self.destination.rglob('.partial-*')))

    def test_reported_insufficient_destination_space_stops_before_opening_partial_zip(self):
        self.event()
        previous = self.run_backup()
        previous_zip = self.artifact(previous)
        with patch.object(backups.shutil, 'disk_usage', return_value=SimpleNamespace(free=1)), \
                patch.object(backups, '_write_zip') as write:
            result = backups.backup_now(self.store, self.profile)
        write.assert_not_called()
        self.assertEqual(result['result'], 'error')
        self.assertIn('backup destination has 0.00 GB free', result['message'])
        self.assertIn('This full backup needs at least', result['message'])
        self.assertTrue(result['message'].endswith(' GB.'))
        self.assertEqual(result['last_success'], previous['last_success'])
        self.assertEqual(list(self.destination.rglob('*.zip')), [previous_zip])
        self.assertEqual(backups._hash(previous_zip), previous['sha256'])

    def test_unreported_destination_space_uses_normal_backup(self):
        with patch.object(backups.shutil, 'disk_usage', side_effect=OSError('Unsupported query')):
            self.run_backup()

    def test_backup_records_each_phase_and_reports_verification_work(self):
        self.event()
        snapshots = []
        save = backups._save

        def track_status(store, name, value):
            if name == 'backup_status':
                snapshots.append(dict(value))
            return save(store, name, value)

        with patch.object(backups, '_save', side_effect=track_status):
            result = self.run_backup()

        phases = list(dict.fromkeys(status['phase'] for status in snapshots))
        self.assertEqual(phases, ['snapshot', 'writing', 'validating', 'checksumming', 'retention'])
        self.assertTrue(all(datetime.fromisoformat(status['progress_at']).tzinfo is not None for status in snapshots))
        self.assertEqual(result['progress_at'], result['completed_at'])
        archive = self.artifact(result)
        validated_bytes = []
        manifest = backups.validate_backup(archive, progress=validated_bytes.append)
        self.assertEqual(sum(validated_bytes), sum(record['bytes'] for record in manifest['files'].values()))
        hashed_bytes = []
        self.assertEqual(backups._hash(archive, progress=hashed_bytes.append), result['sha256'])
        self.assertEqual(sum(hashed_bytes), archive.stat().st_size)

    def test_single_os_job_lock_rejects_duplicates_and_keeps_active_status(self):
        self.event()
        original = backups._write_zip
        def try_duplicate(*args):
            before = backups.backup_status(self.store)
            with self.assertRaises(backups.BackupUnavailable):
                backups.request_backup(self.store, self.profile)
            with self.assertRaises(backups.BackupUnavailable):
                backups.backup_now(self.store, self.profile)
            self.assertEqual(backups.backup_status(self.store), before)
            return original(*args)
        with patch.object(backups, '_write_zip', side_effect=try_duplicate):
            self.run_backup()

    def test_secret_allowlist_captures_present_inactive_and_rejects_missing_live(self):
        self.event()
        name = 'PLATELOG_AXIS_RELAY_PASSWORD_SYNTHETIC'
        with closing(self.store.connect()) as db, db:
            db.execute("""INSERT INTO alarm_rules(camera,mode,plate_status,module,virtual_input,pulse_seconds,username,secret_name,revision)
                          VALUES ('entry','log','unregistered','https://synthetic.invalid',1,2,'synthetic',?,'r')""", (name,))
        with patch.dict(os.environ, {name: 'Synthetic-private-value', 'UNRELATED_SECRET': 'NEVER-COPY-ME'}):
            result = self.run_backup()
        with ZipFile(self.artifact(result)) as archive:
            secret_values = json.loads(archive.read('runtime/secrets.json'))['values']
        self.assertEqual(secret_values, {name: 'Synthetic-private-value'})
        self.assertNotIn('Synthetic-private-value', json.dumps(result))
        with closing(self.store.connect()) as db, db:
            db.execute("UPDATE alarm_rules SET mode='live'")
        with patch.dict(os.environ, {}, clear=True):
            # Preserve SystemRoot only for native ACL setup; do not supply the password.
            os.environ['SystemRoot'] = r'C:\Windows'
            result = backups.backup_now(self.store, self.profile)
        self.assertEqual(result['result'], 'error')
        self.assertIn('password', result['message'])

    def test_profile_reregistration_is_unavailable_until_restart_and_overlap_rejected(self):
        config = json.loads(self.profile.path.read_text(encoding='utf-8'))
        config['launch']['staff_port'] = 444
        self.profile.path.write_text(json.dumps(config), encoding='utf-8')
        self.assertFalse(backups.recovery_available(self.store, self.profile)['available'])
        with self.assertRaises(backups.BackupUnavailable):
            backups.request_backup(self.store, self.profile)
        for location in (self.store.database.parent, self.root, self.profile.package_dir, self.profile.configuration_dir):
            with self.subTest(location=location), self.assertRaises(backups.BackupUnavailable):
                backups._no_overlap(self.store, location, self.profile)

    def test_missing_quarter_is_required_and_no_completed_artifact_is_published(self):
        self.event(200)
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)['passages'], 1)
        with closing(self.store.connect()) as db:
            quarter = Path(db.execute('SELECT path FROM archive_files').fetchone()[0])
        quarter.rename(quarter.with_suffix('.unavailable'))
        result = backups.backup_now(self.store, self.profile)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(list(self.destination.rglob('*.zip')), [])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM archive_passages').fetchone()[0], 1)

    def test_schedule_once_daily_retry_and_backward_clock_use_persistent_claim(self):
        self.event()
        archives.save_archive_schedule(self.store, enabled=False, live_days=90, run_time='02:00', folder='')
        backups.save_backup_schedule(self.store, enabled=True, run_time='03:00',
                                     folder=str(self.destination), keep_count=7, interval_days=1)
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 11, 3, 0, tzinfo=zone)
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, due.replace(hour=2, minute=59)))
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, due)['result'], 'written')
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, due.replace(hour=23)))
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, due.replace(day=10, hour=23)))
        next_day = due.replace(day=12)
        with patch.object(backups, '_write_zip', side_effect=OSError('Synthetic disk full')):
            self.assertEqual(backups.backup_due(self.store, zone, self.profile, next_day)['result'], 'error')
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, next_day.replace(minute=4)))
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, next_day.replace(minute=5))['result'], 'written')

    def test_default_interval_runs_every_30_local_days_and_manual_backup_does_not_reset_it(self):
        self.assertEqual(backups.backup_schedule(Store(self.root / 'fresh'))['interval_days'], 30)
        archives.save_archive_schedule(self.store, enabled=False, live_days=90, run_time='02:00', folder='')
        schedule = backups.save_backup_schedule(self.store, enabled=True, run_time='03:00',
                                                folder=str(self.destination), keep_count=7)
        self.assertEqual(schedule['interval_days'], 30)
        zone = ZoneInfo('Australia/Sydney')
        first = datetime(2026, 10, 2, 3, 0, tzinfo=zone)
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, first)['result'], 'written')
        first_claim = self.store.setting('backup_last_attempt')
        backups.request_backup(self.store, self.profile)
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, first + timedelta(days=10))['result'], 'written')
        self.assertEqual(self.store.setting('backup_last_attempt'), first_claim)
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, first + timedelta(days=29)))

        # The two local due times fall on different UTC offsets.
        next_run = first + timedelta(days=30)
        self.assertNotEqual(first.utcoffset(), next_run.utcoffset())
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, next_run - timedelta(minutes=1)))
        with patch.object(backups, '_write_zip', side_effect=OSError('Synthetic disk full')):
            self.assertEqual(backups.backup_due(self.store, zone, self.profile, next_run)['result'], 'error')
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, next_run + timedelta(minutes=4)))
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, next_run + timedelta(minutes=5))['result'], 'written')
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, next_run + timedelta(days=1)))

    def test_legacy_saved_interval_preserves_daily_and_validates_new_interval(self):
        legacy = backups.backup_schedule(self.store)
        legacy.pop('interval_days')
        backups._save(self.store, 'backup_schedule', legacy)
        self.assertEqual(backups.backup_schedule(self.store)['interval_days'], 1)
        settings = dict(enabled=False, run_time='03:00', folder=str(self.destination), keep_count=7)
        self.assertEqual(backups.save_backup_schedule(self.store, **settings)['interval_days'], 1)
        for invalid in (0, 366, True, '30'):
            with self.subTest(invalid=invalid), self.assertRaises(backups.BackupUnavailable):
                backups.save_backup_schedule(self.store, interval_days=invalid, **settings)
        self.assertEqual(backups.backup_schedule(self.store)['interval_days'], 1)
        backups.save_backup_schedule(self.store, interval_days=365, **settings)
        self.assertEqual(backups.backup_schedule(self.store)['interval_days'], 365)

    def test_scheduled_backup_waits_for_tonights_archive_when_both_are_due_after_restart(self):
        older = self.event(180)
        zone = ZoneInfo('Australia/Sydney')
        self.store.set_setting('display_timezone', zone.key, 'Test site timezone')
        previous_night = datetime(2026, 12, 11, 2, 0, tzinfo=zone)
        self.assertEqual(archives.archive_due(self.store, timezone.utc, previous_night)['result'], 'written')
        backups.save_backup_schedule(self.store, enabled=True, run_time='03:00',
                                     folder=str(self.destination), keep_count=7, interval_days=1)
        previous = backups.backup_due(self.store, timezone.utc, self.profile, previous_night.replace(hour=3))
        self.assertEqual(previous['result'], 'written')
        previous_claim = self.store.setting('backup_last_attempt')
        previous_file = self.artifact(previous)
        tonight = self.event(120)
        live = self.event()

        self.store = Store(self.store.database.parent)
        restarted_at = previous_night.replace(day=12, hour=3, minute=7)
        self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile, restarted_at))
        status = backups.backup_status(self.store)
        self.assertEqual(status['result'], 'waiting_for_archive')
        self.assertEqual(status['last_success'], previous['last_success'])
        self.assertEqual(self.store.setting('backup_last_attempt'), previous_claim)
        self.assertEqual(list(self.destination.rglob('*.zip')), [previous_file])

        with patch.object(archives, '_probe', side_effect=archives.ArchiveUnavailable('Synthetic unavailable archive folder')):
            self.assertEqual(archives.archive_due(self.store, timezone.utc, restarted_at)['result'], 'error')
        self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile, restarted_at + timedelta(minutes=1)))
        self.assertEqual(self.store.setting('backup_last_attempt'), previous_claim)
        self.assertEqual(list(self.destination.rglob('*.zip')), [previous_file])

        retry_at = restarted_at + timedelta(minutes=5)
        started, release = threading.Event(), threading.Event()
        probe = archives._probe

        def hold_archive(folder):
            started.set()
            if not release.wait(10):
                raise AssertionError('Test did not release the archive worker')
            return probe(folder)

        with patch.object(archives, '_probe', side_effect=hold_archive), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(archives.archive_due, self.store, timezone.utc, retry_at)
            try:
                self.assertTrue(started.wait(10), "Tonight's archive retry did not start")
                self.assertEqual(archives.archive_status(self.store)['result'], 'running')
                self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile, retry_at))
                self.assertEqual(self.store.setting('backup_last_attempt'), previous_claim)
                self.assertEqual(list(self.destination.rglob('*.zip')), [previous_file])
            finally:
                release.set()
            archived = pending.result(timeout=15)
        self.assertEqual((archived['result'], archived['passages']), ('written', 1))

        result = backups.backup_due(self.store, timezone.utc, self.profile, retry_at + timedelta(seconds=30))
        self.assertEqual(result['result'], 'written')
        self.assertIs(json.loads(self.store.setting('backup_last_attempt'))['completed'], True)
        restored = self.root / 'restored-nightly'
        recovered = self.artifact(result)
        manifest = backups.extract_backup(recovered, restored)
        self.assertEqual(manifest['counts'], {'passages': 3, 'photos': 3, 'archives': 2})
        with closing(sqlite3.connect(restored / 'data/platelog.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT id FROM passages').fetchall(), [(live['passage_id'],)])
            self.assertEqual({row[0] for row in db.execute('SELECT id FROM archive_passages')},
                             {older['passage_id'], tonight['passage_id']})
        self.assertIsNone(backups.backup_due(self.store, timezone.utc, self.profile, retry_at + timedelta(minutes=1)))
        self.assertEqual(set(self.destination.rglob('*.zip')), {previous_file, recovered})

    def test_interrupted_backup_claim_cannot_reuse_previous_nights_success(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 11, 3, 0, tzinfo=zone)
        self.assertEqual(archives.archive_due(self.store, zone, due.replace(hour=2))['result'], 'written')
        schedule = backups.save_backup_schedule(self.store, enabled=True, run_time='03:00',
                                                folder=str(self.destination), keep_count=7, interval_days=1)
        previous = backups.backup_due(self.store, zone, self.profile, due)
        self.assertEqual(previous['result'], 'written')

        tonight = due.replace(day=12)
        claim = {'date': tonight.date().isoformat(), 'at_ms': int(tonight.timestamp() * 1_000),
                 'revision': schedule['revision']}
        backups._save(self.store, 'backup_last_attempt', claim)
        interrupted_claim = self.store.setting('backup_last_attempt')
        self.store = Store(self.store.database.parent)
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, tonight + timedelta(minutes=4)))
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, tonight + timedelta(minutes=5)))
        self.assertEqual(self.store.setting('backup_last_attempt'), interrupted_claim)
        self.assertEqual(list(self.destination.rglob('*.zip')), [self.artifact(previous)])

        archive = archives.archive_due(self.store, zone, tonight + timedelta(minutes=5))
        self.assertEqual((archive['result'], archive['passages']), ('written', 0))
        backup = backups.backup_due(self.store, zone, self.profile, tonight + timedelta(minutes=5, seconds=30))
        self.assertEqual(backup['result'], 'written')
        self.assertEqual(len(list(self.destination.rglob('*.zip'))), 2)

    def test_queued_manual_backup_can_run_while_scheduled_backup_waits_for_archive(self):
        self.event(120)
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 12, 3, 0, tzinfo=zone)
        backups.save_backup_schedule(self.store, enabled=True, run_time='03:00', folder=str(self.destination), keep_count=7)
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, due))
        self.assertEqual(backups.backup_status(self.store)['result'], 'waiting_for_archive')
        self.assertEqual(backups.request_backup(self.store, self.profile)['result'], 'queued')
        result = backups.backup_due(self.store, zone, self.profile, due)
        self.assertEqual(result['result'], 'written')
        self.assertIsNone(self.store.setting('backup_last_attempt'))
        self.assertEqual(backups.validate_backup(self.artifact(result))['counts'],
                         {'passages': 1, 'photos': 1, 'archives': 0})

    def test_manual_backup_cannot_complete_a_pending_scheduled_claim(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 12, 3, 0, tzinfo=zone)
        schedule = backups.save_backup_schedule(self.store, enabled=True, run_time='03:00',
                                                folder=str(self.destination), keep_count=7)
        claim = {'date': due.date().isoformat(), 'at_ms': int(due.timestamp() * 1_000),
                 'revision': schedule['revision'], 'completed': False}
        backups._save(self.store, 'backup_last_attempt', claim)

        backups.request_backup(self.store, self.profile)
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, due)['result'], 'written')
        self.assertEqual(json.loads(self.store.setting('backup_last_attempt')), claim)

        retry = due + timedelta(minutes=5)
        self.assertIsNone(backups.backup_due(self.store, zone, self.profile, retry))
        self.assertEqual(backups.backup_status(self.store)['result'], 'waiting_for_archive')
        self.assertEqual(archives.archive_due(self.store, zone, retry)['result'], 'written')
        self.assertEqual(backups.backup_due(self.store, zone, self.profile, retry)['result'], 'written')
        self.assertIs(json.loads(self.store.setting('backup_last_attempt'))['completed'], True)

    def test_retention_counts_only_fully_verified_backups_and_keeps_unrelated_files(self):
        self.event()
        first = self.run_backup()
        second = self.run_backup(1000)
        source = self.artifact(second)
        with ZipFile(source) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(content['manifest.json'])
        manifest['backup_id'] = 'f' * 32
        manifest['created_utc'] = '2030-01-01T00:00:00+00:00'
        manifest['backup_name'] = 'platelog-full-20300101T000000Z-' + 'f' * 32 + '.zip'
        photo = manifest['components']['photo_packs'][0]['member']
        content[photo] = bytes([content[photo][0] ^ 1]) + content[photo][1:]
        content['manifest.json'] = json.dumps(manifest).encode()
        corrupt = source.parent / manifest['backup_name']
        with ZipFile(corrupt, 'w') as archive:
            for name, value in content.items():
                archive.writestr(name, value)
        unrelated = source.parent / 'unrelated.zip'
        unrelated.write_bytes(b'Unrelated user file')
        backups.save_backup_schedule(self.store, enabled=False, run_time='03:00', folder=str(self.destination), keep_count=2)
        third = self.run_backup(2000)
        self.assertFalse(self.artifact(first).exists())
        self.assertTrue(self.artifact(second).exists())
        self.assertTrue(self.artifact(third).exists())
        self.assertTrue(corrupt.exists())
        self.assertEqual(unrelated.read_bytes(), b'Unrelated user file')

    def test_invalid_archive_members_and_incomplete_components_are_rejected_before_extract(self):
        self.event()
        result = self.run_backup()
        with ZipFile(self.artifact(result)) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        bad = self.root / 'bad.zip'
        with ZipFile(bad, 'w') as archive:
            for name, value in content.items():
                archive.writestr(name, value)
            archive.writestr('../escape.txt', b'Never extract')
        destination = self.root / 'bad-restore'
        with self.assertRaises(backups.BackupUnavailable):
            backups.extract_backup(bad, destination)
        self.assertFalse(destination.exists())
        manifest = json.loads(content['manifest.json'])
        asset = next(item for item in manifest['components']['assets'] if item['role'] == 'tls_private_key')
        manifest['components']['assets'].remove(asset)
        del manifest['files'][asset['member']]
        del content[asset['member']]
        content['manifest.json'] = json.dumps(manifest).encode()
        with ZipFile(bad, 'w') as archive:
            for name, value in content.items():
                archive.writestr(name, value)
        with self.assertRaisesRegex(backups.BackupUnavailable, 'required'):
            backups.validate_backup(bad)

    @unittest.skipUnless(os.name == 'nt', 'Windows DACL check')
    def test_receipt_file_acl_is_private_and_widened_files_are_not_repaired(self):
        import subprocess
        path = self.root / 'private-receipt.json'
        path.write_text('{}', encoding='utf-8')
        backups._receipt_file_permissions(path, fresh=True)
        backups._receipt_file_permissions(path, fresh=False)
        result = subprocess.run([str(Path(os.environ['SystemRoot']) / 'System32/icacls.exe'),
                                 str(path), '/grant', '*S-1-1-0:(RX)', '/Q'], capture_output=True)
        self.assertEqual(result.returncode, 0)
        with self.assertRaisesRegex(backups.BackupUnavailable, 'unexpected access'):
            backups._receipt_file_permissions(path, fresh=False)

    @unittest.skipUnless(os.name == 'nt', 'Windows DACL check')
    def test_private_acl_rejects_existing_everyone_access_without_silently_resetting_it(self):
        import subprocess
        private = self.root / 'private-acl-probe'
        backups._private_directory(private)
        result = subprocess.run([str(Path(os.environ['SystemRoot']) / 'System32/icacls.exe'),
                                 str(private), '/grant', '*S-1-1-0:(RX)', '/Q'], capture_output=True)
        self.assertEqual(result.returncode, 0)
        with self.assertRaisesRegex(backups.BackupUnavailable, 'unexpected access'):
            backups._private_directory(private)

    @unittest.skipUnless(os.name == 'nt', 'Windows binary SID regression')
    def test_private_acl_accepts_full_sids_when_windows_displays_account_aliases(self):
        current = backups._current_sid()
        identities = [current, 'S-1-5-19', 'S-1-5-20']
        if current.startswith('S-1-5-21-'):
            # The local Administrator RID is often rendered as LA in SDDL.
            # Its full SID must work even when this test runs as another user.
            identities.append(current.rsplit('-', 1)[0] + '-500')
        for index, sid in enumerate(identities):
            with self.subTest(sid=sid):
                private = self.root / ('sid-acl-' + str(index))
                private.mkdir()
                try:
                    backups._windows_private_acl(private, sid, replace=True)
                    backups._windows_private_acl(private, sid, replace=False)
                finally:
                    # Restore this test owner's full access for normal cleanup.
                    backups._windows_private_acl(private, current, replace=True)

    def test_private_acl_binary_validation_rejects_weakened_or_added_entries(self):
        current = 'S-1-5-21-123-456-789-500'
        allowed = {'S-1-5-18', 'S-1-5-32-544', current}
        good = [(0, 3, 0x1f01ff, sid) for sid in sorted(allowed)]
        backups._validate_private_acl(0x1004, good, allowed)
        cases = [good + [(0, 3, 0x1f01ff, 'S-1-1-0')],
                 [(1, *good[0][1:]), *good[1:]],
                 [(0, 1, *good[0][2:]), *good[1:]],
                 [(0, 3, 0x1200a9, good[0][3]), *good[1:]],
                 [good[0], good[0], good[2]],
                 [(0, 0x13, *good[0][2:]), *good[1:]]]
        for entries in cases:
            with self.subTest(entries=entries), self.assertRaisesRegex(backups.BackupUnavailable, 'unexpected access'):
                backups._validate_private_acl(0x1004, entries, allowed)
        with self.assertRaisesRegex(backups.BackupUnavailable, 'unexpected access'):
            backups._validate_private_acl(0x0004, good, allowed)

    def test_cleanup_body_errors_propagate_once_and_release_the_file_lock(self):
        with self.assertRaisesRegex(OSError, 'Synthetic unlink failure'):
            with backups.photo_cleanup_permission(self.store.database.parent) as permitted:
                self.assertTrue(permitted)
                raise OSError('Synthetic unlink failure')
        with backups._file_lock(self.store.database.parent) as acquired:
            self.assertTrue(acquired)


if __name__ == '__main__':
    unittest.main()
