"""Remove source credentials without deleting evidence or reviving alarm work."""
import base64
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog import archives
from platelog.alarms import ALL_CAMERAS, parse_rule, run_due_alarms
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import CameraChangedError, CameraUnavailableError, Store
from platelog.tester import TESTER_CAMERA

NOW = 1_800_000_000_000
RULE = {'mode': 'log', 'trigger': 'unregistered', 'command':
        'https://axis.example.internal/axis-cgi/io/port.cgi?action=2%3A%2F2000%5C',
        'username': '', 'secret_name': ''}


class CameraRemovalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='platelog-camera-remove-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'none', '', '')
        self.store.save_camera('exit', 'none', '', '')

    def event(self, sequence=1, *, at=NOW, track=None, state='new', photo=False):
        body = payload(at, sequence, 'SYNTH001', state)
        body['carID'] = track or str(sequence)
        if photo:
            jpeg = (Path(__file__).parents[1] / 'platelog/fixtures/entry.jpg').read_bytes()
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(jpeg).decode()}]
        return parse_event('application/json', json.dumps(body).encode())

    def save(self, sequence=1, *, camera='entry', **options):
        event = self.event(sequence, **options)
        with patch('platelog.store.time.time_ns', return_value=event.capture_ms * 1_000_000):
            return self.store.save(camera, event)

    def remove(self, camera='entry'):
        return self.store.remove_camera(camera, expected_revision=self.store.camera(camera)['revision'])

    def table(self, name):
        with closing(self.store.connect()) as db:
            return [tuple(row) for row in db.execute('SELECT rowid,* FROM ' + name + ' ORDER BY rowid')]

    def test_remove_drops_credentials_only_and_keeps_other_source_configuration(self):
        before = dict(self.store.camera('exit'))
        self.store.save_camera('entry', 'basic', 'synthetic-camera', 'synthetic-verifier')
        result = self.remove()
        self.assertEqual(result, {'removed': True, 'rule_disabled': False, 'pending_held': 0, 'dispatching': 0})
        self.assertIsNone(self.store.camera('entry'))
        self.assertEqual(dict(self.store.camera('exit')), before)
        self.assertNotIn('entry', {row['id'] for row in self.store.cameras()})
        self.assertTrue(any('Camera entry removed' in row[-1] for row in self.table('admin_audit')))

    def test_historical_hot_rows_photos_and_search_survive_removal(self):
        saved = self.save(photo=True)
        evidence = {table: self.table(table) for table in ('passages', 'packets', 'images')}
        photos = {path.name: path.read_bytes() for path in self.store.images.glob('*.jpg')}
        self.remove()
        self.assertEqual({table: self.table(table) for table in evidence}, evidence)
        self.assertEqual({path.name: path.read_bytes() for path in self.store.images.glob('*.jpg')}, photos)
        self.assertEqual(self.store.detail(saved['passage_id'])['camera'], 'entry')
        self.assertEqual(len(self.store.passages('SYNTH001', 'entry', 25)), 1)
        self.assertIn('entry', self.store.monitoring_cameras())

    def test_archived_rows_and_photo_references_survive_removal(self):
        saved = self.save(at=NOW - 120 * archives.DAY_MS, photo=True)
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'written')
        self.assertEqual(result['passages'], 1)
        catalogue = {table: self.table(table) for table in ('archive_files', 'archive_passages', 'archive_packets', 'archive_images')}
        with closing(self.store.connect()) as db:
            paths = [Path(row[0]) for row in db.execute('SELECT path FROM archive_files')]
        raw = {path: path.read_bytes() for path in paths}
        self.remove()
        self.assertEqual({table: self.table(table) for table in catalogue}, catalogue)
        self.assertEqual({path: path.read_bytes() for path in paths}, raw)
        detail = self.store.detail(saved['passage_id'])
        self.assertEqual((detail['camera'], detail['images']), ('entry', 1))
        self.assertIn('entry', self.store.passage_cameras(include_archives=True))
        self.assertIn('entry', self.store.monitoring_cameras())

    def test_tester_cannot_be_removed_and_no_settings_are_changed(self):
        before = {table: self.table(table) for table in ('camera_settings', 'settings', 'admin_audit')}
        with self.assertRaisesRegex(ValueError, 'built-in'):
            self.store.remove_camera(TESTER_CAMERA, expected_revision='')
        self.assertEqual({table: self.table(table) for table in before}, before)
        self.assertIn(TESTER_CAMERA, {row['id'] for row in self.store.cameras()})

    def test_invalid_and_missing_camera_never_modify_configuration(self):
        before = {table: self.table(table) for table in ('camera_settings', 'settings', 'admin_audit')}
        for camera in ('', '../entry', 'entry;DROP', 'ENTRY', 'missing'):
            with self.subTest(camera=camera), self.assertRaises(ValueError):
                self.store.remove_camera(camera, expected_revision='')
        self.assertEqual({table: self.table(table) for table in before}, before)

    def test_stale_confirmation_does_not_remove_edited_or_recreated_camera(self):
        old = self.store.camera('entry')['revision']
        self.store.save_camera('entry', 'disabled', '', '')
        current = dict(self.store.camera('entry'))
        before = self.table('admin_audit')
        with self.assertRaisesRegex(CameraChangedError, 'changed'):
            self.store.remove_camera('entry', expected_revision=old)
        self.assertEqual(dict(self.store.camera('entry')), current)
        self.assertEqual(self.table('admin_audit'), before)
        self.remove()
        self.store.save_camera('entry', 'none', '', '')
        with self.assertRaises(CameraChangedError):
            self.store.remove_camera('entry', expected_revision=current['revision'])
        self.assertIsNotNone(self.store.camera('entry'))

    def test_legacy_configuration_without_revision_can_be_removed_safely(self):
        with closing(self.store.connect()) as db, db:
            db.execute("DELETE FROM settings WHERE name='camera_revision:entry'")
        self.assertEqual(self.store.camera('entry')['revision'], '')
        self.store.remove_camera('entry', expected_revision='')
        self.assertIsNone(self.store.camera('entry'))
        with self.assertRaises(CameraUnavailableError):
            Store(self.root).save('entry', self.event())

    def test_removed_source_rejects_new_update_and_duplicate_before_writes(self):
        self.save(photo=True)
        revision = self.store.camera('entry')['revision']
        self.remove()
        before = {table: self.table(table) for table in ('passages', 'packets', 'images')}
        photos = {p.name: p.read_bytes() for p in self.store.images.glob('*.jpg')}
        for event in (self.event(photo=True), self.event(2, photo=True), self.event(3, state='update', track='1')):
            for selected_revision in (None, revision):
                with self.subTest(counter=event.counter, snapshot=selected_revision is not None), self.assertRaises(CameraUnavailableError):
                    self.store.save('entry', event, camera_revision=selected_revision)
        self.assertEqual({table: self.table(table) for table in before}, before)
        self.assertEqual({p.name: p.read_bytes() for p in self.store.images.glob('*.jpg')}, photos)

    def test_captured_auth_revision_is_invalid_after_edit_or_remove_and_readd(self):
        old = self.store.camera('entry')['revision']
        self.store.save_camera('entry', 'none', '', '')
        with self.assertRaises(CameraUnavailableError):
            self.store.save('entry', self.event(), camera_revision=old)
        old = self.store.camera('entry')['revision']
        self.remove()
        self.store.save_camera('entry', 'none', '', '')
        with self.assertRaises(CameraUnavailableError):
            self.store.save('entry', self.event(), camera_revision=old)
        current = self.store.camera('entry')['revision']
        self.assertFalse(self.store.save('entry', self.event(), camera_revision=current)['duplicate'])

    def test_specific_rule_is_retained_off_with_history_and_pending_held(self):
        self.store.save_alarm_rule('entry', parse_rule(RULE))
        saved = self.save()
        before = dict(self.store.alarm_overview()[0][0])
        result = self.remove()
        rule = dict(self.store.alarm_overview()[0][0])
        self.assertEqual((result['rule_disabled'], result['pending_held']), (True, 1))
        self.assertEqual(rule['mode'], 'off')
        self.assertNotEqual(rule['revision'], before['revision'])
        self.assertEqual({k: v for k, v in rule.items() if k not in {'mode', 'revision'}},
                         {k: v for k, v in before.items() if k not in {'mode', 'revision'}})
        activity = dict(self.store.alarm_overview()[1][0])
        self.assertEqual((activity['passage_id'], activity['result'], activity['detail']),
                         (saved['passage_id'], 'held', 'Source camera removed.'))
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_all_camera_pending_for_removed_source_is_held_other_sources_unchanged(self):
        self.store.save_alarm_rule(ALL_CAMERAS, parse_rule(RULE))
        entry = self.save()
        exit_pass = self.save(2, camera='exit')
        result = self.remove()
        self.assertEqual((result['rule_disabled'], result['pending_held']), (False, 1))
        with closing(self.store.connect()) as db:
            rows = dict(db.execute('SELECT passage_id,result FROM alarm_runs'))
        self.assertEqual(rows, {entry['passage_id']: 'held', exit_pass['passage_id']: 'pending'})
        self.assertEqual(self.store.alarm_overview()[0][0]['mode'], 'log')
        with patch('platelog.alarms.pulse_axis') as pulse, patch('platelog.alarms.send_alarm_email') as mail:
            run_due_alarms(self.store, NOW + 10_000)
            pulse.assert_not_called(); mail.assert_not_called()

    def test_readded_camera_keeps_off_override_and_never_releases_old_pending(self):
        self.store.save_alarm_rule(ALL_CAMERAS, parse_rule(RULE))
        self.store.save_alarm_rule('entry', parse_rule(RULE))
        first = self.save()
        self.remove()
        self.store.save_camera('entry', 'none', '', '')
        second = self.save(2)
        with closing(self.store.connect()) as db:
            rows = dict(db.execute('SELECT passage_id,result FROM alarm_runs'))
        self.assertEqual(rows, {first['passage_id']: 'held'})
        self.assertNotIn(second['passage_id'], rows)

    def test_dispatching_and_completed_actions_are_not_undone_or_retried(self):
        self.store.save_alarm_rule('entry', parse_rule(RULE))
        first, second = self.save(), self.save(2)
        with closing(self.store.connect()) as db, db:
            db.execute("UPDATE alarm_runs SET result='dispatching',detail='Already claimed' WHERE passage_id=?", (first['passage_id'],))
            db.execute("UPDATE alarm_runs SET result='sent',result_ms=?,detail='Complete',deliveries=? WHERE passage_id=?",
                       (NOW, '{"vapix":{"result":"accepted"}}', second['passage_id']))
        before = self.table('alarm_runs')
        result = self.remove()
        self.assertEqual((result['dispatching'], result['pending_held']), (1, 0))
        self.assertEqual(self.table('alarm_runs'), before)
        self.store.finish_alarm(first['passage_id'], 'unconfirmed', 'Original claim finished')
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT result FROM alarm_runs WHERE passage_id=?', (first['passage_id'],)).fetchone()[0], 'unconfirmed')

    def test_transaction_failure_rolls_back_credentials_rule_pending_and_revision(self):
        self.store.save_alarm_rule('entry', parse_rule(RULE))
        self.save()
        before = {table: self.table(table) for table in ('camera_settings', 'settings', 'alarm_rules', 'alarm_runs', 'admin_audit')}
        with patch.object(self.store, '_audit', side_effect=RuntimeError('synthetic transaction failure')):
            with self.assertRaises(RuntimeError):
                self.remove()
        self.assertEqual({table: self.table(table) for table in before}, before)

    def test_concurrent_authenticated_save_waits_for_remove_and_is_rejected(self):
        revision = self.store.camera('entry')['revision']
        entered, release = threading.Event(), threading.Event()
        original_audit = self.store._audit
        def audit(db, message):
            original_audit(db, message)
            entered.set()
            if not release.wait(5):
                raise AssertionError('synthetic transaction coordination timed out')
        other = Store(self.root)
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(self.store, '_audit', side_effect=audit):
            removing = pool.submit(self.store.remove_camera, 'entry', expected_revision=revision)
            self.assertTrue(entered.wait(5))
            saving = pool.submit(other.save, 'entry', self.event(photo=True), camera_revision=revision)
            release.set()
            self.assertTrue(removing.result(timeout=8)['removed'])
            with self.assertRaises(CameraUnavailableError):
                saving.result(timeout=8)
        self.assertEqual(self.table('packets'), [])
        self.assertEqual(list(self.store.images.glob('*.jpg')), [])


if __name__ == '__main__':
    unittest.main()
