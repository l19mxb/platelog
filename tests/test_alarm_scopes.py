"""Wildcard rules, explicit Tester opt-in and retained migration history."""
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog.alarm_admin import alarm_table
from platelog.alarms import ALL_CAMERAS, SETTLE_MS, parse_rule, run_due_alarms
from platelog.axis import parse_event
from platelog.email_alerts import DEFAULT_SMTP
from platelog.simulator import payload
from platelog.store import ALARM_RULE_SCHEMA, Store
from platelog.tester import TESTER_CAMERA
import test_tester as admin_support

NOW = 1_800_000_000_000
SECRET = 'PLATELOG_AXIS_RELAY_PASSWORD_SCOPE_TEST'
FIELDS = {'mode': 'log', 'trigger': 'unregistered', 'action': 'vapix', 'username': 'test-operator', 'secret_name': SECRET,
          'command': 'https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C'}


class AlarmScopeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.store = Store(self.data)
        for name in ('entry', 'exit'):
            self.store.save_camera(name, 'none', '', '')
        plates = {'known123': 'KNOWN123'}
        preview = self.store.registration_import(plates, False)
        self.store.registration_import(plates, False, preview['revision'])

    def configure(self, camera=ALL_CAMERAS, **fields):
        with patch.dict('os.environ', {SECRET: 'synthetic test value'}):
            self.store.save_alarm_rule(camera, parse_rule({**FIELDS, **fields}))

    def event(self, sequence, camera='entry', plate='UNKNOWN1', *, state='new', track=None, at=NOW):
        body = payload(at, sequence, plate, state)
        body['carID'] = track or str(sequence)
        with patch('platelog.store.time.time_ns', return_value=at * 1_000_000):
            return self.store.save(camera, parse_event('application/json', json.dumps(body).encode()))

    def decisions(self):
        return {row['passage_id']: dict(row) for row in self.store.alarm_overview()[1]}

    def test_all_covers_existing_and_future_cameras_but_excludes_tester_by_default(self):
        self.configure()
        first = self.event(1)
        self.event(2, 'exit')
        self.store.save_camera('future', 'none', '', '')
        self.event(3, 'future')
        self.event(4, TESTER_CAMERA)
        self.assertTrue(self.event(1)['duplicate'])
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(len(rows), 3)
        self.assertEqual({row['camera'] for row in rows.values()}, {'entry', 'exit', 'future'})
        self.assertEqual({row['result'] for row in rows.values()}, {'logged'})
        self.assertEqual(rows[first['passage_id']]['rule_camera'], ALL_CAMERAS)

    def test_included_tester_logs_only_and_preserves_current_registration_matching(self):
        self.configure(include_tester='yes')
        first = self.event(1, TESTER_CAMERA)
        known = self.event(2, TESTER_CAMERA, 'KNOWN123')
        self.assertTrue(self.event(1, TESTER_CAMERA)['duplicate'])
        reopened = Store(self.data)
        self.assertEqual(reopened.alarm_overview()[0][0]['include_tester'], 1)
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as mail:
            run_due_alarms(reopened, NOW + SETTLE_MS)
            pulse.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(rows[first['passage_id']]['result'], 'logged')
        self.assertEqual(rows[known['passage_id']]['result'], 'registered')
        self.assertEqual(rows[first['passage_id']]['camera'], TESTER_CAMERA)

    def test_tester_only_logs_test_events_and_excludes_every_real_camera(self):
        self.configure(TESTER_CAMERA)
        first = self.event(1, TESTER_CAMERA)
        self.event(2, 'entry')
        self.event(3, 'exit')
        self.assertTrue(self.event(1, TESTER_CAMERA)['duplicate'])
        reopened = Store(self.data)
        self.assertEqual(reopened.alarm_overview()[0][0]['include_tester'], 1)
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as mail:
            run_due_alarms(reopened, NOW + SETTLE_MS)
            pulse.assert_not_called()
            mail.assert_not_called()
        rows = self.decisions()
        self.assertEqual(list(rows), [first['passage_id']])
        self.assertEqual(rows[first['passage_id']]['result'], 'logged')

    def test_tester_only_live_delivers_once_without_matching_real_sources(self):
        self.configure(TESTER_CAMERA, mode='live')
        self.event(1, 'entry')
        self.event(2, TESTER_CAMERA)
        self.assertTrue(self.event(2, TESTER_CAMERA)['duplicate'])
        self.event(3, 'exit')
        with patch('platelog.alarms.pulse_axis', return_value=('accepted', 'mock accepted')) as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            run_due_alarms(Store(self.data), NOW + 9_000)
            pulse.assert_called_once_with('axis.example.internal', 2, 2, 'test-operator', SECRET,
                                          data_dir=self.data, camera=TESTER_CAMERA, pulse_kind='output')

    def test_narrowing_all_to_tester_preserves_activity_and_cancels_pending_actions(self):
        self.configure(include_tester='yes')
        history = self.event(1)
        run_due_alarms(self.store, NOW + SETTLE_MS)
        pending = self.event(2, TESTER_CAMERA)
        self.store.save_alarm_rule(TESTER_CAMERA, parse_rule(FIELDS), original_camera=ALL_CAMERAS)
        self.assertEqual([row['camera'] for row in self.store.alarm_overview()[0]], [TESTER_CAMERA])
        self.assertTrue(self.event(2, TESTER_CAMERA)['duplicate'])
        self.event(3, 'entry')
        fresh = self.event(4, TESTER_CAMERA)
        with patch('platelog.alarms.pulse_axis') as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_not_called()
        rows = self.decisions()
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[history['passage_id']]['camera'], rows[history['passage_id']]['result']), ('entry', 'logged'))
        self.assertEqual(rows[pending['passage_id']]['result'], 'held')
        self.assertEqual(rows[fresh['passage_id']]['result'], 'logged')
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_conflicting_or_stale_source_edit_leaves_both_rules_and_pending_work_intact(self):
        self.configure(include_tester='yes')
        self.configure(TESTER_CAMERA)
        self.event(1)
        before = [dict(row) for row in self.store.alarm_overview()[0]]
        with self.assertRaisesRegex(ValueError, 'already has a rule'):
            self.store.save_alarm_rule(TESTER_CAMERA, parse_rule(FIELDS), original_camera=ALL_CAMERAS)
        with self.assertRaisesRegex(ValueError, 'no longer exists'):
            self.store.save_alarm_rule('entry', parse_rule(FIELDS), original_camera='missing')
        self.assertEqual(before, [dict(row) for row in self.store.alarm_overview()[0]])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT result FROM alarm_runs').fetchone()[0], 'pending')

    def test_specific_rule_overrides_all_even_when_off_or_trigger_does_not_match(self):
        self.configure(mode='live')
        self.configure('entry', mode='off')
        self.event(1)
        self.configure('entry', trigger='registered')
        mismatch = self.event(2)
        fallback = self.event(3, 'exit')
        with patch('platelog.alarms.pulse_axis', return_value=('accepted', 'mock accepted')) as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_called_once()
            self.assertEqual(pulse.call_args.kwargs['camera'], 'exit')
        rows = self.decisions()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[mismatch['passage_id']]['result'], 'unregistered')
        self.assertEqual(rows[fallback['passage_id']]['result'], 'accepted')

    def test_adding_specific_rule_cancels_only_that_cameras_pending_wildcard(self):
        self.configure(mode='live')
        entry = self.event(1)
        exit_pass = self.event(2, 'exit')
        self.configure('entry', mode='off')
        with patch('platelog.alarms.pulse_axis', return_value=('accepted', 'mock accepted')) as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_called_once()
        self.assertEqual(self.decisions()[entry['passage_id']]['result'], 'held')
        self.assertEqual(self.decisions()[exit_pass['passage_id']]['result'], 'accepted')

    def test_tester_opt_out_cancels_pending_and_duplicate_replay_cannot_rearm(self):
        self.configure(include_tester='yes', mode='live')
        pending = self.event(1, TESTER_CAMERA)
        self.configure(mode='live')
        self.assertTrue(self.event(1, TESTER_CAMERA)['duplicate'])
        self.event(2, TESTER_CAMERA)
        with patch('platelog.alarms.pulse_axis') as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_not_called()
        self.assertEqual(len(self.decisions()), 1)
        self.assertEqual(self.decisions()[pending['passage_id']]['result'], 'held')

    def test_explicit_live_tester_claims_once_with_actual_source_camera(self):
        self.configure(include_tester='yes', mode='live')
        self.event(1, TESTER_CAMERA)
        reopened = Store(self.data)
        with patch('platelog.alarms.pulse_axis', return_value=('unconfirmed', 'mock timeout')) as pulse:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda store: run_due_alarms(store, NOW + SETTLE_MS), (self.store, reopened)))
            run_due_alarms(reopened, NOW + 9_000)
            pulse.assert_called_once_with('axis.example.internal', 2, 2, 'test-operator', SECRET,
                                          data_dir=self.data, camera=TESTER_CAMERA, pulse_kind='output')
        self.assertEqual(next(iter(self.decisions().values()))['result'], 'unconfirmed')

    def test_tester_email_requires_opt_in_and_uses_actual_source_in_message(self):
        self.store.save_smtp_settings({**DEFAULT_SMTP, 'host': 'mail.example.internal', 'sender': 'test@example.internal'})
        self.configure(action='smtp', mode='live', email_recipients='test@example.internal')
        self.event(1, TESTER_CAMERA)
        self.configure(action='smtp', mode='live', email_recipients='test@example.internal', include_tester='yes')
        self.event(2, TESTER_CAMERA)
        with patch('platelog.alarms.send_alarm_email', return_value=('accepted', 'mock mail')) as mail:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            mail.assert_called_once()
            self.assertEqual(mail.call_args.args[1]['camera'], TESTER_CAMERA)

    def test_include_tester_is_explicit_and_never_applies_to_specific_cameras(self):
        for value in ('true', 'false', '1'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_rule({**FIELDS, 'include_tester': value})
        with self.assertRaisesRegex(ValueError, 'only for All cameras'):
            self.configure('entry', include_tester='yes')
        self.configure(include_tester='yes')
        self.store.save_camera('entry', 'disabled', '', '')
        disabled = self.event(1)
        with patch('platelog.alarms.pulse_axis') as pulse:
            run_due_alarms(self.store, NOW + SETTLE_MS)
            pulse.assert_not_called()
        self.assertEqual(self.decisions()[disabled['passage_id']]['result'], 'held')

    def test_scope_migration_preserves_legacy_rules_pending_runs_and_foreign_keys(self):
        self.configure('entry')
        old = self.event(1)
        revision = self.store.alarm_overview()[0][0]['revision']
        legacy = ALARM_RULE_SCHEMA.replace('camera TEXT PRIMARY KEY,', 'camera TEXT PRIMARY KEY REFERENCES camera_settings(id),')
        legacy = legacy.replace(",\n    include_tester INTEGER NOT NULL DEFAULT 0 CHECK (include_tester IN (0,1))", '')
        with closing(self.store.connect()) as db:
            db.execute('PRAGMA foreign_keys=OFF')
            with db:
                db.execute(legacy.replace('alarm_rules (', 'alarm_rules_old ('))
                columns = ','.join(row['name'] for row in db.execute('PRAGMA table_info(alarm_rules_old)'))
                db.execute(f'INSERT INTO alarm_rules_old ({columns}) SELECT {columns} FROM alarm_rules')
                db.execute('DROP TABLE alarm_rules')
                db.execute('ALTER TABLE alarm_rules_old RENAME TO alarm_rules')
            self.assertTrue(db.execute('PRAGMA foreign_key_list(alarm_rules)').fetchone())
        reopened = Store(self.data)
        rule = reopened.alarm_overview()[0][0]
        self.assertEqual((rule['revision'], rule['include_tester']), (revision, 0))
        with closing(reopened.connect()) as db:
            self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_runs').fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('DELETE FROM alarm_rules WHERE camera=?', ('entry',))
        run_due_alarms(reopened, NOW + SETTLE_MS)
        self.assertEqual(self.decisions()[old['passage_id']]['result'], 'logged')
        self.assertEqual(Store(self.data).alarm_overview()[0][0]['revision'], revision)


class AlarmScopeAdminTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = admin_support.TesterAdminTests.asyncSetUp

    async def test_complete_browser_form_with_both_actions_fits_bounded_field_limit(self):
        fields = {**FIELDS, 'action': 'both', 'camera': ALL_CAMERAS, 'include_tester': 'yes',
                  'email_recipients': 'test@example.internal', 'email_subject': 'Test {plate}', 'csrf': self.csrf}
        self.assertEqual(len(fields), 11)
        self.assertEqual((await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields, cookie=self.cookie))[0], 303)
        self.assertEqual(self.store.alarm_overview()[0][0]['action'], 'both')
        fields['original_camera'] = ALL_CAMERAS
        self.assertEqual(len(fields), 12)
        self.assertEqual((await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields, cookie=self.cookie))[0], 303)
        status, _, body = await admin_support.request(self.app, 'POST', '/admin/alarms',
            fields={**fields, 'unexpected': 'field'}, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertIn(b'Invalid form submission', body)

    async def test_all_scope_save_requires_admin_csrf_and_round_trips_tester_checkbox(self):
        fields = {**FIELDS, 'camera': ALL_CAMERAS, 'include_tester': 'yes', 'csrf': self.csrf}
        self.assertEqual((await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields))[0], 403)
        self.assertEqual((await admin_support.request(self.app, 'POST', '/admin/alarms', fields={**fields, 'csrf': 'wrong'}, cookie=self.cookie))[0], 403)
        status, headers, _ = await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields, cookie=self.cookie)
        self.assertEqual(status, 303)
        self.assertIn(b'camera=%2A', headers[b'location'])
        status, _, body = await admin_support.request(self.app, 'GET', headers[b'location'].decode().split('#')[0], cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'Tester included', body)
        self.assertIn(b'value="yes" checked', body)
        row = self.store.alarm_overview()[0][0]
        self.assertEqual((row['camera'], row['mode'], row['include_tester'], row['pulse_seconds']), ('*', 'log', 1, 2))
        fields.pop('include_tester')
        self.assertEqual((await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields, cookie=self.cookie))[0], 303)
        self.assertEqual(self.store.alarm_overview()[0][0]['include_tester'], 0)

    async def test_all_option_exists_without_real_cameras_and_opt_in_defaults_off(self):
        status, _, body = await admin_support.request(self.app, 'GET', '/admin/alarms', cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'<option value="*">All cameras</option>', body)
        self.assertIn(b'Include Tester', body)
        self.assertNotIn(b'value="yes" checked', body)
        self.assertIn(f'<option value="{TESTER_CAMERA}">Tester only</option>'.encode(), body)
        self.store.save_camera('entry', 'none', '', '')
        self.store.save_alarm_rule('entry', parse_rule(FIELDS))
        html = alarm_table(self.csrf, self.store.cameras(), self.store.alarm_overview()[0], '', None)
        self.assertIn('All cameras', html)

    async def test_admin_can_narrow_saved_all_rule_to_tester_only_and_empty_is_rejected(self):
        self.store.save_alarm_rule(ALL_CAMERAS, parse_rule({**FIELDS, 'include_tester': 'yes'}))
        fields = {**FIELDS, 'camera': TESTER_CAMERA, 'original_camera': ALL_CAMERAS, 'csrf': self.csrf}
        status, headers, _ = await admin_support.request(self.app, 'POST', '/admin/alarms', fields=fields, cookie=self.cookie)
        self.assertEqual(status, 303)
        status, _, body = await admin_support.request(self.app, 'GET', headers[b'location'].decode().split('#')[0], cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn(f'<option value="{TESTER_CAMERA}" selected>Tester only</option>'.encode(), body)
        self.assertIn(b'Tester only: events from real cameras are excluded.', body)
        rows = self.store.alarm_overview()[0]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['camera'], rows[0]['include_tester'], rows[0]['mode']), (TESTER_CAMERA, 1, 'log'))
        status, _, _ = await admin_support.request(self.app, 'POST', '/admin/alarms',
            fields={**fields, 'camera': '', 'original_camera': TESTER_CAMERA}, cookie=self.cookie)
        self.assertEqual(status, 400)
        self.assertEqual(self.store.alarm_overview()[0][0]['camera'], TESTER_CAMERA)
