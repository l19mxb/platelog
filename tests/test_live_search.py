"""Live and historical Search must stay separate without widening access."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.diagnostics import route_category
from platelog.preview import make_preview, register_destination
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

NOW = 1_800_000_000_000


class LiveSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.store.save_camera('entry', 'none', '', '')
        self.app = make_preview(self.data, 'platelog.example.internal', ZoneInfo('Australia/Sydney'), persistent=True)
        for number, (plate, age) in enumerate((('RECENT1', 60_000), ('OLDER1', 86_400_000)), 1):
            event = payload(NOW - age, number, plate, 'new')
            event['carID'] = f'live-search-{number}'
            self.store.save('entry', parse_event('application/json', json.dumps(event).encode()))

    async def get(self, url, cookie=''):
        with patch('platelog.preview.time.time_ns', return_value=NOW * 1_000_000):
            return await request(self.app, 'GET', url, cookie=cookie)

    async def test_live_has_no_time_controls_and_search_has_no_alert_or_activity_controls(self):
        status, _, live = await self.get('/')
        self.assertEqual(status, 200)
        self.assertIn(b'>Live<span', live)
        self.assertIn(b'href="/search">Historic Search</a>', live)
        self.assertIn(b'id="register-audio"', live)
        self.assertIn(b'id="register-activity"', live)
        self.assertNotIn(b'id="timed-search"', live)
        self.assertIn(b'RECENT1', live)
        self.assertIn(b'OLDER1', live)
        with patch('platelog.preview.render_stats', side_effect=AssertionError('Search must not run 24-hour activity queries')):
            status, _, search = await self.get('/search')
        self.assertEqual(status, 200)
        self.assertIn(b'href="/search" aria-current="page">Historic Search</a>', search)
        self.assertIn(b'data-view="search"', search)
        self.assertNotIn(b'id="register-audio"', search)
        self.assertNotIn(b'id="register-activity"', search)
        self.assertIn(b'fixed until you search again', search)
        self.assertIn(b'RECENT1', search)
        self.assertNotIn(b'OLDER1', search)

    async def test_excel_has_no_ignored_choice_on_either_view(self):
        for path in ('/', '/search'):
            with self.subTest(path=path):
                status, _, page = await self.get(path)
                self.assertEqual(status, 200)
                self.assertIn(b'Ignored reads are always included in Excel', page)
                self.assertNotIn(b'name="include_ignored"', page)
                self.assertIn(b'name="photos"', page)
                self.assertIn(b'formnovalidate data-export', page)

    async def test_search_requires_staff_sign_in_and_preserves_safe_return(self):
        password = 'Synthetic Search staff passphrase!'
        self.store.set_register_access(True, password_verifier(password))
        path = '/search?range=relative&duration=10&unit=minutes'
        status, headers, _ = await self.get(path)
        self.assertEqual(status, 303)
        login = urlsplit(headers[b'location'].decode())
        self.assertEqual(login.path, '/login')
        self.assertEqual(parse_qs(login.query)['next'], [path])
        for api in ('/register/results?view=search', '/register/export?view=search'):
            self.assertEqual((await self.get(api))[0], 401)
        status, headers, _ = await request(self.app, 'POST', '/login', fields={'password': password, 'next': path})
        self.assertEqual(status, 303)
        self.assertEqual(headers[b'location'].decode(), path)
        status, _, page = await self.get(path, cookie_value(headers))
        self.assertEqual(status, 200)
        self.assertIn(b'RECENT1', page)
        self.assertNotIn(b'href="/admin"', page)

    async def test_search_return_path_cannot_open_redirect_or_reach_admin(self):
        self.assertEqual(register_destination('/search?plate=ABC123'), '/search?plate=ABC123')
        for value in ('//outside.invalid/search', 'https://outside.invalid/search', '/search/other', '/search#part', '/admin', '/search\\outside'):
            self.assertEqual(register_destination(value), '/')
        self.assertEqual(route_category('/search'), 'plate_log')
        for path in ('/search?view=nope', '/search?apply=no'):
            self.assertEqual((await self.get(path))[0], 400)


if __name__ == '__main__':
    unittest.main()
