import asyncio
import base64
import io
import json
import os
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile

from fastapi import FastAPI

from platelog.alarms import parse_rule
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.diagnostics import build_support_bundle
from platelog.preview import admin_routes, camera_form, camera_table
from platelog.receiver import camera_can_post
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import CONNECTION_FILE, SENDER_FILES, TESTER_CAMERA, VEHICLE_IMAGES, build_tester_bundle, tester_credentials, tester_uri

APP = Path(__file__).resolve().parents[1]
EXAMPLES = APP / 'examples'
if not EXAMPLES.is_dir():
    EXAMPLES = APP.parent / 'examples'


class TesterCameraTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name)
        self.store = Store(self.data)

    def test_camera_is_permanent_enabled_and_not_reconfigurable(self):
        self.assertEqual([row['id'] for row in self.store.cameras()], [TESTER_CAMERA])
        for mode in ('disabled', 'none', 'basic'):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'built-in'):
                self.store.save_camera(TESTER_CAMERA, mode, 'different', 'different')
        with closing(self.store.connect()) as db, db:
            db.execute('DELETE FROM camera_settings WHERE id=?', (TESTER_CAMERA,))
        self.assertEqual(Store(self.data).camera(TESTER_CAMERA)['mode'], 'basic')
        self.assertEqual(len(self.store.cameras()), 1)

    def test_pairing_survives_restart_is_site_specific_and_authenticates_only_tester(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            credentials = list(pool.map(lambda _: tester_credentials(self.data), range(3)))
        self.assertTrue(all(item == credentials[0] for item in credentials))
        config = credentials[0]
        self.assertEqual(tester_credentials(Store(self.data).database.parent), config)
        other = self.data / 'other-site'
        other.mkdir()
        self.assertNotEqual(tester_credentials(other)['password'], config['password'])
        header = 'Basic ' + base64.b64encode(f'{config["username"]}:{config["password"]}'.encode()).decode()
        self.assertTrue(camera_can_post(self.store, TESTER_CAMERA, header))
        self.assertFalse(camera_can_post(self.store, TESTER_CAMERA, ''))
        self.assertFalse(camera_can_post(self.store, TESTER_CAMERA, 'Basic YTpi'))
        self.store.save_camera('entry', 'basic', 'entry', password_verifier('Another synthetic password!'))
        self.assertFalse(camera_can_post(self.store, 'entry', header))
        if os.name != 'nt':
            self.assertEqual((self.data / 'tester-credentials.json').stat().st_mode & 0o777, 0o600)

    def test_tester_pass_is_stored_normally_without_alarm_delivery(self):
        saved = self.store.save(TESTER_CAMERA, parse_event('application/json', json.dumps(payload(1_800_000_000_000, 1, 'TEST123', 'new')).encode()))
        self.assertEqual(self.store.detail(saved['passage_id'])['camera'], TESTER_CAMERA)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_runs').fetchone()[0], 0)
        self.assertIsNone(self.store.claim_alarm(1_800_000_010_000))

    def test_bundle_has_exact_sender_assets_and_only_the_tester_credential(self):
        uri = tester_uri('platelog.example.internal', 8766)
        first = build_tester_bundle(self.data, uri)
        with ZipFile(io.BytesIO(first)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertTrue(set(SENDER_FILES) <= set(archive.namelist()))
            config = json.loads(archive.read(CONNECTION_FILE))
            self.assertEqual(config['uri'], uri)
            self.assertEqual(config['camera_id'], TESTER_CAMERA)
            self.assertEqual(config['password'], tester_credentials(self.data)['password'])
            self.assertNotIn('verifier', config)
            for name in SENDER_FILES:
                self.assertEqual(archive.read(name), (EXAMPLES / name).read_bytes())
        for uri in ('http://example.internal/api/axis/platelog-tester/events',
                    'https://example.internal/api/axis/entry/events',
                    'https://user:pass@example.internal/api/axis/platelog-tester/events'):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                build_tester_bundle(self.data, uri)

    def test_registration_sample_uses_imported_list_and_not_passage_history(self):
        self.store.save(TESTER_CAMERA, parse_event('application/json', json.dumps(payload(1_800_000_000_000, 1, 'LOGONLY', 'new')).encode()))
        self.assertEqual(self.store.tester_registration_sample(), {'total': 0, 'plates': []})
        with ZipFile(io.BytesIO(build_tester_bundle(self.data, tester_uri('platelog.example.internal', 8766),
                     registration_sample=self.store.tester_registration_sample()))) as archive:
            self.assertEqual(json.loads(archive.read(CONNECTION_FILE))['registered_sample'], {'total': 0, 'plates': []})
        self.assertEqual(self.store.registered_count(), 0)

    def test_registration_sample_is_bounded_and_follows_list_replacement(self):
        plates = {f'known{i:03}': f'KNOWN{i:03}' for i in range(150)}
        review = self.store.registration_import(plates, True)
        self.store.registration_import(plates, True, review['revision'])
        sample = self.store.tester_registration_sample()
        self.assertEqual((sample['total'], len(sample['plates']), len(set(sample['plates']))), (150, 100, 100))
        self.assertTrue(set(sample['plates']) <= set(plates.values()))
        review = self.store.registration_import({'fresh9': 'FRESH9'}, True)
        self.store.registration_import({'fresh9': 'FRESH9'}, True, review['revision'])
        self.assertEqual(self.store.tester_registration_sample(), {'total': 1, 'plates': ['FRESH9']})

    def test_bundle_refuses_invalid_or_fabricated_registration_sample(self):
        for sample in ({'total': 0, 'plates': ['KNOWN1']}, {'total': 1, 'plates': ['bad<script>']},
                       {'total': 2, 'plates': ['KNOWN1', 'KNOWN1']}, {'total': '2', 'plates': []},
                       {'total': 101, 'plates': [f'KNOWN{i}' for i in range(101)]}):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                build_tester_bundle(self.data, tester_uri('platelog.example.internal', 8766), registration_sample=sample)

    def test_credentials_are_not_in_diagnostics_and_corruption_does_not_rotate_them(self):
        config = tester_credentials(self.data)
        with ZipFile(io.BytesIO(build_support_bundle(self.data, 'all'))) as archive:
            combined = b'\n'.join(archive.read(name) for name in archive.namelist())
            self.assertNotIn(config['password'].encode(), combined)
            self.assertNotIn(config['verifier'].encode(), combined)
            self.assertNotIn('tester-credentials.json', archive.namelist())
        path = self.data / 'tester-credentials.json'
        path.write_text('broken credential file')
        with self.assertRaisesRegex(ValueError, 'invalid'):
            tester_credentials(self.data)
        self.assertEqual(path.read_text(), 'broken credential file')

    def test_protected_admin_row_has_download_and_no_edit_controls(self):
        html = camera_table(self.store.cameras(), None, 'synthetic-csrf', tester_available=True)
        self.assertIn('Tester (built in)', html)
        self.assertIn('Download Tester', html)
        self.assertNotIn('aria-label="Edit platelog-tester"', html)
        editor = camera_form('synthetic-csrf', TESTER_CAMERA)
        self.assertIn('cannot be deleted', editor)
        self.assertNotIn('name="password"', editor)

    def test_ten_bundled_jpgs_are_distinct_valid_images_within_receiver_limits(self):
        from PIL import Image
        from hashlib import sha256
        self.assertEqual(len(VEHICLE_IMAGES), 10)
        digests = set()
        for filename in VEHICLE_IMAGES:
            path = EXAMPLES / filename
            self.assertLessEqual(path.stat().st_size, 3 * 1024 * 1024)
            with Image.open(path) as image:
                self.assertEqual(image.format, 'JPEG')
                self.assertEqual(image.size, (1536, 1024))
                self.assertLessEqual(image.width * image.height, 12_000_000)
                image.verify()
            digests.add(sha256(path.read_bytes()).hexdigest())
        self.assertEqual(len(digests), 10)


async def request(app, method, path, *, fields=None, cookie='', scheme='https', raw=None, extra_headers=()):
    body = raw if raw is not None else b''
    headers = [(b'host', b'platelog.example.internal'), (b'origin', f'{scheme}://platelog.example.internal'.encode())]
    if fields is not None:
        body = urlencode(fields).encode()
        headers += [(b'content-type', b'application/x-www-form-urlencoded'), (b'content-length', str(len(body)).encode())]
    if cookie:
        headers.append((b'cookie', cookie.encode()))
    headers.extend(extra_headers)
    path, _, query = path.partition('?')
    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1', 'method': method,
             'scheme': scheme, 'path': path, 'raw_path': path.encode(), 'query_string': query.encode(), 'root_path': '',
             'headers': headers, 'server': ('platelog.example.internal', 443), 'client': ('127.0.0.1', 12345)}
    delivered = False
    messages = []
    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {'type': 'http.request', 'body': body, 'more_body': False}
        await asyncio.Event().wait()
    async def send(message):
        messages.append(message)
    await asyncio.wait_for(app(scope, receive, send), 15)
    start = next(item for item in messages if item['type'] == 'http.response.start')
    headers = {}
    for name, value in start['headers']:
        headers.setdefault(name, value)
    return start['status'], headers, b''.join(item.get('body', b'') for item in messages if item['type'] == 'http.response.body')


class TesterAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from zoneinfo import ZoneInfo
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = Store(Path(self.temporary.name))
        self.password = 'Synthetic administrator test password!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.app = FastAPI()
        admin_routes(self.app, self.store, True, False, None, 443, None, ZoneInfo('Australia/Sydney'), 8766, True, None, 'https')
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        cookie = SimpleCookie()
        cookie.load(headers[b'set-cookie'].decode())
        self.cookie = '; '.join(f'{key}={value.value}' for key, value in cookie.items())
        status, _, body = await request(self.app, 'GET', '/admin?section=axis-cameras', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()

    async def test_download_requires_administrator_and_csrf(self):
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': self.csrf}))[0], 403)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': 'wrong'}, cookie=self.cookie))[0], 403)
        status, headers, body = await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': self.csrf}, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'cache-control'], b'no-store')
        with ZipFile(io.BytesIO(body)) as archive:
            config = json.loads(archive.read(CONNECTION_FILE))
            self.assertEqual(config['uri'], 'https://platelog.example.internal:8766/api/axis/platelog-tester/events')

    async def test_admin_cannot_disable_or_change_tester(self):
        status, _, body = await request(self.app, 'POST', '/admin/cameras', cookie=self.cookie,
            fields={'csrf': self.csrf, 'camera_id': TESTER_CAMERA, 'mode': 'disabled'})
        self.assertEqual(status, 400)
        self.assertIn(b'cannot be deleted or reconfigured', body)
        self.assertEqual(self.store.camera(TESTER_CAMERA)['mode'], 'basic')

    async def test_only_admin_download_includes_the_current_registered_sample(self):
        from platelog.vehicle_import import parse_plate_import
        imported=parse_plate_import(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nActive Private Example,001,KNOWN1,Yes\nActive Private Two,002,KNOWN2,Yes\nFormer Private Example,003,FORMER1,No\n','csv')
        plates=imported.plates
        review = self.store.registration_import(plates, True, imported=imported)
        self.store.registration_import(plates, True, review['revision'], imported=imported)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': self.csrf}))[0], 403)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': 'wrong'}, cookie=self.cookie))[0], 403)
        status, headers, body = await request(self.app, 'POST', '/admin/tester/download', fields={'csrf': self.csrf}, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'cache-control'], b'no-store')
        with ZipFile(io.BytesIO(body)) as archive:
            pairing=json.loads(archive.read(CONNECTION_FILE))
            sample = pairing['registered_sample']
            self.assertEqual(sample['total'], 2)
            self.assertEqual(set(sample['plates']), {'KNOWN1', 'KNOWN2'})
            self.assertEqual(pairing['offboarded_sample'],{'total':1,'plates':['FORMER1']})
            self.assertEqual(len(pairing['unregistered_sample']['plates']),100)
            self.assertFalse(set(pairing['unregistered_sample']['plates'])&{'KNOWN1','KNOWN2','FORMER1'})
            self.assertNotIn(b'Private Example',archive.read(CONNECTION_FILE))
            self.assertNotIn('cardholders',pairing)
