"""Real ASGI upload races retain the exact camera authentication snapshot."""
import asyncio
import base64
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from platelog.credentials import password_verifier
from platelog.receiver import make_camera_receiver
from platelog.simulator import payload
from platelog.store import Store


class CameraRemovalReceiverTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = 'Synthetic camera password 2026!'
        cls.verifier = password_verifier(cls.password)
        cls.changed_password = 'Different synthetic camera password!'
        cls.changed_verifier = password_verifier(cls.changed_password)

    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='platelog-remove-receiver-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'basic', 'synthetic-camera', self.verifier)
        self.app = make_camera_receiver(self.root, 'camera-test.example.internal', production=True)
        event = payload(1_800_000_000_000, 1, 'SYNTH001', 'new')
        jpeg = (Path(__file__).parents[1] / 'platelog/fixtures/entry.jpg').read_bytes()
        event['ImageArray'] = [{'BinaryImage': base64.b64encode(jpeg).decode()}]
        self.body = json.dumps(event).encode()

    def header(self, password=None):
        raw = 'synthetic-camera:' + (self.password if password is None else password)
        return 'Basic ' + base64.b64encode(raw.encode()).decode()

    async def request(self, *, entered=None, release=None, password=None):
        complete = asyncio.Event()
        delivered = False
        messages = []
        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                if entered is not None:
                    entered.set()
                if release is not None:
                    await release.wait()
                return {'type': 'http.request', 'body': self.body, 'more_body': False}
            await complete.wait()
            return {'type': 'http.disconnect'}
        async def send(message):
            messages.append(message)
            if message['type'] == 'http.response.body' and not message.get('more_body', False):
                complete.set()
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'},
                 'http_version': '1.1', 'scheme': 'https', 'method': 'POST', 'root_path': '',
                 'path': '/api/axis/entry/events', 'raw_path': b'/api/axis/entry/events', 'query_string': b'',
                 'server': ('camera-test.example.internal', 8766), 'client': ('127.0.0.1', 12345),
                 'headers': [(b'host', b'camera-test.example.internal'), (b'content-type', b'application/json'),
                             (b'content-length', str(len(self.body)).encode()), (b'authorization', self.header(password).encode())]}
        await asyncio.wait_for(self.app(scope, receive, send), 8)
        status = next(m['status'] for m in messages if m['type'] == 'http.response.start')
        body = b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body')
        return status, body

    def evidence(self):
        with closing(self.store.connect()) as db:
            return {name: [tuple(row) for row in db.execute('SELECT rowid,* FROM ' + name + ' ORDER BY rowid')]
                    for name in ('passages', 'packets', 'images')}

    async def paused_request(self):
        entered, release = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(self.request(entered=entered, release=release))
        self.addAsyncCleanup(self.finish_request, task, release)
        # The receiver requests its body only after authenticating the header.
        await asyncio.wait_for(entered.wait(), 5)
        return task, release

    async def finish_request(self, task, release):
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def remove(self):
        return self.store.remove_camera('entry', expected_revision=self.store.camera('entry')['revision'])

    async def test_remove_while_authenticated_body_waits_rejects_without_writes(self):
        task, release = await self.paused_request()
        self.remove()
        release.set()
        status, _ = await task
        self.assertEqual(status, 401)
        self.assertEqual(self.evidence(), {'passages': [], 'packets': [], 'images': []})
        self.assertEqual(list(self.store.images.glob('*.jpg')), [])

    async def test_remove_recreate_same_credentials_rejects_old_snapshot_fresh_request_succeeds(self):
        old_revision = self.store.camera('entry')['revision']
        task, release = await self.paused_request()
        self.remove()
        self.store.save_camera('entry', 'basic', 'synthetic-camera', self.verifier)
        self.assertNotEqual(self.store.camera('entry')['revision'], old_revision)
        release.set()
        self.assertEqual((await task)[0], 401)
        self.assertEqual(self.evidence(), {'passages': [], 'packets': [], 'images': []})
        status, body = await self.request()
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['duplicate'])
        self.assertEqual({name: len(rows) for name, rows in self.evidence().items()}, {'passages': 1, 'packets': 1, 'images': 1})

    async def test_edit_during_authenticated_upload_invalidates_snapshot_and_old_credentials(self):
        task, release = await self.paused_request()
        self.store.save_camera('entry', 'basic', 'synthetic-camera', self.changed_verifier)
        release.set()
        self.assertEqual((await task)[0], 401)
        self.assertEqual((await self.request())[0], 401)
        self.assertEqual(self.evidence(), {'passages': [], 'packets': [], 'images': []})
        self.assertEqual((await self.request(password=self.changed_password))[0], 200)

    async def test_removed_source_cannot_acknowledge_old_duplicate_or_change_evidence(self):
        self.assertEqual((await self.request())[0], 200)
        before = self.evidence()
        photos = {p.name: p.read_bytes() for p in self.store.images.glob('*.jpg')}
        task, release = await self.paused_request()
        self.remove()
        release.set()
        self.assertEqual((await task)[0], 401)
        self.assertEqual(self.evidence(), before)
        self.assertEqual({p.name: p.read_bytes() for p in self.store.images.glob('*.jpg')}, photos)


if __name__ == '__main__':
    unittest.main()
