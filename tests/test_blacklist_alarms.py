"""Blacklist rules and priority over ordinary site-status actions."""

import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from platelog import diagnostics
from platelog.alarms import ALL_CAMERAS, ALARM_TRIGGERS, SETTLE_MS, parse_rule, run_due_alarms
from platelog.axis import parse_event
from platelog.email_alerts import DEFAULT_SMTP, DEFAULT_SUBJECT
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import parse_plate_import

NOW = 1_800_000_000_000
SECRET = "PLATELOG_AXIS_RELAY_PASSWORD_BLACKLIST_TEST"
FIELDS = {
    "mode": "log", "trigger": "blacklisted", "action": "vapix",
    "command": "https://axis.example.invalid/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C",
    "username": "synthetic-operator", "secret_name": SECRET,
    "email_recipients": "gatehouse@example.invalid", "email_subject": "PlateLog {status}: {plate}",
}
DIRECTORY = (b"Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n"
             b"Active Example,001,REG1,Yes\nFormer Example,002,OFF1,No\n")

# Intentionally literal pre-feature DDL, not derived from the current schema:
# otherwise a migration regression could change both fixture and implementation.
LEGACY_RULE_SCHEMA = """CREATE TABLE legacy_alarm_rules (
    camera TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('off', 'log', 'live')),
    plate_status TEXT NOT NULL CHECK (plate_status IN ('registered', 'unregistered', 'offboarded')),
    module TEXT NOT NULL,
    virtual_input INTEGER NOT NULL,
    pulse_seconds INTEGER NOT NULL,
    username TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    revision TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'vapix',
    email_recipients TEXT NOT NULL DEFAULT '',
    email_subject TEXT NOT NULL DEFAULT 'PlateLog {status}: {plate}',
    pulse_kind TEXT NOT NULL DEFAULT 'virtual' CHECK (pulse_kind IN ('virtual', 'output')),
    include_tester INTEGER NOT NULL DEFAULT 0 CHECK (include_tester IN (0,1))
)"""


class BlacklistAlarmTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.store = Store(self.data)
        for camera in ("entry", "exit"):
            self.store.save_camera(camera, "none", "", "")
        self.counter = 0

    def directory(self):
        imported = parse_plate_import(DIRECTORY, "csv")
        draft = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, draft["revision"], imported=imported)

    def blacklist(self, plate="FLAG1", enabled=True):
        identity = self.store.save_blacklist_entry(plate, "Synthetic duty instruction.", enabled)
        return next(row for row in self.store.blacklist_entries() if row["id"] == identity)

    def configure(self, camera="entry", **fields):
        rule = parse_rule({**FIELDS, **fields})
        if rule.mode == "live" and rule.action != "vapix":
            self.store.save_smtp_settings({**DEFAULT_SMTP, "host": "mail.example.invalid",
                                           "sender": "platelog@example.invalid"})
        with patch.dict("os.environ", {SECRET: "Disposable synthetic operator secret"}):
            self.store.save_alarm_rule(camera, rule)

    def event(self, plate="FLAG1", *, at=NOW, received=None, state="new", track=None,
              camera="entry", sequence=None):
        if sequence is None:
            self.counter += 1
            sequence = self.counter
        body = payload(at, sequence, plate, state)
        body["carID"] = track or "blacklist-track-" + str(sequence)
        with patch("platelog.store.time.time_ns", return_value=(at if received is None else received) * 1_000_000):
            return self.store.save(camera, parse_event("application/json", json.dumps(body).encode()))

    def decisions(self, store=None):
        return {row["passage_id"]: dict(row) for row in (store or self.store).alarm_overview()[1]}

    def test_parser_accepts_all_four_actual_types_and_rejects_filter_aggregate(self):
        self.assertEqual(set(ALARM_TRIGGERS), {"registered", "offboarded", "unregistered", "blacklisted"})
        for trigger in ALARM_TRIGGERS:
            with self.subTest(trigger=trigger):
                self.assertEqual(parse_rule({**FIELDS, "trigger": trigger}).trigger, trigger)
        for trigger in ("", "all", "All vehicles", "unknown"):
            with self.subTest(trigger=trigger), self.assertRaises(ValueError):
                parse_rule({**FIELDS, "trigger": trigger})

    def test_log_only_blacklist_matches_each_underlying_registration_type(self):
        self.directory()
        self.configure(action="both")
        saved = {}
        for plate, status in (("REG1", "registered"), ("OFF1", "offboarded"), ("ABSENT1", "unregistered")):
            self.blacklist(plate)
            saved[plate] = self.event(plate)
            self.assertEqual(self.store.detail(saved[plate]["passage_id"])["site_status"], status)
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(rows[event["passage_id"]]["result"] == "logged" for event in saved.values()))
        self.assertTrue(all("Blacklisted" in row["detail"] for row in rows.values()))

    def test_manual_blacklist_works_without_csv_but_existing_types_remain_held(self):
        self.blacklist()
        self.assertEqual(self.store.directory_counts()["total"], 0)
        self.configure()
        flagged = self.event()
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            self.assertEqual(self.decisions()[flagged["passage_id"]]["result"], "logged")
            for trigger in ("registered", "offboarded", "unregistered"):
                self.configure(trigger=trigger)
                saved = self.event(track="empty-directory-" + trigger)
                run_due_alarms(self.store, NOW + SETTLE_MS)
                row = self.decisions()[saved["passage_id"]]
                self.assertEqual(row["result"], "held")
                self.assertIn("Load a registered vehicle list", row["detail"])
            axis.assert_not_called()
            mail.assert_not_called()

    def test_disabled_unlisted_and_removed_before_claim_do_not_match(self):
        self.directory()
        self.configure()
        self.blacklist("DISABLED1", False)
        removed = self.blacklist("REMOVED1")
        saved = [self.event(plate) for plate in ("DISABLED1", "UNLISTED1", "REMOVED1")]
        self.store.change_blacklist_entry(removed["id"], removed["revision"], "remove")
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertTrue(all(rows[event["passage_id"]]["result"] == "unregistered" for event in saved))

    def test_settle_uses_latest_correction_and_an_older_packet_cannot_restore_a_match(self):
        self.directory()
        self.configure()
        self.blacklist()
        becomes_flagged = self.event("ORDINARY1", track="to-flag")
        self.event("FLAG1", at=NOW + 800, state="update", track="to-flag")
        becomes_ordinary = self.event("FLAG1", track="from-flag")
        self.event("ORDINARY2", at=NOW + 900, state="update", track="from-flag")
        self.event("FLAG1", at=NOW + 400, received=NOW + 1000, state="update", track="from-flag")
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            self.assertEqual(self.decisions(), {})
            run_due_alarms(self.store, NOW + 3000)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual((rows[becomes_flagged["passage_id"]]["result"], rows[becomes_flagged["passage_id"]]["plate"]),
                         ("logged", "FLAG1"))
        self.assertEqual((rows[becomes_ordinary["passage_id"]]["result"], rows[becomes_ordinary["passage_id"]]["plate"]),
                         ("unregistered", "ORDINARY2"))

    def test_blacklist_suppresses_all_three_site_status_actions_without_replay(self):
        self.directory()
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            for plate, trigger in (("REG1", "registered"), ("OFF1", "offboarded"), ("ABSENT1", "unregistered")):
                with self.subTest(trigger=trigger):
                    self.blacklist(plate)
                    self.configure(trigger=trigger)
                    saved = self.event(plate)
                    run_due_alarms(self.store, NOW + SETTLE_MS)
                    decision = self.decisions()[saved["passage_id"]]
                    self.assertEqual(decision["result"], "blacklisted")
                    self.assertEqual(decision["deliveries"], "{}")
                    self.assertIn("rule trigger does not match", decision["detail"])
                    self.assertEqual(self.store.detail(saved["passage_id"])["site_status"], trigger)
                    self.assertTrue(self.event(plate, sequence=self.counter)["duplicate"])
                    run_due_alarms(self.store, NOW + SETTLE_MS + 1000)
                    self.assertEqual(self.decisions()[saved["passage_id"]], decision)
            axis.assert_not_called()
            mail.assert_not_called()

    def test_blacklist_does_not_replay_ignored_track_but_fresh_pass_takes_priority(self):
        self.directory()
        self.configure()
        self.store.save_ignored_entry("FLAG1", "Synthetic sign-writing misread.", True)
        old = self.event(track="already-ignored")
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            self.assertEqual(self.decisions()[old["passage_id"]]["result"], "ignored")
            self.blacklist()
            self.event(at=NOW + 3000, state="update", track="already-ignored")
            fresh = self.event(at=NOW + 4000, track="fresh-flagged-pass")
            run_due_alarms(self.store, NOW + 6000)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(rows[old["passage_id"]]["result"], "ignored")
        self.assertEqual(rows[fresh["passage_id"]]["result"], "logged")

    def test_vapix_smtp_and_both_are_claimed_once_without_real_delivery(self):
        self.blacklist()
        for number, action in enumerate(("vapix", "smtp", "both"), 100):
            with self.subTest(action=action):
                self.configure(mode="live", action=action)
                saved = self.event(sequence=number, track=action)
                self.assertTrue(self.event(sequence=number, track=action)["duplicate"])
                reopened = Store(self.data)
                with patch("platelog.alarms.pulse_axis", return_value=("unconfirmed", "Synthetic timeout.")) as axis, \
                        patch("platelog.alarms.send_alarm_email", return_value=("accepted", "Synthetic SMTP acceptance.")) as mail:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        list(pool.map(lambda store: run_due_alarms(store, NOW + SETTLE_MS), (self.store, reopened)))
                    run_due_alarms(reopened, NOW + 9000)
                    self.assertEqual(axis.call_count, int(action != "smtp"))
                    self.assertEqual(mail.call_count, int(action != "vapix"))
                    if action != "vapix":
                        self.assertEqual(mail.call_args.args[1]["plate_status"], "blacklisted")
                        self.assertEqual(mail.call_args.args[1]["plate"], "FLAG1")
                row = self.decisions()[saved["passage_id"]]
                self.assertEqual(row["result"], {"vapix": "unconfirmed", "smtp": "accepted", "both": "partial"}[action])
                self.assertEqual(set(json.loads(row["deliveries"])), {action} if action != "both" else {"vapix", "smtp"})

    def test_blacklist_live_stale_future_and_disabled_source_are_still_held(self):
        self.blacklist()
        self.configure(mode="live", action="both")
        stale = self.event(at=NOW - 120_000, received=NOW)
        future = self.event(at=NOW + 10_000, received=NOW)
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            for saved in (stale, future):
                self.assertEqual(self.decisions()[saved["passage_id"]]["result"], "held")
                self.assertIn("outside the live alarm window", self.decisions()[saved["passage_id"]]["detail"])
            disabled = self.event(at=NOW + 3000)
            self.store.save_camera("entry", "disabled", "", "")
            run_due_alarms(self.store, NOW + 5000)
            self.assertEqual(self.decisions()[disabled["passage_id"]]["result"], "held")
            axis.assert_not_called()
            mail.assert_not_called()

    def test_blacklist_scope_preserves_specific_off_and_explicit_tester_opt_in(self):
        self.blacklist()
        self.configure(camera=ALL_CAMERAS)
        real = self.event()
        excluded = self.event(camera=TESTER_CAMERA)
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            self.configure(camera="entry", mode="off")
            off = self.event(track="specific-off")
            self.configure(camera=ALL_CAMERAS, include_tester="yes")
            included = self.event(camera=TESTER_CAMERA, track="tester-included")
            run_due_alarms(self.store, NOW + SETTLE_MS)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(rows[real["passage_id"]]["result"], "logged")
        self.assertNotIn(excluded["passage_id"], rows)
        self.assertNotIn(off["passage_id"], rows)
        self.assertEqual(rows[included["passage_id"]]["result"], "logged")

    def legacy_rules(self, *, extra_column=False, stray_upgrade=False):
        self.directory()
        self.configure(trigger="unregistered")
        historical = self.event("VISITOR1")
        run_due_alarms(self.store, NOW + SETTLE_MS)
        self.configure(camera="exit", trigger="registered", action="smtp")
        pending = self.event("REG1", camera="exit")
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE alarm_rules SET rowid=43 WHERE camera='entry'")
            db.execute("UPDATE alarm_rules SET rowid=107 WHERE camera='exit'")
            db.execute("UPDATE alarm_runs SET result='unconfirmed',deliveries=? WHERE passage_id=?",
                       (json.dumps({"vapix": {"result": "unconfirmed", "detail": "Synthetic retained timeout."}}),
                        historical["passage_id"]))
            db.execute(LEGACY_RULE_SCHEMA)
            columns = ",".join(row[1] for row in db.execute("PRAGMA table_info(alarm_rules)"))
            db.execute(f"INSERT INTO legacy_alarm_rules (rowid,{columns}) SELECT rowid,{columns} FROM alarm_rules")
            db.execute("DROP TABLE alarm_rules")
            db.execute("ALTER TABLE legacy_alarm_rules RENAME TO alarm_rules")
            db.execute("CREATE INDEX saved_alarm_scope_idx ON alarm_rules(mode,plate_status)")
            db.execute("""CREATE TRIGGER saved_alarm_revision_guard BEFORE UPDATE OF revision ON alarm_rules
                          WHEN NEW.revision='' BEGIN SELECT RAISE(ABORT,'Empty alarm revision'); END""")
            if extra_column:
                db.execute("ALTER TABLE alarm_rules ADD COLUMN extension_value TEXT NOT NULL DEFAULT 'retained-extension'")
            if stray_upgrade:
                db.execute("CREATE TABLE alarm_rules_upgrade (canary TEXT)")
                db.execute("INSERT INTO alarm_rules_upgrade VALUES ('retained-stray-table')")
        return historical, pending, self.migration_snapshot()

    def migration_snapshot(self):
        with closing(sqlite3.connect(self.store.database)) as db:
            return {
                "rules": db.execute("SELECT rowid,* FROM alarm_rules ORDER BY rowid").fetchall(),
                "runs": db.execute("SELECT rowid,* FROM alarm_runs ORDER BY rowid").fetchall(),
                "rule_sql": db.execute("SELECT sql FROM sqlite_schema WHERE name='alarm_rules'").fetchone()[0],
                "extensions": db.execute("SELECT type,name,sql FROM sqlite_schema WHERE name IN "
                                         "('saved_alarm_scope_idx','saved_alarm_revision_guard') ORDER BY name").fetchall(),
            }

    def test_old_check_migration_preserves_sparse_rowids_pending_history_and_schema_extensions(self):
        historical, pending, before = self.legacy_rules()
        self.assertNotIn("blacklisted", before["rule_sql"])
        self.assertEqual([row[0] for row in before["rules"]], [43, 107])
        reopened = Store(self.data)
        after = self.migration_snapshot()
        self.assertEqual(after["rules"], before["rules"])
        self.assertEqual(after["runs"], before["runs"])
        self.assertEqual(after["extensions"], before["extensions"])
        self.assertIn("blacklisted", after["rule_sql"])
        with closing(reopened.connect()) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE alarm_rules SET revision='' WHERE camera='entry'")
        self.assertEqual(Store(self.data).alarm_overview()[0][0]["revision"], reopened.alarm_overview()[0][0]["revision"])
        self.assertEqual(self.migration_snapshot(), after)
        with patch("platelog.alarms.pulse_axis") as axis, patch("platelog.alarms.send_alarm_email") as mail:
            run_due_alarms(reopened, NOW + SETTLE_MS)
            axis.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions(reopened)
        self.assertEqual(rows[historical["passage_id"]]["result"], "unconfirmed")
        self.assertEqual(rows[pending["passage_id"]]["result"], "logged")
        reopened.save_alarm_rule("entry", parse_rule(FIELDS))
        self.assertEqual(next(row for row in reopened.alarm_overview()[0] if row["camera"] == "entry")["plate_status"], "blacklisted")
        with closing(reopened.connect()) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE alarm_rules SET plate_status='invalid' WHERE camera='entry'")

    def test_unexpected_legacy_columns_abort_without_partial_migration(self):
        _, _, before = self.legacy_rules(extra_column=True)
        with self.assertRaisesRegex(ValueError, "Unexpected alarm rule columns"):
            Store(self.data)
        self.assertEqual(self.migration_snapshot(), before)
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='alarm_rules_upgrade'").fetchone())
            self.assertEqual(db.execute("SELECT DISTINCT extension_value FROM alarm_rules").fetchall(), [("retained-extension",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_stray_upgrade_table_is_not_reused_or_deleted(self):
        _, _, before = self.legacy_rules(stray_upgrade=True)
        with self.assertRaises(sqlite3.OperationalError):
            Store(self.data)
        self.assertEqual(self.migration_snapshot(), before)
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute("SELECT * FROM alarm_rules_upgrade").fetchall(), [("retained-stray-table",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_support_bundle_records_trigger_without_blacklist_or_destination_canaries(self):
        plate = "CANARYPLATE91"
        reason = "CANARY_BLACKLIST_REASON_DO_NOT_SHARE"
        username = "CANARY_AXIS_USER_31415"
        secret_name = "PLATELOG_AXIS_RELAY_PASSWORD_CANARY_PRIVATE_31415"
        address = "canary-private-31415@example.invalid"
        self.store.save_blacklist_entry(plate, reason, True)
        self.configure(action="both", username=username, secret_name=secret_name, email_recipients=address)
        with ZipFile(io.BytesIO(diagnostics.build_support_bundle(self.data, "all", now_ms=NOW))) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        configuration = json.loads(members["configuration.json"])
        self.assertEqual(configuration["alarm_rules"][0]["plate_status"], "blacklisted")
        contents = b"\n".join(members.values())
        for private in (plate, reason, username, secret_name, address):
            with self.subTest(private=private):
                self.assertNotIn(private.encode(), contents)


if __name__ == "__main__":
    unittest.main()
