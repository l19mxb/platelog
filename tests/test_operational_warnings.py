import json
import re
import tempfile
import time
import unittest
from datetime import timezone
from pathlib import Path
from unittest.mock import patch

from platelog import camera_health
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_blacklist import cookie_value
from test_tester import request


class OperationalWarningsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.now = time.time_ns() // 1_000_000
        self.store.initialize_admin_password(password_verifier("Synthetic operations administrator"))
        with patch("platelog.store.time.time_ns", return_value=(self.now - 120_000) * 1_000_000):
            self.store.save_camera("entry", "none", "", "", silence_minutes=1)
            self.store.save_camera("exit", "none", "", "", silence_minutes=1)
            self.event = parse_event("application/json", json.dumps(payload(self.now, 1, "SYNTH42", "new")).encode())
            self.store.save("entry", self.event)
        self.store.save("exit", self.event)
        self.app = make_preview(self.store.database.parent, "platelog.example.internal", timezone.utc,
                                persistent=True, camera_online=True)
        status, headers, _ = await request(self.app, "POST", "/admin/login",
                                          fields={"password": "Synthetic operations administrator"})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)

    async def warnings(self, cookie=None):
        status, headers, body = await request(self.app, "GET", "/register/warnings",
                                              cookie=self.cookie if cookie is None else cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        return json.loads(body)

    async def test_camera_and_interrupted_backup_are_visible_without_exposing_paths(self):
        self.store.set_setting("backup_status", json.dumps({
            "result": "error", "phase": "interrupted", "message": str(self.store.database),
        }), "")
        issues = await self.warnings()
        self.assertEqual(issues["count"], 2)
        self.assertIn("entry has sent no events", issues["items"][0]["message"])
        self.assertIn("interrupted", issues["items"][1]["message"])
        self.assertNotIn(str(self.store.database), json.dumps(issues))
        self.assertEqual(issues["items"][0]["link"], "/admin?section=axis-cameras")
        _, _, live = await request(self.app, "GET", "/", cookie=self.cookie)
        self.assertIn(b"data-live-warnings", live)
        self.assertEqual(await self.warnings(cookie=""), {
            "count": 1, "items": [{"message": "PlateLog needs attention. Sign in to see the warnings."}],
        })

    async def test_replay_refreshes_contact_but_not_last_distinct_passage(self):
        before = camera_health.states(self.store, self.now, listener_online=True)
        self.assertTrue(before["entry"]["overdue"])
        self.assertFalse(before["exit"]["overdue"])
        self.assertTrue(self.store.save("entry", self.event)["duplicate"])
        self.assertEqual(camera_health.states(self.store, self.now, listener_online=True), before)
        self.assertTrue(self.store.save("entry", self.event, camera_revision=self.store.camera("entry")["revision"])["duplicate"])
        after = camera_health.states(self.store, self.now, listener_online=True)
        self.assertGreater(after["entry"]["contact_ms"], before["entry"]["contact_ms"])
        self.assertEqual(after["entry"]["passage_ms"], before["entry"]["passage_ms"])
        self.assertFalse(after["entry"]["overdue"])
        self.assertEqual((await self.warnings())["count"], 0)

    async def test_admin_can_adjust_threshold_and_disabled_sources_do_not_warn(self):
        status, _, body = await request(self.app, "GET", "/admin?section=axis-cameras&camera=entry", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b"Last contact", body)
        self.assertIn(b"Last passage", body)
        self.assertIn(b'type="number" name="silence_minutes"', body)
        csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        fields = {"csrf": csrf, "camera_id": "entry", "mode": "disabled", "silence_minutes": "1441"}
        self.assertEqual((await request(self.app, "POST", "/admin/cameras", cookie=self.cookie, fields=fields))[0], 400)
        fields["silence_minutes"] = "30"
        self.assertEqual((await request(self.app, "POST", "/admin/cameras", cookie=self.cookie, fields=fields))[0], 303)
        current = camera_health.states(self.store, self.now, listener_online=True)["entry"]
        self.assertEqual(current["silence_minutes"], 30)
        self.assertEqual(current["status"], "Disabled")
        self.assertEqual((await self.warnings())["count"], 0)
