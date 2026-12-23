"""Admin-only full-backup controls, queued work, recovery hold and redaction."""
import asyncio
import hashlib
import io
import json
import re
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch
from zipfile import ZipFile

from platelog.backups import backup_schedule, check_backup_folder, recovery_available
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle, record_event
from platelog.preview import make_preview
from platelog.recovery import RecoveryAsset, RecoveryProfile
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

ADMIN = '/admin?section=backups'
HOST = 'platelog.example.internal'


class BackupAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.data = self.root / 'data'
        self.folder = self.root / 'backups'
        self.folder.mkdir()
        profile_path = self.root / 'recovery-profile.json'
        profile_path.write_text('{}', encoding='utf-8')
        assets = []
        for role in ('package_zip', 'python_installer', 'installation', 'certificate_config', 'tls_certificate', 'tls_private_key'):
            path = self.root / (role + '.synthetic')
            value = ('Synthetic backup Admin fixture: ' + role).encode()
            path.write_bytes(value)
            assets.append(RecoveryAsset(role, path, hashlib.sha256(value).hexdigest()))
        self.profile = RecoveryProfile(profile_path, self.data, self.root / 'package', self.root / 'configuration',
                                       tuple(assets), MappingProxyType({}),
                                       descriptor_sha256=hashlib.sha256(profile_path.read_bytes()).hexdigest())
        self.store = Store(self.data)
        self.password = 'Synthetic backup administrator passphrase!'
        self.store.initialize_admin_password(password_verifier(self.password))
        # The cheap engine availability check is real. CLI registration and ZIP
        # validity are covered separately; these files are deliberately synthetic.
        available = patch('platelog.preview.recovery_available', wraps=recovery_available)
        self.available = available.start()
        self.addCleanup(available.stop)
        self.app = self.make_app()
        await self.sign_in()

    def make_app(self, **options):
        defaults = {'persistent': True, 'allow_http_admin': False, 'recovery_config': self.profile}
        defaults.update(options)
        return make_preview(self.data, HOST, **defaults)

    async def sign_in(self):
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode()

    async def post(self, url='/admin/backups', fields=None, *, cookie=None, csrf=True,
                   origin='https://' + HOST):
        values = {'run_time': '03:00', 'keep_count': '7', 'folder': str(self.folder)}
        values.update(fields or {})
        if csrf:
            values['csrf'] = self.csrf
        async def with_origin(scope, receive, send):
            scope = dict(scope)
            scope['headers'] = [(name, value) for name, value in scope['headers'] if name != b'origin']
            if origin is not None:
                scope['headers'].append((b'origin', origin.encode()))
            await self.app(scope, receive, send)
        return await request(with_origin, 'POST', url, fields=values,
                             cookie=self.cookie if cookie is None else cookie)

    async def test_defaults_tooltips_and_no_browser_backup_download(self):
        status, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Full recovery backups', page)
        self.assertIn(b'value="03:00"', page)
        self.assertIn(b'name="interval_days" min="1" max="365" value="30"', page)
        self.assertIn(b'name="keep_count" min="1" max="365" value="7"', page)
        self.assertIn(b'name="enabled" value="yes" >', page)
        for label in (b'Test folder', b'Back up now', b'TLS private keys', b'uses the saved settings',
                      b'data-backup-status', b'aria-describedby="help-backup-folder"', b'ZIPs are not encrypted by PlateLog.'):
            self.assertIn(label, page)
        self.assertNotIn(b'/admin/backups/download', page)
        self.assertFalse(backup_schedule(self.store)['enabled'])

    async def test_admin_staff_csrf_and_origin_gates_cover_every_action(self):
        for path in ('/admin/backups', '/admin/backups/run'):
            with self.subTest(path=path):
                self.assertEqual((await self.post(path, cookie=''))[0], 403)
                self.assertEqual((await self.post(path, csrf=False))[0], 403)
                self.assertEqual((await self.post(path, origin=None))[0], 403)
                self.assertEqual((await self.post(path, origin='https://unapproved.invalid'))[0], 403)
        self.assertEqual((await request(self.app, 'GET', '/admin/backups/status'))[0], 403)
        self.assertEqual((await request(self.app, 'GET', '/admin/backups/restore-checksum'))[0], 403)
        self.store.set_register_access(True, password_verifier('Synthetic staff backup access passphrase!'))
        _, headers, _ = await request(self.app, 'POST', '/login', fields={'password': 'Synthetic staff backup access passphrase!'})
        staff = cookie_value(headers)
        self.assertEqual((await request(self.app, 'GET', '/admin/backups/status', cookie=staff))[0], 403)
        self.assertEqual((await request(self.app, 'GET', '/admin/backups/restore-checksum', cookie=staff))[0], 403)
        self.assertEqual((await self.post('/admin/backups/run', cookie=staff))[0], 403)
        self.assertIsNone(self.store.setting('backup_schedule'))

    async def test_save_schedule_validates_and_preserves_user_drafts(self):
        status, headers, _ = await self.post(fields={'enabled': 'yes', 'interval_days': '14', 'keep_count': '12',
                                                     'run_time': '03:15'})
        self.assertEqual(status, 303)
        self.assertIn(b'section=backups', headers[b'location'])
        saved = backup_schedule(self.store)
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['interval_days'], 14)
        self.assertEqual((saved['keep_count'], saved['run_time'], saved['folder']), (12, '03:15', str(self.folder)))
        for invalid in ({'keep_count': '0'}, {'keep_count': '366'}, {'keep_count': 'bad'},
                        {'interval_days': '0'}, {'interval_days': '366'}, {'interval_days': '1.5'},
                        {'run_time': '25:00'}, {'folder': 'relative-folder'}, {'enabled': 'maybe'},
                        {'enabled': 'yes', 'folder': ''}):
            with self.subTest(invalid=invalid):
                status, _, page = await self.post(fields=invalid)
                self.assertEqual(status, 400)
                self.assertIn(b'Full recovery backups', page)
                self.assertEqual(backup_schedule(self.store), saved)

    async def test_existing_daily_schedule_survives_a_save_without_interval(self):
        self.store.set_setting('backup_schedule', json.dumps({
            'enabled': True, 'run_time': '04:00', 'folder': str(self.folder), 'keep_count': 6,
            'revision': 'legacy',
        }), 'Existing daily full backup')
        _, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
        self.assertIn(b'name="interval_days" min="1" max="365" value="1"', page)
        self.assertEqual((await self.post(fields={'enabled': 'yes', 'keep_count': '6'}))[0], 303)
        self.assertEqual(backup_schedule(self.store)['interval_days'], 1)

    async def test_missing_recovery_assets_prevent_enable_and_queue_with_clear_reason(self):
        self.available.return_value = {'available': False, 'message': 'The registered TLS private key cannot be read by the service.'}
        status, _, page = await self.post(fields={'enabled': 'yes'})
        self.assertEqual(status, 400)
        self.assertIn(b'TLS private key cannot be read', page)
        self.assertFalse(backup_schedule(self.store)['enabled'])
        status, _, page = await self.post('/admin/backups/run')
        self.assertEqual(status, 400)
        self.assertIn(b'Full backup unavailable', page)

    async def test_changed_descriptor_blocks_enable_and_queue_without_saving(self):
        self.assertTrue(recovery_available(self.store, self.profile)['available'])
        self.profile.path.write_text('{"changed":"synthetic registration"}', encoding='utf-8')
        for path, fields in (('/admin/backups', {'enabled': 'yes'}),
                             ('/admin/backups', {'test_folder': 'yes'}), ('/admin/backups/run', {})):
            with self.subTest(path=path):
                status, _, page = await self.post(path, fields)
                self.assertEqual(status, 400)
                self.assertIn(b'The recovery registration changed', page)
        self.assertIsNone(self.store.setting('backup_schedule'))
        self.assertIsNone(self.store.setting('backup_request'))

    async def test_unregistered_profile_keeps_main_app_available(self):
        self.app = self.make_app(recovery_config=None)
        await self.sign_in()
        status, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'IT must configure the recovery profile', page)
        self.assertEqual((await request(self.app, 'GET', '/healthz'))[0], 200)
        self.assertEqual((await self.post('/admin/backups/run'))[0], 400)

    async def test_folder_probe_does_not_save_or_start_backup(self):
        before = set(self.folder.iterdir())
        with patch('platelog.preview.request_backup') as queued, \
                patch('platelog.preview.check_backup_folder', wraps=check_backup_folder) as checked:
            status, _, page = await self.post(fields={'test_folder': 'yes', 'run_time': 'not-a-time', 'keep_count': 'bad',
                'backup_storage_sid': 'S-1-1-0', 'backup_storage_root': r'\\unapproved\share'})
        self.assertEqual(status, 200)
        self.assertEqual(checked.call_args.args[2], self.profile, 'Only the existing trusted profile reaches the engine')
        self.assertIsNone(self.profile.backup_storage, 'Web fields must never create a storage identity')
        self.assertIn(b'wrote, read and removed a test file', page)
        self.assertIsNone(self.store.setting('backup_schedule'))
        self.assertEqual(set(self.folder.iterdir()), before)
        queued.assert_not_called()

    async def test_probe_permission_failure_and_draft_are_escaped(self):
        with patch('platelog.preview.check_backup_folder', side_effect=ValueError('Cannot write: <private-folder>')):
            status, _, page = await self.post(fields={'test_folder': 'yes', 'folder': '<private-folder>'})
        self.assertEqual(status, 400)
        self.assertIn(b'Cannot write: &lt;private-folder&gt;', page)
        self.assertNotIn(b'Cannot write: <private-folder>', page)
        self.assertIn(b'value="&lt;private-folder&gt;"', page)
        self.assertIsNone(self.store.setting('backup_schedule'))

    async def test_backup_now_only_queues_saved_settings_and_rejects_duplicate(self):
        self.assertEqual((await self.post())[0], 303)
        saved = backup_schedule(self.store)
        def queue(store, profile):
            store.set_setting('backup_status', json.dumps({'result': 'queued', 'message': 'Full backup queued.'}), 'Full backup queued')
        with patch('platelog.preview.request_backup', side_effect=queue) as queued:
            status, _, _ = await self.post('/admin/backups/run', {'folder': 'UNSAVED-DESTINATION', 'keep_count': '1'})
            self.assertEqual(status, 303)
            self.assertEqual((await self.post('/admin/backups/run'))[0], 409)
        queued.assert_called_once()
        self.assertEqual(queued.call_args.args[0].database, self.store.database)
        self.assertEqual(queued.call_args.args[1], self.profile)
        self.assertEqual(backup_schedule(self.store), saved)

    async def test_status_has_counts_and_verification_but_no_backup_contents_or_private_fields(self):
        private = 'PRIVATE-PATH-SECRET-REGISTRATION'
        self.store.set_setting('backup_status', json.dumps({'result': 'written', 'message': 'Backup verified.',
            'started_at': '2026-12-11T03:00:00+11:00', 'last_success': '2026-12-11T03:01:00+11:00',
            'completed_bytes': 1048576, 'files_completed': 15, 'path': private, 'password': private,
            'profile': {'tls_key': private}, 'backup_name': private}), 'Full backup completed')
        status, headers, body = await request(self.app, 'GET', '/admin/backups/status', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'cache-control'], b'no-store')
        self.assertNotIn(private.encode(), body)
        value = json.loads(body)
        self.assertEqual(value['status']['verification_label'], 'Passed')
        self.assertEqual((value['status']['size_label'], value['status']['files_label']), ('<0.01 GB', '15'))

    async def test_generated_verified_filename_and_checksum_survive_next_job(self):
        name = 'platelog-full-20261211T030000Z-' + 'a' * 32 + '.zip'
        digest = 'b' * 64
        success = {'completed_at': '2026-12-11T03:01:00+11:00', 'backup_name': name, 'sha256': digest}
        for state in ({'result': 'written', **success, 'last_success': success},
                      {'result': 'running', 'message': 'Preparing the next backup.', 'last_success': success},
                      {'result': 'waiting_for_archive', 'message': "Waiting for tonight's archive.", 'last_success': success}):
            self.store.set_setting('backup_status', json.dumps(state), 'Full backup status fixture')
            status, _, data = await request(self.app, 'GET', '/admin/backups/status', cookie=self.cookie)
            self.assertEqual(status, 200)
            result = json.loads(data)['status']
            self.assertEqual(result['result'], state['result'])
            if 'message' in state:
                self.assertEqual(result['message'], state['message'])
            self.assertEqual((result['backup_name'], result['sha256']), (name, digest))
            _, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
            self.assertIn(name.encode(), page)
            self.assertIn(digest.encode(), page)

    async def test_restore_checksum_only_uses_the_last_verified_backup(self):
        route = '/admin/backups/restore-checksum'
        self.assertEqual((await request(self.app, 'GET', route, cookie=self.cookie))[0], 404)
        name = 'platelog-full-20261211T030000Z-' + 'a' * 32 + '.zip'
        digest = 'b' * 64
        self.store.set_setting('backup_status', json.dumps({
            'result': 'verifying', 'backup_name': 'incomplete.zip', 'sha256': 'c' * 64,
            'last_success': {'backup_name': name, 'sha256': digest},
            'phase': 'checksumming', 'phase_completed_bytes': 1, 'phase_total_bytes': 4,
            'completed_bytes': 19_970_000_000, 'total_bytes': 50_700_000_000,
            'progress_at': '2026-12-11T03:00:00+00:00',
        }), 'Backup restore checksum fixture')
        status, headers, data = await request(self.app, 'GET', route, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'cache-control'], b'no-store')
        self.assertEqual(headers[b'content-disposition'], f'attachment; filename="{name}.sha256"'.encode())
        self.assertEqual(data, f'{digest}  {name}\r\n'.encode())
        _, _, payload = await request(self.app, 'GET', '/admin/backups/status', cookie=self.cookie)
        progress = json.loads(payload)['status']
        self.assertEqual(progress['phase_label'], 'Calculating ZIP checksum')
        self.assertEqual(progress['phase_percent'], 25)
        self.assertEqual(progress['size_label'], '19.97 GB of 50.70 GB')

    async def test_restore_upload_requires_admin_csrf_origin_and_a_declared_size(self):
        route = '/admin/backups/restore-inbox'
        raw = b'synthetic recovery ZIP transport body'
        digest = hashlib.sha256(raw).hexdigest()
        headers = [(b'content-type', b'application/zip'), (b'x-platelog-csrf', self.csrf.encode()),
                   (b'x-platelog-sha256', digest.encode())]
        length = (b'content-length', str(len(raw)).encode())
        with patch('platelog.preview.restore_inbox.open_upload') as open_upload:
            self.assertEqual((await request(self.app, 'GET', route))[0], 403)
            self.assertEqual((await request(self.app, 'POST', route, raw=raw,
                                            extra_headers=[*headers, length]))[0], 403)
            self.assertEqual((await request(self.app, 'POST', route, raw=raw, cookie=self.cookie,
                                            extra_headers=[headers[0], headers[2], length]))[0], 403)
            self.assertEqual((await request(self.app, 'POST', route, raw=raw, cookie=self.cookie,
                                            extra_headers=headers))[0], 411)
            async def foreign_origin(scope, receive, send):
                scope = {**scope, 'headers': [(k, v) for k, v in scope['headers'] if k != b'origin']
                         + [(b'origin', b'https://unapproved.invalid')]}
                await self.app(scope, receive, send)
            self.assertEqual((await request(foreign_origin, 'POST', route, raw=raw, cookie=self.cookie,
                                            extra_headers=[*headers, length]))[0], 403)
            open_upload.assert_not_called()

    async def test_restore_upload_streams_into_the_inbox_and_removes_only_the_confirmed_staged_copy(self):
        route = '/admin/backups/restore-inbox'
        raw = b'synthetic recovery ZIP transport body'
        digest = hashlib.sha256(raw).hexdigest()
        expected = {'path': str(self.root / 'staged.zip'), 'sha256': digest, 'bytes': len(raw)}
        received = bytearray()

        class Upload:
            write = received.extend

            def finish(self):
                return expected

        @contextmanager
        def open_upload(folder, size, claimed_digest):
            self.assertEqual((folder, size, claimed_digest), (self.data, len(raw), digest))
            yield Upload()

        headers = [(b'content-type', b'application/zip'), (b'x-platelog-csrf', self.csrf.encode()),
                   (b'x-platelog-sha256', digest.encode()), (b'content-length', str(len(raw)).encode())]
        with patch('platelog.preview.restore_inbox.open_upload', open_upload):
            status, response_headers, body = await request(self.app, 'POST', route, raw=raw, cookie=self.cookie,
                                                          extra_headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(response_headers[b'cache-control'], b'no-store')
        self.assertEqual(json.loads(body), {'staged': expected})
        self.assertEqual(received, raw)
        with patch('platelog.preview.restore_inbox.discard_staged') as discard:
            response = await self.post(route + '/discard', {'sha256': digest}, csrf=False)
            self.assertEqual(response[0], 403)
            discard.assert_not_called()
            response = await self.post(route + '/discard', {'sha256': digest})
            self.assertEqual(response[0], 200)
            discard.assert_called_once_with(self.data, digest)

    async def test_launch_mismatch_error_is_shown_and_recovery_hold_blocks_queue(self):
        self.app = self.make_app(recovery_hold=True, recovery_error='Recovery registration does not match this launch.')
        await self.sign_in()
        _, _, page = await request(self.app, 'GET', ADMIN, cookie=self.cookie)
        self.assertIn(b'Recovery registration does not match this launch.', page)
        self.assertIn(b'Recovery hold is active.', page)
        _, _, live = await request(self.app, 'GET', '/')
        self.assertIn(b'Recovery hold is active.', live)
        with patch('platelog.preview.request_backup') as queued:
            self.assertEqual((await self.post('/admin/backups/run'))[0], 409)
        queued.assert_not_called()
        # An explicit administrator edit is allowed; hold itself changes no setting.
        self.assertEqual((await self.post())[0], 303)

    async def test_backup_worker_runs_only_for_normal_persistent_app(self):
        with ExitStack() as stack:
            jobs = {name: stack.enter_context(patch('platelog.preview.' + name)) for name in
                    ('backup_due', 'archive_due', 'export_due_report', 'refresh_due_registrations', 'run_due_alarms')}
            stack.enter_context(patch('platelog.preview.Store.apply_retention'))
            async with self.app.router.lifespan_context(self.app):
                await asyncio.sleep(.1)
            jobs['backup_due'].assert_called_once()
            self.assertEqual(jobs['backup_due'].call_args.args[0].database, self.store.database)
            self.assertEqual(jobs['backup_due'].call_args.args[2], self.profile)
            for job in jobs.values():
                job.reset_mock()
            held = self.make_app(recovery_hold=True)
            async with held.router.lifespan_context(held):
                await asyncio.sleep(.05)
            for job in jobs.values():
                job.assert_not_called()

    async def test_diagnostics_redacts_backup_paths_keys_and_messages(self):
        private = 'PRIVATE-BACKUP-PATH-PASSWORD-AND-PERSON'
        self.store.set_setting('backup_schedule', json.dumps({'enabled': True, 'run_time': '03:00',
            'folder': str(self.root / private), 'keep_count': 7}), 'Backup settings changed')
        self.store.set_setting('backup_status', json.dumps({'result': 'error', 'message': private,
            'path': private, 'backup_name': private, 'completed_bytes': 1024, 'files_completed': 2}), 'Full backup failed')
        record_event(self.data, 'backup.failed', 'backup', outcome='error', completed_bytes=1024,
                     path=private, password=private)
        with ZipFile(io.BytesIO(build_support_bundle(self.data, 'all'))) as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
        self.assertNotIn(private.encode(), b'\n'.join(contents.values()))
        config = json.loads(contents['configuration.json'])
        self.assertEqual(config['backups'], {'enabled': True, 'custom_folder_configured': True,
                                             'run_time': '03:00', 'keep_count': 7})
        self.assertEqual(config['latest_backup_result'], 'error')
        self.assertIn(b'backup.failed', contents['events.jsonl'])


if __name__ == '__main__':
    unittest.main()
