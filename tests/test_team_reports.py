"""Team report identity and authorisation stay consistent across one read snapshot."""

import base64
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from platelog import archives, daily_csv, team_vehicles
from platelog.axis import parse_event
from platelog.preview import make_preview
from platelog.report_identity import team_report_identity
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import parse_plate_import
from test_blacklist import cookie_value
from test_team_vehicle_display import ADMIN_PASSWORD, TESTER_PASSWORD, verifiers
from test_tester import request


NOW = int(datetime(2026, 12, 20, 12, tzinfo=timezone.utc).timestamp() * 1000)
DAY = 86_400_000
TEAM_NAME = "Operations & Fleet"
REPORT_NAME = "Team vehicle: " + TEAM_NAME
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
PEOPLE = (b"Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n"
          b"Alex Example,0007,SITE1,Yes\nFormer Example,0008,TEAM1,No\n"
          b"Bob Example,0009,TEAM2,Yes\nBill Example,0010,TEAM2,No\n")


def workbook_rows(data):
    with ZipFile(BytesIO(data)) as book:
        root = ET.fromstring(book.read("xl/worksheets/sheet2.xml"))
    rows = []
    for row in root.find(NS + "sheetData"):
        values = []
        for cell in row.findall(NS + "c"):
            text = cell.find(NS + "is/" + NS + "t") if cell.get("t") == "inlineStr" else cell.find(NS + "v")
            values.append(text.text or "" if text is not None else "")
        rows.append(values)
    return [dict(zip(rows[0], row)) for row in rows[1:]]


class TeamReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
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
        imported = parse_plate_import(PEOPLE, "csv")
        preview = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, preview["revision"], imported=imported)
        self.counter = 0

    def team(self, name=TEAM_NAME, plates="TEAM1,TEAM2,TEAM3"):
        return team_vehicles.save_team(self.store, name, plates)

    def capture(self, plate, *, at=None, photo=False):
        self.counter += 1
        at = NOW + self.counter if at is None else at
        body = payload(at, self.counter, plate, "new")
        body["carID"] = "synthetic-team-report-" + str(self.counter)
        if photo:
            image = (Path(__file__).resolve().parents[1] / "platelog/fixtures/entry.jpg").read_bytes()
            body["ImageArray"] = [{"BinaryImage": base64.b64encode(image).decode()}]
        with patch("platelog.store.time.time_ns", return_value=at * 1_000_000):
            return self.store.save("entry", parse_event("application/json", json.dumps(body).encode()))["passage_id"]

    async def download(self, suffix="?photos=false"):
        status, headers, body = await request(self.app, "GET", "/register/export" + suffix, cookie=self.cookie)
        self.assertEqual(status, 200, body[:200])
        return headers, body

    def report(self, target="synthetic-team-report.csv"):
        start = datetime.fromtimestamp(NOW / 1000, timezone.utc) - timedelta(days=1)
        end = start + timedelta(days=2)
        destination = self.root / target
        daily_csv.write_report(self.store, destination, start, end)
        with destination.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    async def test_report_identity_is_pure_and_keeps_raw_people_fields(self):
        row = {"team_name": TEAM_NAME, "cardholder_name": "Bob Example; Bill Example",
               "psf_number": "0009; 0010", "cardholders": [{"name": "Bob Example", "psf": "0009"}]}
        original = json.loads(json.dumps(row))
        self.assertEqual(team_report_identity(row), (REPORT_NAME, ""))
        self.assertEqual(row, original)
        self.assertEqual(team_report_identity({"cardholder_name": "Alex Example", "psf_number": "0007"}),
                         ("Alex Example", "0007"))
        self.assertEqual(team_report_identity({}), ("", ""))

    async def test_store_report_snapshot_carries_team_without_replacing_imported_people(self):
        self.team()
        identity = self.capture("TEAM2")
        row = self.store.export_passages("TEAM2", "", 50)[0]
        self.assertEqual((row["team_name"], row["site_status"], row["registered"]), (TEAM_NAME, "registered", True))
        self.assertEqual((row["cardholder_name"], row["psf_number"]), ("Bob Example; Bill Example", "0009; 0010"))
        detail = self.store.detail(identity)
        self.assertEqual({person["name"] for person in detail["cardholders"]}, {"Bob Example", "Bill Example"})
        self.assertTrue(detail["registration_conflict"])

    async def test_workbooks_with_and_without_photos_use_team_name_and_blank_psf(self):
        self.team()
        self.capture("TEAM1", photo=True)
        self.capture("TEAM2", photo=True)
        self.capture("SITE1", photo=True)
        for photos in (False, True):
            with self.subTest(photos=photos):
                _, data = await self.download("?photos=" + str(photos).lower())
                rows = {row["Vehicle Registration"]: row for row in workbook_rows(data)}
                for plate in ("TEAM1", "TEAM2"):
                    self.assertEqual((rows[plate]["Name"], rows[plate]["PSF #"], rows[plate]["Site status"]),
                                     (REPORT_NAME, "", "Site Registered"))
                self.assertEqual((rows["SITE1"]["Name"], rows["SITE1"]["PSF #"]), ("Alex Example", "0007"))
                with ZipFile(BytesIO(data)) as book:
                    self.assertEqual(len([name for name in book.namelist() if name.startswith("xl/media/")]), 3 if photos else 0)

    async def test_split_photo_workbooks_share_snapshot_even_when_team_is_renamed_during_render(self):
        team = self.team()
        for plate in ("TEAM1", "TEAM2", "TEAM3"):
            self.capture(plate, photo=True)
        from platelog import preview
        renderer = preview.excel_report
        renamed = []

        def rename_after_snapshot(*args, **kwargs):
            if not renamed:
                renamed.append(team_vehicles.save_team(self.store, "Renamed during export", ",".join(team["plates"]),
                                                       team_id=team["id"], expected_revision=team["revision"]))
            return renderer(*args, **kwargs)

        with patch("platelog.preview.PHOTO_LIMIT", 1), patch("platelog.preview.excel_report", side_effect=rename_after_snapshot):
            headers, data = await self.download("?photos=true")
        self.assertTrue(headers[b"content-type"].startswith(b"application/zip"))
        rows = []
        with ZipFile(BytesIO(data)) as archive:
            books = [name for name in archive.namelist() if name.endswith(".xlsx")]
            self.assertEqual(len(books), 3)
            for name in books:
                rows.extend(workbook_rows(archive.read(name)))
        self.assertEqual({row["Vehicle Registration"] for row in rows}, {"TEAM1", "TEAM2", "TEAM3"})
        self.assertTrue(all((row["Name"], row["PSF #"]) == (REPORT_NAME, "") for row in rows))
        self.assertEqual(team_vehicles.get_team(self.store, team["id"])["name"], "Renamed during export")

    async def test_csv_uses_one_team_snapshot_when_renamed_between_rows(self):
        team = self.team()
        for plate in ("TEAM1", "TEAM2", "TEAM3"):
            self.capture(plate)
        text = daily_csv.csv_text
        renamed = []

        def rename_between_rows(value):
            if value == REPORT_NAME and not renamed:
                renamed.append(team_vehicles.save_team(self.store, "Renamed during CSV", ",".join(team["plates"]),
                                                       team_id=team["id"], expected_revision=team["revision"]))
            return text(value)

        with patch("platelog.daily_csv.csv_text", side_effect=rename_between_rows):
            rows = self.report()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all((row["Name"], row["PSF #"], row["Site status"]) ==
                            (REPORT_NAME, "", "Site Registered") for row in rows))
        self.assertEqual(team_vehicles.get_team(self.store, team["id"])["name"], "Renamed during CSV")

    async def test_archived_exports_use_current_team_and_keep_original_status_at_read(self):
        old = NOW - 150 * DAY
        identity = self.capture("TEAM3", at=old)
        self.assertEqual(self.store.detail(identity)["site_status_at_read"], "unregistered")
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)["result"], "written")
        self.team()
        for photos in (False, True):
            _, data = await self.download("?view=search&range=all&photos=" + str(photos).lower())
            row = workbook_rows(data)[0]
            self.assertEqual((row["Name"], row["PSF #"], row["Site status"], row["Status at read"]),
                             (REPORT_NAME, "", "Site Registered", "Site Unregistered"))
        self.assertEqual(self.store.detail(identity)["site_status_at_read"], "unregistered")

    async def test_scheduled_csv_keeps_headers_and_uses_effective_team_identity(self):
        self.team()
        for plate in ("TEAM1", "TEAM2", "SITE1"):
            self.capture(plate)
        output = self.root / "scheduled-output"
        output.mkdir()
        self.store.set_setting("daily_csv_schedule", json.dumps({"enabled": True, "run_time": "00:05",
            "folder": str(output), "include_ignored": False}), "Synthetic report schedule")
        tomorrow = datetime.fromtimestamp(NOW / 1000, timezone.utc).replace(hour=0) + timedelta(days=1, minutes=10)
        daily_csv.export_due_report(self.store, timezone.utc, tomorrow)
        files = list(output.glob("*.csv"))
        self.assertEqual(len(files), 1)
        with files[0].open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            self.assertEqual(tuple(reader.fieldnames), daily_csv.HEADERS)
            rows = {row["Plate"]: row for row in reader}
        for plate in ("TEAM1", "TEAM2"):
            self.assertEqual((rows[plate]["Name"], rows[plate]["PSF #"], rows[plate]["Site status"]),
                             (REPORT_NAME, "", "Site Registered"))
        self.assertEqual((rows["SITE1"]["Name"], rows["SITE1"]["PSF #"]), ("Alex Example", "0007"))

    async def test_csv_and_excel_protect_formula_like_team_name(self):
        name = "=SUM(1,2)"
        self.team(name=name, plates="TEAM1")
        self.capture("TEAM1")
        self.assertEqual(self.report()[0]["Name"], "Team vehicle: " + name)
        _, data = await self.download()
        self.assertEqual(workbook_rows(data)[0]["Name"], "Team vehicle: " + name)
        with ZipFile(BytesIO(data)) as book:
            root = ET.fromstring(book.read("xl/worksheets/sheet2.xml"))
        self.assertFalse(root.findall(".//" + NS + "f"))

    async def test_csv_reports_archive_identity_without_rewriting_past_read(self):
        old = NOW - 150 * DAY
        identity = self.capture("TEAM1", at=old)
        self.assertEqual(self.store.detail(identity)["site_status_at_read"], "offboarded")
        self.assertEqual(archives.archive_now(self.store, now_ms=NOW)["result"], "written")
        self.team()
        start = datetime.fromtimestamp(old / 1000, timezone.utc).replace(hour=0)
        target = self.root / "archived-report.csv"
        self.assertEqual(daily_csv.write_report(self.store, target, start, start + timedelta(days=1)), 1)
        with target.open(encoding="utf-8", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual((row["Name"], row["PSF #"], row["Site status"], row["Status at read"]),
                         (REPORT_NAME, "", "Site Registered", "Offboarded User"))
        self.assertEqual(self.store.detail(identity)["cardholder_name"], "Former Example")
