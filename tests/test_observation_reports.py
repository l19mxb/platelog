"""View exports agree for hot/cold evidence, photos and scheduled CSV reports."""

import base64
import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image

from platelog import archives
from platelog.axis import parse_event
from platelog.daily_csv import HEADERS, export_due_report, write_report
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_ignored_routes import NS, report_rows, sheet_rows
from test_registration_filter import get


NOW = 1_800_000_000_000
DAY = 86_400_000
EXCEL_COLUMNS = ("Image", "Vehicle Registration", "Device capture time", "Server received time", "Camera",
                 "Direction", "Make", "Model", "Colour", "Photos", "Site status", "Status at read",
                 "Name", "PSF #", "Ignored", "Ignore reason")


class ObservationReportTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root / "data")
        self.store.save_camera("entry", "none", "", "")
        self.expected = {}
        self.hot = {}
        image = BytesIO()
        Image.new("RGB", (24, 16), "navy").save(image, format="JPEG")
        jpeg = base64.b64encode(image.getvalue()).decode()
        for age, prefix in ((100 * DAY, "COLD"), (1000, "HOT")):
            for index, (view, expected) in enumerate((("front", "Front"), (" back ", "Rear"),
                                                       ("=SYNTHETIC_VIEW()", "Unknown")), 1):
                plate = prefix + str(index)
                body = payload(NOW - age, index, plate, "update", "out")
                body["carID"] = "observation-report-" + plate
                body["vehicle_info"] = {"view": view, "make": "=SYNTHETIC_MAKE()"}
                body["ImageArray"] = [{"ImageFormat": "jpg", "BinaryImage": jpeg}]
                with patch("platelog.store.time.time_ns", return_value=NOW * 1_000_000):
                    self.store.save("entry", parse_event("application/json", json.dumps(body).encode()))
                self.expected[plate] = expected
                if prefix == "HOT":
                    self.hot[plate] = expected
            if prefix == "COLD":
                self.assertEqual(archives.archive_now(self.store, now_ms=NOW)["passages"], 3)
        self.app = make_preview(self.root / "data", "platelog.example.internal", timezone.utc, persistent=True)

    def workbook(self, data):
        headers, rows = report_rows(data)
        self.assertEqual(tuple(headers), (*EXCEL_COLUMNS, "View"))
        self.assertTrue(all(len(row) == len(headers) for row in sheet_rows(data)))
        with ZipFile(BytesIO(data)) as book:
            sheet = ET.fromstring(book.read("xl/worksheets/sheet2.xml"))
            self.assertEqual(sheet.findall(".//" + NS + "f"), [])
            self.assertTrue(all(cell.get("t") == "inlineStr" for cell in sheet.findall(".//" + NS + "c")
                                if cell.get("r", "").startswith("Q")))
            photos = len([name for name in book.namelist() if name.startswith("xl/media/")])
        for row in rows:
            self.assertEqual(row["Make"], "=SYNTHETIC_MAKE()")
            self.assertEqual(row["Direction"], "Out")
        return {row["Vehicle Registration"]: row["View"] for row in rows}, photos

    def test_photo_and_no_photo_workbooks_append_view_for_hot_and_archived_passes(self):
        for photos in (False, True):
            with self.subTest(photos=photos):
                status, data = get(self.app, "/register/export?view=search&range=all&photos=" + str(photos).lower())
                self.assertEqual(status, 200)
                observed, count = self.workbook(data)
                self.assertEqual(observed, self.expected)
                self.assertEqual(count, 6 if photos else 0)

    def test_each_photo_workbook_part_keeps_view_alignment(self):
        with patch("platelog.preview.PHOTO_LIMIT", 2):
            status, data = get(self.app, "/register/export?view=search&range=all&photos=true")
        self.assertEqual(status, 200)
        observed, photo_count = {}, 0
        with ZipFile(BytesIO(data)) as bundle:
            books = [name for name in bundle.namelist() if name.endswith(".xlsx")]
            self.assertEqual(len(books), 3)
            for name in books:
                part, photos = self.workbook(bundle.read(name))
                observed.update(part)
                photo_count += photos
        self.assertEqual((observed, photo_count), (self.expected, 6))

    def read_csv(self, target):
        with target.open(encoding="utf-8", newline="") as stream:
            raw = list(csv.reader(stream))
        self.assertEqual(tuple(raw[0]), HEADERS)
        self.assertEqual(raw[0][-1], "View")
        self.assertTrue(all(len(row) == len(HEADERS) for row in raw))
        values = [dict(zip(raw[0], row)) for row in raw[1:]]
        for row in values:
            self.assertEqual(row["Make"], "'=SYNTHETIC_MAKE()")
            self.assertEqual(row["Direction"], "out")
        return {row["Plate"]: row["View"] for row in values}

    def test_csv_writer_includes_hot_archived_and_unknown_views_with_literal_metadata(self):
        target = self.root / "all.csv"
        start = datetime.fromtimestamp((NOW - 101 * DAY) / 1000, timezone.utc)
        end = datetime.fromtimestamp((NOW + DAY) / 1000, timezone.utc)
        self.assertEqual(write_report(self.store, target, start, end), 6)
        self.assertEqual(self.read_csv(target), self.expected)

    def test_scheduled_previous_day_csv_uses_view_without_rewriting_existing_reports(self):
        self.store.set_setting("daily_csv_schedule", json.dumps({"enabled": True, "run_time": "00:05",
                               "folder": str(self.root), "include_ignored": False}), "Synthetic report schedule")
        current = datetime.fromtimestamp(NOW / 1000, timezone.utc) + timedelta(days=1)
        target = self.root / ("platelog-" + datetime.fromtimestamp(NOW / 1000, timezone.utc).date().isoformat() + ".csv")
        export_due_report(self.store, timezone.utc, current)
        self.assertEqual(json.loads(self.store.setting("daily_csv_status"))["result"], "written")
        self.assertEqual(self.read_csv(target), self.hot)
        before = target.read_bytes()
        export_due_report(self.store, timezone.utc, current)
        self.assertEqual(target.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
