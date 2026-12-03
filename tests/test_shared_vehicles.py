"""Shared vehicles are informational; duplicate source rows remain reviewable by Admin."""
import json
import re
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle
from platelog.import_review import review_content, review_url
from platelog.preview import make_preview
from platelog.registered_refresh import refresh_due_registrations, save_refresh_schedule
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import ImportRejected, parse_plate_import
from test_blacklist import cookie_value
from test_tester import request

CSV = (b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n'
       b'Bob Example,001,SHARED1,Yes\nBill Example,002,SHARED1,Yes\n'
       b'Bob Example,001,SHARED1,Yes\nAlex Example,003,SINGLE1,Yes\n'
       b'Alex Example,003,SINGLE1,Yes\nFormer Example,004,FORMER1,No\n')


def apply(store, data=CSV):
    imported = parse_plate_import(data, 'csv')
    preview = store.registration_import(imported.plates, True, imported=imported)
    return store.registration_import(imported.plates, True, preview['revision'], imported=imported, source='synthetic.csv')


def capture(store, plate, counter=1):
    body = payload(1_800_000_000_000 + counter * 1000, counter, plate, 'new')
    return store.save('entry', parse_event('application/json', json.dumps(body).encode()))['passage_id']


class DuplicateReviewTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)

    def test_review_retains_first_and_repeated_rows_without_counting_people_twice(self):
        result = apply(self.store)
        run, rows, page, pages, count, groups = self.store.registration_duplicate_page(result['import_run'])
        self.assertEqual((page, pages, count, groups), (1, 1, 5, 2))
        self.assertEqual([(r['name'], r['psf'], r['source_row'], r['entry_number'], r['authorised'])
                          for r in rows if r['plate'] == 'SHARED1'],
                         [('Bob Example', '001', 2, 1, 1), ('Bill Example', '002', 3, 1, 1), ('Bob Example', '001', 4, 1, 1)])
        self.assertEqual(run['summary']['import_report']['duplicate_plates'], 2)
        self.assertEqual(run['summary']['import_report']['duplicates'], 3)
        detail = self.store.detail(capture(self.store, 'SHARED1'))
        self.assertTrue(detail['shared_vehicle'])
        self.assertEqual(len(detail['cardholders']), 2)
        self.assertEqual(detail['site_status'], 'registered')
        self.assertFalse(detail['registration_conflict'])
        self.assertFalse(self.store.detail(capture(self.store, 'SINGLE1', 2))['shared_vehicle'])

    def test_same_person_yes_no_keeps_conflict_separate_from_sharing(self):
        apply(self.store, b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nSame Person,001,SAME1,Yes\nSame Person,001,SAME1,No\n')
        row = self.store.detail(capture(self.store, 'SAME1'))
        self.assertEqual(row['site_status'], 'registered')
        self.assertTrue(row['registration_conflict'])
        self.assertFalse(row['shared_vehicle'])
        self.assertEqual(row['cardholder_name'], 'Same Person')
        self.assertEqual(row['psf_number'], '001')

    def test_normalisation_and_repeats_within_one_source_row_are_reviewable(self):
        result = apply(self.store, b'Vehicle,Cardholder Authorised\n" aBc 123 , ABC123",Yes\n')
        rows = self.store.registration_duplicate_page(result['import_run'])[1]
        self.assertEqual([(r['plate'], r['source_row'], r['entry_number']) for r in rows],
                         [('ABC123', 2, 1), ('ABC123', 2, 2)])
        self.assertFalse(self.store.detail(capture(self.store, 'ABC123'))['shared_vehicle'])
        simple = apply(self.store, b'Plate\nABC-123\nabc123\n')
        rows = self.store.registration_duplicate_page(simple['import_run'])[1]
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]['authorised'])
        self.assertIn('Not provided', review_content(self.store, simple['import_run'], 1, timezone.utc, 'duplicates'))

    def test_large_single_group_paginates_and_survives_restart_and_new_import(self):
        result = apply(self.store, ('Plate\n' + 'REPEAT1\n' * 251).encode())
        run_id = result['import_run']
        first = self.store.registration_duplicate_page(run_id)
        last = self.store.registration_duplicate_page(run_id, 999)
        bounded = self.store.registration_duplicate_page(run_id, 1, 1000)
        self.assertEqual((len(first[1]), first[2:]), (50, (1, 6, 251, 1)))
        self.assertEqual((len(last[1]), last[2:]), (1, (6, 6, 251, 1)))
        self.assertEqual(len(bounded[1]), 100)
        self.assertEqual((first[1][0]['source_row'], last[1][-1]['source_row']), (2, 252))
        apply(self.store, b'Plate\nNEW1\n')
        reopened = Store(self.data)
        self.assertEqual(reopened.registration_duplicate_page(run_id)[4], 251)
        html = review_content(reopened, run_id, 1, timezone.utc, 'duplicates')
        self.assertIn('view=duplicates', html)
        self.assertIn('Page 1 of 6', html)
        self.assertIn(review_url(run_id, 2, 'duplicates').replace('&', '&amp;'), html)

    def test_duplicates_in_rejected_and_scheduled_imports_preserve_review(self):
        apply(self.store)
        with self.assertRaises(ImportRejected) as failed:
            parse_plate_import(b'Vehicle,Cardholder Authorised\nA1,Yes\nA1,No\nNEXT1,Maybe\n', 'csv')
        run_id = self.store.record_registration_failure('bad.csv', 'replace', str(failed.exception), failed.exception.imported)
        self.assertEqual(self.store.registration_duplicate_page(run_id)[4], 2)
        self.assertEqual(self.store.directory_counts()['total'], 3)
        self.assertIn('Failed. The vehicle directory was kept.', review_content(self.store, run_id, 1, timezone.utc, 'duplicates'))
        source = self.data / 'scheduled.csv'
        source.write_bytes(CSV)
        midnight = datetime(2026, 12, 4, tzinfo=timezone.utc)
        save_refresh_schedule(self.store, True, str(source), '01:15', now=midnight)
        refresh_due_registrations(self.store, timezone.utc, midnight + timedelta(hours=1, minutes=15))
        latest = self.store.registration_import_history()[0]
        self.assertEqual(latest['kind'], 'scheduled')
        self.assertEqual(self.store.registration_duplicate_page(latest['id'])[4], 5)

    def test_retention_cascades_duplicate_rows_and_keeps_directory(self):
        with patch('platelog.store.IMPORT_HISTORY_LIMIT', 3):
            old = apply(self.store)
            for _ in range(3):
                apply(self.store, b'Plate\nKEEP1\n')
        with self.assertRaises(LookupError):
            self.store.registration_duplicate_page(old['import_run'])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM registration_import_duplicates').fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(self.store.registered_count(), 1)

    def test_additive_migration_and_legacy_run_do_not_invent_details(self):
        result = apply(self.store)
        with closing(self.store.connect()) as db, db:
            before = [tuple(r) for r in db.execute('SELECT * FROM vehicle_directory ORDER BY plate_key')]
            db.execute('DROP TABLE registration_import_duplicates')
            row = db.execute('SELECT summary FROM registration_import_runs WHERE id=?', (result['import_run'],)).fetchone()
            summary = json.loads(row[0])
            summary['import_report'].pop('duplicate_details_available')
            db.execute('UPDATE registration_import_runs SET summary=? WHERE id=?', (json.dumps(summary), result['import_run']))
        reopened = Store(self.data)
        with closing(reopened.connect()) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM vehicle_directory ORDER BY plate_key')], before)
        self.assertIn('were not recorded for this import', review_content(reopened, result['import_run'], 1, timezone.utc, 'duplicates'))
        clean = apply(reopened, b'Plate\nKEEP1\n')
        self.assertIn('No duplicate registrations were found', review_content(reopened, clean['import_run'], 1, timezone.utc, 'duplicates'))

    def test_untrusted_import_values_are_escaped_and_support_bundle_excludes_people(self):
        data = b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n<img src=x onerror=alert(1)>,PRIVATE_PSF_001,PRIVATE9,Yes\nOther Private Name,PRIVATE_PSF_002,PRIVATE9,No\n'
        result = apply(self.store, data)
        html = review_content(self.store, result['import_run'], 1, timezone.utc, 'duplicates')
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x', html)
        for days in ('1', '2', '3', 'all'):
            with ZipFile(BytesIO(build_support_bundle(self.data, days))) as archive:
                text = b'\n'.join(archive.read(name) for name in archive.namelist())
            for private in (b'PRIVATE9', b'Other Private Name', b'PRIVATE_PSF_001', b'PRIVATE_PSF_002'):
                self.assertNotIn(private, text)


class SharedVehicleUITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.result = apply(self.store)
        self.identity = capture(self.store, 'SHARED1')
        self.password = 'Synthetic shared vehicle administrator!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.app = make_preview(self.data, 'platelog.example.internal', persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)

    async def test_duplicate_review_requires_admin_and_keeps_the_selected_run(self):
        url = review_url(self.result['import_run'], view='duplicates')
        self.assertEqual((await request(self.app, 'GET', url))[0], 303)
        self.store.set_register_access(True, password_verifier('Synthetic shared staff password!'))
        _, headers, _ = await request(self.app, 'POST', '/login', fields={'password': 'Synthetic shared staff password!'})
        self.assertEqual((await request(self.app, 'GET', url, cookie=cookie_value(headers)))[0], 303)
        status, _, body = await request(self.app, 'GET', url, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Duplicate registrations', body)
        self.assertIn(b'Bob Example', body)
        self.assertIn(b'Bill Example', body)
        self.assertIn(b'Cardholder Authorised', body)
        self.assertIn(b'name="view" value="duplicates"', body)
        self.assertIn(review_url(self.result['import_run']).replace('&', '&amp;').encode(), body)
        self.assertEqual((await request(self.app, 'GET', url + '&view=bogus', cookie=self.cookie))[0], 422)

    async def test_shared_name_link_is_used_for_live_rows_and_full_details_and_exports_remain(self):
        for url in ('/', '/register/results?registration=registered'):
            status, _, body = await request(self.app, 'GET', url, cookie=self.cookie)
            self.assertEqual(status, 200)
            name = re.search(rb'<td data-column="name">(.*?)</td>', body, re.S).group(1)
            self.assertIn(b'Shared vehicle', name)
            self.assertNotIn(b'Bob Example', name)
            self.assertNotIn(b'Bill Example', name)
            self.assertIn(f'/passages/{self.identity}'.encode(), name)
        status, _, detail = await request(self.app, 'GET', f'/passages/{self.identity}', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Bob Example', detail)
        self.assertIn(b'Bill Example', detail)
        row = self.store.export_passages('', '', 50)[0]
        self.assertEqual(row['cardholder_name'], 'Bob Example; Bill Example')
        self.assertEqual(row['psf_number'], '001; 002')
        status, _, report = await request(self.app, 'GET', '/register/export?photos=false', cookie=self.cookie)
        self.assertEqual(status, 200)
        with ZipFile(BytesIO(report)) as archive:
            xml = b'\n'.join(archive.read(name) for name in archive.namelist() if name.endswith('.xml'))
        self.assertIn(b'Bob Example; Bill Example', xml)
        self.assertIn(b'001; 002', xml)
