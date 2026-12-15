"""Archive Admin access, preservation wording and complete cold-data responses."""
import asyncio
import json
import re
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from unittest.mock import patch

from platelog.archives import archive_now, archive_schedule
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.preview import archive_status_view, make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_ignored_routes import report_rows, sheet_rows
from test_tester import request

NOW = int(datetime(2026, 12, 10, 12, tzinfo=timezone.utc).timestamp() * 1000)
DAY = 86_400_000
ADMIN = '/admin?section=archives'


class ArchiveAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.password = 'Synthetic archive administrator passphrase!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.app = make_preview(self.data, 'platelog.example.internal', timezone.utc,
                                persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, page = await self.call(ADMIN, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode()

    async def call(self, url, *, cookie=''):
        with patch('platelog.preview.time.time_ns', return_value=NOW * 1_000_000):
            return await request(self.app, 'GET', url, cookie=cookie)

    async def post(self, fields=None, *, cookie=None, csrf=True, origin='https://platelog.example.internal'):
        values = {'enabled': 'yes', 'live_days': '90', 'run_time': '02:00', 'folder': ''}
        values.update(fields or {})
        if csrf:
            values['csrf'] = self.csrf
        async def with_origin(scope, receive, send):
            scope = dict(scope)
            scope['headers'] = [(name, value) for name, value in scope['headers'] if name != b'origin']
            if origin is not None:
                scope['headers'].append((b'origin', origin.encode()))
            await self.app(scope, receive, send)
        return await request(with_origin, 'POST', '/admin/archives', fields=values,
                             cookie=self.cookie if cookie is None else cookie)

    def capture(self, plate, stamp, camera):
        body = payload(stamp, stamp % 100000, plate, 'new')
        body['carID'] = plate
        return self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))['passage_id']

    def archived_fixture(self):
        cold = self.capture('COLDTEST1', NOW - 120 * DAY, 'old-camera')
        hot = self.capture('HOTTEST1', NOW, 'entry')
        archived = archive_now(self.store, now_ms=NOW)
        self.assertEqual(archived['result'], 'written', archived)
        self.assertEqual(archived['passages'], 1)
        return cold, hot

    async def test_admin_defaults_and_retention_copy_preserve_passages_and_independent_photos(self):
        _, _, page = await self.call(ADMIN, cookie=self.cookie)
        self.assertIn(b'Archives', page)
        self.assertIn(b'name="enabled" value="yes" checked', page)
        self.assertIn(b'name="live_days"', page)
        self.assertIn(b'value="90"', page)
        self.assertIn(b'value="02:00"', page)
        self.assertIn(escape(str(self.data / 'archives')).encode(), page)
        self.assertIn(b'Archives are retained indefinitely', page)
        self.assertIn(b'NEW quarters only', page)
        self.assertIn(b'Existing quarters, including the current quarter', page)
        self.assertIn(b'data-archive-success>None yet</span>', page)
        _, _, retention = await self.call('/admin?section=retention', cookie=self.cookie)
        self.assertIn(b'Automatic photo cleanup', retention)
        self.assertIn(b'legacy 360-day passage setting is inactive', retention)
        self.assertIn(b'Pausing archives does not reactivate automatic passage deletion', retention)
        self.assertIn(b'name="passage_days" value="360"', retention)
        self.assertNotIn(b'Permanently delete passages older', retention)
        status, _, _ = await request(self.app, 'POST', '/admin/settings', cookie=self.cookie,
                                    fields={'csrf': self.csrf, 'enabled': 'yes', 'passage_days': '360', 'photo_days': '720'})
        self.assertEqual(status, 303)
        self.assertEqual(self.store.retention()['photo_days'], 720)

    async def test_admin_authentication_csrf_and_origin_are_required(self):
        self.assertEqual((await self.post(cookie=''))[0], 403)
        self.assertEqual((await self.post(csrf=False))[0], 403)
        self.assertEqual((await self.post(origin='https://unapproved.invalid'))[0], 403)
        self.assertEqual((await self.post(origin=None))[0], 403)
        staff_password = 'Synthetic archive staff passphrase!'
        self.store.set_register_access(True, password_verifier(staff_password))
        _, headers, _ = await request(self.app, 'POST', '/login', fields={'password': staff_password})
        staff = cookie_value(headers)
        self.assertEqual((await self.post(cookie=staff))[0], 403)
        self.assertIsNone(self.store.setting('archive_schedule'))

    async def test_save_and_pause_change_schedule_without_deleting_existing_passages(self):
        self.archived_fixture()
        folder = self.data / 'new-quarter-location'
        folder.mkdir()
        status, headers, _ = await self.post({'live_days': '30', 'run_time': '03:15', 'folder': str(folder)})
        self.assertEqual(status, 303)
        self.assertIn(b'archives_saved=true', headers[b'location'])
        saved = archive_schedule(self.store)
        self.assertEqual((saved['enabled'], saved['live_days'], saved['run_time'], saved['folder']),
                         (True, 30, '03:15', str(folder)))
        old_revision = saved['revision']
        status, _, _ = await self.post({'enabled': '', 'live_days': '30', 'run_time': '03:15', 'folder': str(folder)})
        self.assertEqual(status, 303)
        paused = archive_schedule(self.store)
        self.assertFalse(paused['enabled'])
        self.assertNotEqual(paused['revision'], old_revision)
        self.assertEqual(self.store.apply_retention(NOW + 400 * DAY)[0], 0)
        self.assertEqual(self.store.passage_page('', '', 1, 50, include_archives=True)[1], 2)

    async def test_invalid_settings_and_markup_do_not_save(self):
        for values in ({'live_days': '0'}, {'live_days': '3651'}, {'live_days': 'word'},
                       {'run_time': '25:00'}, {'folder': 'relative-folder'},
                       {'folder': r'\\server\share'}, {'enabled': 'maybe'}):
            with self.subTest(values=values):
                self.assertEqual((await self.post(values))[0], 400)
                self.assertIsNone(self.store.setting('archive_schedule'))
        status, _, page = await self.post({'folder': '<script>synthetic()</script>'})
        self.assertEqual(status, 400)
        self.assertNotIn(b'<script>synthetic()', page)
        self.assertIn(b'&lt;script&gt;', page)

    async def test_default_folder_probe_writes_reads_removes_but_does_not_save(self):
        folder = self.data / 'archives'
        self.assertFalse(folder.exists())
        status, _, page = await self.post({'test_folder': 'yes', 'live_days': 'draft', 'run_time': 'draft', 'folder': str(folder)})
        self.assertEqual(status, 200)
        self.assertIn(b'Archive folder test passed', page)
        self.assertIn(b'settings were not saved', page)
        self.assertTrue(folder.is_dir())
        self.assertEqual(list(folder.iterdir()), [])
        self.assertIsNone(self.store.setting('archive_schedule'))
        with patch('platelog.preview.check_archive_folder', side_effect=ValueError('Denied <synthetic>')):
            status, _, page = await self.post({'test_folder': 'yes'})
        self.assertEqual(status, 400)
        self.assertIn(b'Denied &lt;synthetic&gt;', page)
        self.assertIsNone(self.store.setting('archive_schedule'))

    async def test_archive_status_shows_last_success_counters_and_escapes_errors(self):
        self.store.set_setting('archive_status', json.dumps({
            'result': 'error', 'message': 'Failed <synthetic>', 'attempted_at': '2026-12-10T02:00:00+00:00',
            'last_success': '2026-12-09T02:00:01+00:00', 'passages': 7, 'packets': 9, 'photos': 4, 'files': 2,
        }), 'Synthetic archive status')
        _, _, page = await self.call(ADMIN, cookie=self.cookie)
        self.assertIn(b'role="alert">Failed &lt;synthetic&gt;', page)
        self.assertIn(b'Last successful archive:', page)
        self.assertIn(b'data-archive-success>9 December 2026 02:00', page)
        self.assertIn(b'<dt>Passages</dt><dd>7</dd>', page)
        self.assertIn(b'<dt>Packets</dt><dd>9</dd>', page)

    async def test_live_archive_status_is_admin_only_and_does_not_expose_extra_settings(self):
        self.assertEqual((await self.call('/admin/archives/status'))[0], 403)
        self.store.set_setting('archive_status', json.dumps({
            'result': 'running', 'message': 'Verifying archived files.', 'private_path': 'private-do-not-publish',
            'passages': 4, 'progress': {'phase': 'verifying', 'completed': 2_000_000_000,
                                      'total': 4_000_000_000, 'unit': 'bytes'},
        }), 'Synthetic progress')
        status, headers, body = await self.call('/admin/archives/status', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'cache-control'], b'no-store')
        view = json.loads(body)['status']
        self.assertEqual(view['progress']['percent'], 50)
        self.assertEqual(view['progress']['detail'], '2.00 GB of 4.00 GB checked')
        self.assertEqual(view['counters']['passages'], '4')
        self.assertNotIn(b'private-do-not-publish', body)
        _, _, page = await self.call(ADMIN, cookie=self.cookie)
        self.assertIn(b'<progress ', page)
        self.assertIn(b'value="50.0"', re.search(rb'<progress[^>]+>', page).group(0))
        self.assertIn(b'Archived files', page)
        self.assertNotIn(b'Quarter files', page)

    async def test_legacy_running_status_is_indeterminate_and_error_text_is_escaped(self):
        self.store.set_setting('archive_status', json.dumps({'result': 'running', 'message': 'Checking <synthetic>'}), 'Synthetic progress')
        _, _, page = await self.call(ADMIN, cookie=self.cookie)
        self.assertNotIn(b'value=', re.search(rb'<progress[^>]+>', page).group(0))
        self.assertIn(b'Checking &lt;synthetic&gt;', page)
        self.assertIn(b'data-archive-status', page)

    async def test_photo_storage_uses_decimal_gigabytes(self):
        counts, changes = self.store.admin_overview()
        counts = {**counts, 'photo_bytes': int(30225.66 * 1_048_576)}
        with patch.object(Store, 'admin_overview', return_value=(counts, changes)):
            status, _, page = await self.call('/admin?section=retention', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'31.69 GB', page)
        self.assertIn(b'1,000,000,000 bytes', page)
        self.assertNotIn(b'30225.66 MiB', page)

    def test_unknown_or_invalid_progress_never_invents_a_percentage(self):
        for progress in ({}, {'completed': True, 'total': 1, 'unit': 'files'},
                         {'completed': 1, 'total': 0, 'unit': 'files'},
                         {'completed': 5, 'total': 4, 'unit': 'files'},
                         {'completed': 1, 'total': 2, 'unit': {}}, {'phase': []}):
            with self.subTest(progress=progress):
                view = archive_status_view({'result': 'running', 'progress': progress}, 'UTC')
                self.assertIsNone(view['progress']['percent'])
        paused = archive_status_view({'result': 'running'}, 'UTC', recovery_hold=True)
        self.assertFalse(paused['busy'])
        self.assertFalse(paused['progress_visible'])
        self.assertIn('paused', paused['message'])
        failed = archive_status_view({'result': 'error', 'progress': {'phase': 'error'}}, 'UTC')
        self.assertFalse(failed['busy'])
        self.assertFalse(failed['progress']['show_meter'])

    async def test_search_and_excel_include_archives_while_live_stays_hot_only(self):
        cold, hot = self.archived_fixture()
        _, _, live = await self.call('/')
        self.assertIn(b'HOTTEST1', live)
        self.assertNotIn(b'COLDTEST1', live)
        _, _, search = await self.call('/search?range=all')
        self.assertIn(b'COLDTEST1', search)
        self.assertIn(b'old-camera', search)
        self.assertIn(b'data-archive-scope', search)
        self.assertIn(b'class="archive-badge"', search)
        status, headers, data = await self.call('/register/export?range=all&photos=false')
        self.assertEqual(status, 200)
        _, rows = report_rows(data)
        self.assertEqual({row['Vehicle Registration'] for row in rows}, {'COLDTEST1', 'HOTTEST1'})
        self.assertIn(['Archive scope', 'Live and matching quarterly archives'], sheet_rows(data, 'sheet1.xml'))
        self.assertIn(b'attachment', headers[b'content-disposition'])
        status, _, detail = await self.call('/passages/' + cold)
        self.assertEqual(status, 200)
        self.assertIn(b'Archived passage', detail)
        self.assertIn(hot.encode(), live)

    async def test_missing_required_archive_is_503_not_partial_rows_detail_or_download(self):
        cold, _ = self.archived_fixture()
        with closing(self.store.connect()) as db:
            path = Path(db.execute('SELECT path FROM archive_files').fetchone()[0])
        self.assertTrue(path.resolve().is_relative_to(self.data.resolve()))
        path.unlink()
        self.assertEqual((await self.call('/'))[0], 200)
        self.assertEqual((await self.call('/search'))[0], 200)
        for url in ('/search?range=all', '/register/results?view=search&range=all',
                    '/passages/' + cold, '/register/export?range=all&photos=false'):
            with self.subTest(url=url):
                status, headers, body = await self.call(url)
                self.assertEqual(status, 503)
                self.assertIn(b'Archived data unavailable', body)
                self.assertNotIn(b'No matching passages', body)
                self.assertNotIn(str(path).encode(), body)
                self.assertNotIn(b'content-disposition', headers)

    async def test_persistent_lifespan_runs_archive_worker_but_ephemeral_does_not(self):
        with patch('platelog.preview.archive_due') as archive, \
                patch('platelog.preview.Store.apply_retention'), patch('platelog.preview.export_due_report'), \
                patch('platelog.preview.refresh_due_registrations'), patch('platelog.preview.run_due_alarms'):
            async with self.app.router.lifespan_context(self.app):
                await asyncio.sleep(.1)
            archive.assert_called_once()
            self.assertEqual(archive.call_args.args[0].database, self.store.database)
            self.assertIs(archive.call_args.args[1], timezone.utc)
            archive.reset_mock()
            ephemeral = make_preview(self.data, 'platelog.example.internal', timezone.utc, persistent=False)
            async with ephemeral.router.lifespan_context(ephemeral):
                await asyncio.sleep(.05)
            archive.assert_not_called()


if __name__ == '__main__':
    unittest.main()
