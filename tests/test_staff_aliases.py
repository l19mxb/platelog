import asyncio
import tempfile
import unittest
from pathlib import Path

from platelog.preview import make_preview
from platelog.receiver import make_camera_receiver
from platelog.credentials import password_verifier
from platelog.store import Store


def request(app, host, path="/healthz"):
    async def call():
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "http_version": "1.1", "method": "GET", "scheme": "https", "path": path,
                 "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", host.encode())], "client": ("192.168.86.52", 1234),
                 "server": ("127.0.0.1", 443)}
        messages = []
        finished = asyncio.Event()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await finished.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                finished.set()

        await asyncio.wait_for(app(scope, receive, send), 10)
        return next(message["status"] for message in messages if message["type"] == "http.response.start")

    return asyncio.run(call())


class StaffAliasTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)

    def test_explicit_ip_alias_preserves_dns_and_rejects_other_hosts(self):
        app = make_preview(self.data, "platelog.example.internal", staff_aliases=("192.168.86.70",))
        for host in ("platelog.example.internal", "192.168.86.70", "192.168.86.70:443"):
            with self.subTest(host=host):
                self.assertEqual(request(app, host), 200)
        for host in ("unapproved.example.internal", "192.168.86.71"):
            with self.subTest(host=host):
                self.assertEqual(request(app, host), 400)

    def test_alias_does_not_remove_staff_or_admin_authentication(self):
        Store(self.data).set_register_access(True, password_verifier("Synthetic staff passphrase 2026!"))
        app = make_preview(self.data, "platelog.example.internal", persistent=True,
                           allow_http_admin=False, staff_aliases=("192.168.86.70",))
        self.assertEqual(request(app, "192.168.86.70", "/"), 303)
        self.assertEqual(request(app, "192.168.86.70", "/admin"), 200)
        self.assertEqual(request(app, "192.168.86.70", "/admin/alarms"), 303)

    def test_camera_host_scope_is_unchanged(self):
        app = make_camera_receiver(self.data, "platelog.example.internal")
        self.assertEqual(request(app, "platelog.example.internal"), 404)
        self.assertEqual(request(app, "192.168.86.70"), 400)

    def test_alias_requires_an_exact_host(self):
        for alias in ("*", "*.example.internal", "https://192.168.86.70", "192.168.86.70:443", "", "bad host"):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                make_preview(self.data, "platelog.example.internal", staff_aliases=(alias,))
