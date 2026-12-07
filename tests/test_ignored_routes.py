"""Ignore administration, retained-evidence access and timestamped Excel reports."""
import base64
import json
import re
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from PIL import Image

from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle
from platelog.ignored import ADMIN_URL
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

NOW = 1_800_000_000_000
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
ZONE = ZoneInfo('Australia/Sydney')


def sheet_rows(data, sheet='sheet2.xml'):
    with ZipFile(BytesIO(data)) as archive:
        root = ET.fromstring(archive.read('xl/worksheets/' + sheet))
    result = []
    for row in root.find(NS + 'sheetData'):
        values = []
        for cell in row.findall(NS + 'c'):
            value = cell.find(NS + 'is/' + NS + 't') if cell.get('t') == 'inlineStr' else cell.find(NS + 'v')
            values.append(value.text or '' if value is not None else '')
        result.append(values)
    return result


def report_rows(data):
    values = sheet_rows(data)
    return values[0], [dict(zip(values[0], row)) for row in values[1:]]


def time_text(value, zone=ZONE):
    return datetime.fromtimestamp(value / 1000, zone).isoformat(timespec='seconds')


class IgnoredRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.password = 'Synthetic Ignore administrator password!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.store.save_camera('entry', 'none', '', '')
        self.app = make_preview(self.data, 'platelog.example.internal', ZONE,
                                persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, page = await request(self.app, 'GET', ADMIN_URL, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode()
        stream = BytesIO()
        Image.new('RGB', (24, 16), 'navy').save(stream, format='JPEG')
        self.photo = stream.getvalue()

    async def call(self, url, *, cookie=''):
        with patch('platelog.preview.time.time_ns', return_value=NOW * 1_000_000):
            return await request(self.app, 'GET', url, cookie=cookie)

    async def post(self, **fields):
        return await request(self.app, 'POST', '/admin/ignored',
                             fields={'csrf': self.csrf, **fields}, cookie=self.cookie)

    async def post_origin(self, origin, **fields):
        async def changed_origin(scope, receive, send):
            scope = dict(scope)
            scope['headers'] = [(name, value) for name, value in scope['headers'] if name != b'origin']
            if origin is not None:
                scope['headers'].append((b'origin', origin.encode()))
            await self.app(scope, receive, send)
        return await request(changed_origin, 'POST', '/admin/ignored',
                             fields={'csrf': self.csrf, **fields}, cookie=self.cookie)

    async def staff_cookie(self):
        password = 'Synthetic Ignore staff password!'
        self.store.set_register_access(True, password_verifier(password))
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'password': password})
        self.assertEqual(status, 303)
        return cookie_value(headers)

    def capture(self, plate, counter, *, at=None, received=None, state='new', track=None, photo=False):
        at = NOW - 1000 if at is None else at
        received = NOW if received is None else received
        body = payload(at, counter, plate, state)
        body['carID'] = track or 'ignore-route-' + str(counter)
        if photo:
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(self.photo).decode()}]
        with patch('platelog.store.time.time_ns', return_value=received * 1_000_000):
            return self.store.save('entry', parse_event('application/json', json.dumps(body).encode()))

    async def add(self, plate='IGNORE1', reason='Synthetic Ignore reason.'):
        status, _, _ = await self.post(action='save', plate=plate, reason=reason, enabled='yes')
        self.assertEqual(status, 303)
        return next(row for row in self.store.ignored_entries() if row['plate'] == plate)

    async def test_admin_crud_requires_admin_csrf_and_same_origin(self):
        fields = {'csrf': self.csrf, 'plate': 'IGNORE1', 'reason': 'Private Ignore reason.', 'enabled': 'yes'}
        staff = await self.staff_cookie()
        for action in ('save', 'enable', 'disable', 'remove'):
            for cookie in ('', staff):
                status, _, _ = await request(self.app, 'POST', '/admin/ignored',
                                             fields={**fields, 'action': action}, cookie=cookie)
                self.assertEqual(status, 403)
        self.assertEqual((await self.post(action='save', plate='IGNORE1', csrf='wrong'))[0], 403)
        for origin in (None, 'https://untrusted.example'):
            self.assertEqual((await self.post_origin(origin, action='save', plate='IGNORE1'))[0], 403)
        self.assertEqual(self.store.ignored_entries(), [])
        await self.add(reason='PRIVATE_IGNORE_ADMIN_REASON')
        _, _, page = await self.call(ADMIN_URL, cookie=staff)
        self.assertNotIn(b'PRIVATE_IGNORE_ADMIN_REASON', page)

    async def test_add_validation_normalisation_and_limit_do_not_partially_write(self):
        status, _, _ = await self.post(action='save', plate=' \uff41\uff42\uff43 \uff11\uff12\uff13 ', reason=' Normalised. ', enabled='yes')
        self.assertEqual(status, 303)
        self.assertEqual(self.store.ignored_entries()[0]['plate'], 'ABC123')
        for plate in ('', 'ABC/123', 'X' * 33, "x'; DROP TABLE passages;--", 'ABC123'):
            self.assertEqual((await self.post(action='save', plate=plate, enabled='yes'))[0], 400)
        for reason in ('x' * 241, 'bad\x00reason'):
            self.assertEqual((await self.post(action='save', plate='NEXT2', reason=reason, enabled='yes'))[0], 400)
        self.assertEqual((await self.post(action='save', plate='NEXT2', enabled='true'))[0], 400)
        with patch('platelog.store.IGNORED_LIMIT', 1):
            self.assertEqual((await self.post(action='save', plate='NEXT2', enabled='yes'))[0], 400)
        self.assertEqual(len(self.store.ignored_entries()), 1)

    async def test_edit_stale_revision_xss_and_enable_disable(self):
        entry = await self.add()
        reason = '<img src=x onerror=alert(1)>\nSynthetic review note.'
        status, _, _ = await self.post(action='save', id=entry['id'], revision=entry['revision'],
                                      plate='IGNORE1', reason=reason, enabled='yes')
        self.assertEqual(status, 303)
        status, _, stale = await self.post(action='save', id=entry['id'], revision=entry['revision'],
                                          plate='IGNORE1', reason='Keep this stale draft.', enabled='yes')
        self.assertEqual(status, 409)
        self.assertIn(b'Keep this stale draft.', stale)
        self.assertEqual(self.store.ignored_entries()[0]['reason'], reason)
        status, _, page = await self.call(ADMIN_URL, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(b'<img src=x onerror', page)
        self.assertIn(b'&lt;img src=x onerror=alert(1)&gt;', page)
        current = self.store.ignored_entries()[0]
        for action, enabled in (('disable', False), ('enable', True)):
            self.assertEqual((await self.post(action=action, id=current['id'], revision=current['revision']))[0], 303)
            current = self.store.ignored_entries()[0]
            self.assertEqual(bool(current['enabled']), enabled)
            self.assertEqual(current['reason'], reason)
        self.assertEqual((await self.call(ADMIN_URL + '&ignored_entry=' + 'f' * 32, cookie=self.cookie))[0], 404)

    async def test_remove_needs_confirmation_and_current_revision(self):
        entry = await self.add()
        fields = {'action': 'remove', 'id': entry['id'], 'revision': entry['revision']}
        self.assertEqual((await self.post(**fields))[0], 400)
        self.assertEqual(len(self.store.ignored_entries()), 1)
        await self.post(action='save', id=entry['id'], revision=entry['revision'],
                        plate='IGNORE1', reason='Changed before removal.', enabled='yes')
        self.assertEqual((await self.post(**fields, confirm='yes'))[0], 409)
        fields['revision'] = self.store.ignored_entries()[0]['revision']
        self.assertEqual((await self.post(**fields, confirm='yes'))[0], 303)
        self.assertEqual(self.store.ignored_entries(), [])

    async def test_operator_cannot_open_retained_ignored_evidence_but_admin_can(self):
        saved = self.capture('IGNORE1', 1, photo=True)
        image_id = self.store.detail(saved['passage_id'])['photo_id']
        await self.add()
        staff = await self.staff_cookie()
        for path in ('/passages/' + saved['passage_id'], '/images/' + image_id):
            self.assertEqual((await self.call(path, cookie=staff))[0], 404)
            status, headers, body = await self.call(path, cookie=self.cookie)
            self.assertEqual(status, 200)
            self.assertEqual(headers[b'cache-control'], b'no-store')
            if path.startswith('/passages/'):
                self.assertIn(b'Ignored read', body)
                self.assertIn(b'Synthetic Ignore reason.', body)
            else:
                self.assertEqual(body, self.photo)
        _, _, page = await self.call('/register/results?include_ignored=true', cookie=staff)
        self.assertNotIn(b'IGNORE1', page)
        self.store.save_blacklist_entry('IGNORE1', 'Synthetic blacklist priority.', True)
        for path in ('/passages/' + saved['passage_id'], '/images/' + image_id):
            self.assertEqual((await self.call(path, cookie=staff))[0], 200)
        self.assertIn(b'IGNORE1', (await self.call('/register/results', cookie=staff))[2])

    async def test_staff_excel_default_excludes_ignored_and_explicit_option_includes_it(self):
        self.capture('VISIBLE1', 1, at=NOW - 2000, received=NOW - 1000)
        self.capture('IGNORE1', 2, at=NOW - 1000, received=NOW)
        await self.add(reason='PRIVATE_IGNORE_EXPORT_REASON')
        staff = await self.staff_cookie()
        for suffix in ('', '?include_ignored=false'):
            status, headers, data = await self.call('/register/export' + suffix, cookie=staff)
            self.assertEqual(status, 200)
            self.assertEqual(headers[b'cache-control'], b'no-store')
            _, records = report_rows(data)
            self.assertEqual([row['Vehicle Registration'] for row in records], ['VISIBLE1'])
            self.assertEqual(dict(row for row in sheet_rows(data, 'sheet1.xml') if len(row) == 2)['Ignored reads'], 'Excluded')
            with ZipFile(BytesIO(data)) as archive:
                self.assertNotIn(b'PRIVATE_IGNORE_EXPORT_REASON', b'\n'.join(archive.read(name) for name in archive.namelist()))
        status, _, data = await self.call('/register/export?include_ignored=true', cookie=staff)
        self.assertEqual(status, 200)
        headings, records = report_rows(data)
        self.assertIn('Ignored', headings)
        self.assertIn('Ignore reason', headings)
        by_plate = {row['Vehicle Registration']: row for row in records}
        self.assertEqual(set(by_plate), {'VISIBLE1', 'IGNORE1'})
        self.assertEqual(by_plate['IGNORE1']['Ignored'], 'Yes')
        self.assertEqual(by_plate['IGNORE1']['Ignore reason'], 'PRIVATE_IGNORE_EXPORT_REASON')
        self.assertEqual(by_plate['VISIBLE1']['Ignored'], 'No')
        self.assertEqual(dict(row for row in sheet_rows(data, 'sheet1.xml') if len(row) == 2)['Ignored reads'], 'Included')
        self.assertEqual((await self.call('/register/export?include_ignored=true'))[0], 401)

    async def test_included_ignored_photos_split_and_obey_whole_selection_limit(self):
        self.capture('VISIBLE1', 1, at=NOW - 2000, photo=True)
        self.capture('IGNORE1', 2, at=NOW - 1000, photo=True)
        await self.add()
        staff = await self.staff_cookie()
        with patch('platelog.preview.PHOTO_LIMIT', 1):
            status, headers, data = await self.call('/register/export?photos=true&include_ignored=true', cookie=staff)
        self.assertEqual(status, 200)
        self.assertTrue(headers[b'content-type'].startswith(b'application/zip'))
        records = []
        with ZipFile(BytesIO(data)) as archive:
            books = [name for name in archive.namelist() if name.endswith('.xlsx')]
            self.assertEqual(len(books), 2)
            for name in books:
                book = archive.read(name)
                records.extend(report_rows(book)[1])
                with ZipFile(BytesIO(book)) as xlsx:
                    self.assertEqual(sum(path.startswith('xl/media/') for path in xlsx.namelist()), 1)
        self.assertEqual([row['Vehicle Registration'] for row in records], ['IGNORE1', 'VISIBLE1'])
        with patch('platelog.preview.REPORT_LIMIT', 1):
            self.assertEqual((await self.call('/register/export', cookie=staff))[0], 200)
            status, _, data = await self.call('/register/export?include_ignored=true', cookie=staff)
            self.assertEqual(status, 400)
            self.assertFalse(data.startswith(b'PK'))
        with patch('platelog.preview.PHOTO_BUDGET', 1):
            status, _, data = await self.call('/register/export?photos=true&include_ignored=true', cookie=staff)
        self.assertEqual(status, 400)
        self.assertIn(b'include_ignored=true', data)

    async def test_first_stored_receipt_survives_clock_rollback_and_late_capture(self):
        first_receipt = NOW + 5891
        saved = self.capture('TIMING1', 2, state='update', track='timing-track', at=NOW - 1001, received=first_receipt)
        late_new = self.capture('TIMING1', 1, state='new', track='timing-track', at=NOW - 2127, received=NOW + 3000)
        closed = self.capture('TIMING1', 4, state='lost', track='timing-track', at=NOW - 2127, received=NOW + 7000)
        corrected = self.capture('TIMING1', 3, state='update', track='timing-track', at=NOW - 500, received=NOW - 5555)
        self.assertEqual({saved['passage_id'], late_new['passage_id'], closed['passage_id'], corrected['passage_id']}, {saved['passage_id']})
        detail = self.store.detail(saved['passage_id'])
        self.assertEqual(detail['server_received_ms'], first_receipt)
        self.assertEqual(detail['capture_ms'], NOW - 2127)
        with closing(self.store.connect()) as db:
            stored = db.execute('SELECT capture_ms,received_ms FROM packets WHERE passage_id=? ORDER BY rowid',
                                (saved['passage_id'],)).fetchall()
        self.assertEqual([row['received_ms'] for row in stored], [first_receipt, NOW + 3000, NOW + 7000, NOW - 5555])
        status, _, data = await self.call('/register/export')
        self.assertEqual(status, 200)
        _, records = report_rows(data)
        record = records[0]
        self.assertEqual(record['Device capture time'], time_text(NOW - 2127))
        self.assertEqual(record['Server received time'], time_text(first_receipt))
        for key in ('Device capture time', 'Server received time'):
            self.assertRegex(record[key], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$')
        _, _, page = await self.call('/register/results')
        self.assertIn(b'Capture date', page)
        self.assertIn(b'Capture time', page)
        self.assertIn(('datetime="' + time_text(NOW - 2127) + '"').encode(), page)
        self.assertIn(('>' + datetime.fromtimestamp((NOW - 2127) / 1000, ZONE).strftime('%H:%M:%S') + '</time>').encode(), page)
        _, _, page = await self.call('/passages/' + saved['passage_id'])
        self.assertIn(b'Server received time (UTC)', page)
        self.assertIn(time_text(first_receipt, timezone.utc).replace('T', ' ').encode(), page)

    async def test_excel_records_each_timestamp_offset_across_daylight_saving(self):
        captures = {}
        for counter, (plate, month) in enumerate((('SUMMER1', 1), ('WINTER1', 7)), 1):
            captured = int(datetime(2026, month, 1, tzinfo=timezone.utc).timestamp() * 1000) + 789
            captures[plate] = (captured, captured + 2222)
            self.capture(plate, counter, at=captured, received=captured + 2222)
        status, _, data = await self.call('/register/export')
        self.assertEqual(status, 200)
        _, records = report_rows(data)
        for record in records:
            captured, received = captures[record['Vehicle Registration']]
            self.assertEqual(record['Device capture time'], time_text(captured))
            self.assertEqual(record['Server received time'], time_text(received))
        by_plate = {row['Vehicle Registration']: row for row in records}
        self.assertTrue(by_plate['SUMMER1']['Device capture time'].endswith('+11:00'))
        self.assertTrue(by_plate['WINTER1']['Device capture time'].endswith('+10:00'))
        with closing(self.store.connect()) as db:
            saved = {row['plate']: (row['capture_ms'], row['received_ms'])
                     for row in db.execute('SELECT plate,capture_ms,received_ms FROM packets')}
        self.assertEqual(saved, captures)

    async def test_diagnostics_include_ignore_counts_and_safe_outcome_but_no_private_values(self):
        await self.add('PRIVATE9', 'CONFIDENTIAL_IGNORE_REASON')
        with ZipFile(BytesIO(build_support_bundle(self.data, 'all'))) as archive:
            combined = b'\n'.join(archive.read(name) for name in archive.namelist())
        self.assertIn(b'ignored_plates', combined)
        self.assertIn(b'ignore.settings_changed', combined)
        self.assertNotIn(b'PRIVATE9', combined)
        self.assertNotIn(b'CONFIDENTIAL_IGNORE_REASON', combined)


if __name__ == '__main__':
    unittest.main()
