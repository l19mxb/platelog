"""Unified sign-in must preserve recovery, administrator scope and bootstrap gates."""
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platelog import post_accounts
from platelog.credentials import initial_admin_verifier, password_verifier
from platelog.preview import ADMIN_COOKIE, STAFF_COOKIE, make_preview
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

ADMIN_PASSWORD = 'Synthetic existing administrator passphrase!'
POST_PASSWORD = 'Synthetic existing Main Gate passphrase!'
CHANGED_PASSWORD = 'Synthetic changed administrator passphrase!'


class UnifiedAdministratorLoginTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_verifier = password_verifier(ADMIN_PASSWORD)
        cls.post_verifier = password_verifier(POST_PASSWORD)
        cls.initial_verifier = initial_admin_verifier()

    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(self.admin_verifier)
        self.store.set_register_access(True, self.post_verifier)
        self.app = make_preview(self.root, 'platelog.example.internal', persistent=True, allow_http_admin=False)

    def create_post(self, *, enabled=True):
        with patch('platelog.post_accounts.password_verifier', return_value=self.post_verifier):
            return post_accounts.create_account(self.store, 'Main Gate', POST_PASSWORD, enabled=enabled)

    async def login(self, username='admin', password=ADMIN_PASSWORD, *, next='/', cookie='', app=None):
        return await request(app or self.app, 'POST', '/login',
                             fields={'username': username, 'password': password, 'next': next}, cookie=cookie)

    async def admin_cookie(self, **kwargs):
        status, headers, _ = await self.login(**kwargs)
        self.assertEqual(status, 303)
        self.assertIn(ADMIN_COOKIE.encode() + b'=', headers[b'set-cookie'])
        self.assertNotIn(STAFF_COOKIE.encode() + b'=', headers[b'set-cookie'])
        return cookie_value(headers)

    async def test_same_form_admin_uses_existing_credentials_and_administrator_scope(self):
        self.create_post()
        destination = '/search?range=relative&duration=15&unit=minutes'
        status, headers, _ = await self.login(' AdMiN ', next=destination)
        self.assertEqual(status, 303)
        self.assertEqual(headers[b'location'].decode(), destination)
        cookie = cookie_value(headers)
        self.assertIn(ADMIN_COOKIE.encode() + b'=', headers[b'set-cookie'])
        for path in ('/', '/search', '/admin?section=post-accounts', '/register/status'):
            with self.subTest(path=path):
                status, _, body = await request(self.app, 'GET', path, cookie=cookie)
                self.assertEqual(status, 200)
                if path == '/':
                    self.assertIn(b'href="/admin"', body)
                if path.startswith('/admin'):
                    self.assertIn(b'id="post-account-editor"', body)
        self.assertEqual([(a['username'], a['role']) for a in post_accounts.list_accounts(self.store)],
                         [('Main Gate', 'operator')])
        self.assertEqual(self.store.setting('admin_password'), self.admin_verifier)

    async def test_no_staff_credentials_or_required_flag_still_offers_administrator_form(self):
        self.store.set_setting('register_access', json.dumps({'required': False, 'verifier': '', 'revision': ''}), 'Synthetic setup')
        status, _, body = await request(self.app, 'GET', '/login')
        self.assertEqual(status, 200)
        self.assertIn(b'name="username" value="admin"', body)
        self.assertIn(b'name="password"', body)
        cookie = await self.admin_cookie()
        self.assertEqual((await request(self.app, 'GET', '/admin?section=post-accounts', cookie=cookie))[0], 200)

    async def test_no_staff_verifier_uses_generic_failure_without_parsing_an_empty_verifier(self):
        for required in (False, True):
            self.store.set_setting('register_access', json.dumps({'required': required, 'verifier': '', 'revision': ''}), 'Synthetic setup')
            self.app = make_preview(self.root, 'platelog.example.internal', persistent=True, allow_http_admin=False)
            for username in ('Staff', 'Missing Post', ''):
                with self.subTest(required=required, username=username):
                    status, headers, body = await self.login(username, POST_PASSWORD)
                    self.assertEqual(status, 401)
                    self.assertIn(b'Incorrect username or password.', body)
                    self.assertNotIn(b'set-cookie', headers)
            await self.admin_cookie()

    async def test_secure_administrator_never_falls_back_to_default_and_errors_are_generic(self):
        self.create_post()
        for username, password in (('admin', 'admin'), ('admin', POST_PASSWORD),
                                   ('Main Gate', ADMIN_PASSWORD), ('Missing Post', ADMIN_PASSWORD)):
            with self.subTest(username=username):
                status, headers, body = await self.login(username, password)
                self.assertEqual(status, 401)
                self.assertIn(b'Incorrect username or password.', body)
                self.assertNotIn(b'set-cookie', headers)
        self.assertEqual(self.store.setting('admin_password'), self.admin_verifier)

    async def test_post_cooldown_does_not_block_administrator_recovery(self):
        self.create_post()
        for _ in range(5):
            self.assertEqual((await self.login('Main Gate', 'Wrong synthetic password!'))[0], 401)
        self.assertEqual((await self.login('Main Gate', POST_PASSWORD))[0], 429)
        await self.admin_cookie()
        self.assertEqual((await self.login('Main Gate', POST_PASSWORD))[0], 429)

    async def test_administrator_cooldown_is_shared_between_routes_and_expires(self):
        clock = SimpleNamespace(monotonic=lambda: 100.0, time_ns=time.time_ns)
        with patch('platelog.preview.time', clock):
            for index in range(5):
                if index % 2:
                    reply = await request(self.app, 'POST', '/admin/login', fields={'password': 'Wrong synthetic password!'})
                else:
                    reply = await self.login(password='Wrong synthetic password!')
                self.assertEqual(reply[0], 401)
            self.assertEqual((await self.login())[0], 429)
            self.assertEqual((await request(self.app, 'POST', '/admin/login', fields={'password': ADMIN_PASSWORD}))[0], 429)
            clock.monotonic = lambda: 401.0
            await self.admin_cookie()

    async def test_all_disabled_posts_do_not_prevent_existing_administrator_sign_in(self):
        self.create_post(enabled=False)
        self.assertEqual((await self.login('Main Gate', POST_PASSWORD))[0], 401)
        cookie = await self.admin_cookie()
        status, _, body = await request(self.app, 'GET', '/admin?section=post-accounts', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Main Gate', body)
        self.assertEqual(post_accounts.enabled_count(self.store), 0)

    async def test_admin_destination_remains_local_and_cannot_be_an_open_redirect(self):
        for destination in ('https://outside.invalid/', '//outside.invalid/', '/admin?section=post-accounts', '/search\\outside'):
            with self.subTest(destination=destination):
                status, headers, _ = await self.login(next=destination)
                self.assertEqual(status, 303)
                self.assertEqual(headers[b'location'], b'/')

    async def test_password_reset_during_hash_cannot_authenticate_the_previous_administrator_verifier(self):
        def reset_during_hash(password, verifier):
            self.store.set_setting('admin_password', self.post_verifier, 'Synthetic concurrent reset')
            return True
        for route in ('/login', '/admin/login'):
            self.store.set_setting('admin_password', self.admin_verifier, 'Synthetic setup')
            with self.subTest(route=route), patch('platelog.preview.password_matches', side_effect=reset_during_hash):
                status, headers, _ = await request(self.app, 'POST', route,
                                                  fields={'username': 'admin', 'password': ADMIN_PASSWORD})
                self.assertEqual(status, 401)
                self.assertNotIn(b'set-cookie', headers)

    async def test_initial_admin_redirects_to_password_change_and_cannot_fall_back_to_public_or_post_access(self):
        self.store.set_setting('admin_password', self.initial_verifier, 'Synthetic initial setup')
        self.store.set_register_access(False, self.post_verifier)
        self.create_post()
        status, headers, _ = await self.login('Main Gate', POST_PASSWORD)
        self.assertEqual(status, 303)
        post_cookie = cookie_value(headers)
        status, headers, _ = await self.login(password='admin', next='/search?range=all')
        self.assertEqual(status, 303)
        self.assertEqual(headers[b'location'], b'/admin')
        initial_cookie = cookie_value(headers)
        combined = initial_cookie + '; ' + post_cookie
        for cookie in (initial_cookie, combined):
            for path in ('/', '/search', '/passages/nonexistent'):
                with self.subTest(cookie=cookie == combined, path=path):
                    status, headers, _ = await request(self.app, 'GET', path, cookie=cookie)
                    self.assertEqual(status, 303)
                    self.assertEqual(headers[b'location'], b'/admin')
            for path in ('/register/status', '/register/results', '/register/export?range=all',
                         '/register/export/status/nonexistent', '/images/nonexistent', '/images/nonexistent/thumbnail'):
                with self.subTest(path=path):
                    self.assertEqual((await request(self.app, 'GET', path, cookie=cookie))[0], 401)
            self.assertEqual((await request(self.app, 'POST', '/admin/post-accounts', cookie=cookie,
                                            fields={'csrf': 'invalid', 'action': 'revoke'}))[0], 403)
        status, headers, _ = await request(self.app, 'GET', '/login', cookie=initial_cookie)
        self.assertEqual((status, headers[b'location']), (303, b'/admin'))
        status, _, body = await request(self.app, 'GET', '/admin', cookie=initial_cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Set administrator password', body)
        self.assertNotIn(b'id="post-account-editor"', body)
        # A different browser's legitimate Operator session remains independent.
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=post_cookie))[0], 200)

    async def test_initial_password_must_be_changed_before_full_administrator_access(self):
        self.store.set_setting('admin_password', self.initial_verifier, 'Synthetic initial setup')
        cookie = await self.admin_cookie(password='admin')
        status, _, body = await request(self.app, 'GET', '/admin', cookie=cookie)
        self.assertEqual(status, 200)
        csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        fields = {'csrf': csrf, 'current_password': 'admin', 'new_password': 'admin', 'confirm_password': 'admin'}
        status, _, body = await request(self.app, 'POST', '/admin/password', cookie=cookie, fields=fields)
        self.assertEqual(status, 400)
        self.assertIn(b'at least 14 characters', body)
        self.assertEqual((await request(self.app, 'POST', '/admin/password', cookie=cookie,
                                       fields={**fields, 'csrf': 'bad-csrf', 'new_password': CHANGED_PASSWORD,
                                               'confirm_password': CHANGED_PASSWORD}))[0], 403)
        status, headers, _ = await request(self.app, 'POST', '/admin/password', cookie=cookie,
                                         fields={**fields, 'new_password': CHANGED_PASSWORD, 'confirm_password': CHANGED_PASSWORD})
        self.assertEqual(status, 303)
        self.assertFalse(self.store.setting('admin_password').startswith('initial:'))
        self.assertEqual((await self.login(password='admin'))[0], 401)
        await self.admin_cookie(password=CHANGED_PASSWORD)

    async def test_unified_login_requires_https_and_same_origin(self):
        status, _, _ = await request(self.app, 'GET', '/login', scheme='http')
        self.assertEqual(status, 403)
        self.assertEqual((await request(self.app, 'POST', '/login', scheme='http',
                                       fields={'username': 'admin', 'password': ADMIN_PASSWORD}))[0], 403)
        async def wrong_origin(scope, receive, send):
            scope = {**scope, 'headers': [(k, b'https://outside.invalid' if k == b'origin' else v) for k, v in scope['headers']]}
            await self.app(scope, receive, send)
        self.assertEqual((await self.login(app=wrong_origin))[0], 403)

    async def test_unified_administrator_preserves_recovery_hold_and_legacy_entrypoint(self):
        held = make_preview(self.root, 'platelog.example.internal', persistent=True,
                            allow_http_admin=False, recovery_hold=True)
        cookie = await self.admin_cookie(app=held)
        status, _, body = await request(held, 'GET', '/admin?section=backups', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Recovery hold is active.', body)
        csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        with patch('platelog.preview.request_backup') as queued:
            self.assertEqual((await request(held, 'POST', '/admin/backups/run', cookie=cookie, fields={'csrf': csrf}))[0], 409)
        queued.assert_not_called()
        status, headers, _ = await request(held, 'POST', '/admin/login', fields={'password': ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        self.assertEqual(headers[b'location'], b'/admin')


if __name__ == '__main__':
    unittest.main()
