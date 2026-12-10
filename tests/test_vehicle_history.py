"""Exact retained vehicle history: limits, arrival anchors and evidence metadata."""
import base64
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog.axis import parse_event
from platelog.simulator import demo_jpeg, payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import

NOW = 1_800_000_000_000
DAY = 86_400_000


class VehicleHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name))
        self.sequence = 0

    def event(self, plate='L19MXB', *, at=None, received=None, camera='entry', track=None,
              state='new', photo=False):
        self.sequence += 1
        capture = NOW + self.sequence if at is None else at
        body = payload(capture, self.sequence, plate, state)
        body['carID'] = track or str(self.sequence)
        if photo:
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(demo_jpeg(plate)).decode()}]
        event = parse_event('application/json', json.dumps(body).encode())
        with patch('platelog.store.time.time_ns', return_value=(capture if received is None else received) * 1_000_000):
            return self.store.save(camera, event)['passage_id']

    def directory(self, data):
        imported = parse_plate_import(data, 'csv')
        preview = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, preview['revision'], imported=imported)

    def test_latest_100_default_and_view_all_paginate_25_without_losing_selected_pass(self):
        ids = [self.event() for _ in range(115)]
        latest = self.store.vehicle_history(ids[-1])
        self.assertEqual((latest['total'], latest['available'], latest['page'], latest['pages']), (100, 115, 1, 4))
        self.assertEqual([row['id'] for row in latest['rows']], list(reversed(ids[-25:])))
        self.assertEqual([row['id'] for row in latest['rows'] if row['selected']], [ids[-1]])
        self.assertTrue(latest['selected_in_history'])
        self.assertEqual(latest['selected_page'], 1)
        self.assertEqual(latest['selected_detail'], self.store.detail(ids[-1]))
        limited = []
        for page in range(1, 5):
            result = self.store.vehicle_history(ids[-1], page, anchor=latest['anchor'])
            self.assertEqual((result['page'], len(result['rows'])), (page, 25))
            limited.extend(row['id'] for row in result['rows'])
        self.assertEqual(limited, list(reversed(ids[-100:])))
        old = self.store.vehicle_history(ids[0], anchor=latest['anchor'])
        self.assertFalse(old['selected_in_history'])
        self.assertIsNone(old['selected_page'])
        all_rows = []
        for page in range(1, 6):
            result = self.store.vehicle_history(ids[0], page, all_history=True, anchor=latest['anchor'])
            self.assertEqual((result['total'], result['available'], result['pages']), (115, 115, 5))
            self.assertEqual(result['selected_page'], 5)
            all_rows.extend(row['id'] for row in result['rows'])
        self.assertEqual(all_rows, list(reversed(ids)))
        self.assertEqual(len(result['rows']), 15)
        self.assertEqual([row['id'] for row in result['rows'] if row['selected']], [ids[0]])

    def test_exact_normalisation_current_ocr_and_camera_wide_history(self):
        first = self.event(' a b 123 ')
        second = self.event('AB-123', camera='exit')
        self.event('XAB123X')
        corrected = self.event('WRONG1', track='corrected')
        self.assertEqual(self.event('ab123', track='corrected', state='update'), corrected)
        old_alias = self.event('AB123', track='old-alias')
        self.assertEqual(self.event('OTHER1', track='old-alias', state='update'), old_alias)
        result = self.store.vehicle_history(first)
        self.assertEqual(result['plate_key'], 'ab123')
        self.assertEqual({row['id'] for row in result['rows']}, {first, second, corrected})
        self.assertEqual(result['available'], 3)
        self.assertEqual({row['camera'] for row in result['rows']}, {'entry', 'exit'})
        other = self.store.vehicle_history(old_alias)
        self.assertEqual((other['plate_key'], other['total']), ('other1', 1))

    def test_ignored_history_stays_excluded_even_for_admin_detail_but_blacklist_wins(self):
        selected = self.event()
        another = self.event(camera='exit')
        self.store.save_ignored_entry('L19MXB', 'Synthetic signwriting example.', True)
        self.assertTrue(self.store.detail(selected)['ignored'])
        hidden = self.store.vehicle_history(selected, all_history=True)
        self.assertTrue(hidden['selected_detail']['ignored'])
        self.assertEqual((hidden['rows'], hidden['total'], hidden['available'], hidden['page'], hidden['pages']), ([], 0, 0, 1, 1))
        self.assertFalse(hidden['selected_in_history'])
        identity = self.store.save_blacklist_entry('L19MXB', 'Synthetic operator instruction.', True)
        visible = self.store.vehicle_history(selected, all_history=True, anchor=hidden['anchor'])
        self.assertEqual({row['id'] for row in visible['rows']}, {selected, another})
        self.assertTrue(all(row['blacklisted'] and not row['ignored'] for row in visible['rows']))
        blacklist = next(row for row in self.store.blacklist_entries() if row['id'] == identity)
        self.store.change_blacklist_entry(identity, blacklist['revision'], 'disable')
        self.assertEqual(self.store.vehicle_history(selected)['rows'], [])

    def test_thumbnails_expiration_recorded_status_and_first_receipt_are_preserved(self):
        unknown = self.event(at=NOW - 100 * DAY, received=NOW - 99 * DAY, photo=True)
        self.directory(b'Vehicle,Cardholder Authorised\nL19MXB,Yes\n')
        registered = self.event(at=NOW - 2 * DAY)
        self.directory(b'Vehicle,Cardholder Authorised\nL19MXB,No\n')
        offboarded = self.event(at=NOW - DAY, photo=True)
        self.directory(b'Vehicle,Cardholder Authorised\nOTHER1,Yes\n')
        latest = self.event(at=NOW)
        self.store.apply_retention(NOW)
        result = self.store.vehicle_history(latest)
        rows = {row['id']: row for row in result['rows']}
        self.assertEqual(rows[unknown]['site_status_at_read'], None)
        self.assertEqual(rows[registered]['site_status_at_read'], 'registered')
        self.assertEqual(rows[offboarded]['site_status_at_read'], 'offboarded')
        self.assertEqual(rows[latest]['site_status_at_read'], 'unregistered')
        self.assertTrue(all(row['site_status'] == 'unregistered' for row in rows.values()))
        self.assertTrue(rows[unknown]['photo_expired'])
        self.assertIsNone(rows[unknown]['photo_id'])
        self.assertEqual(rows[unknown]['capture_ms'], NOW - 100 * DAY)
        self.assertEqual(rows[unknown]['server_received_ms'], NOW - 99 * DAY)
        self.assertFalse(rows[registered]['photo_expired'])
        self.assertIsNone(rows[registered]['photo_id'])
        self.assertIsNotNone(rows[offboarded]['photo_id'])

    def test_arrival_anchor_excludes_new_and_backdated_passages_while_paging(self):
        ids = [self.event() for _ in range(30)]
        start = self.store.vehicle_history(ids[-1])
        new = self.event(at=NOW + 1000)
        backdated = self.event(at=NOW - DAY)
        second = self.store.vehicle_history(ids[-1], 2, anchor=start['anchor'])
        self.assertEqual((second['available'], second['total'], second['pages']), (30, 30, 2))
        self.assertEqual([row['id'] for row in second['rows']], list(reversed(ids[:5])))
        self.assertNotIn(new, {row['id'] for row in second['rows']})
        self.assertNotIn(backdated, {row['id'] for row in second['rows']})
        refreshed = self.store.vehicle_history(ids[-1])
        self.assertEqual(refreshed['available'], 32)
        self.assertNotEqual(refreshed['anchor'], start['anchor'])

    def test_anchor_sentinel_detects_retention_and_rowid_reuse_then_resets_page(self):
        selected = self.event(at=NOW)
        old = self.event('OLD1', at=NOW - 400 * DAY)
        start = self.store.vehicle_history(selected)
        self.assertEqual(self.store.apply_retention(NOW), (0, 0))
        self.assertFalse(self.store.vehicle_history(selected, anchor=start['anchor'])['anchor_reset'])
        # A restored/legacy database can lack the old sentinel. Simulate that
        # external state explicitly; automatic retention must no longer do it.
        with closing(self.store.connect()) as db, db:
            old_rowid = db.execute('SELECT rowid FROM passages WHERE id=?', (old,)).fetchone()[0]
            db.execute('DELETE FROM packets WHERE passage_id=?', (old,))
            db.execute('DELETE FROM passages WHERE id=?', (old,))
        new = self.event(at=NOW + 1)
        with closing(self.store.connect()) as db, db:
            db.execute('UPDATE passages SET rowid=? WHERE id=?', (old_rowid, new))
        result = self.store.vehicle_history(selected, 999, anchor=start['anchor'])
        self.assertTrue(result['anchor_reset'])
        self.assertEqual(result['page'], 1)
        self.assertNotEqual(result['anchor'], start['anchor'])
        self.assertEqual({row['id'] for row in result['rows']}, {selected, new})

    def test_corrections_can_change_retained_membership_without_adding_an_arrival(self):
        selected = self.event()
        corrected = self.event('WRONG1', track='retained')
        initial = self.store.vehicle_history(selected)
        self.assertEqual(initial['available'], 1)
        self.event('L19MXB', track='retained', state='update')
        changed = self.store.vehicle_history(selected, anchor=initial['anchor'])
        self.assertFalse(changed['anchor_reset'])
        self.assertEqual(changed['available'], 2)
        self.assertEqual({row['id'] for row in changed['rows']}, {selected, corrected})

    def test_page_clamps_huge_inputs_and_anchor_validation_are_bounded(self):
        selected = self.event()
        self.assertEqual(self.store.vehicle_history(selected, 0)['page'], 1)
        self.assertEqual(self.store.vehicle_history(selected, -100)['page'], 1)
        self.assertEqual(self.store.vehicle_history(selected, 10 ** 100)['page'], 1)
        self.assertEqual(self.store.vehicle_history(selected, anchor='')['total'], 1)
        self.assertIsNone(self.store.vehicle_history('missing-passage'))
        self.assertIsNone(self.store.vehicle_history('missing-passage', anchor='bad'))
        for invalid in ('bad', '0:' + 'a' * 32, '1:' + 'A' * 32, '9223372036854775808:' + 'a' * 32):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.vehicle_history(selected, anchor=invalid)
        for invalid in (True, 1.0, '1'):
            with self.subTest(page=invalid), self.assertRaises(ValueError):
                self.store.vehicle_history(selected, invalid)
        with self.assertRaises(ValueError):
            self.store.vehicle_history(selected, all_history='true')

    def test_count_and_rows_share_snapshot_during_an_interleaved_arrival(self):
        selected = self.event()
        writer = Store(self.store.database.parent)
        original_connect = self.store.connect
        body = payload(NOW + 1000, 900, 'L19MXB', 'new')
        body['carID'] = 'new-arrival'
        event = parse_event('application/json', json.dumps(body).encode())
        interleaved = []

        class Connection:
            def __init__(self, real):
                self.real = real

            def execute(self, sql, args=()):
                cursor = self.real.execute(sql, args)
                if sql.startswith('SELECT count(*) FROM passages p') and not interleaved:
                    interleaved.append(writer.save('entry', event)['passage_id'])
                return cursor

            def close(self):
                self.real.close()

        with patch.object(self.store, 'connect', side_effect=lambda: Connection(original_connect())):
            result = self.store.vehicle_history(selected)
        self.assertEqual((result['total'], len(result['rows'])), (1, 1))
        self.assertEqual([row['id'] for row in result['rows']], [selected])
        self.assertEqual(len(interleaved), 1)
        self.assertEqual(self.store.vehicle_history(selected)['total'], 2)
