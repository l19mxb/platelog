"""Direction and photographed view are independent, hideable row observations."""

import json
import tempfile
import unittest
from datetime import timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from platelog import archives
from platelog.axis import parse_event
from platelog.preview import make_preview
from platelog.simulator import payload
from platelog.store import Store
from test_ignored_routes import report_rows
from test_registration_filter import get

NOW = 1_800_000_000_000
DAY = 86_400_000


class ObservationPage(HTMLParser):
    """Read the semantic result table and its column controls, not page snapshots."""

    def __init__(self, body):
        super().__init__()
        self.controls = {}
        self.labels = {}
        self.selects = []
        self.headers = []
        self.rows = []
        self.in_results = False
        self.current_row = None
        self.current_cell = None
        self.current_text = None
        self.registration_cell = False
        self.plate_text = None
        self.label_key = None
        self.label_text = None
        self.feed(body.decode())

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "label":
            self.label_key, self.label_text = None, []
        elif tag == "input" and "data-column-toggle" in fields:
            self.label_key = fields["data-column-toggle"]
            self.controls[self.label_key] = fields
        elif tag == "select":
            self.selects.append(fields.get("name"))
        if tag == "table" and fields.get("aria-labelledby") == "register-summary":
            self.in_results = True
        elif self.in_results and tag == "tr":
            self.current_row = {}
        elif self.in_results and tag in {"th", "td"}:
            self.current_cell = (tag, fields.get("data-column"))
            self.current_text = []
            self.registration_cell = "registration" in fields.get("class", "").split()
        elif self.in_results and tag == "a" and self.registration_cell:
            self.plate_text = []

    def handle_data(self, data):
        if self.current_text is not None:
            self.current_text.append(data)
        if self.plate_text is not None:
            self.plate_text.append(data)
        if self.label_text is not None:
            self.label_text.append(data)

    def handle_endtag(self, tag):
        if tag == "label":
            if self.label_key is not None:
                self.labels[self.label_key] = " ".join("".join(self.label_text).split())
            self.label_key, self.label_text = None, None
        if self.in_results and tag == "a" and self.plate_text is not None:
            self.current_row["plate"] = "".join(self.plate_text).strip()
            self.plate_text = None
        elif self.in_results and tag in {"th", "td"} and self.current_cell is not None:
            kind, column = self.current_cell
            text = " ".join("".join(self.current_text).split())
            if kind == "th":
                self.headers.append((column, text))
            elif column is not None:
                self.current_row[column] = text
            self.current_cell, self.current_text = None, None
            self.registration_cell = False
        elif self.in_results and tag == "tr":
            if self.current_row.get("plate"):
                self.rows.append(self.current_row)
            self.current_row = None
        elif self.in_results and tag == "table":
            self.in_results = False


class ObservationColumnTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.data = Path(scratch.name)
        self.store = Store(self.data)
        self.store.save_camera("entry", "none", "", "")
        self.app = make_preview(self.data, "platelog.example.internal", timezone.utc, persistent=True)
        self.counter = 0

    def call(self, path):
        with patch("platelog.preview.time.time_ns", return_value=NOW * 1_000_000):
            return get(self.app, path)

    def packet(self, plate, *, at=NOW - 1000, track="one-track", state="new", direction="in", vehicle_view="front"):
        self.counter += 1
        body = payload(at, self.counter, plate, state, direction)
        body["carID"] = track
        if vehicle_view is not None:
            body["vehicle_info"] = {"view": vehicle_view}
        with patch("platelog.store.time.time_ns", return_value=NOW * 1_000_000):
            return self.store.save("entry", parse_event("application/json", json.dumps(body).encode()))

    def capture(self, plate, *, direction="in", vehicle_view="front", at=NOW - 1000, initial_only=False):
        track = "column-track-" + str(self.counter + 1)
        first = self.packet(plate, at=at, track=track, direction=direction, vehicle_view=vehicle_view)
        if not initial_only:
            self.packet(plate, at=at + 1, track=track, state="update", direction=direction, vehicle_view=vehicle_view)
        return first["passage_id"]

    def observations(self, body):
        return {row["plate"]: (row["direction"], row["view"]) for row in ObservationPage(body).rows}

    def test_new_column_controls_are_independent_preferences_after_camera(self):
        self.capture("SYNTHETIC1")
        status, stylesheet = self.call("/preview.css")
        self.assertEqual(status, 200)
        for route in ("/", "/search?range=all"):
            with self.subTest(route=route):
                status, body = self.call(route)
                self.assertEqual(status, 200)
                page = ObservationPage(body)
                for column, label in (("direction", "Direction"), ("view", "View")):
                    control = page.controls[column]
                    self.assertEqual(control["type"], "checkbox")
                    self.assertEqual(control["id"], "show-" + column)
                    self.assertEqual(page.labels[column], label)
                    self.assertIn("checked", control)
                    self.assertNotIn("name", control, "Visibility must not become a query filter")
                    self.assertIn(('main:has(#show-' + column + ':not(:checked)) [data-column="' + column + '"]').encode(), stylesheet)
                headers = [column or text for column, text in page.headers]
                camera = headers.index("camera")
                self.assertEqual(headers[camera:camera + 4], ["camera", "direction", "view", "Capture date"])
                self.assertNotIn("direction", page.selects)
                self.assertNotIn("vehicle_view", page.selects)

    def test_live_historic_and_ajax_rows_show_independent_values_including_page_two(self):
        self.capture("INREAR1", direction="in", vehicle_view="rear", at=NOW - 3000)
        self.capture("OUTFRONT1", direction="out", vehicle_view="front", at=NOW - 2000)
        expected = {"INREAR1": ("In", "Rear"), "OUTFRONT1": ("Out", "Front")}
        for route in ("/", "/search?range=all", "/register/results", "/register/results?view=search&range=all"):
            with self.subTest(route=route):
                status, body = self.call(route)
                self.assertEqual(status, 200)
                self.assertEqual(self.observations(body), expected)
        with patch("platelog.preview.REGISTER_PAGE_SIZE", 1):
            status, body = self.call("/register/results?page=2")
        self.assertEqual(status, 200)
        self.assertEqual(self.observations(body), {"INREAR1": ("In", "Rear")})
        self.assertIn(b'data-register-page="2"', body)

    def test_initial_direction_missing_view_and_untrusted_view_stay_unknown_independently(self):
        self.capture("INITIAL1", direction="out", vehicle_view="front", initial_only=True)
        self.capture("MISSING1", direction="in", vehicle_view=None)
        malicious = '<img src=x onerror=alert("CANARY_VIEW_SCRIPT")>'
        self.capture("UNSUPPORTED1", direction="out", vehicle_view=malicious)
        status, body = self.call("/")
        self.assertEqual(status, 200)
        self.assertEqual(self.observations(body), {"INITIAL1": ("Unknown", "Front"),
                                                 "MISSING1": ("In", "Unknown"),
                                                 "UNSUPPORTED1": ("Out", "Unknown")})
        self.assertNotIn(b"CANARY_VIEW_SCRIPT", body)

    def test_a_later_unknown_packet_does_not_erase_the_latest_known_camera_observations(self):
        self.packet("CORRECTED1", at=NOW - 3000, track="corrected", vehicle_view="front")
        self.packet("CORRECTED1", at=NOW - 2000, track="corrected", state="update", direction="out", vehicle_view="rear")
        self.packet("CORRECTED1", at=NOW - 1000, track="corrected", state="lost", direction="unknown", vehicle_view=None)
        status, body = self.call("/register/results")
        self.assertEqual(status, 200)
        self.assertEqual(self.observations(body), {"CORRECTED1": ("Out", "Rear")})

    def test_archived_historic_rows_use_the_same_columns_while_live_stays_local(self):
        self.capture("COLD1", direction="out", vehicle_view="front", at=NOW - 100 * DAY)
        archived = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual((archived["result"], archived["passages"]), ("written", 1))
        self.capture("HOT1", direction="in", vehicle_view="rear")
        status, live = self.call("/")
        self.assertEqual(status, 200)
        self.assertEqual(self.observations(live), {"HOT1": ("In", "Rear")})
        status, search = self.call("/search?range=all")
        self.assertEqual(status, 200)
        self.assertEqual(self.observations(search), {"HOT1": ("In", "Rear"), "COLD1": ("Out", "Front")})

    def test_excel_appends_view_without_moving_existing_direction_column(self):
        self.capture("EXPORT1", direction="out", vehicle_view="front")
        status, workbook = self.call("/register/export?photos=false")
        self.assertEqual(status, 200)
        headers, rows = report_rows(workbook)
        self.assertIn("Direction", headers)
        self.assertEqual(headers[-1], "View")
        self.assertEqual(headers.index("Direction"), 5)
        self.assertNotIn("Vehicle view", headers)
        self.assertEqual([(row["Vehicle Registration"], row["Direction"], row["View"]) for row in rows], [("EXPORT1", "Out", "Front")])


if __name__ == "__main__":
    unittest.main()
