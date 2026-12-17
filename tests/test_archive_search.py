"""Archive catalogue reads preserve operator semantics without touching Live."""
import base64
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from platelog import archives
from platelog.alarms import AlarmRule, SETTLE_MS
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import Store
from platelog.vehicle_import import parse_plate_import

DAY = 86_400_000
NOW = int(datetime(2030, 1, 15, 12, tzinfo=timezone.utc).timestamp() * 1000)


class ArchiveSearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'none', '', '')
        self.counter = 0
        self.events = {}

    def capture(self, plate='DEMO123', *, age=100, at=None, state='new', track=None,
                vehicle=None, image=False, received=None, camera='entry'):
        self.counter += 1
        stamp = NOW - age * DAY if at is None else at
        body = payload(stamp, self.counter, plate, state)
        body['carID'] = track or f'archive-search-{self.counter}'
        body['vehicle_info'] = vehicle or {'make': 'Example', 'model': 'Wagon', 'color': 'BLUE'}
        body['camera_info'] = {'extra_evidence': 'Synthetic raw metadata retained in the quarter'}
        if image:
            buffer = BytesIO()
            Image.new('RGB', (32, 24), 'navy').save(buffer, format='JPEG')
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(buffer.getvalue()).decode(), 'ImageFormat': 'jpg'}]
        event = parse_event('application/json', json.dumps(body).encode())
        with patch('platelog.store.time.time_ns', return_value=(NOW if received is None else received) * 1_000_000):
            result = self.store.save(camera, event)
        self.events[result['passage_id']] = (camera, event)
        return result

    def move(self):
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'written', result['message'])
        return result

    def directory(self, authorised, name='Synthetic Person', psf='00017'):
        source = f'Cardholder Name,PSF #,Vehicle,Cardholder Authorised\n{name},{psf},DEMO123,{authorised}\n'
        imported = parse_plate_import(source.encode(), 'csv')
        review = self.store.registration_import(imported.plates, True, imported=imported)
        self.store.registration_import(imported.plates, True, review['revision'], imported=imported)

    def quarter_file(self):
        with closing(self.store.connect()) as db:
            return Path(db.execute('SELECT path FROM archive_files ORDER BY quarter LIMIT 1').fetchone()[0])

    def test_summary_photo_queries_probe_each_indexed_source_without_materializing_image_catalogues(self):
        cold = self.capture('SAME123', image=True)
        self.move()
        hot = self.capture('SAME123', age=1, image=True)
        queries = []
        connect = self.store.connect

        def traced():
            db = connect()
            db.set_trace_callback(queries.append)
            return db

        with patch.object(self.store, 'connect', side_effect=traced):
            rows, total, _ = self.store.passage_page('', '', 1, 50, include_archives=True)
            history = self.store.vehicle_history(hot['passage_id'])
            detail = self.store.detail(cold['passage_id'])
        self.assertEqual(total, 2)
        self.assertTrue(all(row['images'] == 1 for row in rows))
        self.assertEqual([row['id'] for row in history['rows']], [hot['passage_id'], cold['passage_id']])
        self.assertEqual(detail['history'][0]['images'][0]['id'], next(row['photo_id'] for row in rows if row['archived']))
        photos = [query for query in queries if query.lstrip().startswith('SELECT image.id FROM ')]
        self.assertTrue(any('main.packets packet' in query for query in photos))
        self.assertTrue(any('main.archive_packets packet' in query for query in photos))
        with closing(connect()) as db:
            for query in photos:
                plan = '\n'.join(row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + query))
                self.assertNotIn('MATERIALIZE', plan)
                self.assertNotIn('SCAN image', plan)
                self.assertIn('SEARCH packet USING INDEX ', plan)
                self.assertIn('SEARCH image USING INDEX ', plan)
                expected = 'archive_image_packet' if 'main.archive_images' in query else 'image_packet'
                self.assertIn(expected, plan)

    def test_search_export_daily_report_and_detail_preserve_capture_and_first_receipt(self):
        self.directory('Yes')
        first = self.capture('OLDGUESS', track='same', received=NOW - 1000,
                             vehicle={'make': 'Example', 'color': 'BLUE'})
        self.capture('DEMO123', at=NOW - 100 * DAY + 1000, state='update', track='same',
                     received=NOW - 2000, vehicle={'model': 'Touring'})
        self.capture('HOT123', age=1)
        self.assertEqual(self.move()['passages'], 1)
        self.directory('No', name='Current Synthetic Person', psf='00099')
        rows, total, _ = self.store.passage_page('', '', 1, 50)
        self.assertEqual((total, [row['plate'] for row in rows]), (1, ['HOT123']))
        rows, total, _ = self.store.passage_page('', '', 1, 50, include_archives=True)
        self.assertEqual(total, 2)
        cold = next(row for row in rows if row['id'] == first['passage_id'])
        self.assertTrue(cold['archived'])
        self.assertRegex(cold['archive_quarter'], r'^\d{4}-Q[1-4]$')
        self.assertEqual((cold['capture_ms'], cold['server_received_ms']), (NOW - 100 * DAY, NOW - 1000))
        self.assertEqual((cold['make'], cold['model'], cold['colour']), ('Example', 'Touring', 'Blue'))
        self.assertEqual((cold['site_status'], cold['site_status_at_read']), ('offboarded', 'registered'))
        self.assertEqual((cold['cardholder_name'], cold['psf_number']), ('Current Synthetic Person', '00099'))
        # Plate matching has always included earlier OCR guesses, while displaying
        # the effective plate. Moving the raw packet JSON must not change that.
        matched = self.store.passages('OLDGUESS', '', 10, include_archives=True)
        self.assertEqual([row['plate'] for row in matched], ['DEMO123'])
        self.assertIsNone(self.store.export_passages('', '', 1, include_archives=True))
        self.assertEqual(len(self.store.export_passages('', '', 2, include_archives=True)), 2)
        report = list(self.store.report_passages(NOW - 101 * DAY, NOW - 99 * DAY))
        self.assertEqual([row['id'] for row in report], [first['passage_id']])
        self.assertEqual(len(self.store.detail(first['passage_id'])['history']), 2)

    def test_archived_replay_does_not_create_a_new_passage_packet_or_alarm(self):
        original = self.capture()
        camera, event = self.events[original['passage_id']]
        self.move()
        before = self.store.last_received_ms()
        replay = self.store.save(camera, event)
        self.assertEqual(replay, {**original, 'duplicate': True})
        self.assertEqual(self.store.last_received_ms(), before)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM packets').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM alarm_runs').fetchone()[0], 0)

    def test_last_received_is_empty_without_any_packet(self):
        self.assertIsNone(self.store.last_received_ms())

    def test_last_received_uses_hot_arrival_not_capture_or_largest_receipt(self):
        self.capture(age=1, received=NOW + 1000)
        self.capture(age=2, received=NOW - 1000)
        self.assertEqual(self.store.last_received_ms(), NOW - 1000)

    def test_last_received_uses_archived_arrival_when_no_hot_packets_remain(self):
        self.capture(age=100, received=NOW + 1000)
        self.capture(age=150, received=NOW - 1000)
        self.move()
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM packets').fetchone()[0], 0)
        self.assertEqual(self.store.last_received_ms(), NOW - 1000)

    def test_last_received_selects_latest_arrival_between_hot_and_archive(self):
        self.capture(age=150, received=NOW + 1000)
        self.capture(age=1, received=NOW)
        self.capture(age=100, received=NOW - 1000)
        self.move()
        self.assertEqual(self.store.last_received_ms(), NOW - 1000)
        self.capture(age=2, received=NOW - 2000)
        self.assertEqual(self.store.last_received_ms(), NOW - 2000)

    def test_last_received_lookup_has_bounded_work_on_retained_packet_catalogue(self):
        cold = self.capture(age=100)
        self.move()
        hot = self.capture(age=1)
        with closing(self.store.connect()) as db, db:
            db.executemany('''INSERT INTO archive_packets
                (id,passage_id,camera,fingerprint,capture_ms,received_ms,counter,
                 plate,plate_key,direction,state,metadata,source_rowid,quarter)
                VALUES(?,?,'entry',?,0,?,0,'SCALE','scale','in','new','{}',?,'2029-Q4')''',
                ((f'cold-{n}', cold['passage_id'], f'cold-{n}', NOW + n, n)
                 for n in range(3, 10003)))
            db.executemany('''INSERT INTO packets
                (rowid,id,passage_id,camera,fingerprint,capture_ms,received_ms,counter,
                 plate,plate_key,direction,state,metadata)
                VALUES(?,?,?,'entry',?,0,?,0,'SCALE','scale','in','new','{}')''',
                ((n, f'hot-{n}', hot['passage_id'], f'hot-{n}', NOW - n)
                 for n in range(10003, 11003)))
        queries = []
        progress = []
        connect = self.store.connect

        def bounded():
            db = connect()
            db.set_trace_callback(queries.append)

            def budget():
                progress.append(1)
                return len(progress) >= 10

            # A full catalogue scan exceeds this instruction budget. Indexed
            # top-one reads and ordering their two candidates do bounded work.
            db.set_progress_handler(budget, 100)
            return db

        with patch.object(self.store, 'connect', side_effect=bounded):
            self.assertEqual(self.store.last_received_ms(), NOW - 11002)
        selects = [query for query in queries if query.lstrip().startswith('SELECT')]
        self.assertEqual(len(selects), 1)
        self.assertLess(len(progress), 10)

    def test_arrival_anchor_and_first_receipt_survive_all_hot_rows_moving(self):
        selected = self.capture(age=150)
        self.capture(age=100)
        history = self.store.vehicle_history(selected['passage_id'])
        anchor = history['anchor']
        with closing(self.store.connect()) as db:
            old_passage = db.execute('SELECT max(rowid) FROM passages').fetchone()[0]
            old_packet = db.execute('SELECT max(rowid) FROM packets').fetchone()[0]
        self.move()
        self.assertEqual(self.store.last_received_ms(), NOW)
        new = self.capture(age=160)
        with closing(self.store.connect()) as db:
            self.assertGreater(db.execute('SELECT rowid FROM passages WHERE id=?', (new['passage_id'],)).fetchone()[0], old_passage)
            self.assertGreater(db.execute('SELECT rowid FROM packets WHERE id=?', (new['packet_id'],)).fetchone()[0], old_packet)
        still = self.store.vehicle_history(selected['passage_id'], anchor=anchor)
        self.assertFalse(still['anchor_reset'])
        self.assertEqual(still['total'], 2)
        self.assertNotIn(new['passage_id'], [row['id'] for row in still['rows']])

    def test_distinct_late_packet_near_archived_track_stays_separate_unknown_and_held(self):
        self.directory('Yes')
        original = self.capture(track='old-track')
        self.move()
        unchanged = self.store.detail(original['passage_id'])
        self.store.save_alarm_rule('entry', AlarmRule('log', 'unregistered', 'synthetic.invalid', 2, 2, '', ''))
        late = self.capture('DIFFERENT', at=NOW - 100 * DAY + 1000, state='update', track='old-track')
        self.assertNotEqual(late['passage_id'], original['passage_id'])
        detail = self.store.detail(late['passage_id'])
        self.assertTrue(detail['review'])
        self.assertIsNone(detail['site_status_at_read'])
        self.assertEqual(self.store.detail(original['passage_id']), unchanged)
        decision = self.store.claim_alarm(NOW + SETTLE_MS + 1)
        self.assertEqual(decision['result'], 'held')
        with closing(self.store.connect()) as db:
            run = db.execute('SELECT result,deliveries FROM alarm_runs WHERE passage_id=?', (late['passage_id'],)).fetchone()
            self.assertEqual(tuple(run), ('held', '{}'))
        events = self.store.audible_events(NOW - 1, now_ms=NOW + SETTLE_MS + 1)
        self.assertFalse(any(row['id'] == late['passage_id'] for row in events['events']))

    def test_current_ignore_and_blacklist_apply_to_archive_rows_and_photos(self):
        selected = self.capture(image=True)
        self.move()
        image = self.store.detail(selected['passage_id'])['photo_id']
        self.store.save_ignored_entry('DEMO123', 'Synthetic signwriting', True)
        self.assertEqual(self.store.passage_page('', '', 1, 50, include_archives=True)[1], 0)
        self.assertTrue(self.store.image_is_ignored(image))
        self.assertEqual(len(self.store.export_passages('', '', 10, include_archives=True, include_ignored=True)), 1)
        self.store.save_blacklist_entry('DEMO123', 'Synthetic priority', True)
        self.assertFalse(self.store.image_is_ignored(image))
        row = self.store.passage_page('', '', 1, 50, include_archives=True)[0][0]
        self.assertTrue(row['blacklisted'])

    def test_photo_retention_is_independent_and_cannot_resurrect_raw_archive_refs(self):
        archives.save_archive_schedule(self.store, enabled=True, live_days=1, run_time='02:00', folder='')
        selected = self.capture(age=2, image=True)
        image = self.store.detail(selected['passage_id'])['photo_id']
        self.move()
        self.store.reconcile()
        self.assertIsNotNone(self.store.image_path(image))
        self.assertIn(image, self.store.image_paths([image]))
        self.assertEqual(self.store.apply_retention(NOW), (0, 0))
        self.assertEqual(self.store.apply_retention(NOW + 91 * DAY), (0, 1))
        self.assertIsNone(self.store.image_path(image))
        expired = self.store.detail(selected['passage_id'])
        self.assertTrue(expired['photo_expired'])
        self.assertIsNone(expired['photo_id'])
        self.assertTrue(expired['archived'])

    def test_missing_archive_does_not_break_live_restart_intake_or_delete_photo_assets(self):
        archives.save_archive_schedule(self.store, enabled=True, live_days=1, run_time='02:00', folder='')
        cold = self.capture(age=2, image=True)
        cold_image = self.store.detail(cold['passage_id'])['photo_id']
        self.move()
        hot = self.capture('HOTONLY', age=0, image=True, camera='other')
        hot_image = self.store.detail(hot['passage_id'])['photo_id']
        path = self.quarter_file()
        path.rename(path.with_suffix('.offline'))
        restarted = Store(self.root)
        restarted.reconcile()
        self.store = restarted
        self.assertTrue((restarted.images / f'{cold_image}.jpg').is_file())
        self.assertIsNotNone(restarted.image_path(hot_image))
        self.assertFalse(restarted.image_is_ignored(hot_image))
        self.assertEqual(restarted.passage_cameras(include_archives=True), {'entry', 'other'})
        self.capture('NEWLIVE', age=0)
        self.assertEqual(restarted.passage_page('', '', 1, 50)[1], 2)
        with self.assertRaises(archives.ArchiveUnavailable):
            restarted.passage_page('', '', 1, 50, include_archives=True)
        with self.assertRaises(archives.ArchiveUnavailable):
            restarted.detail(cold['passage_id'])

    def test_paused_or_unavailable_archive_never_falls_back_to_360_day_deletion(self):
        self.capture('PRESERVE1', age=400)
        archives.save_archive_schedule(self.store, enabled=False, live_days=90, run_time='02:00', folder='')
        self.assertEqual(self.store.apply_retention(NOW), (0, 0))
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 1)
        self.assertEqual(self.store.apply_retention(NOW, confirmed_limits=(360, 90)), (0, 0))
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 1)

    def test_search_pagination_and_limit_span_more_than_ten_quarters(self):
        for year in range(2026, 2029):
            for month in (1, 4, 7, 10):
                stamp = int(datetime(year, month, 2, tzinfo=timezone.utc).timestamp() * 1000)
                self.capture(f'Q{year}{month}', at=stamp)
        self.assertEqual(self.move()['quarter_count'], 12)
        rows, total, page = self.store.passage_page('', '', 3, 5, include_archives=True)
        self.assertEqual((total, page, len(rows)), (12, 3, 2))
        self.assertIsNone(self.store.export_passages('', '', 11, include_archives=True))
        self.assertEqual(len(self.store.export_passages('', '', 12, include_archives=True)), 12)
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 0)

    def test_date_pruning_avoids_unrelated_unavailable_quarters(self):
        self.capture('ANCIENT1', age=400)
        self.move()
        self.capture('RECENT1', age=0)
        path = self.quarter_file()
        path.rename(path.with_suffix('.offline'))
        rows, total, _ = self.store.passage_page('', '', 1, 50, include_archives=True,
                                                start_ms=NOW - 60_000, end_ms=NOW + 1)
        self.assertEqual((total, rows[0]['plate']), (1, 'RECENT1'))
        self.assertEqual(len(self.store.export_passages('', '', 10, include_archives=True,
                                                       start_ms=NOW - 60_000, end_ms=NOW + 1)), 1)

    def test_unrelated_missing_quarter_does_not_block_hot_detail_or_anchored_history(self):
        fresh = self.capture('FRESH123', age=0)
        self.capture('OTHER123', age=400)
        self.move()
        path = self.quarter_file()
        path.rename(path.with_suffix('.offline'))
        self.assertEqual(self.store.detail(fresh['passage_id'])['plate'], 'FRESH123')
        history = self.store.vehicle_history(fresh['passage_id'])
        self.assertEqual(history['total'], 1)
        self.assertEqual(history['rows'][0]['id'], fresh['passage_id'])
        # The latest global arrival can belong to the unrelated cold quarter;
        # its stable catalogue anchor must not require opening that raw file.
        again = self.store.vehicle_history(fresh['passage_id'], anchor=history['anchor'])
        self.assertFalse(again['anchor_reset'])
        self.assertEqual(again['total'], 1)

    def test_related_missing_history_quarter_fails_closed_but_hot_detail_still_works(self):
        cold = self.capture('SAME123', age=400)
        self.move()
        fresh = self.capture('SAME123', age=0)
        path = self.quarter_file()
        path.rename(path.with_suffix('.offline'))
        self.assertEqual(self.store.detail(fresh['passage_id'])['plate'], 'SAME123')
        with self.assertRaises(archives.ArchiveUnavailable):
            self.store.vehicle_history(fresh['passage_id'])
        with self.assertRaises(archives.ArchiveUnavailable):
            self.store.detail(cold['passage_id'])

    def test_live_previous_visit_count_uses_catalogue_for_long_window_without_cold_file_io(self):
        self.directory('Yes')
        self.capture('UNLISTED1', age=100)
        self.move()
        fresh = self.capture('UNLISTED1', age=0)
        self.store.set_unregistered_history_days(180)
        path = self.quarter_file()
        path.rename(path.with_suffix('.offline'))
        rows, total, _ = self.store.passage_page('', '', 1, 50)
        self.assertEqual((total, rows[0]['id']), (1, fresh['passage_id']))
        self.assertEqual((rows[0]['unregistered_passes'], rows[0]['history_unknown']), (1, 0))
        self.store.save_ignored_entry('UNLISTED1', 'Synthetic noise', True)
        self.assertEqual(self.store.passage_page('', '', 1, 50)[1], 0)
        self.store.save_blacklist_entry('UNLISTED1', 'Synthetic priority', True)
        self.assertEqual(self.store.passage_page('', '', 1, 50)[0][0]['unregistered_passes'], 1)
        with self.assertRaises(archives.ArchiveUnavailable):
            self.store.passage_page('', '', 1, 50, include_archives=True)


if __name__ == '__main__':
    unittest.main()
