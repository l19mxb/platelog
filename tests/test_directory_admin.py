"""The troubleshooting view reads the current directory without changing it."""

import csv
import io
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from platelog.directory_admin import directory_page, directory_url, render_directory
from platelog.store import Store
from platelog.team_vehicles import save_team, delete_team
from platelog.vehicle_import import parse_plate_import


class DirectoryAdminTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.store = Store(Path(scratch.name))

    def apply(self, rows, *, replace=True):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Cardholder Name", "PSF #", "Vehicle", "Cardholder Authorised"))
        writer.writerows(rows)
        imported = parse_plate_import(output.getvalue().encode(), "csv")
        preview = self.store.registration_import(imported.plates, replace, imported=imported)
        return self.store.registration_import(imported.plates, replace, preview["revision"], imported=imported)

    def snapshot(self):
        with closing(self.store.connect()) as db:
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {name: [tuple(row) for row in db.execute('SELECT * FROM "' + name + '" ORDER BY rowid')]
                    for name in tables}

    def test_pages_are_bounded_and_stable_and_count_both_statuses(self):
        self.apply([(f"Person {i}", f"{i:04}", f"CAR{i:03}", "No" if i % 2 else "Yes") for i in range(63)])
        first, second, last = directory_page(self.store), directory_page(self.store, page=2), directory_page(self.store, page=999)
        self.assertEqual((len(first.rows), first.total, first.page, first.pages), (25, 63, 1, 3))
        self.assertEqual(first.counts, {"registered": 32, "offboarded": 31, "total": 63})
        self.assertEqual((len(last.rows), last.page, last.rows[-1]["plate"]), (13, 3, "CAR062"))
        self.assertEqual(second.rows[0]["plate"], "CAR025")
        self.assertEqual(directory_page(self.store, page=-4).page, 1)
        self.assertEqual(directory_page(self.store, page="2").rows, second.rows)

    def test_search_and_status_filter_happen_before_limit(self):
        self.apply([(f"Person {i}", str(i), f"CAR{i:03}", "No" if i == 61 else "Yes") for i in range(70)])
        self.assertEqual([row["plate"] for row in directory_page(self.store, q="car 0 61").rows], ["CAR061"])
        self.assertEqual([row["plate"] for row in directory_page(self.store, q="Person 61").rows], ["CAR061"])
        self.assertEqual(directory_page(self.store, q="61", status="registered").total, 0)
        former = directory_page(self.store, status="offboarded")
        self.assertEqual((former.total, former.rows[0]["plate"], former.counts["total"]), (1, "CAR061", 70))

    def test_unicode_casefold_names_and_psf_and_normalized_plate_search(self):
        self.apply([("Straße Élodie", "Ä001", " ab c 123 ", "Yes"), ("Other", "B002", "OTHER2", "No")])
        for query in ("STRASSE", "ÉLODIE", "ä001", "ABC-123", "abc.123"):
            with self.subTest(query=query):
                self.assertEqual([row["plate"] for row in directory_page(self.store, query).rows], ["ABC123"])
        self.assertEqual(directory_page(self.store, q="authorised").total, 0)
        self.assertEqual(directory_page(self.store, q="00e9").total, 0)

    def test_like_wildcards_and_quotes_are_literal_not_query_syntax(self):
        self.apply([("Percent %_\\' person", "ID%_\\", "LITERAL1", "Yes"),
                    ("Ordinary person", "ID000", "ORDINARY2", "Yes")])
        for query in ("%", "_", "\\", "%_", "' person", "ID%_\\"):
            with self.subTest(query=query):
                self.assertEqual([row["plate"] for row in directory_page(self.store, q=query).rows], ["LITERAL1"])
        self.assertEqual(directory_page(self.store, q="' OR 1=1 --").total, 0)
        self.assertEqual(directory_page(self.store, q="LITERAL%").total, 0)
        self.assertEqual(directory_page(self.store, q="LITERAL_").total, 0)

    def test_full_linked_people_keep_shared_and_conflicting_states_distinct(self):
        self.apply([("Bob", "001", "SHARED1", "Yes"), ("Bill", "002", "SHARED1", "Yes"),
                    ("Bob", "001", "SHARED1", "Yes"), ("Same", "003", "MIXED1", "Yes"),
                    ("Same", "003", "MIXED1", "No"), ("Former", "004", "FORMER1", "No")])
        rows = {row["plate"]: row for row in directory_page(self.store).rows}
        self.assertEqual(len(rows["SHARED1"]["cardholders"]), 2)
        self.assertTrue(rows["SHARED1"]["shared_vehicle"])
        self.assertFalse(rows["SHARED1"]["registration_conflict"])
        self.assertFalse(rows["MIXED1"]["shared_vehicle"])
        self.assertTrue(rows["MIXED1"]["registration_conflict"])
        self.assertEqual(rows["MIXED1"]["status"], "registered")
        self.assertEqual(rows["FORMER1"]["status"], "offboarded")
        html = render_directory(self.store)
        for label in ("Bob", "Bill", "001", "002", "Shared vehicle", "Both Yes and No entries; Yes takes priority", "Authorised:</strong> Yes", "Authorised:</strong> No"):
            self.assertIn(label, html)

    def test_html_escapes_people_plate_and_search_without_inventing_provenance(self):
        self.apply([('<img src=x onerror="bad">', "<PSF&001>", "SAFE1", "Yes")])
        html = render_directory(self.store)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x onerror=&quot;bad&quot;&gt;', html)
        self.assertIn('&lt;PSF&amp;001&gt;', html)
        searched = render_directory(self.store, q='" autofocus onfocus="bad')
        self.assertIn('value="&quot; autofocus onfocus=&quot;bad"', searched)
        self.assertNotIn('value="" autofocus', searched)
        self.assertNotIn('Source file', html)
        self.assertNotIn('Imported at', html)

    def test_all_one_hundred_linked_people_remain_available_for_troubleshooting(self):
        self.apply([(f"Person {i:03}", f"PSF{i:03}", "FLEET1", "Yes" if i % 2 else "No") for i in range(100)])
        page = directory_page(self.store)
        self.assertEqual((page.total, len(page.rows[0]["cardholders"])), (1, 100))
        html = render_directory(self.store)
        for number in range(100):
            self.assertIn(f"Person {number:03}", html)
            self.assertIn(f"PSF{number:03}", html)

    def test_pagination_links_keep_filters_and_get_form_has_safe_fallback(self):
        self.apply([("Person & One", "001", f"CAR{i:03}", "No") for i in range(51)])
        url = directory_url("Person & One", "offboarded", 2)
        self.assertEqual(parse_qs(urlsplit(url).query), {"section": ["registered-vehicles"], "view": ["current"],
                         "directory_q": ["Person & One"], "directory_status": ["offboarded"], "directory_page": ["2"]})
        html = render_directory(self.store, "Person & One", "offboarded", 2)
        self.assertIn('method="get" action="/admin"', html)
        self.assertIn('data-directory-page="1"', html)
        self.assertIn('data-directory-page="3"', html)
        self.assertIn('Page 2 of 3', html)
        self.assertIn('Showing 26–50 of 51 matching vehicles.', html)
        self.assertIn('value="Person &amp; One"', html)

    def test_reads_do_not_change_any_database_rows_or_import_history(self):
        self.apply([("Person", "001", "ONE1", "Yes"), ("Former", "002", "TWO2", "No")])
        before = self.snapshot()
        directory_page(self.store, q="Person")
        render_directory(self.store, status="offboarded", page=999)
        self.assertEqual(self.snapshot(), before)

    def test_team_override_filters_current_status_without_replacing_imported_people(self):
        self.apply([("Former owner", "0007", "TEAM1", "No"), ("Other", "0008", "OTHER2", "No")])
        team = save_team(self.store, "Operations", "TEAM1,TEAMONLY3")
        before = self.snapshot()
        current = directory_page(self.store, status="registered")
        self.assertEqual((current.total, current.counts), (1, {"registered": 1, "offboarded": 1, "total": 2}))
        row = current.rows[0]
        self.assertEqual((row["plate"], row["status"], row["imported_status"], row["team_name"]),
                         ("TEAM1", "registered", "offboarded", "Operations"))
        self.assertEqual(row["cardholders"], [{"name": "Former owner", "psf": "0007", "authorised": False}])
        self.assertEqual([r["plate"] for r in directory_page(self.store, status="offboarded").rows], ["OTHER2"])
        html = render_directory(self.store, status="registered")
        for text in ("Team vehicle: Operations", "Former owner", "0007", "Authorised:</strong> No", "Team-only vehicles are managed in Team vehicles"):
            self.assertIn(text, html)
        self.assertEqual(self.snapshot(), before)
        delete_team(self.store, team["id"], team["revision"])
        self.assertEqual(directory_page(self.store, status="registered").total, 0)
        self.assertEqual(directory_page(self.store, status="offboarded").total, 2)

    def test_empty_and_legacy_plate_only_directory_have_honest_messages(self):
        self.assertIn("The vehicle directory is empty.", render_directory(self.store))
        preview = self.store.registration_import({"legacy1": "LEGACY1"}, False)
        self.store.registration_import({"legacy1": "LEGACY1"}, False, preview["revision"])
        html = render_directory(self.store)
        self.assertIn("No cardholder details provided", html)
        self.assertNotIn("Authorised:</strong> Yes", html)
        self.assertIn("No vehicles match these filters.", render_directory(self.store, q="ABSENT"))

    def test_successful_replace_removes_manual_records_without_retaining_stale_people(self):
        self.apply([("Manual", "001", "MANUAL1", "Yes")])
        self.apply([("Authoritative", "002", "FILE2", "No")])
        self.assertEqual([row["plate"] for row in directory_page(self.store).rows], ["FILE2"])
        self.assertEqual(directory_page(self.store, q="Manual").total, 0)
        self.assertIn("The next successful Replace import", render_directory(self.store))

    def test_invalid_arguments_fail_clearly(self):
        for kwargs in ({"q": "x" * 201}, {"q": None}, {"status": "unregistered"}, {"status": []},
                       {"page": "invalid"}, {"page": 1.2}, {"page": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                directory_page(self.store, **kwargs)


if __name__ == "__main__":
    unittest.main()
