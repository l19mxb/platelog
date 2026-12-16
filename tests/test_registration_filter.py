"""Current site-list filtering must agree across rows, pagination and reports."""
import asyncio
import json
import tempfile
import unittest
from datetime import timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from platelog.axis import parse_event
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store

NOW = 1_800_000_000_000
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def get(app, url):
    async def call():
        parsed = urlsplit(url)
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'},
                 'http_version': '1.1', 'method': 'GET', 'scheme': 'https',
                 'path': parsed.path, 'raw_path': parsed.path.encode(),
                 'query_string': parsed.query.encode(), 'root_path': '',
                 'headers': [(b'host', b'platelog.example.internal')],
                 'client': ('127.0.0.1', 1234), 'server': ('127.0.0.1', 443)}
        messages = []
        finished = asyncio.Event()
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': b'', 'more_body': False}
            await finished.wait()
            return {'type': 'http.disconnect'}

        async def send(message):
            messages.append(message)
            if message['type'] == 'http.response.body' and not message.get('more_body'):
                finished.set()

        await asyncio.wait_for(app(scope, receive, send), 10)
        status = next(item['status'] for item in messages if item['type'] == 'http.response.start')
        return status, b''.join(item.get('body', b'') for item in messages if item['type'] == 'http.response.body')
    return asyncio.run(call())


class RegistrationFilterTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.sequence = 0

    def register(self, *plates):
        values = {plate.lower(): plate for plate in plates}
        review = self.store.registration_import(values, True)
        self.store.registration_import(values, True, review['revision'])

    def event(self, plate, *, camera='entry', at=None, track=None, state='new'):
        self.sequence += 1
        body = payload(NOW + self.sequence if at is None else at, self.sequence, plate, state)
        body['carID'] = track or str(self.sequence)
        return self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))['passage_id']

    def page(self, registration, **filters):
        return self.store.passage_page(filters.pop('plate', ''), filters.pop('camera', ''),
                                       filters.pop('page', 1), filters.pop('size', 50),
                                       registration=registration, **filters)

    def test_current_list_changes_reclassify_filters_without_rewriting_history(self):
        self.register('KNOWN01')
        prior = self.event('KNOWN01')
        added = self.event('NEW02')
        self.register('NEW02')
        known, total, _ = self.page('registered')
        unknown, _, _ = self.page('unregistered')
        self.assertEqual((total, [row['id'] for row in known]), (1, [added]))
        self.assertEqual([row['id'] for row in unknown], [prior])
        self.assertFalse(known[0]['registered_at_read'])
        self.assertTrue(unknown[0]['registered_at_read'])
        self.assertTrue(known[0]['registered'])
        self.assertFalse(unknown[0]['registered'])

    def test_latest_ocr_controls_status_while_earlier_plate_remains_searchable(self):
        self.register('KNOWN01')
        passage = self.event('KNOWN01', track='correction')
        self.event('UNKNOWN02', track='correction', state='update')
        self.assertEqual(self.page('registered', plate='KNOWN')[1], 0)
        rows, _, _ = self.page('unregistered', plate='KNOWN')
        self.assertEqual([(row['id'], row['plate']) for row in rows], [(passage, 'UNKNOWN02')])

    def test_registration_filter_composes_with_plate_camera_and_time(self):
        self.register('SITE01')
        expected = self.event('SITE01', camera='entry', at=NOW)
        self.event('SITE01', camera='exit', at=NOW)
        self.event('SITE01', camera='entry', at=NOW - 1000)
        self.event('OTHER02', camera='entry', at=NOW)
        rows, total, _ = self.page('registered', plate='SITE', camera='entry', start_ms=NOW, end_ms=NOW + 1)
        self.assertEqual((total, [row['id'] for row in rows]), (1, [expected]))

    def test_pagination_counts_and_export_limits_are_applied_after_status_filter(self):
        self.register('KNOWN01')
        for index in range(8):
            self.event('KNOWN01' if index % 3 == 0 else 'UNKNOWN02')
        rows, total, page = self.page('registered', page=99, size=2)
        self.assertEqual((len(rows), total, page), (1, 3, 2))
        self.assertTrue(all(row['registered'] for row in rows))
        self.assertIsNone(self.store.export_passages('', '', 2, registration='registered'))
        report = self.store.export_passages('', '', 5, registration='unregistered')
        self.assertEqual(len(report), 5)
        self.assertTrue(all(row['plate'] == 'UNKNOWN02' for row in report))

    def test_empty_list_and_invalid_filter_do_not_bypass_status_selection(self):
        self.event('UNKNOWN02')
        self.assertEqual(self.page('registered')[1], 0)
        self.assertEqual(self.page('unregistered')[1], 1)
        with self.assertRaises(ValueError):
            self.page("registered' OR 1=1")
        app = make_preview(self.data, 'platelog.example.internal', timezone.utc)
        for route in ('/', '/register/results', '/register/export'):
            with self.subTest(route=route):
                status, body = get(app, route + '?registration=invalid')
                self.assertEqual(status, 400)
                self.assertIn(b'Choose All vehicles', body)

    def test_http_rows_page_links_and_excel_keep_the_selected_site_status(self):
        self.register('KNOWN01')
        for plate in ('KNOWN01', 'UNKNOWN02', 'KNOWN01'):
            self.event(plate)
        app = make_preview(self.data, 'platelog.example.internal', timezone.utc)
        with patch('platelog.preview.REGISTER_PAGE_SIZE', 1):
            status, page = get(app, '/?registration=registered')
            self.assertEqual(status, 200)
            self.assertIn(b'value="registered" selected', page)
            self.assertRegex(page, rb'<th\b[^>]*>Vehicle Registration\s*<span class="help-wrap">')
            self.assertIn(b'aria-label="Help: Vehicle Registration" aria-describedby="help-log-registration"', page)
            status, rows = get(app, '/register/results?registration=registered&page=2')
            self.assertEqual(status, 200)
            self.assertIn(b'data-register-page="2"', rows)
            self.assertIn(b'registration=registered', rows)
            self.assertIn(b'data-registered="true"', rows)
            self.assertNotIn(b'data-registered="false"', rows)
            self.assertIn(b'Site Registered</span>', rows)
        status, body = get(app, '/register/export?registration=unregistered&photos=false')
        self.assertEqual(status, 200)
        with ZipFile(BytesIO(body)) as archive:
            summary = archive.read('xl/worksheets/sheet1.xml')
            report = ET.fromstring(archive.read('xl/worksheets/sheet2.xml'))
        rows = report.findall(f'{NS}sheetData/{NS}row')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].findall(f'{NS}c')[1].find(f'{NS}is/{NS}t').text, 'Vehicle Registration')
        self.assertEqual(rows[1].findall(f'{NS}c')[1].find(f'{NS}is/{NS}t').text, 'UNKNOWN02')
        self.assertIn(b'Site Unregistered', summary)
