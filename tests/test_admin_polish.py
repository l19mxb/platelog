"""Readable UI status must not change the precise machine timestamps."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request


class AdminPolishTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = Store(Path(scratch.name))
        self.password = 'Synthetic readable status passphrase!'
        self.store.initialize_admin_password(password_verifier(self.password))
        self.store.set_setting('display_timezone', 'Australia/Sydney', 'Synthetic display zone')
        self.app = make_preview(Path(scratch.name), 'platelog.example.internal', ZoneInfo('Australia/Sydney'),
                                persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)

    async def test_system_identifies_the_running_release_for_signed_in_admins(self):
        revision = b'abc123' + b'0' * 34
        with patch('platelog.preview.application_identity', return_value=('1.2.3', revision.decode('ascii'))):
            status, _, page = await request(self.app, 'GET', '/admin?section=system', cookie=self.cookie)
            self.assertEqual(status, 200)
            self.assertIn(b'PlateLog version', page)
            self.assertIn(b'Release version <strong>1.2.3</strong>', page)
            self.assertIn(b'Build revision <code class="release-revision">' + revision + b'</code>', page)
            _, _, anonymous = await request(self.app, 'GET', '/admin?section=system')
            self.assertNotIn(revision, anonymous)
        with patch('platelog.preview.application_identity', return_value=(None, None)):
            status, _, page = await request(self.app, 'GET', '/admin?section=system', cookie=self.cookie)
            self.assertEqual(status, 200)
            self.assertIn(b'Build revision unavailable.', page)

    async def test_backup_status_readable_dates_preserve_precise_api_and_store_values(self):
        raw = {'result': 'running', 'started_at': '2026-12-13T03:00:42+00:00',
               'last_success': '2026-12-12T13:05:59+00:00'}
        saved = json.dumps(raw)
        self.store.set_setting('backup_status', saved, 'Synthetic backup state')
        status, _, body = await request(self.app, 'GET', '/admin/backups/status', cookie=self.cookie)
        self.assertEqual(status, 200)
        state = json.loads(body)['status']
        self.assertEqual(state['attempted_at'], raw['started_at'])
        self.assertEqual(state['last_success'], raw['last_success'])
        self.assertEqual(state['attempted_at_display'], '13 December 2026 14:00')
        self.assertEqual(state['last_success_display'], '13 December 2026 00:05')
        self.assertEqual(self.store.setting('backup_status'), saved)
        _, _, html = await request(self.app, 'GET', '/admin?section=backups', cookie=self.cookie)
        self.assertIn(b'13 December 2026 14:00', html)

    async def test_brand_asset_is_public_image_and_login_has_local_brand_reference(self):
        status, headers, body = await request(self.app, 'GET', '/brand-mark.png')
        self.assertEqual(status, 200)
        self.assertTrue(headers[b'content-type'].startswith(b'image/png'))
        self.assertTrue(body.startswith(b'\x89PNG\r\n\x1a\n'))
        status, _, html = await request(self.app, 'GET', '/login')
        self.assertEqual(status, 200)
        self.assertIn(b'src="/brand-mark.png"', html)
        self.assertIn(b'rel="icon"', html)
        self.assertIn(b'creator-tooltip', html)
