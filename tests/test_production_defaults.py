"""Production defaults fail closed without changing compatibility deployments."""
import base64
import io
import json
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from platelog import post_accounts
from platelog.alarms import AlarmRule, SETTLE_MS
from platelog.axis import parse_event
from platelog.credentials import initial_admin_verifier, password_verifier
from platelog.preview import make_preview
from platelog.receiver import camera_can_post, make_camera_receiver
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA, TesterDisabledError
from test_blacklist import cookie_value
from test_tester import request


NOW = 1_900_000_000_000
ADMIN = 'Synthetic strong administrator password!'
OPERATOR = 'Synthetic strong operator password!'
TESTER_PASSWORD = 't' * 43


class ProductionDefaultsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_verifier = password_verifier(ADMIN)
        cls.operator_verifier = password_verifier(OPERATOR)
        cls.tester_verifier = password_verifier(TESTER_PASSWORD)

    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(self.admin_verifier)
        # Exercise preservation of existing pairing bytes without depending on
        # a local AppContainer's permission to create Windows hard links.
        self.pairing = self.root / 'tester-credentials.json'
        self.pairing.write_text(json.dumps({'username': TESTER_CAMERA, 'password': TESTER_PASSWORD,
                                           'verifier': self.tester_verifier}))
        self.pairing_bytes = self.pairing.read_bytes()
        self.app = self.application()

    def application(self, **changes):
        options = {'persistent': True, 'production': True, 'camera_online': True,
                   'camera_port': 8766, 'pilot_camera_transport': 'https'}
        options.update(changes)
        return make_preview(self.root, 'platelog.example.internal', **options)

    async def administrator(self):
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'username': 'admin', 'password': ADMIN})
        self.assertEqual(status, 303)
        cookie = cookie_value(headers)
        status, _, page = await request(self.app, 'GET', '/admin?section=axis-cameras', cookie=cookie)
        self.assertEqual(status, 200)
        return cookie, re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode(), page

    def event(self, counter=1):
        return parse_event('application/json', json.dumps(payload(NOW, counter, 'SYNTHETIC1', 'new')).encode())

    def counts(self):
        with closing(self.store.connect()) as db:
            return tuple(db.execute('SELECT (SELECT count(*) FROM passages),'
                                    '(SELECT count(*) FROM packets),(SELECT count(*) FROM images)').fetchone())

    async def test_production_starts_without_synthetic_records_and_preserves_credentials(self):
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.store.setting('production_initialized'), 'true')
        access = self.store.register_access()
        self.assertTrue(access['required'])
        self.assertEqual(access['verifier'], '')
        self.assertRegex(access['revision'], r'^[a-f0-9]{32}$')
        self.assertFalse(self.store.tester_enabled())
        self.assertEqual(self.store.camera(TESTER_CAMERA)['mode'], 'disabled')
        self.assertEqual(self.store.cameras()[-1]['mode'], 'disabled')
        self.assertEqual(self.store.setting('admin_password'), self.admin_verifier)
        self.assertEqual(self.pairing.read_bytes(), self.pairing_bytes)
        self.store.set_tester_enabled(True)
        self.application()
        self.assertTrue(self.store.tester_enabled(), 'Explicit commissioning choice must survive restart')
        self.assertEqual(self.store.register_access(), access)
        self.assertEqual(self.pairing.read_bytes(), self.pairing_bytes)

    async def test_legacy_empty_revision_requires_login_until_an_admin_saves_a_choice(self):
        self.store.set_setting('register_access', json.dumps({'required': False, 'verifier': '', 'revision': ''}), 'Synthetic legacy setting')
        for path in ('/', '/search', '/register/status', '/register/results', '/register/export'):
            with self.subTest(path=path):
                self.assertIn((await request(self.app, 'GET', path))[0], (303, 401))
        cookie, csrf, _ = await self.administrator()
        self.assertEqual((await request(self.app, 'GET', '/', cookie=cookie))[0], 200)
        status, _, page = await request(self.app, 'GET', '/admin?section=access', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Require staff sign-in', page)
        controls = re.findall(rb'<input\b[^>]*name="required"[^>]*>', page)
        self.assertEqual(len(controls), 1)
        self.assertIn(b'type="checkbox"', controls[0])
        self.assertNotIn(b'disabled', controls[0])
        before = self.store.setting('register_access')
        status, _, _ = await request(self.app, 'POST', '/admin/register-access', cookie=cookie, fields={'csrf': csrf})
        self.assertEqual(status, 303)
        self.assertNotEqual(self.store.setting('register_access'), before)
        saved = self.store.register_access()
        self.assertFalse(saved['required'])
        self.assertRegex(saved['revision'], r'^[a-f0-9]{32}$')
        # A production restart preserves an explicit saved public-access choice.
        self.app = self.application()
        for path in ('/', '/search', '/register/status', '/register/results'):
            with self.subTest(path=path):
                self.assertEqual((await request(self.app, 'GET', path))[0], 200)
        self.assertEqual(self.store.register_access(), saved)
        self.assertEqual((await request(self.app, 'POST', '/login', scheme='http',
            fields={'username': 'admin', 'password': ADMIN}))[0], 403)

    async def test_commissioning_toggle_and_download_require_administrator_and_csrf(self):
        cookie, csrf, page = await self.administrator()
        self.assertIn(b'Disabled', page)
        self.assertIn(b'Enable commissioning Tester', page)
        self.assertNotIn(b'>Download Tester</button>', page)
        self.assertNotIn(TESTER_PASSWORD.encode(), page)
        for path in ('/admin/tester-settings', '/admin/tester/download'):
            self.assertEqual((await request(self.app, 'POST', path, fields={'csrf': csrf, 'enabled': 'yes'}))[0], 403)
            self.assertEqual((await request(self.app, 'POST', path, cookie=cookie,
                fields={'csrf': 'wrong', 'enabled': 'yes'}))[0], 403)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', cookie=cookie,
            fields={'csrf': csrf}))[0], 400)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester-settings', cookie=cookie,
            fields={'csrf': csrf, 'enabled': 'yes'}))[0], 303)
        self.assertTrue(self.store.tester_enabled())
        self.assertEqual((await request(self.app, 'POST', '/admin/tester/download', cookie=cookie,
            fields={'csrf': csrf}))[0], 200)
        self.assertEqual((await request(self.app, 'POST', '/admin/tester-settings', cookie=cookie,
            fields={'csrf': csrf}))[0], 303)
        self.assertFalse(self.store.tester_enabled())

    async def test_operators_cannot_change_commissioning_or_download_pairing(self):
        with patch('platelog.post_accounts.password_verifier', return_value=self.operator_verifier):
            post_accounts.create_account(self.store, 'Synthetic Gate', OPERATOR)
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'username': 'Synthetic Gate', 'password': OPERATOR})
        self.assertEqual(status, 303)
        cookie = cookie_value(headers)
        for path in ('/admin/tester-settings', '/admin/tester/download'):
            self.assertEqual((await request(self.app, 'POST', path, cookie=cookie,
                fields={'csrf': 'synthetic-token', 'enabled': 'yes'}))[0], 403)
        self.assertFalse(self.store.tester_enabled())

    async def test_disabled_tester_cannot_authenticate_append_or_replay(self):
        header = 'Basic ' + base64.b64encode(f'{TESTER_CAMERA}:{TESTER_PASSWORD}'.encode()).decode()
        self.assertFalse(camera_can_post(self.store, TESTER_CAMERA, header))
        before = self.counts()
        with patch.object(self.store, 'reconcile') as reconcile:
            with self.assertRaises(TesterDisabledError):
                self.store.save(TESTER_CAMERA, self.event())
        reconcile.assert_not_called()
        self.assertEqual(self.counts(), before)
        self.store.set_tester_enabled(True)
        self.assertTrue(camera_can_post(self.store, TESTER_CAMERA, header))
        self.store.save(TESTER_CAMERA, self.event())
        self.store.set_tester_enabled(False)
        with self.assertRaises(TesterDisabledError):
            self.store.save(TESTER_CAMERA, self.event())
        self.assertEqual(self.counts(), (1, 1, 0))

    async def test_disable_holds_pending_actions_and_reenable_never_retries_them(self):
        review = self.store.registration_import({'other1': 'OTHER1'}, True)
        self.store.registration_import({'other1': 'OTHER1'}, True, review['revision'])
        self.store.save_alarm_rule(TESTER_CAMERA, AlarmRule('log', 'unregistered', 'axis.example.internal', 2, 2, '', '', include_tester=True))
        self.store.set_tester_enabled(True)
        with patch('platelog.store.time.time_ns', return_value=NOW * 1_000_000):
            self.store.save(TESTER_CAMERA, self.event())
        self.store.set_tester_enabled(False)
        self.assertIsNone(self.store.claim_alarm(NOW + SETTLE_MS + 1))
        self.store.set_tester_enabled(True)
        self.assertIsNone(self.store.claim_alarm(NOW + SETTLE_MS + 2))
        with closing(self.store.connect()) as db:
            state = db.execute('SELECT result,deliveries FROM alarm_runs').fetchone()
        self.assertEqual(tuple(state), ('held', '{}'))

    async def test_first_production_transition_holds_legacy_tester_work_without_losing_reads(self):
        other = self.root / 'transition'
        legacy = Store(other)
        legacy.initialize_admin_password(self.admin_verifier)
        (other / 'tester-credentials.json').write_bytes(self.pairing_bytes)
        review = legacy.registration_import({'other1': 'OTHER1'}, True)
        legacy.registration_import({'other1': 'OTHER1'}, True, review['revision'])
        legacy.save_alarm_rule(TESTER_CAMERA, AlarmRule('log', 'unregistered', 'axis.example.internal', 2, 2, '', '', include_tester=True))
        with patch('platelog.store.time.time_ns', return_value=NOW * 1_000_000):
            saved = legacy.save(TESTER_CAMERA, self.event())
        make_preview(other, 'platelog.example.internal', persistent=True, production=True)
        decision = legacy.claim_alarm(NOW + SETTLE_MS + 1)
        self.assertEqual(decision['result'], 'held')
        with closing(legacy.connect()) as db:
            detail = db.execute('SELECT detail FROM alarm_runs WHERE passage_id=?', (saved['passage_id'],)).fetchone()[0]
        self.assertIn('Tester is disabled', detail)
        self.assertEqual(legacy.detail(saved['passage_id'])['packets'], 1)
        self.assertFalse(legacy.tester_enabled())

    async def test_production_rejects_unauthenticated_camera_configuration(self):
        cookie, csrf, _ = await self.administrator()
        status, _, _ = await request(self.app, 'POST', '/admin/cameras', cookie=cookie,
            fields={'csrf': csrf, 'camera_id': 'entry', 'mode': 'none'})
        self.assertEqual(status, 400)
        self.assertIsNone(self.store.camera('entry'))
        status, _, page = await request(self.app, 'GET', '/admin?section=axis-cameras&camera=', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(b'<option value="none"', page)

    async def test_production_assets_and_diagnostics_use_supported_surface(self):
        status, _, login = await request(self.app, 'GET', '/login')
        self.assertEqual(status, 200)
        cookie, csrf, _ = await self.administrator()
        status, _, live = await request(self.app, 'GET', '/', cookie=cookie)
        self.assertEqual(status, 200)
        for page in (login, live):
            self.assertIn(b'href="/app.css"', page)
            self.assertNotIn(b'/preview.css', page)
            self.assertNotIn(b'/preview.js', page)
        self.assertIn(b'src="/admin.js"', login)
        self.assertIn(b'src="/app.js"', live)
        for path, alias, content_type in (('/app.css', '/preview.css', b'text/css'),
                                          ('/app.js', '/preview.js', b'text/javascript')):
            with self.subTest(asset=path):
                status, headers, body = await request(self.app, 'GET', path)
                self.assertEqual(status, 200)
                self.assertEqual(headers[b'content-type'].split(b';')[0], content_type)
                self.assertTrue(body)
                self.assertEqual((await request(self.app, 'GET', alias))[2], body)
        status, _, page = await request(self.app, 'GET', '/admin?section=diagnostics', cookie=cookie)
        self.assertEqual(status, 200)
        for obsolete in (b'pilot-data', b'platelog-demo'):
            self.assertNotIn(obsolete, page.lower())
        self.assertIn(b'C:\\ProgramData\\PlateLog\\data', page)
        status, headers, body = await request(self.app, 'POST', '/admin/diagnostics/download',
            cookie=cookie, fields={'csrf': csrf, 'days': '1'})
        self.assertEqual(status, 200)
        self.assertEqual(headers[b'content-type'], b'application/zip')
        with ZipFile(io.BytesIO(body)) as bundle:
            configuration = json.loads(bundle.read('configuration.json'))
        self.assertEqual(configuration['runtime']['mode'], 'production')
        self.assertTrue(configuration['staff_sign_in_required'])
        self.assertFalse(configuration['tester']['enabled'])

    async def test_production_marker_blocks_anonymous_camera_through_both_entry_points(self):
        self.store.save_camera('entry', 'none', '', '')
        self.assertEqual(self.store.camera('entry')['mode'], 'none')
        self.assertFalse(camera_can_post(self.store, 'entry', '', production=False))
        self.assertFalse(camera_can_post(self.store, 'entry', 'Basic Zm9vOmJhcg=='))
        # The factory must derive the persisted production boundary even when
        # a compatibility caller omits its production argument.
        receiver = make_camera_receiver(self.root, 'platelog.example.internal', production=False)
        before = self.counts()
        with patch('platelog.receiver.parse_event') as parse:
            status, headers, _ = await request(receiver, 'POST', '/api/axis/entry/events',
                                               fields={'synthetic': 'not parsed'})
        self.assertEqual(status, 401)
        self.assertIn(b'Basic', headers[b'www-authenticate'])
        parse.assert_not_called()
        self.assertEqual(self.counts(), before)

    async def test_health_is_readonly_and_reports_database_unavailable_without_recreating_it(self):
        status, _, body = await request(self.app, 'GET', '/healthz')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'status': 'ready', 'mode': 'production', 'recovery_hold': False})
        held = self.application(recovery_hold=True)
        self.assertTrue(json.loads((await request(held, 'GET', '/healthz'))[2])['recovery_hold'])
        parked = self.root / 'parked.sqlite3'
        self.store.database.rename(parked)
        try:
            status, _, body = await request(self.app, 'GET', '/healthz')
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body)['status'], 'unavailable')
            self.assertFalse(self.store.database.exists())
            self.assertNotIn(str(self.root).encode(), body)
        finally:
            parked.rename(self.store.database)

    async def test_legacy_profile_still_uses_prior_defaults_without_production_marker(self):
        other = self.root / 'legacy'
        legacy = Store(other)
        legacy.initialize_admin_password(self.admin_verifier)
        app = make_preview(other, 'platelog.example.internal', persistent=True)
        self.assertTrue(legacy.tester_enabled())
        self.assertIsNone(legacy.setting('production_initialized'))
        self.assertEqual((await request(app, 'GET', '/'))[0], 200)
        self.assertEqual(json.loads((await request(app, 'GET', '/healthz'))[2])['mode'], 'synthetic-preview')

    async def test_marked_deployment_cannot_downgrade_through_compatibility_factory(self):
        self.store.set_setting('register_access', json.dumps({'required': False, 'verifier': '', 'revision': ''}),
                               'Synthetic legacy public access setting')
        compatibility = self.application(production=False, allow_http_admin=True, pilot_camera_transport=None)
        self.assertEqual((await request(compatibility, 'GET', '/'))[0], 303)
        self.assertEqual(json.loads((await request(compatibility, 'GET', '/healthz'))[2])['mode'], 'production')
        status, _, _ = await request(compatibility, 'POST', '/admin/login',
                                    fields={'password': ADMIN}, scheme='http')
        self.assertEqual(status, 403)
        self.assertFalse(self.store.tester_enabled())
        self.assertFalse(self.store.register_access()['required'], 'Keep the saved choice while enforcing production at runtime')

    async def test_production_factory_refuses_missing_initial_admin_and_ephemeral_or_wildcard_modes(self):
        for initial in (False, True):
            other = self.root / ('initial' if initial else 'unconfigured')
            store = Store(other)
            if initial:
                store.initialize_admin_password(initial_admin_verifier())
            with self.assertRaises(ValueError):
                make_preview(other, 'platelog.example.internal', persistent=True, production=True)
            self.assertIsNone(store.setting('production_initialized'))
        with self.assertRaises(ValueError):
            self.application(persistent=False)
        with self.assertRaises(ValueError):
            make_preview(self.root, '*', persistent=True, production=True)


if __name__ == '__main__':
    unittest.main()
