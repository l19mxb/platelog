"""Offline update staging is local, bounded and administrator-only."""

from datetime import timezone
import json
import os
from tempfile import TemporaryDirectory
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
import re
from unittest.mock import patch

from fastapi import FastAPI

from platelog.credentials import password_verifier
from platelog.preview import admin_routes
from platelog.recovery import RecoveryProfile
from platelog.store import Store
from platelog.update_admin import PACKAGE_NAME, STAGING_DIR, release_for, staged_update
from test_tester import request


class AdminOfflineUpdateTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = 'Synthetic update administrator password!'
        cls.verifier = password_verifier(cls.password)

    async def asyncSetUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.data = root / 'data'
        self.configuration = root / 'config'
        self.package = root / "PlateLog's release"
        self.configuration.mkdir()
        self.package.mkdir()
        self.store = Store(self.data)
        self.store.initialize_admin_password(self.verifier)
        self.profile = RecoveryProfile(self.configuration / 'recovery.json', self.data, self.package,
                                       self.configuration, (), {})
        self.current = {'commit': 'a' * 40, 'release_version': '1.2.0'}
        self.inspection = {'status': 'ready', 'current_commit': 'a' * 40, 'target_commit': 'b' * 40,
                           'target_version': '1.5.0', 'message': 'Ready'}
        self.app = FastAPI()
        with patch('platelog.update_admin.release_for', return_value=self.current):
            admin_routes(self.app, self.store, True, False, None, 443, None, timezone.utc, 8766, True, None,
                         'https', recovery_config=self.profile, production=True)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': self.password})
        self.assertEqual(status, 303)
        cookies = SimpleCookie()
        cookies.load(headers[b'set-cookie'].decode())
        self.cookie = '; '.join(f'{name}={value.value}' for name, value in cookies.items())
        status, _, page = await request(self.app, 'GET', '/admin?section=updates', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^\"]+)"', page).group(1).decode()
        self.assertIn(b'>Updates<', page)
        self.assertIn(b'Latest verified recovery backup', page)

    async def upload(self, payload, *, cookie=None, csrf=None, scheme='https', content_length=None):
        headers = [(b'content-type', b'application/zip'),
                   (b'x-platelog-csrf', (self.csrf if csrf is None else csrf).encode()),
                   (b'x-platelog-sha256', b'e' * 64)]
        if content_length is not None:
            headers.append((b'content-length', str(content_length).encode()))
        return await request(self.app, 'POST', '/admin/updates/stage', raw=payload,
                             cookie=self.cookie if cookie is None else cookie, scheme=scheme, extra_headers=headers)

    async def test_requires_admin_https_and_csrf_before_obtaining_a_stage(self):
        for arguments in ({'cookie': ''}, {'csrf': 'invalid'}, {'scheme': 'http'}):
            with self.subTest(arguments=arguments):
                self.assertEqual((await self.upload(b'raw', **arguments))[0], 403)
        self.assertFalse((self.data / STAGING_DIR).exists())

    async def test_preserves_valid_stage_and_only_shows_elevated_command(self):
        with patch('platelog.update_admin.inspect_update', return_value=self.inspection):
            response = await self.upload(b'approved zip bytes')
        self.assertEqual(response[0], 200)
        self.assertEqual(response[1][b'cache-control'], b'no-store')
        blocked = {**self.inspection, 'status': 'bridge_required', 'message': 'Install the intermediate release.'}
        with patch('platelog.update_admin.inspect_update', return_value=blocked):
            response = await self.upload(b'incompatible update')
        self.assertEqual(response[0], 409)
        self.assertEqual(json.loads(response[2])['status'], 'bridge_required')
        folder = self.data / STAGING_DIR
        self.assertEqual((folder / PACKAGE_NAME).read_bytes(), b'approved zip bytes')
        self.assertEqual(set(path.name for path in folder.iterdir()), {PACKAGE_NAME, 'staged.json'})
        _, _, page = await request(self.app, 'GET', '/admin?section=updates', cookie=self.cookie)
        self.assertIn(b'1.5.0', page)
        self.assertIn(b'PlateLog&#x27;&#x27;s release', page)
        self.assertIn(b'-UseStaged -ExpectedSha256', page)
        self.assertIn(b'&lt;SHA-256 from the approved release channel&gt;', page)
        self.assertIn(b'Windows PowerShell as Administrator', page)

    async def test_chunks_over_limit_and_missing_data_are_rejected(self):
        with patch('platelog.update_admin.MAX_UPDATE_ZIP_BYTES', 10):
            self.assertEqual((await self.upload(b'x' * 4, content_length=11))[0], 413)
            self.assertEqual((await self.upload(b'x' * 11))[0], 413)
            self.assertEqual((await self.upload(b''))[0], 400)
        self.assertEqual(list((self.data / STAGING_DIR).iterdir()), [])

    async def test_replaced_file_does_not_display_a_stale_stage(self):
        with patch('platelog.update_admin.inspect_update', return_value=self.inspection):
            self.assertEqual((await self.upload(b'approved zip bytes'))[0], 200)
        self.assertTrue(staged_update(self.data, self.current['commit']))
        (self.data / STAGING_DIR / PACKAGE_NAME).write_bytes(b'replacement')
        self.assertFalse(staged_update(self.data, self.current['commit']))

    async def test_update_history_reads_the_protected_status_summary(self):
        entry = {'state': 'rolled_back', 'from_commit': 'a' * 40, 'to_commit': 'b' * 40,
                 'at_utc': '2026-12-19T12:00:00Z', 'message': 'PRIVATE STATUS DETAILS'}
        status = {'schema_version': 1, **entry, 'history': [entry]}
        (self.configuration / 'update-status.json').write_text(json.dumps(status), encoding='utf-8')
        _, _, page = await request(self.app, 'GET', '/admin?section=updates', cookie=self.cookie)
        self.assertIn(b'Rolled back', page)
        self.assertIn(b'19 Dec 2026 12:00 UTC', page)
        self.assertNotIn(b'PRIVATE STATUS DETAILS', page)

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows package paths')
    def test_detects_native_windows_package_with_matching_recovery_profile(self):
        release = {**self.current, 'distribution': 'windows-server', 'launch_command': 'run',
                   'python_reference': '3.15.3', 'sqlite_reference': '3.53.4', 'openssl_reference': '3.5.10'}
        (self.package / 'SOURCE-REVISION.json').write_text(json.dumps(release), encoding='utf-8')
        self.assertEqual(release_for(self.profile, self.data), release)
        self.assertIsNone(release_for(self.profile, self.configuration))


if __name__ == '__main__':
    unittest.main()
