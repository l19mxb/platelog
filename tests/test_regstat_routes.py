"""Admin-only kiosk setup and source replacement must preserve camera scope."""

from contextlib import closing
import re
import unittest

from platelog import regstat
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from test_optional_access import AccessFixture, OPERATOR_PASSWORD, verifiers
from test_tester import request


class RegstatSetupTests(AccessFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store.save_camera('entry', 'basic', 'entry', verifiers()[OPERATOR_PASSWORD])
        self.cookie, self.csrf = await self.admin_session()

    def fields(self, **changes):
        return {'csrf': self.csrf, 'camera': 'entry', 'revision': regstat.load_settings(self.store, 'entry')['revision'],
                'camera_revision': self.store.setting('camera_revision:entry') or '',
                'enabled': 'yes', 'hold_seconds': '30', **changes}

    async def save(self, fields, *, cookie=None):
        return await request(self.app, 'POST', '/admin/regstat', fields=fields,
                             cookie=self.cookie if cookie is None else cookie)

    async def test_only_admin_with_csrf_can_enable_and_screen_link_is_explicit(self):
        self.create_account()
        operator = await self.operator_cookie()
        for cookie in ('', operator):
            self.assertEqual((await self.save(self.fields(), cookie=cookie))[0], 403)
        self.assertEqual((await self.save(self.fields(csrf='wrong')))[0], 403)
        self.assertFalse(regstat.load_settings(self.store, 'entry')['enabled'])
        status, _, _ = await self.save(self.fields())
        self.assertEqual(status, 303)
        status, _, page = await request(self.app, 'GET', '/admin?section=axis-cameras&camera=entry', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'href="/REGSTAT/entry"', page)
        self.assertIn(b'name="camera_revision"', page)
        self.assertIn(b'Require sign-in for this screen', page)
        self.assertFalse(regstat.load_settings(self.store, 'entry')['require_login'])
        # Opening one explicitly public kiosk does not open normal Plate log.
        self.assertEqual((await request(self.app, 'GET', '/REGSTAT/entry'))[0], 200)
        self.assertEqual((await request(self.app, 'GET', '/'))[0], 303)

    async def test_full_option_form_fits_limit_and_private_setting_is_saved(self):
        fields = self.fields(require_login='yes', flash='yes', sound='yes', hold_seconds='45')
        self.assertEqual((await self.save(fields))[0], 303)
        saved = regstat.load_settings(self.store, 'entry')
        self.assertEqual({key: saved[key] for key in ('enabled', 'require_login', 'flash', 'sound', 'hold_seconds')},
                         dict(enabled=True, require_login=True, flash=True, sound=True, hold_seconds=45))
        self.assertEqual((await request(self.app, 'GET', '/api/regstat/entry'))[0], 401)

    async def test_invalid_options_or_unknown_source_do_not_change_settings(self):
        for changes in ({'sound': 'maybe'}, {'hold_seconds': '0'}, {'hold_seconds': '301'},
                        {'hold_seconds': 'not-a-number'}, {'camera': 'missing'}, {'camera': '../entry'}):
            with self.subTest(changes=changes):
                self.assertEqual((await self.save(self.fields(**changes)))[0], 400)
                self.assertFalse(regstat.load_settings(self.store, 'entry')['enabled'])

    async def test_stale_kiosk_or_replaced_camera_form_is_rejected(self):
        original = self.fields()
        self.assertEqual((await self.save(original))[0], 303)
        self.assertEqual((await self.save({**original, 'sound': 'yes'}))[0], 409)
        self.assertFalse(regstat.load_settings(self.store, 'entry')['sound'])
        # Even an initial empty kiosk revision cannot match a replacement source.
        self.store.save_camera('new-entry', 'basic', 'new-entry', verifiers()[OPERATOR_PASSWORD])
        old = self.fields(camera='new-entry', revision='',
                          camera_revision=self.store.setting('camera_revision:new-entry'))
        self.store.remove_camera('new-entry', expected_revision=old['camera_revision'])
        self.store.save_camera('new-entry', 'basic', 'replacement', verifiers()[OPERATOR_PASSWORD])
        self.assertEqual((await self.save(old))[0], 409)
        self.assertFalse(regstat.load_settings(self.store, 'new-entry')['enabled'])

    async def test_tester_screen_configuration_does_not_enable_commissioning_intake(self):
        self.assertFalse(self.store.tester_enabled())
        self.assertEqual((await self.save(self.fields(camera=TESTER_CAMERA, camera_revision='', revision='')))[0], 303)
        self.assertFalse(self.store.tester_enabled())
        self.assertEqual((await request(self.app, 'GET', f'/REGSTAT/{TESTER_CAMERA}'))[0], 404)
        self.store.set_tester_enabled(True)
        self.assertEqual((await request(self.app, 'GET', f'/REGSTAT/{TESTER_CAMERA}'))[0], 200)

    async def test_disabled_and_unknown_endpoints_are_not_cached_or_listed(self):
        for path in ('/REGSTAT/entry', '/api/regstat/entry', '/REGSTAT/missing', '/api/regstat/missing'):
            status, headers, _ = await request(self.app, 'GET', path)
            self.assertEqual(status, 404)
            self.assertIn(b'no-store', headers[b'cache-control'])
        status, _, body = await request(self.app, 'GET', '/REGSTAT')
        self.assertEqual(status, 200)
        self.assertNotIn(b'/REGSTAT/entry', body)

    async def test_kiosk_assets_work_with_the_existing_strict_content_security_policy(self):
        self.assertEqual((await self.save(self.fields()))[0], 303)
        status, headers, body = await request(self.app, 'GET', '/REGSTAT/entry')
        self.assertEqual(status, 200)
        self.assertIn(b"script-src 'self'", headers[b'content-security-policy'])
        self.assertNotIn(b'unsafe-inline', headers[b'content-security-policy'])
        self.assertIn(b'href="/regstat.css"', body)
        self.assertIn(b'src="/regstat.js"', body)
        self.assertNotIn(b'<style>', body)
        self.assertNotIn(b'<script>\n', body)
        for path, content, mime in (('/regstat.css', regstat.CSS, b'text/css'),
                                    ('/regstat.js', regstat.SCRIPT, b'application/javascript')):
            code, asset_headers, asset = await request(self.app, 'GET', path)
            self.assertEqual(code, 200)
            self.assertEqual(asset.decode(), content)
            self.assertIn(mime, asset_headers[b'content-type'])


class RegstatIndexMigrationTests(unittest.TestCase):
    def test_new_index_is_only_schema_change_and_startup_is_idempotent(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root))
            with closing(store.connect()) as db, db:
                db.execute('DROP INDEX regstat_camera_receipt')
                before = list(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"))
                settings = list(db.execute('SELECT rowid,* FROM settings ORDER BY rowid'))
            Store(Path(root))
            with closing(store.connect()) as db:
                after = list(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name!='regstat_camera_receipt' ORDER BY type,name"))
                self.assertEqual([tuple(row) for row in before], [tuple(row) for row in after])
                self.assertEqual([tuple(row) for row in settings], [tuple(row) for row in db.execute('SELECT rowid,* FROM settings ORDER BY rowid')])
                self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='regstat_camera_receipt'").fetchone())


if __name__ == '__main__':
    unittest.main()
