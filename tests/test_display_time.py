"""Readable UI dates must retain the site's zone and machine timestamp precision."""

import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from platelog.display_time import format_date, format_datetime, format_time, format_timestamp
from platelog.post_accounts_ui import panel
from platelog.vehicle_history_ui import render_history


class DisplayTimeTests(unittest.TestCase):
    def test_requested_format_uses_english_month_and_24_hour_minute(self):
        value = datetime(2026, 12, 13, 14, 0, 59, 999999, tzinfo=ZoneInfo("Australia/Sydney"))
        self.assertEqual(format_datetime(value), "13 December 2026 14:00")
        self.assertEqual(format_date(value), "13 December 2026")
        self.assertEqual(format_time(value), "14:00")

    def test_epoch_and_iso_are_same_in_site_zone_across_midnight(self):
        original = datetime(2026, 12, 12, 13, 5, 42, tzinfo=timezone.utc)
        milliseconds = int(original.timestamp() * 1000)
        zone = ZoneInfo("Australia/Sydney")
        self.assertEqual(format_timestamp(milliseconds, zone), "13 December 2026 00:05")
        self.assertEqual(format_timestamp(original.isoformat(), zone), "13 December 2026 00:05")
        self.assertEqual(format_timestamp(original, timezone.utc), "12 December 2026 13:05")
        self.assertEqual(original.isoformat(), "2026-12-12T13:05:42+00:00")

    def test_site_dst_transition_is_converted_before_display(self):
        zone = ZoneInfo("Australia/Sydney")
        self.assertEqual(format_timestamp("2026-10-03T15:59:59Z", zone), "4 October 2026 01:59")
        self.assertEqual(format_timestamp("2026-10-03T16:00:00Z", zone), "4 October 2026 03:00")

    def test_zone_strings_support_named_zones_and_fixed_offsets(self):
        stamp = "2026-12-13T03:00:42Z"
        self.assertEqual(format_timestamp(stamp, "Australia/Sydney"), "13 December 2026 14:00")
        self.assertEqual(format_timestamp(stamp, "UTC+05:30"), "13 December 2026 08:30")
        self.assertEqual(format_timestamp(stamp, "UTC-03:30"), "12 December 2026 23:30")
        self.assertEqual(format_timestamp(stamp, "UTC+24:00", fallback="Invalid"), "Invalid")

    def test_missing_invalid_and_naive_stamps_do_not_invent_local_host_time(self):
        for value in (None, True, "", "not a timestamp", "2026-12-13T14:00", float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(format_timestamp(value, fallback="Not run"), "Not run")
        self.assertEqual(format_timestamp(0), "1 January 1970 00:00")

    def test_user_activity_has_readable_label_and_precise_machine_datetime(self):
        stamp = datetime(2026, 12, 13, 3, 0, 42, tzinfo=timezone.utc)
        html = panel("csrf", [], [{"at_ms": int(stamp.timestamp() * 1000), "account_name": "Test post",
            "action": "search", "outcome": "success", "client_ip": "127.0.0.1"}], zone=ZoneInfo("Australia/Sydney"))
        self.assertIn("13 December 2026 14:00", html)
        self.assertIn('datetime="2026-12-13T14:00:42+11:00"', html)
        self.assertNotIn('title="AEDT +1100"', html)
        self.assertNotIn(' · Australia/Sydney</p>', html)

    def test_vehicle_history_dates_and_photo_label_use_readable_capture_time(self):
        stamp = datetime(2026, 12, 13, 3, 0, 42, tzinfo=timezone.utc)
        history = {"anchor": 1, "all_history": False, "pages": 1, "page": 1, "total": 1, "available": 1,
            "plate": "DEMO123", "rows": [{"id": "synthetic-pass", "plate": "DEMO123", "camera": "test-camera",
                "capture_ms": int(stamp.timestamp() * 1000), "photo_id": "synthetic-photo",
                "site_status_at_read": "registered", "selected": True}]}
        html = render_history("synthetic-pass", history, ZoneInfo("Australia/Sydney"), {})
        self.assertIn("Open passage captured 13 December 2026 14:00", html)
        self.assertIn("13 December 2026</td>", html)
        self.assertIn(">14:00</time>", html)
        self.assertIn('datetime="2026-12-13T14:00:42+11:00"', html)


if __name__ == "__main__":
    unittest.main()
