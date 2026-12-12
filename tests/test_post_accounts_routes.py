"""Real sign-in and administration routes keep post identities and permissions separate."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from platelog import post_accounts as accounts
from platelog.archives import ArchiveUnavailable
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request

ADMIN_PASSWORD = 'Synthetic administrator passphrase!'
LEGACY_PASSWORD = 'Synthetic old staff passphrase!'
GATE_PASSWORD = 'Synthetic Main Gate passphrase!'
RECEPTION_PASSWORD = 'Synthetic Reception passphrase!'
NEW_PASSWORD = 'Synthetic changed post passphrase!'


class PostAccountRouteTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.verifiers = {password: password_verifier(password) for password in
                         (ADMIN_PASSWORD, LEGACY_PASSWORD, GATE_PASSWORD, RECEPTION_PASSWORD, NEW_PASSWORD)}

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(self.verifiers[ADMIN_PASSWORD])
        self.store.set_register_access(True, self.verifiers[LEGACY_PASSWORD])
        self.app = make_preview(self.root, 'platelog.example.internal', persistent=True, allow_http_admin=False)

    def create(self, name='Main Gate', password=GATE_PASSWORD, *, enabled=True):
        with patch('platelog.post_accounts.password_verifier', return_value=self.verifiers[password]):
            return accounts.create_account(self.store, name, password, enabled=enabled)

    async def login(self, username, password, *, next='/', cookie='', peer=None):
        app = self.app
        if peer is not None:
            async def at_peer(scope, receive, send):
                scope = dict(scope)
                scope['client'] = (peer, 12345)
                await self.app(scope, receive, send)
            app = at_peer
        return await request(app, 'POST', '/login', fields={'username': username, 'password': password, 'next': next}, cookie=cookie)

    async def staff_cookie(self, username='Main Gate', password=GATE_PASSWORD):
        status, headers, _ = await self.login(username, password)
        self.assertEqual(status, 303)
        return cookie_value(headers)

    async def admin_session(self):
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        cookie = cookie_value(headers)
        status, _, body = await request(self.app, 'GET', '/admin?section=post-accounts', cookie=cookie)
        self.assertEqual(status, 200)
        csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        return cookie, csrf

    async def manage(self, cookie, csrf, **fields):
        return await request(self.app, 'POST', '/admin/post-accounts', fields={'csrf': csrf, **fields}, cookie=cookie)

    async def test_login_has_username_password_and_no_navigation_or_tagline(self):
        self.create()
        status, _, body = await request(self.app, 'GET', '/login')
        self.assertEqual(status, 200)
        self.assertIn(b'Username <input', body)
        self.assertIn(b'name="username"', body)
        self.assertIn(b'autocomplete="username"', body)
        self.assertIn(b'name="password"', body)
        self.assertIn(b'class="signin-page"', body)
        self.assertNotIn(b'<nav', body)
        self.assertNotIn(b'Vehicle passage log', body)
        self.assertNotIn(b'value="Staff"', body)

    async def test_different_post_cookies_keep_independent_identity_and_access(self):
        self.create()
        self.create('Reception', RECEPTION_PASSWORD)
        gate = await self.staff_cookie()
        reception = await self.staff_cookie('Reception', RECEPTION_PASSWORD)
        self.assertNotEqual(gate, reception)
        for cookie, name, other in ((gate, b'Main Gate', b'Reception'), (reception, b'Reception', b'Main Gate')):
            with self.subTest(name=name):
                self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=cookie))[0], 200)
                status, _, body = await request(self.app, 'GET', '/', cookie=cookie)
                self.assertEqual(status, 200)
                self.assertIn(name, body)
                self.assertNotIn(other, body)

    async def test_switching_account_rotates_the_cookie_without_reusing_prior_identity(self):
        self.create()
        self.create('Reception', RECEPTION_PASSWORD)
        gate = await self.staff_cookie()
        status, headers, _ = await self.login('Reception', RECEPTION_PASSWORD, cookie=gate)
        self.assertEqual(status, 303)
        reception = cookie_value(headers)
        self.assertNotEqual(gate, reception)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=gate))[0], 401)
        status, _, body = await request(self.app, 'GET', '/', cookie=reception)
        self.assertEqual(status, 200)
        self.assertIn(b'Reception', body)
        self.assertNotIn(b'Main Gate', body)

    async def test_operator_cannot_access_admin_controls_or_manage_accounts(self):
        self.create()
        operator = await self.staff_cookie()
        status, _, body = await request(self.app, 'GET', '/', cookie=operator)
        self.assertEqual(status, 200)
        self.assertNotIn(b'href="/admin"', body)
        status, _, body = await request(self.app, 'GET', '/admin?section=post-accounts', cookie=operator)
        self.assertEqual(status, 200)
        self.assertIn(b'Administrator password', body)
        self.assertNotIn(b'Post accounts are Operators', body)
        status, _, _ = await self.manage(operator, 'not-an-admin-token', action='create', name='Hidden Privilege',
                                        password=GATE_PASSWORD, confirmation=GATE_PASSWORD, enabled='yes', role='administrator')
        self.assertEqual(status, 403)
        self.assertEqual(accounts.account_count(self.store), 1)

    async def test_administrator_create_requires_its_session_and_valid_csrf(self):
        admin, csrf = await self.admin_session()
        fields = {'action': 'create', 'name': 'Main Gate', 'password': GATE_PASSWORD,
                  'confirmation': GATE_PASSWORD, 'enabled': 'yes'}
        for cookie, token in (('', csrf), (admin, ''), (admin, 'invalid-csrf')):
            with self.subTest(cookie=bool(cookie), token=bool(token)):
                status, _, _ = await self.manage(cookie, token, **fields)
                self.assertEqual(status, 403)
                self.assertEqual(accounts.account_count(self.store), 0)
        with patch('platelog.post_accounts.password_verifier', return_value=self.verifiers[GATE_PASSWORD]):
            status, headers, _ = await self.manage(admin, csrf, **fields)
        self.assertEqual(status, 303)
        self.assertIn(b'section=post-accounts', headers[b'location'])
        saved = accounts.list_accounts(self.store)
        self.assertEqual([(row['username'], row['role']) for row in saved], [('Main Gate', 'operator')])
        self.assertEqual((await self.login('main gate', GATE_PASSWORD))[0], 303)

    async def test_reset_disables_old_credentials_and_existing_cookie_immediately(self):
        saved = self.create()
        operator = await self.staff_cookie()
        admin, csrf = await self.admin_session()
        with patch('platelog.post_accounts.password_verifier', return_value=self.verifiers[NEW_PASSWORD]):
            status, _, _ = await self.manage(admin, csrf, action='password', id=saved['id'], revision=saved['revision'],
                                            password=NEW_PASSWORD, confirmation=NEW_PASSWORD)
        self.assertEqual(status, 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=operator))[0], 401)
        self.assertEqual((await self.login('Main Gate', GATE_PASSWORD))[0], 401)
        self.assertEqual((await self.login('Main Gate', NEW_PASSWORD))[0], 303)
        status, _, _ = await self.manage(admin, csrf, action='revoke', id=saved['id'], revision=saved['revision'], confirm='yes')
        self.assertEqual(status, 409)

    async def test_disable_and_revoke_invalidate_only_the_target_post_sessions(self):
        gate = self.create()
        reception = self.create('Reception', RECEPTION_PASSWORD)
        gate_cookie = await self.staff_cookie()
        reception_cookie = await self.staff_cookie('Reception', RECEPTION_PASSWORD)
        admin, csrf = await self.admin_session()
        status, _, _ = await self.manage(admin, csrf, action='enabled', id=gate['id'], revision=gate['revision'], enabled='no', confirm='yes')
        self.assertEqual(status, 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=gate_cookie))[0], 401)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=reception_cookie))[0], 200)
        status, _, _ = await self.manage(admin, csrf, action='revoke', id=reception['id'], revision=reception['revision'], confirm='yes')
        self.assertEqual(status, 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=reception_cookie))[0], 401)
        self.assertEqual((await self.login('Reception', RECEPTION_PASSWORD))[0], 303)

    async def test_first_named_account_retires_legacy_cookie_and_blank_or_staff_password_login(self):
        legacy = await self.staff_cookie('Staff', LEGACY_PASSWORD)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=legacy))[0], 200)
        self.create()
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=legacy))[0], 401)
        for username in ('', 'Staff', 'Random User'):
            with self.subTest(username=username):
                self.assertEqual((await self.login(username, LEGACY_PASSWORD))[0], 401)
        self.assertEqual((await self.login('Main Gate', GATE_PASSWORD))[0], 303)

    async def test_all_disabled_accounts_never_restore_legacy_staff_access(self):
        self.create(enabled=False)
        self.assertEqual(accounts.enabled_count(self.store), 0)
        for username, password in (('Staff', LEGACY_PASSWORD), ('', LEGACY_PASSWORD), ('Main Gate', GATE_PASSWORD)):
            with self.subTest(username=username):
                self.assertEqual((await self.login(username, password))[0], 401)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 401)
        status, _, body = await request(self.app, 'GET', '/login')
        self.assertEqual(status, 200)
        self.assertNotIn(b'value="Staff"', body)

    async def test_success_keeps_safe_search_destination_and_rejects_unsafe_destinations(self):
        self.create()
        destination = '/search?range=relative&duration=10&unit=minutes&plate=SYNTHETIC'
        status, headers, _ = await self.login('MAIN  GATE', GATE_PASSWORD, next=destination)
        self.assertEqual(status, 303)
        self.assertEqual(headers[b'location'].decode(), destination)
        for unsafe in ('https://example.invalid/private', '//example.invalid/private', '/admin?section=post-accounts'):
            with self.subTest(unsafe=unsafe):
                status, headers, _ = await self.login('Main Gate', GATE_PASSWORD, next=unsafe)
                self.assertEqual(status, 303)
                self.assertEqual(headers[b'location'], b'/')

    async def test_bad_credentials_are_uniform_and_do_not_echo_attempted_usernames(self):
        self.create('PrivateGateIdentity')
        replies = []
        for username in ('PrivateGateIdentity', 'UnknownPrivateIdentity'):
            status, _, body = await self.login(username, 'Wrong synthetic passphrase!')
            self.assertEqual(status, 401)
            self.assertIn(b'Incorrect username or password.', body)
            self.assertNotIn(username.encode(), body)
            replies.append(body)
        self.assertEqual(replies[0], replies[1])

    async def test_unavailable_archive_records_failed_search_without_false_success(self):
        saved = self.create()
        operator = await self.staff_cookie()
        with patch('platelog.store.Store.passage_page', side_effect=ArchiveUnavailable('Synthetic archive unavailable.')):
            status, _, _ = await request(self.app, 'GET', '/search?range=all', cookie=operator)
        self.assertEqual(status, 503)
        activity, _, _ = accounts.activity_page(self.store)
        searches = [row for row in activity if row['action'] == 'search']
        self.assertEqual([(row['account_id'], row['account_name'], row['outcome']) for row in searches],
                         [(saved['id'], 'Main Gate', 'failed')])

    async def test_rate_limit_is_per_peer_and_does_not_distinguish_known_from_unknown_usernames(self):
        self.create()
        for index in range(5):
            username = 'Main Gate' if index % 2 else 'Unknown Post'
            self.assertEqual((await self.login(username, 'Wrong synthetic passphrase!', peer='192.0.2.10'))[0], 401)
        for username in ('Main Gate', 'Unknown Post'):
            status, _, body = await self.login(username, GATE_PASSWORD, peer='192.0.2.10')
            self.assertEqual(status, 429)
            self.assertIn(b'Try again in five minutes.', body)
        self.assertEqual((await self.login('Main Gate', GATE_PASSWORD, peer='192.0.2.11'))[0], 303)


if __name__ == '__main__':
    unittest.main()
