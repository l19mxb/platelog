"""Blacklisted selection is an independent current-list filter, never a site status."""
import json
import tempfile
import unittest
from contextlib import closing
from datetime import timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from platelog import archives
from platelog.axis import parse_event
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import
from test_registration_filter import NS, get

NOW = 1_800_000_000_000
DAY = 86_400_000


class BlacklistedFilterTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.counter = 0
        imported = parse_plate_import(b'Vehicle,Cardholder Authorised\nACTIVE1,Yes\nFORMER1,No\n', 'csv')
        review = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, review['revision'], imported=imported)

    def event(self, plate, *, camera='entry', at=NOW, track=None, state='new'):
        self.counter += 1
        body = payload(at, self.counter, plate, state)
        body['carID'] = track or str(self.counter)
        with patch('platelog.store.time.time_ns', return_value=NOW * 1_000_000):
            return self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))['passage_id']

    def blacklist(self, plate, enabled=True):
        identity = self.store.save_blacklist_entry(plate, 'Synthetic operator instructions.', enabled)
        return next(row for row in self.store.blacklist_entries() if row['id'] == identity)

    def page(self, **filters):
        return self.store.passage_page(filters.pop('plate', ''), filters.pop('camera', ''),
                                       filters.pop('page', 1), filters.pop('size', 50),
                                       registration='blacklisted', **filters)

    def test_blacklisted_matches_all_site_statuses_without_changing_classification(self):
        expected = {}
        for plate, status in (('ACTIVE1', 'registered'), ('FORMER1', 'offboarded'), ('ALERT1', 'unregistered')):
            self.blacklist(plate)
            expected[self.event(plate)] = status
        excluded = self.event('ORDINARY1')
        rows, total, _ = self.page()
        self.assertEqual(total, 3)
        self.assertEqual({row['id']: row['site_status'] for row in rows}, expected)
        self.assertTrue(all(row['blacklisted'] for row in rows))
        self.assertNotIn(excluded, {row['id'] for row in rows})
        for status in expected.values():
            selected = self.store.passages('', '', 50, registration=status)
            self.assertTrue(any(row['blacklisted'] for row in selected))

    def test_enable_disable_remove_reclassifies_existing_reads_without_rewriting_them(self):
        passage = self.event('ACTIVE1')
        with closing(self.store.connect()) as db:
            before = tuple(db.execute('SELECT * FROM passages WHERE id=?', (passage,)).fetchone())
        entry = self.blacklist('ACTIVE1', enabled=False)
        self.assertEqual(self.page()[1], 0)
        for action, expected in (('enable', 1), ('disable', 0), ('enable', 1), ('remove', 0)):
            entry = next(row for row in self.store.blacklist_entries() if row['id'] == entry['id'])
            self.store.change_blacklist_entry(entry['id'], entry['revision'], action)
            self.assertEqual(self.page()[1], expected)
        with closing(self.store.connect()) as db:
            after = tuple(db.execute('SELECT * FROM passages WHERE id=?', (passage,)).fetchone())
        self.assertEqual(after, before)
        self.assertEqual(self.store.detail(passage)['site_status_at_read'], 'registered')

    def test_latest_effective_ocr_matches_blacklist_but_prior_guess_remains_searchable(self):
        self.blacklist('ALERT1')
        passage = self.event('WRONG1', track='corrected')
        self.event('ALERT1', track='corrected', state='update', at=NOW + 1)
        rows, total, _ = self.page(plate='WRONG')
        self.assertEqual((total, [(row['id'], row['plate']) for row in rows]), (1, [(passage, 'ALERT1')]))
        self.event('ORDINARY1', track='corrected', state='update', at=NOW + 2)
        self.assertEqual(self.page(plate='ALERT')[1], 0)

    def test_blacklisted_composes_with_multiple_cameras_plate_and_exclusive_time_bounds(self):
        self.blacklist('ALERT1')
        self.blacklist('OTHER2')
        expected = {self.event('ALERT1', camera=camera) for camera in ('entry', 'exit')}
        self.event('ALERT1', camera='remote')
        self.event('ALERT1', at=NOW - 1)
        self.event('ALERT1', at=NOW + 1)
        self.event('OTHER2')
        rows, total, _ = self.page(plate='ALERT', camera='entry,exit', start_ms=NOW, end_ms=NOW + 1)
        self.assertEqual((total, {row['id'] for row in rows}), (2, expected))
        self.assertEqual(self.page(camera='~none')[1], 0)

    def test_pagination_and_export_limits_count_only_blacklisted_matches(self):
        self.blacklist('ALERT1')
        expected = {self.event('ALERT1') for _ in range(3)}
        for _ in range(4):
            self.event('ORDINARY1')
        first, total, page = self.page(size=2)
        last, last_total, last_page = self.page(size=2, page=99)
        self.assertEqual((len(first), total, page, len(last), last_total, last_page), (2, 3, 1, 1, 3, 2))
        self.assertEqual({row['id'] for row in first + last}, expected)
        self.assertIsNone(self.store.export_passages('', '', 2, registration='blacklisted'))
        self.assertEqual({row['id'] for row in self.store.export_passages('', '', 3, registration='blacklisted')}, expected)

    def test_current_blacklist_applies_to_archives_and_takes_priority_over_ignore(self):
        cold = self.event('ALERT1', at=NOW - 100 * DAY)
        self.event('ORDINARY1', at=NOW - 100 * DAY)
        archived = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual((archived['result'], archived['passages']), ('written', 2))
        hot = self.event('ALERT1')
        self.store.save_ignored_entry('ALERT1', 'Synthetic mistaken ignore entry.', True)
        self.blacklist('ALERT1')
        self.assertEqual({row['id'] for row in self.page()[0]}, {hot})
        rows, total, _ = self.page(include_archives=True)
        self.assertEqual((total, {row['id'] for row in rows}), (2, {hot, cold}))
        self.assertTrue(any(row['archived'] for row in rows))
        report = self.store.export_passages('', '', 10, registration='blacklisted', include_archives=True)
        self.assertEqual({row['id'] for row in report}, {hot, cold})
        self.assertTrue(all(row['blacklisted'] and not row['ignored'] for row in report))

    def test_live_search_and_pagination_keep_blacklisted_selection(self):
        self.blacklist('ACTIVE1')
        for _ in range(2):
            self.event('ACTIVE1')
        self.event('ORDINARY1')
        app = make_preview(self.root, 'platelog.example.internal', timezone.utc)
        with patch('platelog.preview.REGISTER_PAGE_SIZE', 1):
            for path in ('/?registration=blacklisted', '/search?registration=blacklisted&range=all'):
                with self.subTest(path=path):
                    status, body = get(app, path)
                    self.assertEqual(status, 200)
                    self.assertIn(b'value="blacklisted" selected>Blacklisted</option>', body)
                    self.assertIn(b'ACTIVE1', body)
                    self.assertNotIn(b'ORDINARY1', body)
            status, body = get(app, '/register/results?registration=blacklisted&page=2')
            self.assertEqual(status, 200)
            self.assertIn(b'data-register-page="2"', body)
            self.assertIn(b'registration=blacklisted', body)
            self.assertIn(b'data-blacklisted="true"', body)
            self.assertIn(b'Site Registered</span>', body)
            self.assertNotIn(b'ORDINARY1', body)

    def test_excel_keeps_blacklisted_filter_label_and_matching_rows_only(self):
        for plate in ('ACTIVE1', 'FORMER1'):
            self.blacklist(plate)
            self.event(plate)
        self.event('ORDINARY1')
        app = make_preview(self.root, 'platelog.example.internal', timezone.utc)
        status, body = get(app, '/register/export?registration=blacklisted&photos=false')
        self.assertEqual(status, 200)
        with ZipFile(BytesIO(body)) as archive:
            summary = archive.read('xl/worksheets/sheet1.xml')
            sheet = ET.fromstring(archive.read('xl/worksheets/sheet2.xml'))
        rows = sheet.findall(f'{NS}sheetData/{NS}row')
        self.assertEqual(len(rows), 3)
        registrations = {row.findall(f'{NS}c')[1].find(f'{NS}is/{NS}t').text for row in rows[1:]}
        self.assertEqual(registrations, {'ACTIVE1', 'FORMER1'})
        self.assertIn(b'Blacklisted', summary)
        self.assertNotIn(b'All vehicles', summary)
