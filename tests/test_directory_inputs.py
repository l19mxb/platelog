"""Pasted/manual directory inputs preserve shared records, preview binding and Admin access."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from platelog import directory, post_accounts
from platelog.credentials import password_verifier
from platelog.preview import make_preview
from platelog.registered_refresh import refresh_due_registrations, refresh_status, save_refresh_schedule
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import IMPORT_BYTES, parse_plate_import
from test_blacklist import cookie_value
from test_tester import request


ADMIN_PASSWORD = "Synthetic directory administrator password!"
OPERATOR_PASSWORD = "Synthetic directory operator password!"
TESTER_PASSWORD = "t" * 43
HEADERS = ("Cardholder Name", "PSF #", "Vehicle", "Cardholder Authorised")


@lru_cache(maxsize=1)
def verifiers():
    return {value: password_verifier(value) for value in (ADMIN_PASSWORD, OPERATOR_PASSWORD, TESTER_PASSWORD)}


def csv_body(*rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(HEADERS)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


async def raw_request(app, method, path, body, headers, cookie=""):
    """Use the existing tests' ASGI pattern with an exact raw upload body."""
    wire_headers = [(b"host", b"platelog.example.internal"),
                    (b"content-length", str(len(body)).encode()),
                    *[(key.lower().encode(), value.encode()) for key, value in headers.items()]]
    if cookie:
        wire_headers.append((b"cookie", cookie.encode()))
    path, _, query = path.partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "http_version": "1.1", "method": method, "scheme": "https", "path": path,
             "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
             "headers": wire_headers, "server": ("platelog.example.internal", 443),
             "client": ("127.0.0.1", 12345)}
    delivered = False
    messages = []

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    await asyncio.wait_for(app(scope, receive, send), 15)
    start = next(item for item in messages if item["type"] == "http.response.start")
    return (start["status"], dict(start["headers"]),
            b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body"))


class DirectoryInputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(verifiers()[ADMIN_PASSWORD])
        # A valid synthetic pair avoids exercising Windows hard-link setup in
        # these unrelated input-route tests, as in test_optional_access.py.
        (self.root / "tester-credentials.json").write_text(json.dumps({
            "username": TESTER_CAMERA, "password": TESTER_PASSWORD,
            "verifier": verifiers()[TESTER_PASSWORD]}))
        self.app = make_preview(self.root, "platelog.example.internal", ZoneInfo("UTC"),
                                persistent=True, production=True, allow_http_admin=False,
                                camera_online=False)
        self.cookie, self.csrf = await self.admin_session()

    async def admin_session(self):
        status, headers, _ = await request(self.app, "POST", "/admin/login",
                                           fields={"password": ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        cookie = cookie_value(headers)
        status, _, page = await request(self.app, "GET", "/admin?section=registered-vehicles", cookie=cookie)
        self.assertEqual(status, 200)
        match = re.search(rb'name="csrf" value="([^"]+)"', page)
        self.assertIsNotNone(match)
        return cookie, match[1].decode()

    async def upload(self, body, *, action="preview", source="manual", mode="add", file_type="csv",
                     receipt="", confirm=False, cookie=None, csrf=None,
                     origin="https://platelog.example.internal"):
        query = {"mode": mode, "format": file_type, "filename": "Synthetic directory input.csv"}
        if source is not None:
            query["input_source"] = source
        headers = {"Content-Type": "text/csv", "Origin": origin,
                   "X-CSRF-Token": self.csrf if csrf is None else csrf}
        if receipt:
            headers["X-Import-Receipt"] = receipt
        if confirm:
            headers["X-Confirm-Replace"] = "yes"
        return await raw_request(self.app, "POST", "/admin/registered-vehicles/" + action + "?" + urlencode(query),
                                 body, headers, self.cookie if cookie is None else cookie)

    async def preview(self, body, **options):
        status, _, content = await self.upload(body, **options)
        self.assertEqual(status, 200, content.decode())
        result = json.loads(content)
        self.assertRegex(result["receipt"], r"^(?:[a-f0-9]{32}|)\.[a-f0-9]{64}$")
        return result

    async def apply(self, body, preview, **options):
        return await self.upload(body, action="apply", receipt=preview["receipt"], **options)

    def snapshot(self):
        # Failed imports may retain audit/review history; the current directory,
        # effective memberships and their generation/revision must not change.
        with closing(self.store.connect()) as db:
            result = {table: [tuple(row) for row in db.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid")]
                      for table in ("vehicle_directory", "registered_plates",
                                    "registration_membership", "offboarded_membership")}
            result["settings"] = [tuple(row) for row in db.execute(
                "SELECT name,value FROM settings WHERE name IN "
                "('registration_generation','registered_plates_revision') ORDER BY name")]
        return result

    def details(self, plate):
        with closing(self.store.connect()) as db:
            return directory.details(db, plate.casefold())

    def seed(self, body, *, replace=True):
        imported = parse_plate_import(body, "csv")
        preview = self.store.registration_import(imported.plates, replace, imported=imported)
        return self.store.registration_import(imported.plates, replace, preview["revision"], imported=imported)

    async def test_manual_preview_then_apply_preserves_name_psf_and_yes_no_status(self):
        for plate, authorised, expected in ((" new 001 ", "Yes", "registered"),
                                            (" former 002 ", "No", "offboarded")):
            with self.subTest(authorised=authorised):
                body = csv_body(("O'Example <Synthetic>", "000123", plate, authorised))
                before = self.snapshot()
                review = await self.preview(body)
                self.assertEqual(review["added"], 1)
                self.assertEqual(review["removed"], 0)
                self.assertEqual(self.snapshot(), before, "Preview must not change the current directory")
                status, _, content = await self.apply(body, review)
                self.assertEqual(status, 200, content.decode())
                clean = "".join(plate.split()).casefold()
                detail = self.details(clean)
                self.assertEqual(detail["site_status"], expected)
                self.assertEqual(detail["cardholders"], [
                    {"name": "O'Example <Synthetic>", "psf": "000123", "authorised": authorised == "Yes"}])
        self.assertEqual(self.store.directory_counts(), {"total": 2, "registered": 1, "offboarded": 1})

    async def test_pasted_csv_uses_existing_parser_shared_records_and_replace_confirmation(self):
        self.seed(csv_body(("Existing", "001", "REMOVE1", "Yes")))
        body = b"\xef\xbb\xbf" + csv_body(("First synthetic person", "0001", " share 1 ", "Yes"),
                                         ("Second synthetic person", "0002", "SHARE1", "No"),
                                         ("Former synthetic person", "0003", "FORMER1", "No"))
        before = self.snapshot()
        review = await self.preview(body, source="paste", mode="replace")
        self.assertEqual((review["total"], review["removed"], review["registered"], review["offboarded"]),
                         (2, 1, 1, 1))
        status, _, _ = await self.apply(body, review, source="paste", mode="replace")
        self.assertEqual(status, 400)
        self.assertEqual(self.snapshot(), before)
        status, _, content = await self.apply(body, review, source="paste", mode="replace", confirm=True)
        self.assertEqual(status, 200, content.decode())
        shared = self.details("share1")
        self.assertTrue(shared["shared_vehicle"])
        self.assertTrue(shared["registration_conflict"])
        self.assertEqual(shared["site_status"], "registered")
        self.assertEqual(len(shared["cardholders"]), 2)
        self.assertEqual(self.details("former1")["site_status"], "offboarded")
        self.assertEqual(self.details("remove1")["site_status"], "unregistered")

    async def test_manual_rejects_batches_duplicate_occurrences_skips_and_plate_only_format(self):
        invalid = {
            "header only": csv_body(),
            "invalid registration": csv_body(("Example", "001", "???", "Yes")),
            "two source rows": csv_body(("One", "001", "ONE1", "Yes"), ("Two", "002", "TWO2", "Yes")),
            "same registration twice": csv_body(("One", "001", "ONE1", "Yes"), ("One", "001", "ONE1", "Yes")),
            "two registrations in one cell": csv_body(("One", "001", "ONE1,TWO2", "Yes")),
            "same registration repeated in one cell": csv_body(("One", "001", "ONE1,ONE1", "Yes")),
            "valid plus skipped registration": csv_body(("One", "001", "ONE1,???", "Yes")),
            "plate-only header": b"Plate\r\nONE1\r\n",
        }
        before = self.snapshot()
        for label, body in invalid.items():
            with self.subTest(label=label):
                status, _, _ = await self.upload(body)
                self.assertEqual(status, 400)
                self.assertEqual(self.snapshot(), before)

    async def test_manual_rejects_replace_xlsx_and_unknown_input_source(self):
        body = csv_body(("Example", "001", "ONE1", "Yes"))
        before = self.snapshot()
        for options in ({"mode": "replace"}, {"file_type": "xlsx"}, {"source": "unexpected"}):
            with self.subTest(options=options):
                status, _, _ = await self.upload(body, **options)
                self.assertEqual(status, 400)
                self.assertEqual(self.snapshot(), before)

    async def test_existing_normalised_shared_registration_is_not_overwritten_by_manual_add(self):
        self.seed(csv_body(("Shared first", "0001", "SHARED1", "Yes"),
                           ("Shared second", "0002", "SHARED1", "Yes")))
        before = self.snapshot()
        status, _, body = await self.upload(csv_body(("Replacement attempt", "0099", " s h a r e d 1 ", "No")))
        self.assertEqual(status, 400, body.decode())
        self.assertEqual(self.snapshot(), before)
        detail = self.details("shared1")
        self.assertTrue(detail["shared_vehicle"])
        self.assertEqual({person["name"] for person in detail["cardholders"]}, {"Shared first", "Shared second"})

    async def test_new_only_store_guard_preserves_existing_record_inside_apply_transaction(self):
        self.seed(csv_body(("Original one", "001", "SHARED1", "Yes"), ("Original two", "002", "SHARED1", "Yes")))
        incoming = parse_plate_import(csv_body(("Replacement", "999", "SHARED1", "No")), "csv")
        review = self.store.registration_import(incoming.plates, False, imported=incoming)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "already"):
            self.store.registration_import(incoming.plates, False, review["revision"], imported=incoming, new_only=True)
        self.assertEqual(self.snapshot(), before)

    async def test_simultaneous_new_only_adds_cannot_replace_the_first_new_record(self):
        body = csv_body(("Original synthetic", "001", "ONE1", "Yes"))
        incoming = parse_plate_import(body, "csv")
        review = self.store.registration_import(incoming.plates, False, imported=incoming, new_only=True)

        def apply_once():
            try:
                self.store.registration_import(incoming.plates, False, review["revision"], imported=incoming, new_only=True)
                return "applied"
            except ValueError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(lambda _: apply_once(), range(2)))
        self.assertCountEqual(outcomes, ["applied", "rejected"])
        self.assertEqual(self.store.directory_counts()["total"], 1)
        self.assertEqual(self.details("one1")["cardholders"][0]["name"], "Original synthetic")

    async def test_preview_receipt_cannot_change_input_source(self):
        body = csv_body(("Example", "001", "ONE1", "Yes"))
        before = self.snapshot()
        for reviewed_source, applied_source in (("manual", "paste"), ("paste", "file"), ("file", "manual")):
            with self.subTest(reviewed=reviewed_source, applied=applied_source):
                review = await self.preview(body, source=reviewed_source)
                status, _, _ = await self.apply(body, review, source=applied_source)
                self.assertEqual(status, 409)
                self.assertEqual(self.snapshot(), before)

    async def test_preview_receipt_cannot_apply_edited_bytes_mode_or_format(self):
        body = csv_body(("Example", "0001", "ONE1", "Yes"))
        before = self.snapshot()
        review = await self.preview(body, source="file")
        edited = csv_body(("Changed person", "0002", "TWO2", "No"))
        for content, options in ((edited, {}), (body, {"mode": "replace", "confirm": True}),
                                 (body, {"file_type": "xlsx"})):
            with self.subTest(options=options):
                status, _, _ = await self.apply(content, review, source="file", **options)
                self.assertEqual(status, 409)
                self.assertEqual(self.snapshot(), before)

    async def test_preview_receipt_cannot_be_reused_by_a_second_admin_session(self):
        body = csv_body(("Example", "001", "ONE1", "Yes"))
        review = await self.preview(body, source="paste")
        other_cookie, other_csrf = await self.admin_session()
        status, _, _ = await self.apply(body, review, source="paste", cookie=other_cookie, csrf=other_csrf)
        self.assertEqual(status, 409)
        self.assertEqual(self.store.directory_counts()["total"], 0)

    async def test_default_file_source_remains_backwards_compatible(self):
        body = csv_body(("Example", "001", "FILE1", "Yes"))
        review = await self.preview(body, source=None)
        status, _, content = await self.apply(body, review, source=None)
        self.assertEqual(status, 200, content.decode())
        self.assertEqual(self.details("file1")["site_status"], "registered")

    async def test_scheduled_replace_between_preview_and_apply_requires_a_new_preview(self):
        body = csv_body(("Manual candidate", "001", "MANUAL1", "Yes"))
        review = await self.preview(body)
        source = self.root / "scheduled.csv"
        source.write_bytes(csv_body(("Scheduled record", "002", "SCHEDULE1", "Yes")))
        due = datetime(2027, 1, 15, 2, tzinfo=timezone.utc)
        save_refresh_schedule(self.store, True, str(source), "01:15", now=due - timedelta(hours=1))
        refresh_due_registrations(self.store, ZoneInfo("UTC"), now=due)
        self.assertEqual(self.details("schedule1")["site_status"], "registered")
        before = self.snapshot()
        status, _, _ = await self.apply(body, review)
        self.assertEqual(status, 409)
        self.assertEqual(self.snapshot(), before)

    async def test_authoritative_scheduled_replace_removes_manual_and_failed_refresh_keeps_current(self):
        manual = csv_body(("Temporary manual", "001", "MANUAL1", "Yes"))
        status, _, content = await self.apply(manual, await self.preview(manual))
        self.assertEqual(status, 200, content.decode())
        source = self.root / "scheduled.csv"
        source.write_bytes(csv_body(("Scheduled record", "002", "SCHEDULE1", "Yes")))
        due = datetime(2027, 1, 15, 2, tzinfo=timezone.utc)
        save_refresh_schedule(self.store, True, str(source), "01:15", now=due - timedelta(hours=1))
        refresh_due_registrations(self.store, ZoneInfo("UTC"), now=due)
        self.assertEqual(self.details("manual1")["site_status"], "unregistered")
        self.assertEqual(self.details("schedule1")["site_status"], "registered")
        later_manual = csv_body(("Former temporary manual", "0003", "FORMER1", "No"))
        status, _, content = await self.apply(later_manual, await self.preview(later_manual))
        self.assertEqual(status, 200, content.decode())
        before_failure = self.snapshot()
        source.write_bytes(b"Vehicle,Cardholder Authorised\r\nINVALID1,Maybe\r\n")
        refresh_due_registrations(self.store, ZoneInfo("UTC"), now=due + timedelta(days=1))
        self.assertEqual(self.snapshot(), before_failure)
        self.assertEqual(self.details("former1")["site_status"], "offboarded")
        self.assertTrue(refresh_status(self.store)["last_attempt"]["error"])

    async def test_import_actions_require_admin_csrf_and_same_origin(self):
        body = csv_body(("Private synthetic directory name", "000001", "ONE1", "Yes"))
        before = self.snapshot()
        for options in ({"cookie": ""}, {"csrf": ""}, {"csrf": "incorrect"},
                        {"origin": "https://different.example.invalid"}):
            with self.subTest(options=options):
                status, _, content = await self.upload(body, **options)
                self.assertEqual(status, 403)
                self.assertNotIn(b"Private synthetic directory name", content)
                self.assertEqual(self.snapshot(), before)

    async def test_current_directory_stays_admin_only_when_main_access_is_optional(self):
        self.seed(csv_body(("PRIVATE-DIRECTORY-PERSON", "000987", "ONE1", "Yes")))
        with patch("platelog.post_accounts.password_verifier", return_value=verifiers()[OPERATOR_PASSWORD]):
            post_accounts.create_account(self.store, "Reception", OPERATOR_PASSWORD)
        status, headers, _ = await request(self.app, "POST", "/login",
                                           fields={"username": "Reception", "password": OPERATOR_PASSWORD, "next": "/"})
        self.assertEqual(status, 303)
        operator_cookie = cookie_value(headers)
        status, _, _ = await request(self.app, "POST", "/admin/register-access",
                                     fields={"csrf": self.csrf}, cookie=self.cookie)
        self.assertEqual(status, 303)
        self.assertEqual((await request(self.app, "GET", "/register/status"))[0], 200)
        for login_cookie in ("", operator_cookie):
            with self.subTest(actor="anonymous" if not login_cookie else "operator"):
                status, _, body = await request(self.app, "GET", "/admin/registered-directory?q=ONE1", cookie=login_cookie)
                self.assertEqual(status, 403)
                self.assertNotIn(b"PRIVATE-DIRECTORY-PERSON", body)
                self.assertNotIn(b"000987", body)
                status, _, _ = await self.upload(csv_body(("Other", "003", "OTHER1", "Yes")), cookie=login_cookie)
                self.assertEqual(status, 403)
        status, headers, body = await request(self.app, "GET", "/admin/registered-directory?q=ONE1", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b"PRIVATE-DIRECTORY-PERSON", body)
        self.assertIn(b"000987", body)
        self.assertIn(b"no-store", headers.get(b"cache-control", b""))

    async def test_paste_limit_is_enforced_in_bytes_and_preserves_current_directory(self):
        self.seed(csv_body(("Existing", "001", "KEEP1", "Yes")))
        before = self.snapshot()
        oversized = "é".encode("utf-8") * (IMPORT_BYTES // 2 + 1)
        self.assertGreater(len(oversized), IMPORT_BYTES)
        status, _, _ = await self.upload(oversized, source="paste")
        self.assertEqual(status, 413)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
