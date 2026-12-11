"""Camera scope remains consistent without changing collection or server rules."""

import json
import tempfile
import unittest
from contextlib import closing
from datetime import timezone
from http.cookies import SimpleCookie
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from zipfile import ZipFile

from platelog import archives
from platelog.axis import parse_event
from platelog.camera_filters import camera_ids, camera_match_args
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.register_stats import render_stats
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import parse_plate_import
from test_tester import request


NOW = 1_800_000_000_000
OLD = 1_770_000_000_000


class CameraMonitoringTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.counter = 0
        for camera in ('entry', 'exit', 'warehouse'):
            self.store.save_camera(camera, 'none', '', '')
        imported = parse_plate_import(b'Vehicle,Cardholder Authorised\nACTIVE1,Yes\nFORMER1,No\n', 'csv')
        review = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, review['revision'], imported=imported)
        self.store.set_setting('audible_alerts', json.dumps({
            'registered': True, 'unregistered': True, 'blacklisted': True}), 'Synthetic sound configuration')

    def event(self, camera, plate='SYN001', *, at=NOW):
        self.counter += 1
        body = payload(at, self.counter, plate, 'new')
        body['carID'] = str(self.counter)
        with patch('platelog.store.time.time_ns', return_value=at * 1_000_000):
            return self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))['passage_id']

    def test_selection_preserves_all_none_unknown_and_legacy_single_semantics(self):
        self.assertIsNone(camera_ids(''))
        self.assertIsNone(camera_ids('  '))
        self.assertEqual(camera_ids('~none'), ())
        self.assertEqual(camera_ids('entry'), ('entry',))
        self.assertEqual(camera_ids(' entry,exit,entry '), ('entry', 'exit'))
        self.assertEqual(camera_ids('missing'), ('missing',))
        self.assertEqual(camera_ids(','), ())
        self.assertEqual(camera_match_args('entry,exit'), (False, '["entry","exit"]'))
        for invalid in ('entry,~none', 'x' * 8193, ','.join(str(i) for i in range(129))):
            with self.subTest(invalid=invalid[:40]), self.assertRaises(ValueError):
                camera_ids(invalid)

    def test_live_pagination_and_exports_use_the_same_multiple_camera_selection(self):
        selected = {self.event('entry', 'ACTIVE1'), self.event('exit', 'FORMER1')}
        excluded = self.event('warehouse', 'OTHER1')
        rows, total, page = self.store.passage_page('', 'entry,exit', 1, 1)
        self.assertEqual((len(rows), total, page), (1, 2, 1))
        next_rows, _, next_page = self.store.passage_page('', 'entry,exit', 2, 1)
        self.assertEqual(next_page, 2)
        self.assertEqual({row['id'] for row in [*rows, *next_rows]}, selected)
        self.assertEqual({row['id'] for row in self.store.passages('', 'entry,exit', 50)}, selected)
        self.assertEqual({row['id'] for row in self.store.export_passages('', 'entry,exit', 50)}, selected)
        self.assertNotIn(excluded, selected)
        self.assertEqual(len(self.store.passages('', '', 50)), 3)
        self.assertEqual(len(self.store.passages('', 'entry', 50)), 1)

    def test_empty_unknown_and_sql_text_never_widen_scope_or_change_stored_reads(self):
        self.event('entry', 'ACTIVE1')
        self.event('warehouse', 'UNKNOWN1')
        for selection in ('~none', ',', 'removed-camera', "entry') OR 1=1 --"):
            with self.subTest(selection=selection):
                self.assertEqual(self.store.passage_page('', selection, 1, 50), ([], 0, 1))
                self.assertEqual(self.store.export_passages('', selection, 50), [])
                self.assertEqual(self.store.passage_activity(NOW - 1, NOW + 1, selection), [])
                self.assertEqual(self.store.audible_events(NOW - 1, selection, now_ms=NOW + 2500)['events'], [])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_rules').fetchone()[0], 0)

    def test_selected_cameras_scope_all_sound_categories_and_activity_counts(self):
        self.store.save_blacklist_entry('ALERT1', 'Synthetic operator instruction.', True)
        active = self.event('entry', 'ACTIVE1')
        former = self.event('exit', 'FORMER1')
        alert = self.event('exit', 'ALERT1')
        remote = self.event('warehouse', 'UNKNOWN1')
        audible = self.store.audible_events(NOW - 1, 'entry,exit', now_ms=NOW + 2500)['events']
        self.assertEqual({row['id']: row['kind'] for row in audible}, {
            active: 'registered', former: 'unregistered', alert: 'blacklisted'})
        self.assertTrue(next(row for row in audible if row['id'] == former)['offboarded'])
        self.assertNotIn(remote, {row['id'] for row in audible})
        activity = self.store.passage_activity(NOW - 1, NOW + 1, 'entry,exit')
        self.assertCountEqual([row['site_status'] for row in activity], ['registered', 'offboarded', 'unregistered'])
        self.assertEqual(sum(row['blacklisted'] for row in activity), 1)
        rendered = render_stats(self.store, NOW + 1, 'entry,exit', timezone.utc)
        for name, count in (('total', 3), ('registered', 1), ('unregistered', 1), ('offboarded', 1), ('blacklisted', 1)):
            self.assertIn(f'data-{name}>{count}</dd>', rendered)

    def test_catalog_discovers_configured_camera_before_first_read_and_all_stays_dynamic(self):
        self.event('entry')
        first = self.store.monitoring_cameras()
        self.assertEqual(first, {'entry', 'exit', 'warehouse', TESTER_CAMERA})
        self.store.save_camera('remote-new', 'basic', 'secret-user', 'opaque-verifier')
        self.assertIn('remote-new', self.store.monitoring_cameras())
        self.assertNotIn('secret-user', self.store.monitoring_cameras())
        newest = self.event('remote-new', 'NEW001')
        self.assertIn(newest, {row['id'] for row in self.store.passages('', '', 50)})
        self.assertNotIn(newest, {row['id'] for row in self.store.passages('', 'entry,exit', 50)})

    def test_archived_and_live_results_share_camera_scope_and_catalog_survives_missing_quarter(self):
        old_entry = self.event('entry', 'OLD001', at=OLD)
        old_remote = self.event('remote-old', 'OLD002', at=OLD)
        archived = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(archived['result'], 'written', archived)
        current = self.event('warehouse', 'CURRENT1')
        rows, total, _ = self.store.passage_page('', 'entry,warehouse', 1, 50, include_archives=True)
        self.assertEqual(total, 2)
        self.assertEqual({row['id'] for row in rows}, {old_entry, current})
        self.assertNotIn(old_remote, {row['id'] for row in rows})
        report = self.store.export_passages('', 'entry,warehouse', 50, include_archives=True)
        self.assertEqual({row['id'] for row in report}, {old_entry, current})
        self.assertEqual(self.store.export_passages('', '~none', 50, include_archives=True), [])
        with closing(self.store.connect()) as db:
            quarter = Path(db.execute('SELECT path FROM archive_files').fetchone()[0])
        quarter.rename(quarter.with_suffix('.unavailable'))
        self.assertIn('remote-old', self.store.monitoring_cameras())
        self.assertEqual(len(self.store.passages('', 'warehouse', 50)), 1)

    def test_ignore_remains_effective_inside_each_selected_scope(self):
        self.store.save_ignored_entry('NOISE1', 'Synthetic misread.', True)
        self.event('entry', 'NOISE1')
        visible = self.event('exit', 'ACTIVE1')
        self.assertEqual({row['id'] for row in self.store.passages('', 'entry,exit', 50)}, {visible})
        self.assertEqual(len(self.store.export_passages('', 'entry,exit', 50, include_ignored=True)), 2)
        self.assertEqual(len(self.store.audible_events(NOW - 1, 'entry,exit', now_ms=NOW + 2500)['events']), 1)


class CameraMonitoringEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'none', '', '')
        self.store.save_camera('remote-never-read', 'basic', 'PrivateCameraUsername', 'PrivateVerifierMaterial')
        imported = parse_plate_import(b'Vehicle,Cardholder Authorised\nACTIVE1,Yes\nFORMER1,No\n', 'csv')
        review = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, review['revision'], imported=imported)
        self.store.set_setting('audible_alerts', json.dumps({
            'registered': True, 'unregistered': True, 'blacklisted': True}), 'Synthetic sound configuration')
        for counter, (camera, plate) in enumerate((('entry', 'ACTIVE1'), ('exit', 'FORMER1'), ('warehouse', 'UNKNOWN1')), 1):
            body = payload(NOW, counter, plate, 'new')
            body['carID'] = str(counter)
            with patch('platelog.store.time.time_ns', return_value=NOW * 1_000_000):
                self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))
        self.app = make_preview(self.root, 'platelog.example.internal', timezone.utc, persistent=True)

    async def get(self, path, cookie=''):
        with patch('platelog.preview.time.time_ns', return_value=(NOW + 3000) * 1_000_000):
            return await request(self.app, 'GET', path, cookie=cookie)

    async def test_catalog_requires_staff_access_and_discovers_new_configuration_without_credentials(self):
        staff_password = 'Synthetic staff monitoring password!'
        self.store.set_register_access(True, password_verifier(staff_password))
        for path in ('/register/cameras', '/register/stats', '/register/audible-alerts', '/register/results', '/register/export'):
            self.assertEqual((await self.get(path))[0], 401)
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'password': staff_password, 'next': '/'})
        self.assertEqual(status, 303)
        cookies = SimpleCookie()
        cookies.load(headers[b'set-cookie'].decode())
        cookie = '; '.join(f'{name}={item.value}' for name, item in cookies.items())
        status, _, raw = await self.get('/register/cameras', cookie)
        self.assertEqual(status, 200)
        entries = json.loads(raw)['cameras']
        self.assertTrue(all(set(item) == {'id', 'name'} for item in entries))
        self.assertIn('remote-never-read', {item['id'] for item in entries})
        for secret in (b'PrivateCameraUsername', b'PrivateVerifierMaterial', b'username', b'verifier', b'password'):
            self.assertNotIn(secret, raw)
        self.store.save_camera('new-after-open', 'none', '', '')
        updated = json.loads((await self.get('/register/cameras', cookie))[2])['cameras']
        self.assertIn('new-after-open', {item['id'] for item in updated})

    async def test_live_results_stats_audio_and_excel_have_identical_camera_scope(self):
        selections = (('', ('ACTIVE1', 'FORMER1', 'UNKNOWN1')),
                      ('entry,exit', ('ACTIVE1', 'FORMER1')), ('~none', ()))
        for camera, expected in selections:
            query = urlencode({'camera': camera})
            with self.subTest(camera=camera):
                status, _, live = await self.get('/?' + query)
                self.assertEqual(status, 200)
                self.assertIn(b'id="monitoring-status"', live)
                self.assertIn(b'id="camera-monitoring"', live)
                status, _, rows = await self.get('/register/results?' + query)
                self.assertEqual(status, 200)
                for plate in ('ACTIVE1', 'FORMER1', 'UNKNOWN1'):
                    self.assertEqual(plate.encode() in rows, plate in expected)
                status, _, stats = await self.get('/register/stats?' + query)
                self.assertEqual(status, 200)
                self.assertIn(f'data-total>{len(expected)}</dd>'.encode(), stats)
                status, _, audio = await self.get('/register/audible-alerts?' + query + f'&since={NOW - 1}')
                self.assertEqual(status, 200)
                self.assertEqual(len(json.loads(audio)['events']), len(expected))
                status, headers, workbook = await self.get('/register/export?' + query)
                self.assertEqual(status, 200)
                self.assertIn(b'spreadsheetml.sheet', headers[b'content-type'])
                with ZipFile(BytesIO(workbook)) as bundle:
                    sheet = bundle.read('xl/worksheets/sheet2.xml')
                    for plate in ('ACTIVE1', 'FORMER1', 'UNKNOWN1'):
                        self.assertEqual(plate.encode() in sheet, plate in expected)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_rules').fetchone()[0], 0)

    async def test_invalid_selections_return_validation_errors_without_tracebacks(self):
        invalid = ('entry,~none', 'x' * 129, ','.join(str(index) for index in range(129)))
        for path in ('/', '/register/results', '/register/stats', '/register/audible-alerts', '/register/export'):
            for camera in invalid:
                with self.subTest(path=path, length=len(camera)):
                    status, _, body = await self.get(path + '?' + urlencode({'camera': camera}))
                    self.assertEqual(status, 400)
                    self.assertNotIn(b'Traceback', body)
            # FastAPI handles a string beyond the bounded transport length before
            # application parsing, using its standard validation response.
            status, _, body = await self.get(path + '?' + urlencode({'camera': 'x' * 8193}))
            self.assertEqual(status, 422)
            self.assertNotIn(b'Traceback', body)
