"""Team registration, display and reports retain the raw imported people."""

from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html import unescape
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from platelog import archives, backups, recovery, regstat, team_vehicles
from platelog.axis import parse_event
from platelog.credentials import password_verifier
from platelog.daily_csv import write_report
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import parse_plate_import
from test_admin_settings_search import Controls
from test_backups import recovery_fixture
from test_blacklist import cookie_value
from test_tester import request


ADMIN_PASSWORD = "Synthetic team display administrator!"
TESTER_PASSWORD = "v" * 43
PEOPLE = (b"Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n"
          b"Alex Example,001,ACTIVE1,Yes\n"
          b"Bob Example,002,SHARED1,Yes\nBill Example,003,SHARED1,Yes\n"
          b"Former Example,004,FORMER1,No\n"
          b"Current Example,005,CONFLICT1,Yes\nPrevious Example,006,CONFLICT1,No\n")


@lru_cache(maxsize=1)
def verifiers():
    return {value: password_verifier(value) for value in (ADMIN_PASSWORD, TESTER_PASSWORD)}


def plain(value):
    return unescape(re.sub(r"<[^>]*>", "", value.decode() if isinstance(value, bytes) else value)).strip()


class TeamVehicleDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.initialize_admin_password(verifiers()[ADMIN_PASSWORD])
        self.store.save_camera("entry", "none", "", "")
        (self.root / "tester-credentials.json").write_text(json.dumps({
            "username": TESTER_CAMERA, "password": TESTER_PASSWORD,
            "verifier": verifiers()[TESTER_PASSWORD]}))
        self.app = make_preview(self.root, "platelog.example.internal", timezone.utc,
                                persistent=True, production=True, allow_http_admin=False,
                                camera_online=False)
        status, headers, _ = await request(self.app, "POST", "/admin/login",
                                           fields={"password": ADMIN_PASSWORD})
        self.assertEqual(status, 303)
        self.cookie = cookie_value(headers)
        status, _, page = await request(self.app, "GET", "/admin?section=registered-vehicles", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.csrf = re.search(rb'name="csrf" value="([^"]+)"', page).group(1).decode()
        self.now = time.time_ns() // 1_000_000 - 10_000
        self.counter = 0
        self.import_people()

    def import_people(self, data=PEOPLE):
        imported = parse_plate_import(data, "csv")
        draft = self.store.registration_import(imported.plates, True, imported=imported)
        return self.store.registration_import(imported.plates, True, draft["revision"],
                                               imported=imported, source="synthetic-team-input.csv")

    def capture(self, plate, *, captured=None, received=None):
        self.counter += 1
        at = self.now + self.counter * 100 if captured is None else captured
        body = payload(at, self.counter, plate, "new")
        body["carID"] = "synthetic-team-" + str(self.counter)
        event = parse_event("application/json", json.dumps(body).encode())
        with patch("platelog.store.time.time_ns", return_value=(at if received is None else received) * 1_000_000):
            return self.store.save("entry", event)["passage_id"]

    def team(self, name="Maintenance & Fleet", plates="ACTIVE1"):
        return team_vehicles.save_team(self.store, name, plates)

    async def page(self, url="/register/results"):
        status, _, body = await request(self.app, "GET", url, cookie=self.cookie)
        self.assertEqual(status, 200, body[:300])
        return body

    def cells(self, page, passage_id):
        for row in re.findall(rb"<tr\b[^>]*>.*?</tr>", page, re.S):
            if ("/passages/" + passage_id).encode() in row:
                name = re.search(rb'<td\b[^>]*\bdata-column="name"[^>]*>(.*?)</td>', row, re.S)
                psf = re.search(rb'<td\b[^>]*\bdata-column="psf"[^>]*>(.*?)</td>', row, re.S)
                if name is not None and psf is not None:
                    return row, name.group(1), psf.group(1)
        self.fail("The selected passage's visible row was not found.")

    def assert_team_cells(self, page, passage_id, name="Maintenance & Fleet"):
        row, display, psf = self.cells(page, passage_id)
        self.assertEqual(plain(display), "Team vehicle: " + name)
        self.assertIn(plain(psf), ("", "—"))
        self.assertIn(("/passages/" + passage_id).encode(), display)
        self.assertNotIn("Team vehicle —", plain(display))
        return row

    async def post_team(self, *, cookie=None, csrf=None, **fields):
        return await request(self.app, "POST", "/admin/team-vehicles", fields={
            "csrf": self.csrf if csrf is None else csrf, **fields},
            cookie=self.cookie if cookie is None else cookie)

    async def test_live_and_historic_rows_show_team_label_and_blank_psf(self):
        team = self.team()
        selected = self.capture("ACTIVE1")
        for url in ("/", "/register/results", "/search?range=all", "/register/results?view=search&range=all"):
            with self.subTest(url=url):
                self.assert_team_cells(await self.page(url), selected)
        current = team_vehicles.get_team(self.store, team["id"])
        self.assertEqual(current["name"], "Maintenance & Fleet")
        self.assertEqual(self.store.detail(selected)["cardholder_name"], "Alex Example")
        self.assertEqual(self.store.detail(selected)["psf_number"], "001")

    async def test_shared_and_conflicted_people_remain_in_vehicle_details(self):
        self.team(plates="SHARED1,CONFLICT1")
        for plate, names, numbers in (("SHARED1", ("Bob Example", "Bill Example"), ("002", "003")),
                                      ("CONFLICT1", ("Current Example", "Previous Example"), ("005", "006"))):
            with self.subTest(plate=plate):
                identity = self.capture(plate)
                self.assert_team_cells(await self.page(), identity)
                detail = await self.page("/passages/" + identity)
                self.assertIn("Team vehicle: Maintenance &amp; Fleet", detail.decode())
                for value in (*names, *numbers):
                    self.assertIn(value.encode(), detail)
                if plate == "CONFLICT1":
                    self.assertIn(b"Shared authorisation conflict", detail)
                self.assertTrue(self.store.detail(identity)["shared_vehicle"])

    async def test_team_membership_registers_vehicles_without_removing_blacklist(self):
        self.team(plates="ACTIVE1,SHARED1,FORMER1,UNKNOWN1,BLACK1")
        self.store.save_blacklist_entry("BLACK1", "Synthetic instructions", True)
        expected = (("ACTIVE1", "registered", False), ("FORMER1", "registered", False),
                    ("UNKNOWN1", "registered", False), ("BLACK1", "registered", True))
        for plate, status, blacklisted in expected:
            with self.subTest(plate=plate):
                identity = self.capture(plate)
                row = self.assert_team_cells(await self.page(), identity)
                self.assertIn(f'data-site-status="{status}"'.encode(), row)
                self.assertIn(f'data-blacklisted="{str(blacklisted).lower()}"'.encode(), row)
                record = self.store.detail(identity)
                self.assertEqual((record["site_status"], record["blacklisted"]), (status, blacklisted))
        self.assertEqual(self.store.directory_counts(), {"total": 4, "registered": 3, "offboarded": 1})

    async def test_regstat_uses_same_team_overlay_and_retains_status_and_audio_policy(self):
        self.team(plates="ACTIVE1,SHARED1,FORMER1,UNKNOWN1,BLACK1")
        self.store.save_blacklist_entry("BLACK1", "Synthetic instructions", True)
        regstat.save_settings(self.store, "entry", enabled=True, require_login=False,
                              flash=True, sound=True, hold_seconds=30)
        for plate, expected in (("ACTIVE1", "registered"), ("SHARED1", "registered"), ("FORMER1", "registered"),
                                ("UNKNOWN1", "registered"), ("BLACK1", "blacklisted")):
            with self.subTest(plate=plate):
                self.capture(plate)
                data = regstat.latest_status(self.store, "entry", now_ms=self.now + self.counter * 100)
                vehicle = data["vehicle"]
                self.assertEqual((vehicle["status"], vehicle["name"]), (expected, "Team vehicle: Maintenance & Fleet"))
                self.assertIn(vehicle["psf"], ("", "—"))
                self.assertTrue(data["flash"])
                self.assertTrue(data["sound"])
                self.assertTrue(data["has_registered_list"])

    async def test_normalisation_matches_team_registration_without_changing_imports(self):
        team = self.team(plates=" aBc 123 ")
        identity = self.capture("ABC-123")
        row = self.assert_team_cells(await self.page(), identity)
        self.assertIn(b'data-site-status="registered"', row)
        with closing(self.store.connect()) as db:
            self.assertEqual(team_vehicles.team_for_plate(db, "abc 123")["id"], team["id"])
        self.assertEqual(self.store.registered_count(), 3)

    async def test_rename_remove_and_delete_restore_imported_display_immediately(self):
        team = self.team(plates="ACTIVE1,SHARED1")
        active, shared = self.capture("ACTIVE1"), self.capture("SHARED1")
        updated = team_vehicles.save_team(self.store, "Operations", "ACTIVE1,SHARED1",
                                          team_id=team["id"], expected_revision=team["revision"])
        self.assert_team_cells(await self.page(), active, "Operations")
        updated = team_vehicles.remove_plate(self.store, updated["id"], updated["revision"], "ACTIVE1")
        self.assertEqual(plain(self.cells(await self.page(), active)[1]), "Alex Example")
        team_vehicles.delete_team(self.store, updated["id"], updated["revision"])
        self.assertEqual(plain(self.cells(await self.page(), shared)[1]), "Shared vehicle")

    async def test_authoritative_csv_replace_changes_people_without_revoking_team_registration(self):
        team = self.team()
        identity = self.capture("ACTIVE1")
        self.import_people(b"Plate\nOTHER1\n")
        row = self.assert_team_cells(await self.page(), identity)
        self.assertIn(b'data-site-status="registered"', row)
        self.assertEqual(team_vehicles.get_team(self.store, team["id"])["name"], team["name"])
        self.import_people(b"Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nNew Example,009,ACTIVE1,No\n")
        row = self.assert_team_cells(await self.page(), identity)
        self.assertIn(b'data-site-status="registered"', row)
        detail = await self.page("/passages/" + identity)
        self.assertIn(b"New Example", detail)
        self.assertIn(b"009", detail)
        self.assertNotIn(b"Alex Example", detail)

    async def test_team_reports_show_team_name_and_blank_psf_while_detail_keeps_people(self):
        self.team(plates="SHARED1")
        identity = self.capture("SHARED1")
        before = self.store.detail(identity)
        report = await self.page("/register/export?photos=false")
        with ZipFile(BytesIO(report)) as archive:
            xml = b"\n".join(archive.read(name) for name in archive.namelist() if name.endswith(".xml"))
        self.assertIn(b"Team vehicle: Maintenance &amp; Fleet", xml)
        self.assertNotIn(b"Bob Example; Bill Example", xml)
        self.assertNotIn(b"002; 003", xml)
        start = datetime.fromtimestamp(self.now / 1000, timezone.utc) - timedelta(days=1)
        end = start + timedelta(days=2)
        target = self.root / "synthetic-report.csv"
        self.assertEqual(write_report(self.store, target, start, end), 1)
        with target.open(encoding="utf-8", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual((row["Name"], row["PSF #"]), ("Team vehicle: Maintenance & Fleet", ""))
        self.assertEqual(self.store.detail(identity)["cardholders"], before["cardholders"])

    async def test_archived_historic_rows_use_current_team_without_rewriting_old_status(self):
        self.team()
        old = self.now - 150 * 86_400_000
        identity = self.capture("ACTIVE1", captured=old, received=old)
        result = archives.archive_now(self.store, now_ms=self.now)
        self.assertEqual(result["result"], "written", result)
        self.assertTrue(self.store.detail(identity)["archived"])
        self.assert_team_cells(await self.page("/register/results?view=search&range=all"), identity)
        detail = await self.page("/passages/" + identity)
        self.assertIn(b"Alex Example", detail)
        self.assertIn(b"001", detail)
        self.assertEqual(self.store.detail(identity)["site_status_at_read"], "registered")

    async def test_team_name_is_escaped_in_html_and_plain_text_in_regstat_json(self):
        label = '<img src=x onerror="alert(1)"> & Operations'
        self.team(name=label)
        identity = self.capture("ACTIVE1")
        for url in ("/register/results", "/passages/" + identity, "/admin?section=team-vehicles"):
            page = await self.page(url)
            self.assertNotIn(b'<img src=x onerror="alert(1)">', page)
            self.assertIn(b"&lt;img", page)
        regstat.save_settings(self.store, "entry", enabled=True, require_login=False,
                              flash=False, sound=False, hold_seconds=30)
        vehicle = regstat.latest_status(self.store, "entry", now_ms=self.now + 100)["vehicle"]
        self.assertEqual(vehicle["name"], "Team vehicle: " + label)

    async def test_admin_team_routes_require_admin_and_csrf_even_when_staff_login_is_off(self):
        status, _, _ = await request(self.app, "POST", "/admin/register-access",
                                     fields={"csrf": self.csrf}, cookie=self.cookie)
        self.assertEqual(status, 303)
        status, _, anonymous = await request(self.app, "GET", "/admin?section=team-vehicles")
        self.assertEqual(status, 200)
        self.assertIn(b"Administrator sign-in", anonymous)
        self.assertNotIn(b'id="team-vehicles"', anonymous)
        self.assertNotIn(b'action="/admin/team-vehicles"', anonymous)
        fields = {"action": "save", "name": "Synthetic fleet", "plates": "NEW1"}
        self.assertEqual((await self.post_team(cookie="", **fields))[0], 403)
        self.assertEqual((await self.post_team(csrf="wrong", **fields))[0], 403)
        self.assertEqual(team_vehicles.list_teams(self.store), [])
        self.assertEqual((await self.post_team(**fields))[0], 303)
        self.assertEqual(len(team_vehicles.list_teams(self.store)), 1)

    async def test_stale_admin_edit_cannot_overwrite_newer_team_or_delete_without_confirmation(self):
        team = self.team()
        updated = team_vehicles.save_team(self.store, "Newer name", "ACTIVE1,FORMER1",
                                          team_id=team["id"], expected_revision=team["revision"])
        status, _, _ = await self.post_team(action="save", id=team["id"], revision=team["revision"],
                                            name="Stale name", plates="UNKNOWN1")
        self.assertEqual(status, 409)
        status, _, _ = await self.post_team(action="delete", id=updated["id"], revision=updated["revision"])
        self.assertEqual(status, 400)
        retained = team_vehicles.get_team(self.store, team["id"])
        self.assertEqual((retained["name"], set(retained["plates"])), ("Newer name", {"ACTIVE1", "FORMER1"}))

    async def test_current_directory_keeps_imported_people_beside_effective_team_status(self):
        self.team()
        directory = await self.page("/admin/registered-directory?q=ACTIVE1")
        self.assertIn(b"Alex Example", directory)
        self.assertIn(b"001", directory)
        imported_rows = re.search(rb"<tbody>(.*?)</tbody>", directory, re.S).group(1)
        visible = plain(imported_rows)
        self.assertIn("Team vehicle: Maintenance & Fleet", visible)
        self.assertIn("Site Registered", visible)
        self.assertIn("Name: Alex Example", visible)
        self.assertIn("PSF #: 001", visible)
        self.assertEqual(self.store.directory_counts(), {"total": 4, "registered": 3, "offboarded": 1})

    async def test_settings_search_finds_team_vehicles_without_indexing_private_team_names(self):
        self.team(name="PRIVATE_TEAM_81f9")
        page = await self.page("/admin?section=team-vehicles")
        controls = Controls(page.decode())
        index = {link["href"]: link["data-search"] for link in controls.search_links}
        terms = index["/admin?section=team-vehicles"]
        for word in ("team", "vehicle", "registration", "manual", "csv", "name"):
            self.assertIn(word, terms)
        self.assertNotIn("PRIVATE_TEAM_81f9", terms)
        self.assertIn(b"Team Name", page)
        self.assertIn(b"Vehicle Registrations", page)
        self.assertIn(b"Site Registered", page)

    async def test_full_backup_restore_preserves_team_tables_memberships_and_imported_people(self):
        fleet = self.team(name="Maintenance & Fleet", plates="ACTIVE1,SHARED1")
        former = self.team(name="Previous fleet", plates="FORMER1")
        empty = self.team(name="Empty team", plates="TEMP1")
        empty = team_vehicles.remove_plate(self.store, empty["id"], empty["revision"], "TEMP1")
        identity = self.capture("SHARED1")

        def team_snapshot(db):
            return {
                "teams": [tuple(row) for row in db.execute("SELECT rowid,* FROM vehicle_teams ORDER BY id")],
                "members": [tuple(row) for row in db.execute("SELECT rowid,* FROM team_vehicle_plates ORDER BY plate_key")],
                "schema": [tuple(row) for row in db.execute(
                    "SELECT name,sql FROM sqlite_master WHERE name IN "
                    "('vehicle_teams','team_vehicle_plates','team_vehicle_members') ORDER BY name")],
            }

        with closing(self.store.connect()) as db:
            original = team_snapshot(db)
        original_people = self.store.detail(identity)["cardholders"]
        recovery_scratch = tempfile.TemporaryDirectory()
        self.addCleanup(recovery_scratch.cleanup)
        recovery_root = Path(recovery_scratch.name)
        registration, installer_pin = recovery_fixture(recovery_root, self.store)
        destination = recovery_root / "synthetic-full-backups"
        destination.mkdir()
        backups.save_backup_schedule(self.store, enabled=False, run_time="03:00",
                                     folder=str(destination), keep_count=6)
        # The shared synthetic package fixture retains its historical runtime
        # reference; its fake installer is never executed by this round trip.
        with patch.object(recovery, "APPROVED_PYTHON_INSTALLERS", {installer_pin: "python-3.15.2-amd64.exe"}):
            profile = recovery.load_profile(registration, data_dir=self.root)
            result = backups.backup_now(self.store, profile, now_ms=self.now + 1000)
            self.assertEqual(result["result"], "written", result)
            artifact = destination / ("platelog-full-" + self.store.setting("archive_source_id")) / result["backup_name"]
            manifest = backups.validate_backup(artifact)
            restored = recovery_root / "synthetic-restored"
            self.assertEqual(backups.extract_backup(artifact, restored), manifest)

        with closing(sqlite3.connect(restored / "data/platelog.sqlite3")) as db:
            self.assertEqual(team_snapshot(db), original)
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        reopened = Store(restored / "data")
        for team in (fleet, former, empty):
            self.assertEqual(team_vehicles.get_team(reopened, team["id"]), team)
        detail = reopened.detail(identity)
        self.assertEqual(detail["cardholders"], original_people)
        self.assertEqual((detail["site_status"], detail["cardholder_name"], detail["psf_number"]),
                         ("registered", "Bob Example; Bill Example", "002; 003"))
        with closing(reopened.connect()) as db:
            self.assertEqual(team_vehicles.team_for_plate(db, "shared1"),
                             {"id": fleet["id"], "name": "Maintenance & Fleet"})
