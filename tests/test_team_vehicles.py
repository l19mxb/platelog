"""Manual Team authorisation retains imported authorisation and ownership records."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from platelog import team_vehicles as teams
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import


class TeamVehicleTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)
        self.store = Store(self.path)
        with closing(self.store.connect()) as db, db:
            teams.initialize_schema(db)

    def import_file(self, data, replace=True):
        imported = parse_plate_import(data, "csv")
        review = self.store.registration_import(imported.plates, replace, imported=imported)
        return self.store.registration_import(imported.plates, replace, review["revision"], imported=imported)

    def protected_rows(self):
        with closing(self.store.connect()) as db:
            names = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")
                     if row[0] not in {"vehicle_teams", "team_vehicle_plates", "admin_audit"}]
            return {name: [tuple(row) for row in db.execute('SELECT * FROM "' + name + '" ORDER BY rowid')]
                    for name in names}

    def test_create_normalizes_and_deduplicates_bulk_input_without_importing_it(self):
        team = teams.save_team(self.store, "  Operations   Team  ", " ab c 123,ABC123\r\n００１２\nL19MXB,")
        self.assertEqual(team["name"], "Operations Team")
        self.assertEqual(team["plates"], ["0012", "ABC123", "L19MXB"])
        self.assertEqual(team["plate_count"], 3)
        self.assertRegex(team["id"], r"^[a-f0-9]{32}$")
        self.assertRegex(team["revision"], r"^[a-f0-9]{32}$")
        self.assertEqual(self.store.directory_counts()["total"], 0)
        with closing(self.store.connect()) as db:
            self.assertEqual(teams.team_for_plate(db, "abc-123"), {"id": team["id"], "name": "Operations Team"})
            self.assertIsNone(teams.team_for_plate(db, "ABSENT1"))

    def test_overview_contains_only_five_sorted_preview_plates_and_selected_team_is_complete(self):
        team = teams.save_team(self.store, "Z Operations", ",".join(f"CAR{i:03}" for i in range(17)))
        teams.save_team(self.store, "A Reception", "FRONT1")
        listing = teams.list_teams(self.store)
        self.assertEqual([row["name"] for row in listing], ["A Reception", "Z Operations"])
        self.assertEqual(listing[1]["plate_count"], 17)
        self.assertEqual(listing[1]["preview_plates"], [f"CAR{i:03}" for i in range(5)])
        self.assertNotIn("plates", listing[1])
        self.assertEqual(len(teams.get_team(self.store, team["id"])["plates"]), 17)

    def test_edit_preserves_identity_changes_revision_and_releases_removed_plate(self):
        team = teams.save_team(self.store, "Operations", "ONE1,TWO2")
        updated = teams.save_team(self.store, "Operations East", "TWO2,THREE3", team_id=team["id"], expected_revision=team["revision"])
        self.assertEqual(updated["id"], team["id"])
        self.assertNotEqual(updated["revision"], team["revision"])
        self.assertEqual(updated["plates"], ["THREE3", "TWO2"])
        other = teams.save_team(self.store, "Reception", "ONE1")
        self.assertNotEqual(other["id"], updated["id"])
        unchanged = teams.save_team(self.store, "Operations East", "TWO2, THREE3, TWO2", team_id=updated["id"], expected_revision=updated["revision"])
        self.assertEqual(unchanged, updated)

    def test_cross_team_conflict_is_normalized_and_failed_edit_is_atomic(self):
        first = teams.save_team(self.store, "Operations", "SHARED1")
        second = teams.save_team(self.store, "Reception", "FRONT2")
        with self.assertRaises(teams.TeamConflict) as conflict:
            teams.save_team(self.store, "Reception renamed", "NEW3, shared 1", team_id=second["id"], expected_revision=second["revision"])
        self.assertEqual((conflict.exception.plate, conflict.exception.team_id, conflict.exception.team_name),
                         ("SHARED1", first["id"], "Operations"))
        self.assertIn("already belongs", str(conflict.exception))
        self.assertEqual(teams.get_team(self.store, second["id"]), second)
        self.assertEqual(len(teams.list_teams(self.store)), 2)
        with closing(self.store.connect()) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO team_vehicle_plates VALUES (?,?,?)", ("shared1", "SHARED1", second["id"]))

    def test_stale_form_cannot_edit_remove_member_or_delete_team(self):
        team = teams.save_team(self.store, "Operations", "ONE1,TWO2")
        updated = teams.save_team(self.store, "Operations", "ONE1,TWO2,THREE3", team_id=team["id"], expected_revision=team["revision"])
        actions = (lambda: teams.save_team(self.store, "Old name", "ONE1", team_id=team["id"], expected_revision=team["revision"]),
                   lambda: teams.remove_plate(self.store, team["id"], team["revision"], "ONE1"),
                   lambda: teams.delete_team(self.store, team["id"], team["revision"]))
        for action in actions:
            with self.assertRaises(teams.TeamChanged):
                action()
            self.assertEqual(teams.get_team(self.store, team["id"]), updated)

    def test_remove_last_plate_retains_empty_team_delete_cascades_only_its_members(self):
        team = teams.save_team(self.store, "Operations", "ONE1")
        empty = teams.remove_plate(self.store, team["id"], team["revision"], " one 1 ")
        self.assertEqual((empty["plate_count"], empty["plates"]), (0, []))
        self.assertEqual(teams.list_teams(self.store)[0]["preview_plates"], [])
        replacement = teams.save_team(self.store, "Reception", "ONE1,TWO2")
        teams.delete_team(self.store, empty["id"], empty["revision"])
        self.assertEqual(teams.get_team(self.store, replacement["id"]), replacement)
        teams.delete_team(self.store, replacement["id"], replacement["revision"])
        self.assertEqual(teams.list_teams(self.store), [])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM team_vehicle_plates").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with self.assertRaises(LookupError):
            teams.get_team(self.store, replacement["id"])

    def test_duplicate_unicode_casefold_team_names_are_rejected_without_changing_first(self):
        team = teams.save_team(self.store, "Straße Operations", "ONE1")
        with self.assertRaisesRegex(ValueError, "name already exists"):
            teams.save_team(self.store, "  STRASSE   Operations ", "TWO2")
        self.assertEqual(teams.list_teams(self.store)[0]["id"], team["id"])
        self.assertEqual(teams.get_team(self.store, team["id"]), team)

    def test_invalid_names_and_registrations_reject_whole_request(self):
        bad_names = ("", " ", "x" * 101, "Operations\nInjected", "Gate\u202e123", "Zero\u200bWidth", None)
        for name in bad_names:
            with self.subTest(name=name), self.assertRaises(ValueError):
                teams.save_team(self.store, name, "ONE1")
        for plates in ("", ",\n", "VALID1,BAD/PLATE", "A" * 33, "BAD-ONE", "BAD.ONE", "é123", None, "\ud800"):
            with self.subTest(plates=plates), self.assertRaises(ValueError):
                teams.save_team(self.store, "Operations", plates)
        self.assertEqual(teams.list_teams(self.store), [])

    def test_bounds_cover_raw_bytes_unique_members_team_count_and_total_members(self):
        with patch.object(teams, "MAX_INPUT_BYTES", 8):
            with self.assertRaisesRegex(ValueError, "256 KiB"):
                teams.save_team(self.store, "Operations", "A1," * 4)
        with patch.object(teams, "MAX_TEAM_PLATES", 2):
            with self.assertRaisesRegex(ValueError, "2 registrations"):
                teams.save_team(self.store, "Operations", "ONE1,TWO2,THREE3")
            team = teams.save_team(self.store, "Operations", "ONE1,ONE1,TWO2")
        with patch.object(teams, "MAX_TEAMS", 1):
            with self.assertRaisesRegex(ValueError, "1 teams"):
                teams.save_team(self.store, "Reception", "THREE3")
        with patch.object(teams, "MAX_TOTAL_PLATES", 2):
            with self.assertRaisesRegex(ValueError, "2 registrations in total"):
                teams.save_team(self.store, "Reception", "THREE3")
        self.assertEqual(teams.get_team(self.store, team["id"]), team)

    def test_team_operations_preserve_people_and_other_rows_with_exact_authorisation_boundaries(self):
        self.import_file(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nBob,001,ACTIVE1,Yes\nFormer,002,FORMER2,No\n')
        self.store.save_blacklist_entry("ACTIVE1", "Synthetic instruction", True)
        protected = self.protected_rows()
        team = teams.save_team(self.store, "Operations", "ACTIVE1,FORMER2,ABSENT3")
        updated = teams.remove_plate(self.store, team["id"], team["revision"], "FORMER2")
        teams.delete_team(self.store, updated["id"], updated["revision"])
        after = self.protected_rows()
        self.assertEqual(set(after), set(protected))
        changed = {"settings", "registration_membership", "offboarded_membership"}
        for name in set(protected) - changed:
            self.assertEqual(after[name], protected[name], name)
        self.assertEqual(dict(after["settings"]), {**dict(protected["settings"]), "registration_generation": "5"})
        self.assertEqual(set(after["registration_membership"]),
                         {("active1", 2, None), ("former2", 3, 4), ("absent3", 3, 5)})
        self.assertEqual(set(after["offboarded_membership"]), {("former2", 2, 3), ("former2", 4, None)})

    def test_csv_replace_add_and_clear_never_change_team_membership_or_identity(self):
        self.import_file(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nBob,001,SHARED1,Yes\nBill,002,SHARED1,Yes\n')
        team = teams.save_team(self.store, "Operations", "SHARED1,FORMER2,ABSENT3")
        self.import_file(b'Vehicle,Cardholder Authorised\nNEW1,No\n')
        self.assertEqual(teams.get_team(self.store, team["id"]), team)
        self.import_file(b'Vehicle,Cardholder Authorised\nSHARED1,No\n', replace=False)
        self.assertEqual(teams.get_team(self.store, team["id"]), team)
        draft = self.store.registration_import({}, True)
        self.store.registration_import({}, True, draft["revision"])
        self.assertEqual(self.store.directory_counts()["total"], 0)
        self.assertEqual(teams.get_team(self.store, team["id"]), team)

    def test_team_association_survives_restart_and_schema_initialization_is_additive(self):
        team = teams.save_team(self.store, "Operations", "ONE1")
        before = self.protected_rows()
        with closing(self.store.connect()) as db, db:
            schema = [tuple(row) for row in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name")]
            teams.initialize_schema(db)
            self.assertEqual([tuple(row) for row in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name")], schema)
        reopened = Store(self.path)
        self.assertEqual(teams.get_team(reopened, team["id"]), team)
        self.assertEqual(self.protected_rows(), before)

    def test_lookup_batches_are_bounded_read_only_and_preserve_owner_pairs(self):
        self.import_file(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nBob,001,SHARED1,Yes\nBill,002,SHARED1,Yes\n')
        team = teams.save_team(self.store, "Operations", "SHARED1")
        protected = self.protected_rows()
        with closing(self.store.connect()) as db:
            db.execute("PRAGMA query_only=ON")
            result = teams.teams_for_keys(db, [f"MISS{i}" for i in range(700)] + ["SHARED1", "shared 1"])
            self.assertEqual(result, {"shared1": {"id": team["id"], "name": "Operations"}})
            people = json.loads(db.execute("SELECT cardholders FROM vehicle_directory WHERE plate_key='shared1'").fetchone()[0])
            self.assertEqual({(p["name"], p["psf"]) for p in people}, {("Bob", "001"), ("Bill", "002")})
        self.assertEqual(self.protected_rows(), protected)

    def test_audit_failure_rolls_back_team_and_all_members(self):
        with patch.object(self.store, "_audit", side_effect=RuntimeError("Synthetic audit fault")):
            with self.assertRaisesRegex(RuntimeError, "audit fault"):
                teams.save_team(self.store, "Operations", "ONE1,TWO2")
        self.assertEqual(teams.list_teams(self.store), [])

    def test_database_constraints_reject_null_noncanonical_and_duplicate_plate_keys(self):
        team = teams.save_team(self.store, "Operations", "ONE1")
        with closing(self.store.connect()) as db:
            for key, plate in ((None, "TWO2"), ("TWO2", "TWO2"), ("wrong", "TWO2"),
                               ("two-2", "TWO-2"), ("", ""), ("one1", "ONE1")):
                with self.subTest(key=key, plate=plate), self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO team_vehicle_plates VALUES (?,?,?)", (key, plate, team["id"]))
            self.assertEqual(db.execute("SELECT count(*) FROM team_vehicle_plates").fetchone()[0], 1)

    def test_simultaneous_claims_leave_exactly_one_owner_without_partial_team(self):
        barrier = Barrier(2)

        def claim(name, plate):
            barrier.wait(timeout=10)
            try:
                return teams.save_team(self.store, name, plate)
            except teams.TeamConflict as exc:
                return exc

        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(claim, "Operations", "SHARED1"),
                       workers.submit(claim, "Reception", "shared 1")]
            results = [future.result(timeout=15) for future in futures]
        winners = [result for result in results if isinstance(result, dict)]
        self.assertEqual(len(winners), 1)
        self.assertEqual(sum(isinstance(result, teams.TeamConflict) for result in results), 1)
        self.assertEqual(len(teams.list_teams(self.store)), 1)
        self.assertEqual(teams.get_team(self.store, winners[0]["id"])["plates"], ["SHARED1"])

    def test_missing_and_malformed_identifiers_and_lookup_inputs_fail_without_mutation(self):
        team = teams.save_team(self.store, "Operations", "ONE1")
        with self.assertRaises(LookupError):
            teams.get_team(self.store, "0" * 32)
        with self.assertRaises(teams.TeamChanged):
            teams.save_team(self.store, "Operations", "ONE1", team_id="0" * 32, expected_revision="0" * 32)
        with self.assertRaises(teams.TeamChanged):
            teams.remove_plate(self.store, team["id"], team["revision"], "ABSENT1")
        with self.assertRaises(ValueError):
            teams.save_team(self.store, "Operations", "ONE1", team_id=None)
        with closing(self.store.connect()) as db:
            for keys in (None, 1, "ONE1", [None], ["A" * 129]):
                with self.subTest(keys=keys), self.assertRaises(ValueError):
                    teams.teams_for_keys(db, keys)
            with patch.object(teams, "MAX_TOTAL_PLATES", 2), self.assertRaises(ValueError):
                teams.teams_for_keys(db, ["ONE1", "TWO2", "THREE3"])
        self.assertEqual(teams.get_team(self.store, team["id"]), team)


if __name__ == "__main__":
    unittest.main()
