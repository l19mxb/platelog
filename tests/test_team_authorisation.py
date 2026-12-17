"""Teams grant current site access without rewriting historical authorisation."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog import archives, team_vehicles
from platelog.alarms import SETTLE_MS, parse_rule
from platelog.axis import parse_event
from platelog.directory import details, ensure_initial_authorisation, has_directory
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import


NOW = 1_800_000_000_000


class TeamAuthorisationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)
        self.store = Store(self.path)
        self.store.save_camera("entry", "none", "", "")
        self.sequence = 0

    def apply(self, data, *, replace=True):
        imported = parse_plate_import(data, "csv")
        preview = self.store.registration_import(imported.plates, replace, imported=imported)
        return self.store.registration_import(imported.plates, replace, preview["revision"], imported=imported)

    def event(self, plate, *, at=None, state="new", track=None):
        self.sequence += 1
        timestamp = NOW + self.sequence * 100 if at is None else at
        data = payload(timestamp, self.sequence, plate, state)
        data["carID"] = track or f"team-{self.sequence}"
        event = parse_event("application/json", json.dumps(data).encode())
        with patch("platelog.store.time.time_ns", return_value=timestamp * 1_000_000):
            saved = self.store.save("entry", event)
        return saved, event

    def stored(self, identity):
        with closing(self.store.connect()) as db:
            return dict(db.execute("SELECT history_plate_key,registered_at_read,registration_generation,site_status_at_read "
                                   "FROM passages WHERE id=?", (identity,)).fetchone())

    def current(self, plate):
        with closing(self.store.connect()) as db:
            return details(db, plate.lower())

    def generation(self):
        return int(self.store.setting("registration_generation"))

    def all_rows(self):
        with closing(self.store.connect()) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")]
            return {name: [tuple(row) for row in db.execute('SELECT rowid,* FROM "' + name + '" ORDER BY rowid')]
                    for name in tables}

    def legacy_team(self, plate="FORMER1"):
        # Simulate the previously deployed presentation-only policy, which had
        # Team rows but no Team authorisation intervals or policy marker.
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM settings WHERE name='team_authorisation_policy'")
            db.execute("INSERT INTO vehicle_teams VALUES (?,?,?,?)", ("a" * 32, "operations", "Operations", "b" * 32))
            db.execute("INSERT INTO team_vehicle_plates VALUES (?,?,?)", (plate.lower(), plate, "a" * 32))

    def log_rule(self, trigger):
        self.store.save_alarm_rule("entry", parse_rule({"mode": "log", "trigger": trigger,
            "command": "https://axis.example.internal/axis-cgi/virtualinput/activate.cgi?schemaversion=1&port=2&duration=1",
            "username": "", "secret_name": ""}))

    def test_team_overrides_no_and_missing_but_keeps_all_imported_people_and_csv_status(self):
        self.apply(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nFormer,001,FORMER1,No\n')
        team_vehicles.save_team(self.store, "Operations", "FORMER1,MISSING2")
        for plate in ("FORMER1", "MISSING2"):
            row = self.current(plate)
            self.assertEqual((row["site_status"], row["registered"], row["team_vehicle"], row["team_name"]),
                             ("registered", True, True, "Operations"))
            saved, _ = self.event(plate)
            self.assertEqual(self.stored(saved["passage_id"])["site_status_at_read"], "registered")
        former = self.current("FORMER1")
        self.assertEqual((former["cardholder_name"], former["psf_number"], former["imported_site_status"]),
                         ("Former", "001", "offboarded"))
        self.assertEqual(former["cardholders"], [{"authorised": False, "name": "Former", "psf": "001"}])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT status FROM vehicle_directory WHERE plate_key='former1'").fetchone()[0], "offboarded")
            self.assertEqual(db.execute("SELECT count(*) FROM registered_plates").fetchone()[0], 0)

    def test_current_filters_counts_and_registered_flags_use_effective_union(self):
        self.apply(b'Vehicle,Cardholder Authorised\nCSV1,Yes\nFORMER1,No\nOTHERNO,No\n')
        team_vehicles.save_team(self.store, "Operations", "FORMER1,MISSING2")
        for plate in ("CSV1", "FORMER1", "MISSING2", "OTHERNO", "UNKNOWN9"):
            self.event(plate)
        wanted = {"registered": {"CSV1", "FORMER1", "MISSING2"}, "offboarded": {"OTHERNO"}, "unregistered": {"UNKNOWN9"}}
        for state, plates in wanted.items():
            rows, total, _ = self.store.passage_page("", "", 1, 50, registration=state)
            self.assertEqual(total, len(plates))
            self.assertEqual({row["plate"] for row in rows}, plates)
            self.assertTrue(all(row["registered"] == (state == "registered") for row in rows))
        activity = self.store.passage_activity(NOW, NOW + 60_000, "")
        self.assertEqual(sum(bool(row["registered"]) for row in activity), 3)
        self.assertEqual([row["site_status"] for row in activity].count("offboarded"), 1)
        # Import-management counts continue to describe the raw CSV directory.
        self.assertEqual(self.store.directory_counts(), {"total": 3, "registered": 1, "offboarded": 2})

    def test_csv_replace_add_and_clear_cannot_revoke_team_and_history_uses_union(self):
        self.apply(b'Vehicle,Cardholder Authorised\nTEAM1,No\n')
        team = team_vehicles.save_team(self.store, "Operations", "TEAM1")
        first, _ = self.event("TEAM1")
        snapshot = self.stored(first["passage_id"])
        self.apply(b'Vehicle,Cardholder Authorised\nOTHER2,Yes\n')
        self.apply(b'Vehicle,Cardholder Authorised\nTEAM1,No\n', replace=False)
        review = self.store.registration_import({}, True)
        self.store.registration_import({}, True, review["revision"])
        self.assertEqual(team_vehicles.get_team(self.store, team["id"]), team)
        self.assertEqual(self.current("TEAM1")["site_status"], "registered")
        self.assertEqual(self.stored(first["passage_id"]), snapshot)
        with closing(self.store.connect()) as db:
            active = {row[0] for row in db.execute("SELECT plate_key FROM registration_membership WHERE removed_generation IS NULL")}
            self.assertEqual(active, {"team1"})
            self.assertEqual(db.execute("SELECT count(*) FROM offboarded_membership WHERE removed_generation IS NULL").fetchone()[0], 0)

    def test_remove_team_restores_no_or_missing_without_rewriting_old_passages(self):
        self.apply(b'Vehicle,Cardholder Authorised\nFORMER1,No\n')
        team = team_vehicles.save_team(self.store, "Operations", "FORMER1,MISSING2")
        old, _ = self.event("FORMER1", track="old")
        snapshot = self.stored(old["passage_id"])
        team_vehicles.delete_team(self.store, team["id"], team["revision"])
        self.assertEqual(self.current("FORMER1")["site_status"], "offboarded")
        self.assertEqual(self.current("MISSING2")["site_status"], "unregistered")
        self.assertEqual(self.stored(old["passage_id"]), snapshot)
        update, _ = self.event("FORMER1", state="update", track="old")
        self.assertEqual(update["passage_id"], old["passage_id"])
        self.assertEqual(self.stored(old["passage_id"]), snapshot)
        new, _ = self.event("FORMER1")
        self.assertEqual(self.stored(new["passage_id"])["site_status_at_read"], "offboarded")

    def test_startup_reads_and_preview_have_zero_row_delta_even_with_prepolicy_teams(self):
        self.apply(b'Vehicle,Cardholder Authorised\nFORMER1,No\n')
        self.legacy_team()
        before = self.all_rows()
        reopened = Store(self.path)
        with closing(reopened.connect()) as db:
            self.assertTrue(has_directory(db))
            self.assertEqual(details(db, "former1")["site_status"], "registered")
        team_vehicles.list_teams(reopened)
        reopened.registration_import({"other2": "OTHER2"}, True)
        self.assertEqual(self.all_rows(), before)
        self.assertIsNone(self.store.setting("team_authorisation_policy"))

    def test_delayed_prepolicy_ocr_update_bootstraps_forward_without_reclassifying_old_generation(self):
        self.apply(b'Vehicle,Cardholder Authorised\nFORMER1,No\n')
        old, _ = self.event("WRONG1", track="old")
        generation = self.stored(old["passage_id"])["registration_generation"]
        self.legacy_team()
        update, _ = self.event("FORMER1", state="update", track="old")
        self.assertEqual(update["passage_id"], old["passage_id"])
        row = self.stored(old["passage_id"])
        self.assertEqual((row["registration_generation"], row["site_status_at_read"], row["registered_at_read"]),
                         (generation, "offboarded", 0))
        self.assertGreater(self.generation(), generation)
        new, _ = self.event("FORMER1")
        self.assertEqual(self.stored(new["passage_id"])["site_status_at_read"], "registered")
        self.assertEqual(self.store.setting("team_authorisation_policy"), "1")

    def test_duplicate_replay_does_not_bootstrap_or_rewrite_old_snapshot(self):
        self.apply(b'Vehicle,Cardholder Authorised\nFORMER1,No\n')
        saved, event = self.event("FORMER1")
        self.legacy_team()
        before = self.all_rows()
        result = self.store.save("entry", event)
        self.assertTrue(result["duplicate"])
        self.assertEqual(result["passage_id"], saved["passage_id"])
        self.assertEqual(self.all_rows(), before)

    def test_prepolicy_unknown_passage_stays_unknown_after_team_only_bootstrap_and_update(self):
        old, _ = self.event("TEAM1", track="old")
        snapshot = self.stored(old["passage_id"])
        self.assertIsNone(snapshot["registration_generation"])
        self.assertIsNone(snapshot["site_status_at_read"])
        self.legacy_team("TEAM1")
        updated, _ = self.event("TEAM1", state="update", track="old")
        self.assertEqual(updated["passage_id"], old["passage_id"])
        self.assertEqual(self.stored(old["passage_id"]), snapshot)
        new, _ = self.event("TEAM1")
        self.assertEqual(self.stored(new["passage_id"])["site_status_at_read"], "registered")

    def test_first_team_mutation_bootstraps_old_policy_then_records_forward_removal(self):
        self.apply(b'Vehicle,Cardholder Authorised\nFORMER1,No\n')
        old, _ = self.event("FORMER1")
        snapshot = self.stored(old["passage_id"])
        self.legacy_team()
        team = team_vehicles.get_team(self.store, "a" * 32)
        team_vehicles.delete_team(self.store, team["id"], team["revision"])
        self.assertEqual(self.current("FORMER1")["site_status"], "offboarded")
        self.assertEqual(self.stored(old["passage_id"]), snapshot)
        with closing(self.store.connect()) as db:
            registration = db.execute("SELECT added_generation,removed_generation FROM registration_membership WHERE plate_key='former1'").fetchone()
            self.assertGreater(registration[0], snapshot["registration_generation"])
            self.assertGreater(registration[1], registration[0])

    def test_lazy_policy_is_idempotent_and_name_only_edit_does_not_change_membership_generation(self):
        team = team_vehicles.save_team(self.store, "Operations", "TEAM1")
        generation = self.generation()
        with closing(self.store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            ensure_initial_authorisation(db)
        teams = team_vehicles.save_team(self.store, "Operations East", "TEAM1", team_id=team["id"], expected_revision=team["revision"])
        self.assertEqual(self.generation(), generation)
        self.assertEqual(self.current("TEAM1")["team_name"], teams["name"])

    def test_tester_pools_and_audible_gate_include_team_only_and_exclude_team_from_no_pool(self):
        team_vehicles.save_team(self.store, "Operations", "TEAM1")
        self.assertEqual(self.store.tester_registration_sample(), {"total": 1, "plates": ["TEAM1"]})
        pool = self.store.tester_scenario_samples()
        self.assertEqual(pool["registered"], {"total": 1, "plates": ["TEAM1"]})
        self.assertEqual(pool["offboarded"]["total"], 0)
        self.assertNotIn("TEAM1", pool["unregistered"]["plates"])
        self.store.set_setting("audible_alerts", json.dumps({"registered": True, "unregistered": True}),
                               "Synthetic enabled sound categories")
        saved, _ = self.event("TEAM1", at=NOW)
        result = self.store.audible_events(NOW - 1, now_ms=NOW + SETTLE_MS + 1)
        self.assertTrue(result["has_registered_list"])
        self.assertEqual([(r["id"], r["kind"]) for r in result["events"]], [(saved["passage_id"], "registered")])
        self.apply(b'Vehicle,Cardholder Authorised\nTEAM1,No\nOTHER2,No\n')
        pool = self.store.tester_scenario_samples()
        self.assertEqual(pool["offboarded"], {"total": 1, "plates": ["OTHER2"]})

    def test_team_only_alarm_is_registered_settled_once_and_ocr_can_correct_into_team(self):
        team_vehicles.save_team(self.store, "Operations", "TEAM1")
        self.log_rule("registered")
        original, _ = self.event("WRONG1", at=NOW, track="one")
        corrected, update = self.event("TEAM1", at=NOW + 100, state="update", track="one")
        self.assertEqual(corrected["passage_id"], original["passage_id"])
        self.assertIsNone(self.store.claim_alarm(NOW + SETTLE_MS))
        claimed = self.store.claim_alarm(NOW + SETTLE_MS + 100)
        self.assertEqual((claimed["result"], claimed["site_status"], claimed["team_name"]), ("logged", "registered", "Operations"))
        self.assertTrue(self.store.save("entry", update)["duplicate"])
        self.assertIsNone(self.store.claim_alarm(NOW + SETTLE_MS + 10_000))

    def test_team_added_during_settle_uses_current_authorisation_but_keeps_at_read_snapshot(self):
        self.apply(b'Vehicle,Cardholder Authorised\nTEAM1,No\n')
        self.log_rule("registered")
        old, _ = self.event("TEAM1", at=NOW)
        snapshot = self.stored(old["passage_id"])
        team_vehicles.save_team(self.store, "Operations", "TEAM1")
        claimed = self.store.claim_alarm(NOW + SETTLE_MS)
        self.assertEqual(claimed["result"], "logged")
        self.assertEqual(self.stored(old["passage_id"]), snapshot)
        self.assertEqual(snapshot["site_status_at_read"], "offboarded")

    def test_blacklist_remains_separate_and_takes_priority_in_sound_and_blacklist_rule(self):
        team_vehicles.save_team(self.store, "Operations", "TEAM1")
        self.store.save_blacklist_entry("TEAM1", "Synthetic instruction", True)
        self.log_rule("blacklisted")
        saved, _ = self.event("TEAM1", at=NOW)
        claimed = self.store.claim_alarm(NOW + SETTLE_MS)
        self.assertEqual(claimed["result"], "logged")
        row = self.store.detail(saved["passage_id"])
        self.assertTrue(row["blacklisted"])
        self.assertEqual(row["site_status"], "registered")
        sounds = self.store.audible_events(NOW - 1, now_ms=NOW + SETTLE_MS + 1)
        self.assertEqual(sounds["events"][0]["kind"], "blacklisted")

    def test_blacklisted_team_and_csv_yes_cannot_match_registered_success_rule_or_replay_it(self):
        self.apply(b'Vehicle,Cardholder Authorised\nCSV1,Yes\nTEAM1,No\n')
        team_vehicles.save_team(self.store, "Operations", "TEAM1")
        self.log_rule("registered")
        for index, plate in enumerate(("TEAM1", "CSV1")):
            with self.subTest(plate=plate):
                self.store.save_blacklist_entry(plate, "Synthetic higher priority instruction", True)
                at = NOW + index * 10_000
                saved, event = self.event(plate, at=at)
                claimed = self.store.claim_alarm(at + SETTLE_MS)
                self.assertEqual((claimed["result"], claimed["site_status"], claimed["deliveries"]),
                                 ("blacklisted", "registered", "{}"))
                self.assertTrue(self.store.save("entry", event)["duplicate"])
                self.assertIsNone(self.store.claim_alarm(at + SETTLE_MS + 1))
                with closing(self.store.connect()) as db:
                    decision = db.execute("SELECT result,detail,deliveries FROM alarm_runs WHERE passage_id=?", (saved["passage_id"],)).fetchone()
                    self.assertEqual(decision["result"], "blacklisted")
                    self.assertIn("rule trigger does not match", decision["detail"])
                    self.assertEqual(decision["deliveries"], "{}")

    def test_archived_current_status_filters_and_team_fields_change_without_rewriting_recorded_status(self):
        self.apply(b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\nFormer,001,FORMER1,No\n')
        saved, _ = self.event("FORMER1", at=NOW - 150 * 86_400_000)
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result["result"], "written", result)
        team_vehicles.save_team(self.store, "Operations", "FORMER1")
        rows = self.store.export_passages("", "", 100, registration="registered", include_archives=True)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["site_status"], row["site_status_at_read"], row["team_name"], row["cardholder_name"]),
                         ("registered", "offboarded", "Operations", "Former"))
        self.assertEqual(self.store.detail(saved["passage_id"])["site_status_at_read"], "offboarded")


if __name__ == "__main__":
    unittest.main()
