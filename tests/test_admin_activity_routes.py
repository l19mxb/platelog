"""Activity routes enforce Admin access and bounded, stable review windows."""

import csv
import html
import io
import re
import tempfile
import time
import unittest
from contextlib import closing
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from platelog import post_accounts
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.store import Store
from test_tester import request


ADMIN_PASSWORD = "Synthetic activity administrator password!"
STAFF_PASSWORD = "Synthetic activity operator password!"


def cookie(headers):
    value = SimpleCookie()
    value.load(headers[b"set-cookie"].decode())
    return "; ".join(f"{key}={part.value}" for key, part in value.items())


class AdminActivityRouteTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_verifier = password_verifier(ADMIN_PASSWORD)
        cls.staff_verifier = password_verifier(STAFF_PASSWORD)

    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(self.admin_verifier)
        self.store.set_register_access(True, self.staff_verifier)
        self.store.set_setting("display_timezone", "Australia/Sydney", "Set the site time zone")
        self.app = make_preview(self.root, "platelog.example.internal", ZoneInfo("Australia/Sydney"),
                                persistent=True, allow_http_admin=False)
        status, headers, _ = await request(self.app, "POST", "/admin/login", fields={"password": ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        self.admin_cookie = cookie(headers)
        self.now = time.time_ns() // 1_000_000

    def seed_admin(self, count=120):
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM admin_audit")
            db.executemany("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)",
                           ((self.now - count * 1000 + number * 1000, f"AUDIT-{number:03}") for number in range(count)))

    def seed_accounts(self, count=120):
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM account_activity")
            db.executemany("INSERT INTO account_activity(at_ms,account_name,action,outcome,client_ip) VALUES (?,?,?,?,?)",
                           ((self.now - count * 1000 + number * 1000, f"TEAM-{number:03}", "search", "success", "192.0.2.7")
                            for number in range(count)))

    def seed_delivery(self, result, detail, *, at):
        with closing(self.store.connect()) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            identity = f"{db.execute('SELECT count(*) FROM passages').fetchone()[0] + 1:032x}"
            db.execute("""INSERT INTO passages(id,camera,runtime_id,profile,area,first_ms,last_ms)
                          VALUES (?,?,?,?,?,?,?)""", (identity, "entry", identity, "1", "1", at, at))
            db.execute("""INSERT INTO alarm_runs(passage_id,camera,revision,due_ms,plate,result,result_ms,detail,deliveries)
                          VALUES (?,?,?,?,?,?,?,?,?)""", (identity, "entry", "r", at, "DEMO123", result, at, detail, "{}"))

    async def admin_get(self, path):
        return await request(self.app, "GET", path, cookie=self.admin_cookie)

    @staticmethod
    def section(body, heading):
        text = body.decode()
        return text.split(f"<h3>{heading}</h3>", 1)[1].split("</section>", 1)[0]

    async def test_system_recent_activity_pages_last_one_hundred_in_twenty_five_rows(self):
        self.seed_admin()
        status, _, body = await self.admin_get("/admin?section=system")
        self.assertEqual(status, 200)
        section = self.section(body, "Recent admin activity")
        self.assertEqual(section.count("<li>"), 25)
        self.assertIn("AUDIT-119", section)
        self.assertNotIn("AUDIT-094", section)
        self.assertIn("Showing 1–25 of 100", section)
        self.assertNotIn("Australia/Sydney", section)
        self.assertNotRegex(section, r"<time[^>]+title=")
        status, _, body = await self.admin_get("/admin?section=system&activity_page=4")
        self.assertEqual(status, 200)
        section = self.section(body, "Recent admin activity")
        self.assertEqual(section.count("<li>"), 25)
        self.assertIn("AUDIT-020", section)
        self.assertNotIn("AUDIT-019", section)

    async def test_accounts_activity_pages_last_one_hundred_without_time_zone_reference(self):
        self.seed_accounts()
        status, _, body = await self.admin_get("/admin?section=post-accounts&activity_page=4")
        self.assertEqual(status, 200)
        text = body.decode()
        activity = text.split('<table aria-label="Recent account activity">', 1)[1].split("</table>", 1)[0]
        self.assertEqual(activity.split("<tbody>")[1].count("<tr>"), 25)
        self.assertIn("TEAM-020", activity)
        self.assertNotIn("TEAM-019", activity)
        self.assertIn("Showing 76–100 of 100", text)
        self.assertNotIn("Australia/Sydney", text)
        self.assertNotRegex(activity, r"<time[^>]+title=")

    async def test_anonymous_and_operator_cannot_export_any_activity_kind(self):
        with patch("platelog.post_accounts.password_verifier", return_value=self.staff_verifier):
            post_accounts.create_account(self.store, "Main Gate", STAFF_PASSWORD)
        status, headers, _ = await request(self.app, "POST", "/login", fields={"username": "Main Gate", "password": STAFF_PASSWORD})
        self.assertEqual(status, 303)
        staff = cookie(headers)
        for supplied in ("", staff):
            for kind in ("admin", "accounts", "deliveries"):
                with self.subTest(staff=bool(supplied), kind=kind):
                    status, headers, body = await request(self.app, "GET", f"/admin/activity/export?kind={kind}", cookie=supplied)
                    self.assertEqual(status, 401)
                    self.assertEqual(headers[b"cache-control"], b"no-store")
                    self.assertNotIn(b"Activity\r\n", body)
            status, _, body = await request(self.app, "GET", "/admin?section=system", cookie=supplied)
            self.assertEqual(status, 200)
            self.assertIn(b"Administrator sign-in", body)
            self.assertNotIn(b"Recent admin activity", body)
            self.assertEqual((await request(self.app, "GET", "/admin/alarms", cookie=supplied))[0], 303)

    async def test_relative_search_paging_and_export_share_frozen_anchor(self):
        self.seed_admin()
        url = "/admin?section=system&activity_range=relative&activity_duration=1&activity_unit=minutes"
        with patch("platelog.admin_activity.time.time_ns", return_value=self.now * 1_000_000):
            status, _, body = await self.admin_get(url)
        self.assertEqual(status, 200)
        section = self.section(body, "Recent admin activity")
        self.assertIn("Showing 1–25 of 60", section)
        links = [html.unescape(item) for item in re.findall(r'href="([^"]+)"', section)]
        download = next(item for item in links if item.startswith("/admin/activity/export?"))
        page_two = next(item for item in links if "activity_page=2" in item)
        self.assertEqual(parse_qs(urlsplit(download).query)["activity_as_of"], [str(self.now)])
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)", (self.now + 1000, "NEW-AFTER-SNAPSHOT"))
        with patch("platelog.admin_activity.time.time_ns", return_value=(self.now + 2000) * 1_000_000):
            status, _, body = await self.admin_get(page_two)
            csv_status, _, content = await self.admin_get(download)
        self.assertEqual((status, csv_status), (200, 200))
        self.assertNotIn(b"NEW-AFTER-SNAPSHOT", body + content)
        self.assertEqual(len(list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))), 61)

    async def test_admin_csv_has_headers_formula_protection_and_private_cache_headers(self):
        self.seed_admin(2)
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)", (self.now - 100, '=HYPERLINK("bad")'))
        status, headers, content = await self.admin_get("/admin/activity/export?kind=admin")
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertTrue(headers[b"content-disposition"].startswith(b'attachment; filename="platelog-admin-activity-'))
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Time", "Activity", "Event ID"])
        self.assertEqual(rows[1][1], '\'=HYPERLINK("bad")')
        self.assertRegex(rows[1][0], r"^\d{4}-\d{2}-\d{2}T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertRegex(rows[1][-1], r"^\d+$")

    async def test_invalid_activity_requests_are_clear_bad_requests(self):
        for url in ("/admin/activity/export?kind=unknown", "/admin/activity/export?activity_range=relative&activity_duration=0",
                    "/admin/activity/export?activity_as_of=bad", "/admin?section=system&activity_page=0",
                    "/admin?section=post-accounts&activity_range=bad", "/admin/alarms?activity_page=invalid"):
            with self.subTest(url=url):
                status, _, body = await self.admin_get(url)
                self.assertEqual(status, 400)
                self.assertNotIn(b"Internal Server Error", body)

    async def test_export_limit_returns_instruction_to_narrow_the_period(self):
        self.seed_admin(5)
        with patch("platelog.admin_activity.EXPORT_LIMIT", 3):
            status, headers, body = await self.admin_get("/admin/activity/export?kind=admin")
        self.assertEqual(status, 400)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertIn(b"shorter time period", body)
        self.assertNotIn(b"content-disposition", headers)

    async def test_recent_delivery_matches_are_not_crowded_out_and_export_scope_is_explicit(self):
        self.seed_delivery("logged", "MATCH-STAYS-VISIBLE", at=self.now - 200_000)
        self.seed_delivery("failed", "FAULT-STAYS-VISIBLE", at=self.now - 199_000)
        for number in range(150):
            self.seed_delivery("registered", "NONMATCH-SHOULD-HIDE", at=self.now - 150_000 + number)
        status, _, body = await self.admin_get("/admin/alarms")
        self.assertEqual(status, 200)
        section = self.section(body, "Recent delivery activity")
        self.assertIn("MATCH-STAYS-VISIBLE", section)
        self.assertIn("FAULT-STAYS-VISIBLE", section)
        self.assertNotIn("NONMATCH-SHOULD-HIDE", section)
        self.assertNotIn("Australia/Sydney", section)
        self.assertNotRegex(section, r"<time[^>]+title=")
        status, _, body = await self.admin_get("/admin/activity/export?kind=deliveries")
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][-2:], ["Log scope", "Passage ID"])
        self.assertEqual(rows[1][-2], "Live delivery log; archived activity excluded")
        self.assertRegex(rows[1][-1], r"^[a-f0-9]{32}$")


if __name__ == "__main__":
    unittest.main()
