"""Exact Ignore matching preserves evidence while suppressing ordinary activity."""
import base64
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog.alarms import SETTLE_MS, parse_rule, run_due_alarms
from platelog.axis import parse_event
from platelog.ignored import IgnoredChanged
from platelog.simulator import demo_jpeg, payload
from platelog.store import Store

NOW = 1_800_000_000_000
DAY = 86_400_000


class IgnoredStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.store = Store(self.data)
        self.store.save_camera('entry', 'none', '', '')
        self.store.save_camera('exit', 'none', '', '')
        self.counter = 0

    def entry(self, plate='SIGNTEXT', reason='Printed on the side of a van.', enabled=True):
        identity = self.store.save_ignored_entry(plate, reason, enabled)
        return next(row for row in self.store.ignored_entries() if row['id'] == identity)

    def event(self, plate='SIGNTEXT', *, at=NOW, received=None, camera='entry', track=None,
              state='new', photo=False):
        self.counter += 1
        body = payload(at, self.counter, plate, state)
        body['carID'] = track or str(self.counter)
        if photo:
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(demo_jpeg(plate)).decode()}]
        parsed = parse_event('application/json', json.dumps(body).encode())
        with patch('platelog.store.time.time_ns', return_value=(at if received is None else received) * 1_000_000):
            return self.store.save(camera, parsed), parsed

    def register(self, *plates):
        values = {plate.lower(): plate for plate in plates}
        draft = self.store.registration_import(values, True)
        self.store.registration_import(values, True, draft['revision'])

    def sound_settings(self):
        self.store.set_setting('audible_alerts', json.dumps({'registered': True, 'unregistered': True, 'blacklisted': True}),
                               'Synthetic sound configuration')

    def alarm(self, mode='log'):
        with patch.dict('os.environ', {'PLATELOG_AXIS_RELAY_PASSWORD_IGNORE_TEST': 'Synthetic disposable password!'}):
            self.store.save_alarm_rule('entry', parse_rule({
                'mode': mode, 'trigger': 'unregistered',
                'command': 'https://axis.example.invalid/axis-cgi/virtualinput/activate.cgi?schemaversion=1&port=2&duration=1',
                'username': 'synthetic-operator', 'secret_name': 'PLATELOG_AXIS_RELAY_PASSWORD_IGNORE_TEST',
            }))

    def audible(self, at=NOW + 3000):
        return self.store.audible_events(NOW - 60_000, now_ms=at)['events']

    def test_crud_normalisation_exact_match_revisions_limits_and_atomic_audit(self):
        entry = self.entry(' s i g n t e x t ')
        self.assertEqual((entry['plate'], entry['plate_key']), ('SIGNTEXT', 'signtext'))
        with self.assertRaisesRegex(ValueError, 'already'):
            self.entry('SIGNTEXT')
        for invalid in ('SIGN*', '*', 'SIGN,TEXT', ''):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.entry(invalid)
        with self.assertRaises(ValueError):
            self.entry('OTHER', enabled='yes')
        with patch('platelog.store.IGNORED_LIMIT', 1), self.assertRaisesRegex(ValueError, 'limited'):
            self.entry('OTHER')
        with patch.object(self.store, '_audit', side_effect=RuntimeError('Synthetic audit failure')):
            with self.assertRaisesRegex(RuntimeError, 'audit failure'):
                self.store.save_ignored_entry('NEWVALUE', '', True, entry_id=entry['id'], expected_revision=entry['revision'])
        self.assertEqual(self.store.ignored_entries(), [entry])
        self.store.save_ignored_entry('RENAMED', 'Updated explanation.', True,
                                      entry_id=entry['id'], expected_revision=entry['revision'])
        for action in ('enable', 'disable', 'remove'):
            with self.subTest(action=action), self.assertRaises(IgnoredChanged):
                self.store.change_ignored_entry(entry['id'], entry['revision'], action)
        current = self.store.ignored_entries()[0]
        self.store.change_ignored_entry(current['id'], current['revision'], 'disable')
        disabled = self.store.ignored_entries()[0]
        self.assertFalse(disabled['enabled'])
        self.store.change_ignored_entry(disabled['id'], disabled['revision'], 'enable')
        enabled = self.store.ignored_entries()[0]
        self.store.change_ignored_entry(enabled['id'], enabled['revision'], 'remove')
        self.assertEqual(self.store.ignored_entries(), [])

    def test_retains_packet_photo_and_duplicate_while_normal_views_hide_exact_matches(self):
        self.entry()
        saved, parsed = self.event('SIGN-TEXT', photo=True)
        replay = self.store.save('entry', parsed)
        self.assertTrue(replay['duplicate'])
        self.assertEqual(saved['passage_id'], replay['passage_id'])
        self.assertEqual(self.store.passage_page('', '', 1, 50), ([], 0, 1))
        self.assertEqual(self.store.passages('', '', 50), [])
        detail = self.store.detail(saved['passage_id'])
        self.assertTrue(detail['ignored'])
        self.assertEqual(detail['ignored_reason'], 'Printed on the side of a van.')
        self.assertEqual((detail['packets'], detail['images'], len(detail['history'])), (1, 1, 1))
        self.assertEqual(detail['capture_ms'], NOW)
        self.assertEqual(detail['server_received_ms'], NOW)
        self.assertEqual(self.store.last_received_ms(), NOW)
        self.assertTrue(self.store.image_is_ignored(detail['photo_id']))
        self.assertTrue(self.store.image_path(detail['photo_id']).is_file())
        self.assertFalse(self.store.image_is_ignored('not-a-known-image'))
        longer, _ = self.event('XSIGNTEXTX', at=NOW + 100, camera='exit')
        self.assertEqual([row['id'] for row in self.store.passages('', '', 50)], [longer['passage_id']])
        self.assertEqual(len(self.store.passage_activity(NOW - 1, NOW + 1000, '')), 1)
        self.assertEqual(self.store.passage_activity(NOW - 1, NOW + 1000, 'entry'), [])

    def test_exports_opt_in_preserves_current_filters_order_and_safeguards(self):
        self.entry()
        ignored, _ = self.event(photo=True)
        normal, _ = self.event('REAL123', at=NOW + 100, camera='exit')
        self.assertEqual([row['id'] for row in self.store.export_passages('', '', 1)], [normal['passage_id']])
        self.assertIsNone(self.store.export_passages('', '', 1, include_ignored=True))
        included = self.store.export_passages('', '', 2, include_ignored=True)
        self.assertEqual([row['id'] for row in included], [normal['passage_id'], ignored['passage_id']])
        self.assertEqual([row['ignored'] for row in included], [False, True])
        filtered = self.store.export_passages('SIGN', 'entry', 2, include_ignored=True, start_ms=NOW, end_ms=NOW + 1)
        self.assertEqual([row['id'] for row in filtered], [ignored['passage_id']])
        self.assertEqual(list(self.store.report_passages(NOW, NOW + 1)), [])
        self.assertEqual([row['id'] for row in self.store.report_passages(NOW, NOW + 1, include_ignored=True)], [ignored['passage_id']])
        self.assertEqual([row['id'] for row in self.store.report_passages(NOW, NOW + 1000)], [normal['passage_id']])
        with self.assertRaises(ValueError):
            self.store.export_passages('', '', 2, include_ignored='yes')

    def test_first_stored_receipt_survives_clock_rollback_and_earlier_capture_correction(self):
        self.entry()
        saved, _ = self.event(at=NOW + 1000, received=NOW + 9000, track='clock', state='update')
        corrected, _ = self.event('REAL123', at=NOW - 1000, received=NOW - 9000,
                                  track='clock', state='new')
        self.assertEqual(saved['passage_id'], corrected['passage_id'])
        detail = self.store.detail(saved['passage_id'])
        self.assertEqual(detail['capture_ms'], NOW - 1000)
        self.assertEqual(detail['server_received_ms'], NOW + 9000)
        self.assertEqual(self.store.export_passages('', '', 10, include_ignored=True)[0]['server_received_ms'], NOW + 9000)
        self.assertEqual(next(self.store.report_passages(NOW - 1001, NOW + 2000, include_ignored=True))['server_received_ms'], NOW + 9000)

    def test_enabled_blacklist_overrides_ignore_for_view_stats_audio_history_and_exports(self):
        self.register('OTHER1')
        self.sound_settings()
        self.entry()
        first, _ = self.event(at=NOW - 10_000)
        second, _ = self.event(at=NOW)
        self.assertEqual(self.audible(), [])
        identity = self.store.save_blacklist_entry('SIGNTEXT', 'Contact the operator.', True)
        rows, total, _ = self.store.passage_page('', '', 1, 50)
        self.assertEqual(total, 2)
        self.assertTrue(all(row['blacklisted'] and not row['ignored'] for row in rows))
        self.assertEqual(rows[0]['unregistered_passes'], 1)
        self.assertEqual(len(self.store.passage_activity(NOW - DAY, NOW + 1, '')), 2)
        self.assertEqual(self.audible(), [], 'Adding a blacklist entry does not replay retained ignored alerts.')
        self.assertEqual(len(self.store.export_passages('', '', 10)), 2)
        self.assertEqual(len(list(self.store.report_passages(NOW - DAY, NOW + 1))), 2)
        fresh, _ = self.event(at=NOW + 4000)
        self.assertEqual([(row['id'], row['kind']) for row in self.audible(NOW + 7000)],
                         [(fresh['passage_id'], 'blacklisted')])
        entry = next(row for row in self.store.blacklist_entries() if row['id'] == identity)
        self.store.change_blacklist_entry(entry['id'], entry['revision'], 'disable')
        self.assertTrue(self.store.detail(first['passage_id'])['ignored'])
        self.assertTrue(self.store.detail(second['passage_id'])['ignored'])
        self.assertEqual(self.store.passage_activity(NOW - DAY, NOW + 1, ''), [])
        self.assertEqual(self.audible(), [])

    def test_removing_ignore_reveals_history_without_replaying_notifications(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        entry = self.entry()
        saved, _ = self.event()
        claimed = self.store.claim_alarm(NOW + SETTLE_MS)
        self.assertEqual(claimed['result'], 'ignored')
        self.store.change_ignored_entry(entry['id'], entry['revision'], 'remove')
        self.assertFalse(self.store.detail(saved['passage_id'])['ignored'])
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 1)
        self.assertEqual(self.audible(), [])
        self.assertIsNone(self.store.claim_alarm(NOW + 5000))

    def test_ignored_ocr_correction_becomes_one_normal_pass_and_can_settle_once(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        self.entry()
        saved, parsed = self.event(track='correction', photo=True)
        self.assertEqual(self.store.claim_alarm(NOW + SETTLE_MS)['result'], 'ignored')
        self.assertTrue(self.store.save('entry', parsed)['duplicate'])
        self.assertIsNone(self.store.claim_alarm(NOW + 3000))
        corrected, _ = self.event('REAL123', at=NOW + 4000, track='correction', state='update')
        self.assertEqual(saved['passage_id'], corrected['passage_id'])
        self.assertIsNone(self.store.claim_alarm(NOW + 4000 + SETTLE_MS - 1))
        self.assertEqual(self.store.claim_alarm(NOW + 4000 + SETTLE_MS)['result'], 'logged')
        detail = self.store.detail(saved['passage_id'])
        self.assertFalse(detail['ignored'])
        self.assertFalse(self.store.image_is_ignored(detail['photo_id']))
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 1)
        self.assertEqual([row['id'] for row in self.audible(NOW + 7000)], [saved['passage_id']])
        self.event('OTHER456', at=NOW + 8000, track='correction', state='update')
        self.assertIsNone(self.store.claim_alarm(NOW + 11000))

    def test_correction_inside_settle_window_and_blacklist_priority_before_alarm_claim(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        self.entry()
        saved, _ = self.event(track='quick')
        self.event('REAL123', at=NOW + 800, track='quick', state='update')
        self.assertIsNone(self.store.claim_alarm(NOW + 2799))
        self.assertEqual(self.store.claim_alarm(NOW + 2800)['result'], 'logged')
        self.assertFalse(self.store.detail(saved['passage_id'])['ignored'])
        self.assertEqual([row['id'] for row in self.audible()], [saved['passage_id']])
        blocked, _ = self.event(at=NOW + 4000)
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as email:
            run_due_alarms(self.store, NOW + 7000)
            pulse.assert_not_called()
            email.assert_not_called()
        decisions = {row['passage_id']: row['result'] for row in self.store.alarm_overview()[1]}
        self.assertEqual(decisions[blocked['passage_id']], 'ignored')
        self.store.save_blacklist_entry('SIGNTEXT', 'Synthetic instruction.', True)
        override, parsed = self.event(at=NOW + 8000)
        decision = self.store.claim_alarm(NOW + 11000)
        self.assertEqual(decision['result'], 'blacklisted')
        self.assertEqual(decision['deliveries'], '{}')
        self.assertTrue(self.store.save('entry', parsed)['duplicate'])
        self.assertIsNone(self.store.claim_alarm(NOW + 12000))
        self.assertFalse(self.store.detail(override['passage_id'])['ignored'])

    def test_normal_to_ignored_settles_quiet_and_old_delayed_packet_does_not_release_hold(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        entry = self.entry()
        saved, _ = self.event('REAL123', track='late')
        self.event(at=NOW + 500, track='late', state='update')
        self.assertEqual(self.store.claim_alarm(NOW + 2500)['result'], 'ignored')
        self.store.change_ignored_entry(entry['id'], entry['revision'], 'disable')
        self.event('REAL123', at=NOW + 100, received=NOW + 3000, track='late', state='update')
        self.assertIsNone(self.store.claim_alarm(NOW + 6000))
        self.assertEqual(self.audible(NOW + 6000), [])
        self.assertEqual(self.store.detail(saved['passage_id'])['plate'], 'SIGNTEXT')

    def test_same_registration_update_or_lost_after_ignore_removal_never_replays_old_passage(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        entry = self.entry()
        saved, _ = self.event(track='same-plate')
        self.assertEqual(self.store.claim_alarm(NOW + SETTLE_MS)['result'], 'ignored')
        self.store.change_ignored_entry(entry['id'], entry['revision'], 'remove')
        self.event('SIGN-TEXT', at=NOW + 4000, track='same-plate', state='update')
        self.event('SIGNTEXT', at=NOW + 5000, track='same-plate', state='lost')
        self.assertIsNone(self.store.claim_alarm(NOW + 8000))
        self.assertEqual(self.audible(NOW + 8000), [])
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 1)
        self.assertFalse(self.store.detail(saved['passage_id'])['ignored'])
        future, _ = self.event('SIGNTEXT', at=NOW + 9000)
        self.assertEqual(self.store.claim_alarm(NOW + 12000)['result'], 'logged')
        self.assertEqual([row['id'] for row in self.audible(NOW + 12000)], [future['passage_id']])

    def test_blacklist_change_does_not_release_old_ignore_hold_but_genuine_correction_can(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        self.entry()
        self.entry('ALERT2')
        saved, _ = self.event(track='blacklist-correction')
        self.store.save_blacklist_entry('SIGNTEXT', 'Synthetic instruction.', True)
        self.store.save_blacklist_entry('ALERT2', 'Synthetic instruction.', True)
        self.assertEqual(self.store.claim_alarm(NOW + SETTLE_MS)['result'], 'ignored')
        self.assertFalse(self.store.detail(saved['passage_id'])['ignored'])
        self.event(at=NOW + 4000, state='update', track='blacklist-correction')
        self.assertIsNone(self.store.claim_alarm(NOW + 7000))
        self.assertEqual(self.audible(NOW + 7000), [])
        corrected, parsed = self.event('ALERT2', at=NOW + 8000, state='update', track='blacklist-correction')
        self.assertEqual(corrected['passage_id'], saved['passage_id'])
        decision = self.store.claim_alarm(NOW + 11000)
        self.assertEqual(decision['result'], 'blacklisted')
        self.assertEqual(decision['deliveries'], '{}')
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT ignore_notification_held FROM passages WHERE id=?',
                                        (saved['passage_id'],)).fetchone()[0], 0)
        self.assertTrue(self.store.save('entry', parsed)['duplicate'])
        self.assertIsNone(self.store.claim_alarm(NOW + 12000))
        self.assertEqual([(row['id'], row['kind']) for row in self.audible(NOW + 11000)],
                         [(saved['passage_id'], 'blacklisted')])

    def test_adding_ignore_holds_existing_pending_run_even_if_removed_before_claim(self):
        self.register('OTHER1')
        self.sound_settings()
        self.alarm()
        self.event('SIGNTEXT')
        entry = self.entry()
        self.store.change_ignored_entry(entry['id'], entry['revision'], 'remove')
        self.assertEqual(self.store.claim_alarm(NOW + 3000)['result'], 'ignored')
        self.assertEqual(self.audible(), [])

    def test_unknown_unconfirmed_or_dispatched_action_is_never_rearmed_by_correction(self):
        self.register('OTHER1')
        self.alarm('live')
        saved, _ = self.event('REAL123', track='attempted')
        claimed = self.store.claim_alarm(NOW + 3000)
        self.assertEqual(claimed['result'], 'dispatching')
        self.store.record_alarm_delivery(saved['passage_id'], 'vapix', 'unconfirmed', 'Synthetic timeout.')
        self.store.finish_alarm(saved['passage_id'], 'unconfirmed', 'Synthetic timeout.')
        entry = self.entry('REAL123')
        self.event('REAL123', at=NOW + 4000, state='update', track='attempted')
        self.store.change_ignored_entry(entry['id'], entry['revision'], 'remove')
        self.event('CORRECT1', at=NOW + 8000, state='update', track='attempted')
        self.assertIsNone(self.store.claim_alarm(NOW + 11000))
        self.assertEqual(self.store.alarm_overview()[1][0]['result'], 'unconfirmed')

    def test_csv_replacement_and_retention_do_not_remove_ignore_entries(self):
        entry = self.entry()
        saved, _ = self.event(at=NOW - 400 * DAY, received=NOW, photo=True)
        self.register('SIGNTEXT')
        self.assertEqual(self.store.ignored_entries(), [entry])
        self.assertTrue(self.store.detail(saved['passage_id'])['ignored'])
        passages, photos = self.store.apply_retention(NOW)
        self.assertEqual((passages, photos), (0, 1))
        self.assertEqual(self.store.ignored_entries(), [entry])
        kept = self.store.detail(saved['passage_id'])
        self.assertTrue(kept['ignored'])
        self.assertTrue(kept['photo_expired'])

    def test_legacy_database_adds_ignore_schema_without_changing_retained_evidence(self):
        self.register('OTHER1')
        self.alarm()
        saved, _ = self.event('REAL123', photo=True)
        with closing(self.store.connect()) as db, db:
            packets = [tuple(row) for row in db.execute('SELECT * FROM packets')]
            images = [tuple(row) for row in db.execute('SELECT * FROM images')]
            rules = [tuple(row) for row in db.execute('SELECT * FROM alarm_rules')]
            # A pre-Ignore database also predates archiving. Remove only empty
            # archive evidence/catalogues and their arrival-counter metadata.
            archive_tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'archive_*'")]
            for table in archive_tables:
                if table != 'archive_watermarks':
                    self.assertEqual(db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0], 0)
                db.execute(f'DROP TABLE "{table}"')
            db.execute('DROP TABLE ignored_plates')
            db.execute('ALTER TABLE passages DROP COLUMN ignore_notification_held')
        reopened = Store(self.data)
        self.assertEqual(reopened.ignored_entries(), [])
        self.assertFalse(reopened.detail(saved['passage_id'])['ignored'])
        self.assertEqual(reopened.detail(saved['passage_id'])['server_received_ms'], NOW)
        with closing(reopened.connect()) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM packets')], packets)
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM images')], images)
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM alarm_rules')], rules)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(db.execute('SELECT ignore_notification_held FROM passages').fetchone()[0], 0)
