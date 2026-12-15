"""Explicit Admin removal retains source history and requires fresh confirmation."""
import json
import re
import tempfile
import unittest
from datetime import timezone
from pathlib import Path

from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from test_blacklist import cookie_value
from test_tester import request


class CameraRemovalAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        password = 'Synthetic administrator for camera removal!'
        self.store.initialize_admin_password(password_verifier(password))
        self.store.save_camera('entry', 'basic', 'camera-user', password_verifier('Synthetic camera credential!'))
        self.app = make_preview(self.store.database.parent, 'platelog.example.internal', timezone.utc, persistent=True)
        status, headers, _ = await request(self.app, 'POST', '/admin/login', fields={'password': password})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, body = await self.get('/admin/cameras/remove?camera=entry')
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        self.revision = re.search(rb'name="revision" value="([^"]*)"', body).group(1).decode()

    async def get(self, path, *, cookie=None):
        return await request(self.app, 'GET', path, cookie=self.cookie if cookie is None else cookie)

    async def remove(self, **extra):
        fields = {'csrf': self.csrf, 'camera_id': 'entry', 'revision': self.revision, 'confirm': 'yes', **extra}
        return await request(self.app, 'POST', '/admin/cameras/remove', fields=fields, cookie=self.cookie)

    async def test_remove_is_explicit_and_history_remains_searchable(self):
        event = parse_event('application/json', json.dumps(payload(1_800_000_000_000, 1, 'SYNTH001', 'new')).encode())
        passage = self.store.save('entry', event)['passage_id']
        _, _, body = await self.get('/admin?section=axis-cameras')
        self.assertIn(b'aria-label="Remove entry"', body)
        self.assertNotIn(b'aria-label="Remove Tester"', body)
        status, _, _ = await self.remove(confirm='')
        self.assertEqual(status, 400)
        self.assertIsNotNone(self.store.camera('entry'))
        status, headers, _ = await self.remove()
        self.assertEqual(status, 303)
        self.assertIn(b'camera_removed=true', headers[b'location'])
        self.assertIsNone(self.store.camera('entry'))
        self.assertIsNotNone(self.store.detail(passage))
        self.assertIn('entry', self.store.passage_cameras())

    async def test_stale_confirmation_cannot_remove_edited_camera(self):
        self.store.save_camera('entry', 'basic', 'camera-user', '')
        self.assertEqual((await self.remove())[0], 409)
        self.assertIsNotNone(self.store.camera('entry'))

    async def test_csrf_and_admin_are_required(self):
        self.assertEqual((await self.get('/admin/cameras/remove?camera=entry', cookie=''))[0], 403)
        self.assertEqual((await self.remove(csrf='invalid'))[0], 403)
        status, _, _ = await request(self.app, 'POST', '/admin/cameras/remove', fields={
            'camera_id': 'entry', 'confirm': 'yes', 'revision': self.revision, 'csrf': self.csrf})
        self.assertEqual(status, 403)
        self.assertIsNotNone(self.store.camera('entry'))

    async def test_tester_cannot_be_removed_and_get_never_mutates(self):
        before = dict(self.store.camera('entry'))
        self.assertEqual((await self.get('/admin/cameras/remove?camera=entry'))[0], 200)
        self.assertEqual(dict(self.store.camera('entry')), before)
        self.assertEqual((await self.get('/admin/cameras/remove?camera=' + TESTER_CAMERA))[0], 400)
        self.assertEqual((await self.remove(camera_id=TESTER_CAMERA, revision=''))[0], 400)
        self.assertIn(TESTER_CAMERA, {row['id'] for row in self.store.cameras()})
