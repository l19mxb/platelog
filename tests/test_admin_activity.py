"""Activity views stay useful under a high volume of nonmatching reads."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from platelog.admin_activity import (
    ActivityExportLimit, activity_controls, activity_csv, activity_page,
    activity_page_number, activity_pagination, admin_activity_list,
    delivery_is_visible, resolve_activity_window,
)
from platelog.alarm_admin import alarm_activity
from platelog.post_accounts_ui import panel
from platelog.store import Store
from platelog.time_ranges import TimeWindow


NOW = 1_800_000_000_000
ZONE = ZoneInfo("Australia/Sydney")


class AdminActivityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name))

    def admin_rows(self, count=120):
        with closing(self.store.connect()) as db, db:
            db.executemany("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)",
                           ((NOW + i * 1000, f"Entry {i}") for i in range(count)))

    def delivery_row(self, result, detail="Decision", *, at=NOW, deliveries="{}"):
        # Use the real schema while avoiding receiver/network actions. The
        # activity query does not evaluate rules or look up current credentials.
        with closing(self.store.connect()) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            identity = f"{db.execute('SELECT count(*) FROM passages').fetchone()[0] + 1:032x}"
            db.execute("""INSERT INTO passages(id,camera,runtime_id,profile,area,first_ms,last_ms,has_new,closed,review)
                          VALUES (?,?,?,?,?,?,?,1,0,0)""", (identity, "entry", identity, "1", "1", at, at))
            db.execute("""INSERT INTO alarm_runs(passage_id,camera,revision,due_ms,plate,result,result_ms,detail,deliveries)
                          VALUES (?,?,?,?,?,?,?,?,?)""", (identity, "entry", "r", at, "DEMO123", result, at, detail, deliveries))
        return identity

    def test_latest_one_hundred_are_paginated_in_groups_of_twenty_five(self):
        self.admin_rows()
        first = activity_page(self.store, "admin")
        last = activity_page(self.store, "admin", 999)
        self.assertEqual((first.total, first.page, len(first.rows), first.rows[0]["activity"]), (100, 1, 25, "Entry 119"))
        self.assertEqual((last.total, last.page, len(last.rows), last.rows[-1]["activity"]), (100, 4, 25, "Entry 20"))
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM admin_audit").fetchone()[0], 120)

    def test_matching_delivery_survives_a_flood_of_newer_nonmatches(self):
        wanted = self.delivery_row("logged", "Plate matched; would send.")
        for i in range(125):
            self.delivery_row(("registered", "unregistered", "offboarded", "blacklisted")[i % 4],
                              "Rule trigger does not match.", at=NOW + i + 1)
        page = activity_page(self.store, "deliveries")
        self.assertEqual(page.total, 1)
        self.assertEqual(page.rows[0]["passage_id"], wanted)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM alarm_runs").fetchone()[0], 126)

    def test_routine_holds_are_hidden_but_qualifying_faults_and_delivery_attempts_remain(self):
        hidden = [self.delivery_row("held", text) for text in (
            "Commissioning Tester is disabled.", "Tester is not included in this alarm rule.",
            "Alarm rule or source camera is disabled or changed.", "Alarm rule changed.", "Source camera removed.")]
        wanted = [self.delivery_row("held", text) for text in (
            "Load a registered vehicle list before evaluating alarms.",
            "The camera packets could not be matched to one passage.",
            "The plate capture is outside the live alarm window.",
            "Configure SMTP and recipients for this rule.")]
        wanted.extend(self.delivery_row(result) for result in ("logged", "dispatching", "accepted", "failed", "unconfirmed", "partial"))
        wanted.append(self.delivery_row("registered", deliveries='{"vapix":{"result":"failed","detail":"HTTP error"}}'))
        rows = activity_page(self.store, "deliveries").rows
        self.assertEqual({row["passage_id"] for row in rows}, set(wanted))
        self.assertTrue(set(hidden).isdisjoint(row["passage_id"] for row in rows))
        for row in rows:
            self.assertTrue(delivery_is_visible(row))

    def test_relative_window_filters_before_paging_and_freezes_pagination_export_anchor(self):
        self.admin_rows()
        query = {"activity_range": "relative", "activity_duration": "1", "activity_unit": "minutes"}
        window = resolve_activity_window(query, ZONE, now_ms=NOW + 119_000)
        page = activity_page(self.store, "admin", window=window)
        self.assertEqual(page.total, 61)
        self.assertEqual(page.rows[0]["activity"], "Entry 119")
        html = activity_pagination(page, "/admin?section=system", query=query)
        self.assertIn(f"activity_as_of={NOW + 119_000}", html)
        self.assertIn("activity_page=2", html)
        controls = activity_controls(page, "/admin?section=system", query=query)
        self.assertIn('name="section" value="system"', controls)
        self.assertIn("kind=admin", controls)
        self.assertIn(f"activity_as_of={NOW + 119_000}", controls)
        self.assertNotIn("Australia/Sydney", html + controls)

    def test_empty_page_and_invalid_request_values(self):
        page = activity_page(self.store, "admin", page=25)
        self.assertEqual((page.page, page.total, page.rows), (1, 0, []))
        self.assertIn("No matching activity", activity_pagination(page, "/admin?section=system"))
        for number in (0, -1, True, "2"):
            with self.assertRaises(ValueError):
                activity_page(self.store, "admin", number)
        for number in ("0", "-1", "1.1", "x", "9999999"):
            with self.assertRaises(ValueError):
                activity_page_number({"activity_page": number})
        with self.assertRaises(ValueError):
            activity_page(self.store, "admin;DROP TABLE admin_audit")
        with self.assertRaises(ValueError):
            resolve_activity_window({"activity_as_of": "not-a-number"}, ZONE, now_ms=NOW)
        with self.assertRaises(HTTPException):
            resolve_activity_window({"activity_range": "relative", "activity_duration": "0"}, ZONE, now_ms=NOW)

    def test_default_latest_list_stays_fixed_when_new_activity_arrives_during_paging(self):
        self.admin_rows(3)
        initial = resolve_activity_window({}, ZONE, now_ms=NOW + 2000)
        self.assertEqual(activity_page(self.store, "admin", window=initial).total, 3)
        with closing(self.store.connect()) as db, db:
            db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)", (NOW + 3000, "Arrived later"))
        later = resolve_activity_window({"activity_range": "all", "activity_as_of": str(initial.anchor)}, ZONE, now_ms=NOW + 4000)
        self.assertEqual(activity_page(self.store, "admin", window=later).total, 3)
        self.assertEqual(activity_page(self.store, "admin").total, 4)
        with self.assertRaises(ValueError):
            resolve_activity_window({"activity_as_of": str(NOW + 61_000)}, ZONE, now_ms=NOW)

    def test_csv_exports_available_events_beyond_browse_cap_with_headers_and_formula_protection(self):
        self.admin_rows()
        with closing(self.store.connect()) as db, db:
            identity = db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)",
                                  (NOW + 121_000, '=HYPERLINK("bad")')).lastrowid
        rows = list(csv.reader(io.StringIO(activity_csv(self.store, "admin", None, ZONE).decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Time", "Activity", "Event ID"])
        self.assertEqual(len(rows), 122)
        self.assertTrue(rows[1][1].startswith("'="))
        self.assertEqual(rows[1][0], "2027-01-15T19:02:01+11:00")
        self.assertEqual(rows[1][-1], str(identity))

    def test_csv_time_distinguishes_repeated_local_hours_during_daylight_saving_change(self):
        instants = ("2026-04-04T15:30:00+00:00", "2026-04-04T16:30:00+00:00")
        with closing(self.store.connect()) as db, db:
            identities = [db.execute("INSERT INTO admin_audit(at_ms,activity) VALUES (?,?)",
                                     (int(datetime.fromisoformat(instant).timestamp() * 1000), "Same local minute")).lastrowid
                          for instant in instants]
        rows = list(csv.reader(io.StringIO(activity_csv(self.store, "admin", None, ZONE).decode("utf-8-sig"))))
        self.assertEqual([row[0] for row in rows[1:]], ["2026-04-05T02:30:00+10:00", "2026-04-05T02:30:00+11:00"])
        self.assertEqual([row[-1] for row in rows[1:]], [str(identity) for identity in reversed(identities)])

    def test_export_limit_is_explicit_and_window_can_narrow_it(self):
        self.admin_rows(5)
        with patch("platelog.admin_activity.EXPORT_LIMIT", 3):
            with self.assertRaisesRegex(ActivityExportLimit, "shorter time period"):
                activity_csv(self.store, "admin", None, ZONE)
            content = activity_csv(self.store, "admin", TimeWindow("custom", "Custom dates", NOW + 3000, NOW + 5000), ZONE)
        self.assertEqual(len(list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))), 3)

    def test_account_csv_whitelists_fields_without_credentials(self):
        with closing(self.store.connect()) as db, db:
            identity = db.execute("""INSERT INTO account_activity(at_ms,account_name,action,outcome,client_ip)
                                    VALUES (?,?,?,?,?)""", (NOW, "=Main Gate", "search", "success", "192.0.2.5")).lastrowid
        rows = list(csv.reader(io.StringIO(activity_csv(self.store, "accounts", None, ZONE).decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Time", "Username", "Action", "Outcome", "Client IP", "Event ID"])
        self.assertEqual(rows[1][0], "2027-01-15T19:00:00+11:00")
        self.assertEqual(rows[1][1:], ["'=Main Gate", "search", "success", "192.0.2.5", str(identity)])

    def test_delivery_csv_scope_and_known_delivery_keys_only(self):
        identity = self.delivery_row("failed", "Delivery failed", deliveries=json.dumps({
            "vapix": {"result": "failed", "detail": "=BAD"}, "private": {"password": "NEVER_EXPORT_THIS"}}))
        content = activity_csv(self.store, "deliveries", None, ZONE).decode("utf-8-sig")
        self.assertNotIn("NEVER_EXPORT_THIS", content)
        rows = list(csv.reader(io.StringIO(content)))
        self.assertEqual(rows[0][-2:], ["Log scope", "Passage ID"])
        self.assertEqual(rows[1][-2:], ["Live delivery log; archived activity excluded", identity])
        self.assertEqual(rows[1][0], "2027-01-15T19:00:00+11:00")
        self.assertEqual(rows[1][7], "'=BAD")

    def test_ui_removes_timezone_labels_preserves_converted_time_and_escapes_activity(self):
        rows = [{"at_ms": NOW, "activity": "<script>bad</script>"}]
        html = admin_activity_list(rows, ZONE)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        account_html = panel("csrf", [], [{"at_ms": NOW, "account_name": "Gate", "action": "search", "outcome": "success"}],
                             zone=ZONE, activity_controls="CONTROLS", activity_pagination="PAGINATION")
        self.assertNotIn("Australia/Sydney", account_html)
        self.assertNotIn('title="AEDT', account_html)
        self.assertIn("CONTROLS", account_html)
        self.assertIn("PAGINATION", account_html)
        self.assertIn("January 2027", html + account_html)

    def test_alarm_renderer_hides_nonmatches_and_escapes_unknown_details(self):
        self.delivery_row("registered", "Nonmatch")
        self.delivery_row("failed", "<script>bad</script>", deliveries="not-json")
        with closing(self.store.connect()) as db:
            rows = db.execute("""SELECT a.*,p.camera FROM alarm_runs a JOIN passages p ON p.id=a.passage_id""").fetchall()
        html = alarm_activity(rows, ZONE, pagination="PAGINATION")
        self.assertNotIn("Nonmatch", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('title="AEDT', html)
        self.assertIn("PAGINATION", html)


if __name__ == "__main__":
    unittest.main()
