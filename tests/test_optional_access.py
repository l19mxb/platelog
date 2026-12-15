"""Optional Plate log sign-in must preserve Admin and per-camera kiosk boundaries."""

from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from platelog import post_accounts, regstat
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from test_blacklist import cookie_value
from test_tester import request


ADMIN_PASSWORD = 'Synthetic optional-access administrator password!'
OPERATOR_PASSWORD = 'Synthetic optional-access operator password!'
TESTER_PASSWORD = 't' * 43


@lru_cache(maxsize=1)
def verifiers():
    return {password: password_verifier(password)
            for password in (ADMIN_PASSWORD, OPERATOR_PASSWORD, TESTER_PASSWORD)}


class AccessFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(verifiers()[ADMIN_PASSWORD])
        # Seed an existing valid pair; these route tests need no Windows link operation.
        self.pairing = self.root / 'tester-credentials.json'
        self.pairing.write_text(json.dumps({'username': TESTER_CAMERA, 'password': TESTER_PASSWORD,
                                           'verifier': verifiers()[TESTER_PASSWORD]}))
        self.app = self.application()

    def application(self):
        return make_preview(self.root, 'platelog.example.internal', persistent=True,
                            production=True, allow_http_admin=False, camera_online=True,
                            camera_port=8766, pilot_camera_transport='https')

    def create_account(self, username='Main Gate', *, enabled=True):
        with patch('platelog.post_accounts.password_verifier', return_value=verifiers()[OPERATOR_PASSWORD]):
            return post_accounts.create_account(self.store, username, OPERATOR_PASSWORD, enabled=enabled)

    def account_rows(self):
        with closing(self.store.connect()) as db:
            return [tuple(row) for row in db.execute('SELECT * FROM post_accounts ORDER BY id')]

    async def admin_session(self):
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        cookie = cookie_value(headers)
        status, _, page = await request(self.app, 'GET', '/admin?section=access', cookie=cookie)
        self.assertEqual(status, 200)
        csrf = re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode()
        return cookie, csrf

    async def operator_cookie(self, username='Main Gate', *, next='/'):
        status, headers, _ = await request(self.app, 'POST', '/login',
            fields={'username': username, 'password': OPERATOR_PASSWORD, 'next': next})
        self.assertEqual(status, 303)
        return cookie_value(headers)

    async def set_required(self, cookie, csrf, required):
        fields = {'csrf': csrf}
        if required:
            fields['required'] = 'yes'
        return await request(self.app, 'POST', '/admin/register-access', fields=fields, cookie=cookie)

    def configure_kiosk(self, camera, *, require_login):
        self.store.save_camera(camera, 'basic', camera, verifiers()[OPERATOR_PASSWORD])
        return regstat.save_settings(self.store, camera, enabled=True, require_login=require_login,
                                     flash=False, sound=False, hold_seconds=30)


class OptionalAccessTests(AccessFixture):
    async def test_new_production_deployment_requires_login_before_any_admin_choice(self):
        self.assertTrue(self.store.register_access()['required'])
        for path in ('/', '/search'):
            with self.subTest(path=path):
                status, headers, _ = await request(self.app, 'GET', path)
                self.assertEqual(status, 303)
                self.assertTrue(headers[b'location'].startswith(b'/login?'))
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 401)

    async def test_admin_can_make_access_optional_with_named_users_without_rewriting_accounts(self):
        self.create_account('Main Gate')
        self.create_account('Reception')
        accounts_before = self.account_rows()
        admin_before = self.store.setting('admin_password')
        pairing_before = self.pairing.read_bytes()
        cookie, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(cookie, csrf, False))[0], 303)
        for path in ('/', '/search', '/register/status', '/register/results', '/register/cameras', '/register/stats'):
            with self.subTest(path=path):
                self.assertEqual((await request(self.app, 'GET', path))[0], 200)
        self.assertEqual(self.account_rows(), accounts_before)
        self.assertEqual(self.store.setting('admin_password'), admin_before)
        self.assertEqual(self.pairing.read_bytes(), pairing_before)
        saved = self.store.register_access()
        self.assertFalse(saved['required'])
        self.app = self.application()
        self.assertEqual(self.store.register_access(), saved)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 200)
        # Optional access still allows a team to sign in for attribution.
        self.assertTrue(await self.operator_cookie())

    async def test_optional_access_does_not_open_admin_routes_or_remove_csrf(self):
        self.create_account()
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        operator = await self.operator_cookie()
        before = self.store.setting('register_access')
        for cookie, token in (('', csrf), (operator, csrf), (admin, 'invalid-csrf')):
            with self.subTest(cookie=bool(cookie), token_valid=token == csrf):
                status, _, _ = await request(self.app, 'POST', '/admin/register-access',
                                            fields={'csrf': token, 'required': 'yes'}, cookie=cookie)
                self.assertEqual(status, 403)
        self.assertEqual(self.store.setting('register_access'), before)
        for cookie in ('', operator):
            self.assertEqual((await request(self.app, 'GET', '/admin/backups/status', cookie=cookie))[0], 403)
            status, headers, _ = await request(self.app, 'GET', '/admin/alarms', cookie=cookie)
            self.assertEqual((status, headers[b'location']), (303, b'/admin'))
        status, _, page = await request(self.app, 'GET', '/admin?section=access')
        self.assertEqual(status, 200)
        self.assertIn(b'Administrator sign-in', page)
        self.assertNotIn(b'id="register-access"', page)

    async def test_reenabling_sign_in_restores_anonymous_boundary_and_preserves_valid_sessions(self):
        self.create_account()
        operator = await self.operator_cookie()
        accounts_before = self.account_rows()
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 200)
        self.assertEqual((await self.set_required(admin, csrf, True))[0], 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 401)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=operator))[0], 200)
        self.assertEqual(self.account_rows(), accounts_before)

    async def test_all_disabled_accounts_cannot_be_relocked_until_a_user_is_enabled(self):
        self.create_account(enabled=False)
        self.create_account('Reception', enabled=False)
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        before = self.store.setting('register_access')
        status, _, page = await self.set_required(admin, csrf, True)
        self.assertEqual(status, 400)
        self.assertIn(b'Enable a user account', page)
        self.assertEqual(self.store.setting('register_access'), before)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 200)
        self.assertEqual((await request(self.app, 'GET', '/admin?section=post-accounts', cookie=admin))[0], 200)

    async def test_revoked_operator_session_does_not_revive_when_access_becomes_required(self):
        account = self.create_account()
        operator = await self.operator_cookie()
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        post_accounts.revoke_sessions(self.store, account['id'], account['revision'])
        self.assertEqual((await self.set_required(admin, csrf, True))[0], 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=operator))[0], 401)
        renewed = await self.operator_cookie()
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=renewed))[0], 200)

    async def test_legacy_staff_cookie_revision_does_not_survive_access_policy_changes(self):
        self.store.set_register_access(True, verifiers()[OPERATOR_PASSWORD])
        operator = await self.operator_cookie('Staff')
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        self.assertEqual((await self.set_required(admin, csrf, True))[0], 303)
        self.assertEqual((await request(self.app, 'GET', '/register/status', cookie=operator))[0], 401)
        self.assertTrue(await self.operator_cookie('Staff'))

    async def test_invalid_toggle_does_not_change_policy_or_relax_https_authentication(self):
        self.create_account()
        admin, csrf = await self.admin_session()
        before = self.store.setting('register_access')
        status, _, _ = await request(self.app, 'POST', '/admin/register-access',
                                     fields={'csrf': csrf, 'required': 'unexpected'}, cookie=admin)
        self.assertEqual(status, 400)
        self.assertEqual(self.store.setting('register_access'), before)
        self.assertEqual((await request(self.app, 'POST', '/admin/login', scheme='http',
                                        fields={'password': ADMIN_PASSWORD}))[0], 403)


class KioskAccessTests(AccessFixture):
    async def test_revocation_during_status_read_does_not_release_the_response(self):
        account = self.create_account()
        self.configure_kiosk('private-gate', require_login=True)
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        operator = await self.operator_cookie()
        original = regstat.latest_status

        def revoke_after_read(*args, **kwargs):
            result = original(*args, **kwargs)
            post_accounts.revoke_sessions(self.store, account['id'], account['revision'])
            result['private_marker'] = 'SYNTHETIC_PRIVATE_REGSTAT_RESPONSE'
            return result

        with patch('platelog.regstat.latest_status', side_effect=revoke_after_read) as read:
            status, headers, body = await request(self.app, 'GET', '/api/regstat/private-gate', cookie=operator)
        self.assertEqual(status, 401)
        self.assertIn(b'no-store', headers[b'cache-control'])
        self.assertNotIn(b'SYNTHETIC_PRIVATE_REGSTAT_RESPONSE', body)
        read.assert_called_once()

    async def test_enabling_kiosk_login_during_read_does_not_release_the_public_response(self):
        self.create_account()
        self.configure_kiosk('public-gate', require_login=False)
        original = regstat.latest_status

        def protect_after_read(*args, **kwargs):
            result = original(*args, **kwargs)
            regstat.save_settings(self.store, 'public-gate', enabled=True, require_login=True,
                                  flash=False, sound=False, hold_seconds=30)
            result['private_marker'] = 'SYNTHETIC_PRIVATE_REGSTAT_RESPONSE'
            return result

        with patch('platelog.regstat.latest_status', side_effect=protect_after_read) as read:
            status, headers, body = await request(self.app, 'GET', '/api/regstat/public-gate')
        self.assertEqual(status, 409)
        self.assertIn(b'no-store', headers[b'cache-control'])
        self.assertNotIn(b'SYNTHETIC_PRIVATE_REGSTAT_RESPONSE', body)
        read.assert_called_once()
        self.assertEqual((await request(self.app, 'GET', '/api/regstat/public-gate'))[0], 401)

    async def test_protected_kiosk_requires_a_real_session_even_when_plate_log_is_public(self):
        account = self.create_account()
        self.configure_kiosk('private-gate', require_login=True)
        admin, csrf = await self.admin_session()
        self.assertEqual((await self.set_required(admin, csrf, False))[0], 303)
        status, headers, _ = await request(self.app, 'GET', '/REGSTAT/private-gate')
        self.assertEqual(status, 303)
        self.assertEqual(parse_qs(urlsplit(headers[b'location'].decode()).query)['next'], ['/REGSTAT/private-gate'])
        for path in ('/api/regstat/private-gate', '/api/regstat/private-gate?camera=public-gate'):
            self.assertEqual((await request(self.app, 'GET', path))[0], 401)
        operator = await self.operator_cookie()
        for cookie in (operator, admin):
            for path in ('/REGSTAT/private-gate', '/api/regstat/private-gate'):
                with self.subTest(path=path, admin=cookie == admin):
                    self.assertEqual((await request(self.app, 'GET', path, cookie=cookie))[0], 200)
        self.assertEqual((await request(self.app, 'GET', '/api/regstat/private-gate',
                                        cookie=operator, scheme='http'))[0], 401)
        post_accounts.set_enabled(self.store, account['id'], account['revision'], False)
        self.assertEqual((await request(self.app, 'GET', '/api/regstat/private-gate', cookie=operator))[0], 401)
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 200)

    async def test_public_kiosk_does_not_open_the_plate_log_or_other_camera_screens(self):
        self.configure_kiosk('public-gate', require_login=False)
        self.configure_kiosk('private-gate', require_login=True)
        before = self.store.setting('register_access')
        for path in ('/REGSTAT/public-gate', '/api/regstat/public-gate'):
            status, headers, _ = await request(self.app, 'GET', path)
            self.assertEqual(status, 200)
            self.assertIn(b'no-store', headers[b'cache-control'])
        self.assertEqual((await request(self.app, 'GET', '/register/status'))[0], 401)
        self.assertEqual((await request(self.app, 'GET', '/REGSTAT/private-gate'))[0], 303)
        self.assertEqual((await request(self.app, 'GET', '/api/regstat/private-gate'))[0], 401)
        self.assertEqual(self.store.setting('register_access'), before)

    async def test_safe_kiosk_login_destination_and_unsafe_redirect_rejection(self):
        self.create_account()
        self.configure_kiosk('private-gate', require_login=True)
        status, headers, _ = await request(self.app, 'POST', '/login', fields={
            'username': 'Main Gate', 'password': OPERATOR_PASSWORD, 'next': '/REGSTAT/private-gate'})
        self.assertEqual((status, headers[b'location']), (303, b'/REGSTAT/private-gate'))
        for unsafe in ('https://example.invalid/', '//example.invalid/', '/admin', '/REGSTAT/../admin',
                       '/REGSTAT/%2e%2e', '/REGSTAT/private-gate\\evil', '/REGSTAT/private-gate#fragment'):
            with self.subTest(destination=unsafe):
                status, headers, _ = await request(self.app, 'POST', '/login', fields={
                    'username': 'Main Gate', 'password': OPERATOR_PASSWORD, 'next': unsafe})
                self.assertEqual((status, headers[b'location']), (303, b'/'))

    async def test_only_admin_with_csrf_can_change_kiosk_access_policy(self):
        self.create_account()
        self.store.save_camera('gate-a', 'basic', 'gate-a', verifiers()[OPERATOR_PASSWORD])
        admin, csrf = await self.admin_session()
        operator = await self.operator_cookie()
        before = self.store.setting(regstat.setting_key('gate-a'))
        for cookie, token in (('', csrf), (operator, csrf), (admin, 'wrong-csrf')):
            with self.subTest(admin=cookie == admin, token_valid=token == csrf):
                status, _, _ = await request(self.app, 'POST', '/admin/regstat', cookie=cookie, fields={
                    'csrf': token, 'camera': 'gate-a', 'revision': '', 'enabled': 'yes', 'hold_seconds': '30'})
                self.assertEqual(status, 403)
                self.assertEqual(self.store.setting(regstat.setting_key('gate-a')), before)


if __name__ == '__main__':
    unittest.main()
