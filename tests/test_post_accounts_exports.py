"""Exports belong to one login session and stop when that access is revoked."""
import asyncio
import base64
import json
import re
import tempfile
import threading
import time
import unittest
from contextlib import suppress
from datetime import timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from platelog import post_accounts, preview
from platelog.axis import parse_event
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request


PASSWORD = "Synthetic operator account passphrase!"
REPLACEMENT = "Replacement operator account passphrase!"


class PostAccountExportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.main = post_accounts.create_account(self.store, "Main Gate", PASSWORD)
        self.reception = post_accounts.create_account(self.store, "Reception", PASSWORD)
        self.store.set_register_access(True, "")
        self.store.save_camera("entry", "none", "", "")
        picture = BytesIO()
        Image.new("RGB", (24, 16), "navy").save(picture, format="JPEG")
        body = payload(1_800_000_000_000, 1, "SYNTH001", "new")
        body["carID"] = "synthetic-account-export"
        body["ImageArray"] = [{"BinaryImage": base64.b64encode(picture.getvalue()).decode()}]
        self.store.save("entry", parse_event("application/json", json.dumps(body).encode()))
        self.app = make_preview(self.store.database.parent, "platelog.example.internal", timezone.utc,
                                persistent=True, allow_http_admin=False)
        self.main_cookie = await self.login("Main Gate")
        self.same_post_cookie = await self.login("Main Gate")
        self.reception_cookie = await self.login("Reception")
        self.assertNotEqual(self.main_cookie, self.same_post_cookie)

    async def login(self, username, password=PASSWORD):
        status, headers, _ = await request(self.app, "POST", "/login",
                                           fields={"username": username, "password": password})
        self.assertEqual(status, 303)
        return cookie_value(headers)

    async def call(self, path, cookie=None, method="GET", fields=None):
        return await request(self.app, method, path, fields=fields,
                             cookie=self.main_cookie if cookie is None else cookie)

    async def held_export(self, callback, *, photos=False):
        """Hold the real workbook renderer after authorization and data reading."""
        started, release = threading.Event(), threading.Event()
        original = preview.excel_report
        export_id = "d" * 32

        def render(*args, **kwargs):
            started.set()
            if not release.wait(10):
                raise RuntimeError("Synthetic workbook hold timed out")
            return original(*args, **kwargs)

        with patch("platelog.preview.excel_report", render):
            running = asyncio.create_task(self.call("/register/export?photos=" + str(photos).lower() + "&export_id=" + export_id))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                await callback(export_id)
            finally:
                release.set()
                if not running.done():
                    with suppress(Exception):
                        await asyncio.wait_for(asyncio.shield(running), 5)
            return await running

    async def test_progress_and_cancellation_are_private_to_one_session_even_at_same_post(self):
        async def inspect(export_id):
            status_path = "/register/export/status/" + export_id
            cancel_path = "/register/export/cancel/" + export_id
            status, _, body = await self.call(status_path)
            self.assertEqual(status, 200)
            self.assertEqual(set(json.loads(body)), {"stage", "completed", "total"})
            self.assertNotIn(b"Main Gate", body)
            self.assertNotIn(self.main_cookie.encode(), body)
            for other in (self.reception_cookie, self.same_post_cookie):
                with self.subTest(other_session=other == self.same_post_cookie):
                    self.assertEqual((await self.call(status_path, other))[0], 404)
                    self.assertEqual((await self.call(cancel_path, other, "POST"))[0], 404)
            self.assertEqual((await self.call(status_path))[0], 200, "Other sessions must not cancel the owner export")
            self.assertEqual((await self.call(cancel_path, method="POST"))[0], 200)

        status, headers, body = await self.held_export(inspect, photos=True)
        self.assertEqual(status, 499)
        self.assertNotIn(b"content-disposition", headers)
        self.assertFalse(body.startswith(b"PK"))
        self.assertFalse(preview._excel_export_lock.locked())
        self.assertEqual((await self.call("/register/export/status/" + "d" * 32))[0], 404)
        self.assertEqual((await self.call("/register/export?photos=false", self.reception_cookie))[0], 200)

    async def test_many_worker_checkpoints_do_not_repeat_account_database_validation(self):
        original_build = preview.build_export
        repeated_checkpoint_validations = []
        # Patch only this module's clock reference; asyncio and the rest of the
        # process retain their real clocks and request timeouts.
        clock = SimpleNamespace(monotonic=lambda: fixed_time, time_ns=time.time_ns)
        fixed_time = time.monotonic()
        with patch.object(post_accounts, "session_account", wraps=post_accounts.session_account) as validate:
            def many_checkpoints(*args, check_cancelled, **kwargs):
                before = validate.call_count
                for _ in range(1000):
                    check_cancelled()
                repeated_checkpoint_validations.append(validate.call_count - before)
                return original_build(*args, check_cancelled=check_cancelled, **kwargs)

            with patch("platelog.preview.time", clock), patch("platelog.preview.build_export", many_checkpoints):
                status, headers, body = await self.call("/register/export?photos=true")
            self.assertEqual(status, 200)
            self.assertIn(b".xlsx", headers[b"content-disposition"])
            self.assertEqual(len(repeated_checkpoint_validations), 1)
            self.assertLessEqual(repeated_checkpoint_validations[0], 1,
                                 "A burst of worker checkpoints must not reconnect for every photo")
            self.assertGreaterEqual(validate.call_count, 2, "The request and final response still require fresh authorization")
            self.assertLessEqual(validate.call_count, 6)
        with ZipFile(BytesIO(body)) as book:
            self.assertIn(b"SYNTH001", book.read("xl/worksheets/sheet2.xml"))
            self.assertTrue(any(name.startswith("xl/media/") for name in book.namelist()))
        self.assertFalse(preview._excel_export_lock.locked())

    async def assert_invalidation_stops_bytes(self, action):
        async def invalidate(export_id):
            if action == "disable":
                post_accounts.set_enabled(self.store, self.main["id"], self.main["revision"], False)
            elif action == "reset":
                post_accounts.reset_password(self.store, self.main["id"], self.main["revision"], REPLACEMENT)
            elif action == "revoke":
                post_accounts.revoke_sessions(self.store, self.main["id"], self.main["revision"])
            else:
                raise AssertionError("Unsupported synthetic mutation")
            self.assertEqual((await self.call("/register/export/status/" + export_id))[0], 401)
            self.assertEqual((await self.call("/register/export/status/" + export_id, self.reception_cookie))[0], 404)

        status, headers, body = await self.held_export(invalidate)
        self.assertEqual(status, 401)
        self.assertNotIn(b"content-disposition", headers)
        self.assertFalse(body.startswith(b"PK"))
        self.assertFalse(preview._excel_export_lock.locked())
        self.assertEqual((await self.call("/register/export/status/" + "d" * 32, self.reception_cookie))[0], 404)
        self.assertEqual((await self.call("/register/export?photos=false", self.reception_cookie))[0], 200)
        rows, _, _ = post_accounts.activity_page(self.store)
        self.assertTrue(any(row["action"] == "export" and row["outcome"] == "denied" and row["account_id"] == self.main["id"] for row in rows))

    async def test_disable_during_render_denies_download_and_releases_export_lock(self):
        await self.assert_invalidation_stops_bytes("disable")

    async def test_password_reset_during_render_denies_download_and_releases_export_lock(self):
        await self.assert_invalidation_stops_bytes("reset")
        current_cookie = await self.login("Main Gate", REPLACEMENT)
        self.assertEqual((await self.call("/register/export?photos=false", current_cookie))[0], 200)

    async def test_revoke_during_render_denies_download_and_releases_export_lock(self):
        await self.assert_invalidation_stops_bytes("revoke")
        current_cookie = await self.login("Main Gate")
        self.assertEqual((await self.call("/register/export?photos=false", current_cookie))[0], 200)

    async def test_logout_during_render_revokes_only_that_session_and_denies_download(self):
        _, _, live = await self.call("/")
        csrf = re.search(rb'name="csrf" value="([^\"]+)"', live).group(1).decode()

        async def logout(export_id):
            self.assertEqual((await self.call("/logout", method="POST", fields={"csrf": csrf}))[0], 303)
            self.assertEqual((await self.call("/register/export/status/" + export_id))[0], 401)
            self.assertEqual((await self.call("/register/export/status/" + export_id, self.same_post_cookie))[0], 404)

        status, headers, body = await self.held_export(logout)
        self.assertEqual(status, 401)
        self.assertNotIn(b"content-disposition", headers)
        self.assertFalse(body.startswith(b"PK"))
        self.assertFalse(preview._excel_export_lock.locked())
        self.assertEqual((await self.call("/register/export?photos=false", self.same_post_cookie))[0], 200)
