"""REGSTAT isolates cameras, expires stale status and limits publicly visible data."""

from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from platelog.axis import parse_event
from platelog import regstat
from platelog.simulator import payload
from platelog.store import Store
from platelog.tester import TESTER_CAMERA
from platelog.vehicle_import import parse_plate_import


NOW = 1_800_000_000_000
CSV = (b'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n'
       b'Alex Example,001,ACTIVE1,Yes\nFormer Example,002,FORMER1,No\n'
       b'Alex Example,001,SHARED1,Yes\nTaylor Example,003,SHARED1,Yes\n')


class RegstatTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.store.save_camera('entry', 'none', '', '')
        self.store.save_camera('exit', 'none', '', '')
        self.counter = 0

    def enable(self, camera='entry', **changes):
        values = dict(enabled=True, require_login=False, flash=False, sound=False, hold_seconds=30)
        values.update(changes)
        return regstat.save_settings(self.store, camera, **values)

    def import_people(self, data=CSV):
        imported = parse_plate_import(data, 'csv')
        draft = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, draft['revision'], imported=imported)

    def capture(self, plate, *, camera='entry', captured=NOW, received=NOW, track=None, state='new'):
        self.counter += 1
        body = payload(captured, self.counter, plate, state)
        body['carID'] = track or str(self.counter)
        parsed = parse_event('application/json', json.dumps(body).encode())
        with patch('platelog.store.time.time_ns', return_value=received * 1_000_000):
            return self.store.save(camera, parsed), parsed

    def test_default_disabled_and_public_only_after_explicit_camera_opt_in(self):
        self.capture('ACTIVE1')
        self.assertEqual(regstat.load_settings(self.store, 'entry'), regstat.DEFAULT_SETTINGS)
        self.assertIsNone(regstat.available_settings(self.store, 'entry'))
        with self.assertRaises(regstat.RegstatUnavailable):
            regstat.latest_status(self.store, 'entry', now_ms=NOW)
        self.enable()
        self.assertFalse(regstat.available_settings(self.store, 'entry')['require_login'])
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW)['vehicle']['plate'], 'ACTIVE1')
        self.assertIsNone(regstat.available_settings(self.store, 'exit'))

    def test_invalid_saved_policy_fails_closed_instead_of_becoming_public(self):
        policy = self.enable()
        for corrupted in ('{', '[]', 'null', json.dumps({**policy, 'require_login': 'false'}),
                          json.dumps({**policy, 'hold_seconds': True}), json.dumps({**policy, 'revision': ''})):
            with self.subTest(corrupted=corrupted):
                self.store.set_setting('regstat:entry', corrupted, 'Synthetic invalid policy')
                self.assertFalse(regstat.load_settings(self.store, 'entry')['enabled'])
                self.assertIsNone(regstat.available_settings(self.store, 'entry'))

    def test_settings_validation_cannot_write_arbitrary_camera_or_coerce_security_flags(self):
        for camera in ('', '../entry', 'ENTRY', 'entry/other', 'x' * 65):
            with self.subTest(camera=camera), self.assertRaises(regstat.RegstatUnavailable):
                self.enable(camera)
        with self.assertRaises(regstat.RegstatUnavailable):
            self.enable('missing')
        for change in ({'enabled': 1}, {'require_login': 'no'}, {'hold_seconds': True},
                       {'hold_seconds': 4}, {'hold_seconds': 301}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.enable(**change)
        self.assertIsNone(self.store.setting('regstat:missing'))

    def test_login_policy_is_independent_and_stale_auth_decision_is_rejected(self):
        first = self.enable(require_login=False)
        self.capture('ACTIVE1')
        self.enable(require_login=True)
        self.assertTrue(regstat.available_settings(self.store, 'entry')['require_login'])
        with self.assertRaises(regstat.RegstatUnavailable):
            regstat.latest_status(self.store, 'entry', now_ms=NOW, expected_revision=first['revision'])
        self.assertTrue(regstat.available_settings(self.store, 'entry')['require_login'])

    def test_stale_admin_save_rejected_and_unrelated_policy_fields_retained(self):
        first = self.enable(require_login=True, flash=True, hold_seconds=60)
        second = self.enable(require_login=True, flash=True, sound=True, hold_seconds=60)
        with self.assertRaises(regstat.RegstatChanged):
            regstat.save_settings(self.store, 'entry', enabled=True, require_login=False, flash=False,
                                 sound=False, hold_seconds=30, expected_revision=first['revision'])
        self.assertEqual(regstat.load_settings(self.store, 'entry'), second)
        with closing(self.store.connect()) as db:
            before = db.execute('SELECT count(*) FROM admin_audit').fetchone()[0]
        self.assertEqual(self.enable(require_login=True, flash=True, sound=True, hold_seconds=60), second)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM admin_audit').fetchone()[0], before)

    def test_disabled_or_removed_camera_never_serves_its_old_history(self):
        self.enable()
        self.capture('ACTIVE1')
        self.store.save_camera('entry', 'disabled', '', '')
        self.assertIsNone(regstat.available_settings(self.store, 'entry'))
        with self.assertRaises(regstat.RegstatUnavailable):
            regstat.latest_status(self.store, 'entry', now_ms=NOW)
        self.store.remove_camera('entry', expected_revision=self.store.camera('entry')['revision'])
        self.assertIsNone(self.store.setting('regstat:entry'))
        self.store.save_camera('entry', 'none', '', '')
        self.assertIsNone(regstat.available_settings(self.store, 'entry'))

    def test_tester_needs_actual_commissioning_gate_and_does_not_create_pairing(self):
        self.store.set_setting('production_initialized', 'true', 'Synthetic production marker')
        self.store.set_setting('tester_enabled', 'false', 'Synthetic commissioning off')
        self.enable(TESTER_CAMERA)
        self.assertIsNone(regstat.available_settings(self.store, TESTER_CAMERA))
        with patch('platelog.store.tester_credentials', side_effect=AssertionError('Public read created credentials')):
            self.store.set_setting('tester_enabled', 'true', 'Synthetic commissioning on')
            self.assertTrue(regstat.available_settings(self.store, TESTER_CAMERA)['enabled'])
            self.assertEqual(regstat.latest_status(self.store, TESTER_CAMERA, now_ms=NOW)['state'], 'waiting')

    def test_camera_isolation_and_staleness_never_fall_back_to_another_camera(self):
        self.enable()
        self.enable('exit')
        self.capture('ENTRY1', received=NOW)
        self.capture('EXIT1', camera='exit', received=NOW + 1000)
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW + 1000)['vehicle']['plate'], 'ENTRY1')
        self.assertEqual(regstat.latest_status(self.store, 'exit', now_ms=NOW + 1000)['vehicle']['plate'], 'EXIT1')
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW + 30_000)['state'], 'waiting')
        self.assertEqual(regstat.latest_status(self.store, 'exit', now_ms=NOW + 30_000)['vehicle']['plate'], 'EXIT1')

    def test_server_receipt_drives_freshness_even_if_camera_capture_is_old(self):
        self.enable()
        self.capture('REPLAY1', captured=NOW - 86_400_000, received=NOW)
        result = regstat.latest_status(self.store, 'entry', now_ms=NOW + 1)
        self.assertEqual(result['state'], 'vehicle')
        self.assertEqual(result['vehicle']['received_ms'], NOW)
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW - 1)['state'], 'waiting')

    def test_duplicate_payload_does_not_extend_freshness_or_create_new_passage(self):
        self.enable()
        saved, parsed = self.capture('PLATE1')
        with patch('platelog.store.time.time_ns', return_value=(NOW + 29_000) * 1_000_000):
            duplicate = self.store.save('entry', parsed)
        self.assertTrue(duplicate['duplicate'])
        first = regstat.latest_status(self.store, 'entry', now_ms=NOW + 29_000)
        self.assertEqual(first['vehicle']['id'], saved['passage_id'])
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW + 30_000)['state'], 'waiting')

    def test_corrected_plate_and_directory_status_follow_normal_packet_precedence(self):
        self.enable()
        self.import_people()
        saved, _ = self.capture('ACT1VE1', track='track-one')
        corrected, _ = self.capture('ACTIVE1', track='track-one', state='update', captured=NOW + 100, received=NOW + 100)
        self.assertEqual(saved['passage_id'], corrected['passage_id'])
        result = regstat.latest_status(self.store, 'entry', now_ms=NOW + 101)['vehicle']
        self.assertEqual((result['plate'], result['status'], result['name'], result['psf']),
                         ('ACTIVE1', 'registered', 'Alex Example', '001'))

    def test_all_states_shared_vehicle_and_blacklist_precedence(self):
        self.enable()
        self.import_people()
        for offset, (plate, expected, name, psf) in enumerate((('ACTIVE1', 'registered', 'Alex Example', '001'),
                                                            ('FORMER1', 'offboarded', 'Former Example', '002'),
                                                            ('UNKNOWN1', 'unregistered', 'Unknown', '—'),
                                                            ('SHARED1', 'registered', 'Shared vehicle', '001; 003'))):
            with self.subTest(plate=plate):
                at = NOW + offset * 1000
                self.capture(plate, captured=at, received=at)
                person = regstat.latest_status(self.store, 'entry', now_ms=at)['vehicle']
                self.assertEqual((person['status'], person['name'], person['psf']), (expected, name, psf))
                self.assertNotIn('cardholders', person)
        self.store.save_blacklist_entry('SHARED1', 'Synthetic reason', True)
        self.store.save_ignored_entry('SHARED1', 'Synthetic ignore', True)
        self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW + 3001)['vehicle']['status'], 'blacklisted')

    def test_ignored_latest_read_clears_instead_of_reviving_previous_green_status(self):
        self.enable()
        self.import_people()
        self.capture('ACTIVE1')
        self.capture('SIGNTEXT', captured=NOW + 1000, received=NOW + 1000)
        self.store.save_ignored_entry('SIGNTEXT', 'Printed on side of van', True)
        result = regstat.latest_status(self.store, 'entry', now_ms=NOW + 1001)
        self.assertEqual((result['state'], result['vehicle']), ('waiting', None))

    def test_queries_are_camera_receipt_indexed_hot_only_and_read_only(self):
        self.enable()
        self.capture('PLATE1')
        with closing(self.store.connect()) as db:
            plan = db.execute('EXPLAIN QUERY PLAN SELECT passage_id,received_ms FROM packets INDEXED BY regstat_camera_receipt '
                              'WHERE camera=? AND received_ms>? AND received_ms<=? ORDER BY received_ms DESC,id DESC LIMIT 1',
                              ('entry', NOW - 30_000, NOW)).fetchall()
        self.assertTrue(any('regstat_camera_receipt' in row['detail'] and 'SEARCH' in row['detail'] for row in plan))
        original_connect = self.store.connect
        def readonly_connect():
            db = original_connect()
            db.execute('PRAGMA query_only=ON')
            return db
        with patch.object(self.store, 'connect', side_effect=readonly_connect), \
                patch('platelog.archives.read_connection', side_effect=AssertionError('Kiosk opened archives')):
            result = regstat.latest_status(self.store, 'entry', now_ms=NOW)
        self.assertEqual(result['vehicle']['plate'], 'PLATE1')

    def test_kiosk_sound_permissions_follow_admin_and_expose_only_effective_flags(self):
        self.enable(sound=True)
        expected = dict(registered=True, unregistered=True, blacklisted=False)
        self.store.set_setting('audible_alerts', json.dumps({**expected, 'private_note': 'not-public'}),
                               'Synthetic sound settings')
        result = regstat.latest_status(self.store, 'entry', now_ms=NOW)
        self.assertEqual(result['audible_settings'], expected)
        self.assertFalse(result['has_registered_list'])
        self.assertNotIn('not-public', json.dumps(result))
        self.import_people()
        result = regstat.latest_status(self.store, 'entry', now_ms=NOW)
        self.assertTrue(result['has_registered_list'])
        self.assertEqual(result['audible_settings'], expected)
        for invalid in ('{', '[]', '"invalid"'):
            with self.subTest(saved=invalid):
                self.store.set_setting('audible_alerts', invalid, 'Synthetic corrupt sound settings')
                self.assertEqual(regstat.latest_status(self.store, 'entry', now_ms=NOW)['audible_settings'],
                                 dict.fromkeys(expected, False))

    def test_rendered_controls_have_independent_guarded_form_and_explicit_public_access_help(self):
        settings = self.enable(require_login=True, flash=True, sound=True)
        html = regstat.admin_controls('entry', 'csrf-value', settings)
        self.assertIn('action="/admin/regstat"', html)
        self.assertIn('name="csrf" value="csrf-value"', html)
        self.assertIn('name="camera" value="entry"', html)
        self.assertIn('name="revision" value="' + settings['revision'] + '"', html)
        self.assertIn('/REGSTAT/entry', html)
        self.assertIn('anyone who can reach this URL', html)
        self.assertNotIn('name="password"', html)

    def test_standalone_page_starts_neutral_and_does_not_embed_person_data(self):
        self.enable(sound=True, flash=True)
        self.import_people()
        self.capture('ACTIVE1')
        html = regstat.render_page('entry', regstat.load_settings(self.store, 'entry'))
        self.assertIn('<title>REGSTAT · entry | PlateLog</title>', html)
        self.assertIn('Waiting for vehicle', html)
        self.assertIn('/api/regstat/entry', html)
        self.assertIn('next=%2FREGSTAT%2Fentry', html)
        self.assertNotIn('ACTIVE1', html)
        self.assertNotIn('Alex Example', html)
        self.assertIn('href="/regstat.css"', html)
        self.assertIn('prefers-reduced-motion', regstat.CSS)
        self.assertIn('Enable sound', html)
        self.assertNotIn('<nav', html)
        self.assertEqual(regstat.NO_STORE_HEADERS['Cache-Control'], 'no-store, private')


if __name__ == '__main__':
    unittest.main()
