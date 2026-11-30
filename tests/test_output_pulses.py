import json
import sqlite3
import ssl
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from platelog.alarm_admin import rule_url
from platelog.alarms import SETTLE_MS, parse_rule, pulse_axis, pulse_path, run_due_alarms
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import Store

SECRET = "PLATELOG_AXIS_RELAY_PASSWORD_OUTPUT_TEST"
COMMAND = "https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C"
FIELDS = {"mode": "log", "trigger": "unregistered", "action": "vapix", "command": COMMAND,
          "username": "operator", "secret_name": SECRET}


def response(body=b"", status=200):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status = status
    result.read.return_value = body
    return result


class OutputPulseTests(unittest.TestCase):
    def test_only_one_bounded_pulse_ending_inactive_is_accepted(self):
        rule = parse_rule(FIELDS)
        self.assertEqual((rule.pulse_kind, rule.virtual_input, rule.pulse_seconds), ("output", 2, 2))
        self.assertEqual("https://" + rule.module + pulse_path(2, 2, rule.pulse_kind), COMMAND)
        for action in ("2:/", "2:/2000", "2:/0\\", "0:/2000\\", "65:/2000\\", "2:/31000\\",
                       "2:/2500\\", "2:/2000\\1000/", "2:/2000\\,3:/2000\\"):
            from urllib.parse import urlencode
            with self.subTest(action=action), self.assertRaises(ValueError):
                parse_rule({**FIELDS, "command": COMMAND.split("?")[0] + "?" + urlencode({"action": action})})
        for command in (COMMAND.replace("https://", "http://"), COMMAND + "&action=2%3A%2F2000%5C",
                        COMMAND + "&checkactive=2", COMMAND + "#fragment"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                parse_rule({**FIELDS, "command": command})

    def test_rule_persists_and_editor_round_trips_output_url(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.save_camera("entry", "none", "", "")
            store.save_alarm_rule("entry", parse_rule(FIELDS))
            rule = Store(Path(directory)).alarm_overview()[0][0]
            self.assertEqual(rule["pulse_kind"], "output")
            self.assertEqual(rule_url(rule), COMMAND)
            self.assertEqual(rule["pulse_seconds"], 2)

    def test_existing_virtual_rules_migrate_without_changing_their_command(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.save_camera("entry", "none", "", "")
            command = "https://axis.example.internal/axis-cgi/virtualinput/activate.cgi?schemaversion=1&port=2&duration=2"
            store.save_alarm_rule("entry", parse_rule({**FIELDS, "command": command}))
            with closing(sqlite3.connect(store.database)) as db, db:
                db.execute("ALTER TABLE alarm_rules DROP COLUMN pulse_kind")
            rule = Store(Path(directory)).alarm_overview()[0][0]
            self.assertEqual(rule["pulse_kind"], "virtual")
            self.assertEqual(rule_url(rule), command)

    def run_output(self, replies, *, connect_error=None):
        with patch.dict("os.environ", {SECRET: "synthetic secret"}), \
                patch("platelog.alarms.http.client.HTTPSConnection") as connection, \
                patch("platelog.alarms.time.sleep"):
            client = connection.return_value
            client.getresponse.side_effect = replies
            if connect_error:
                client.connect.side_effect = connect_error
            result = pulse_axis("axis.example.internal", 2, 2, "operator", SECRET, pulse_kind="output")
            self.assertTrue(connection.call_args.kwargs["context"].check_hostname)
            self.assertEqual(connection.call_args.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
            return result, [call.args for call in client.request.call_args_list]

    def test_physical_pulse_checks_direction_inactive_and_return_to_idle(self):
        result, requests = self.run_output([response(b"port2=output\r\n"), response(b"port2=inactive\r\n"),
                                            response(), response(b"port2=inactive\r\n")])
        self.assertEqual(result[0], "accepted")
        self.assertEqual(requests, [("GET", "/axis-cgi/io/port.cgi?checkdirection=2"),
                                   ("GET", "/axis-cgi/io/port.cgi?checkactive=2"),
                                   ("GET", "/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C"),
                                   ("GET", "/axis-cgi/io/port.cgi?checkactive=2")])

    def test_active_output_and_input_port_never_receive_an_activation(self):
        for replies, expected in (([response(b"port2=input")], "failed"),
                                  ([response(b"port2=output"), response(b"port2=active")], "held"),
                                  ([response(status=403)], "failed")):
            with self.subTest(expected=expected):
                result, requests = self.run_output(replies)
                self.assertEqual(result[0], expected)
                self.assertFalse(any("?action=" in path for _, path in requests))

    def test_timeout_or_unexpected_action_response_never_resends_or_adds_a_command(self):
        for reply in (TimeoutError(), response(b"unexpected error"), response(status=500)):
            with self.subTest(reply=type(reply).__name__):
                result, requests = self.run_output([response(b"port2=output"), response(b"port2=inactive"), reply])
                self.assertEqual(result[0], "unconfirmed")
                self.assertEqual(sum("?action=" in path for _, path in requests), 1)
                self.assertEqual(len(requests), 3)

    def test_output_still_active_after_pulse_is_unconfirmed_without_extra_off(self):
        result, requests = self.run_output([response(b"port2=output"), response(b"port2=inactive"),
                                            response(), response(b"port2=active")])
        self.assertEqual(result[0], "unconfirmed")
        self.assertEqual(sum("?action=" in path for _, path in requests), 1)

    def test_untrusted_tls_prevents_all_device_requests(self):
        result, requests = self.run_output([], connect_error=ssl.SSLCertVerificationError(1, "untrusted"))
        self.assertEqual(result[0], "failed")
        self.assertEqual(requests, [])

    def test_missing_secret_and_invalid_duration_do_not_connect(self):
        with patch.dict("os.environ", {SECRET: ""}), patch("platelog.alarms.http.client.HTTPSConnection") as connection:
            self.assertEqual(pulse_axis("axis.example.internal", 2, 2, "operator", SECRET, pulse_kind="output")[0], "failed")
            self.assertEqual(pulse_axis("axis.example.internal", 2, 0, "operator", SECRET, pulse_kind="output")[0], "failed")
            connection.assert_not_called()

    def test_oversized_preflight_reply_prevents_activation(self):
        result, requests = self.run_output([response(b"x" * 16_385)])
        self.assertEqual(result[0], "failed")
        self.assertEqual(len(requests), 1)
        self.assertNotIn("?action=", requests[0][1])

    def test_physical_rule_dispatches_once_and_preserves_unconfirmed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.save_camera("entry", "none", "", "")
            known = {"known": "KNOWN"}
            preview = store.registration_import(known, False)
            store.registration_import(known, False, preview["revision"])
            with patch.dict("os.environ", {SECRET: "synthetic secret"}):
                store.save_alarm_rule("entry", parse_rule({**FIELDS, "mode": "live"}))
            now = 1_800_000_000_000
            body = payload(now, 1, "UNKNOWN", "new")
            body["carID"] = "unique-output-track"
            event = parse_event("application/json", json.dumps(body).encode())
            with patch("platelog.store.time.time_ns", return_value=now * 1_000_000):
                store.save("entry", event)
                store.save("entry", event)
            with patch("platelog.alarms.pulse_axis", return_value=("unconfirmed", "No resend.")) as send:
                run_due_alarms(store, now + SETTLE_MS)
                run_due_alarms(Store(Path(directory)), now + SETTLE_MS + 10_000)
                send.assert_called_once_with("axis.example.internal", 2, 2, "operator", SECRET,
                                             data_dir=Path(directory), camera="entry", pulse_kind="output")
            self.assertEqual(store.alarm_overview()[1][0]["result"], "unconfirmed")

