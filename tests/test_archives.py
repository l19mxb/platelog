"""Archive copies, interruption recovery and offline retention guarantees."""

import base64
import json
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog import archives
from platelog.axis import parse_event
from platelog.simulator import payload
from platelog.store import Store


def milliseconds(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


NOW = milliseconds('2026-12-10T04:00:00+00:00')
OLD = milliseconds('2026-02-01T12:00:00+00:00')


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'none', '', '')
        self.counter = 0

    def event(self, at=OLD, plate='SYN001', *, track=None, state='new', image=False, received=None):
        self.counter += 1
        body = payload(at, self.counter, plate, state)
        body['carID'] = track or str(self.counter)
        body['vehicle_info'] = {'make': 'Synthetic', 'model': 'Test', 'color': 'GREY'}
        if image:
            jpeg = (Path(__file__).parents[1] / 'platelog/fixtures/entry.jpg').read_bytes()
            body['ImageArray'] = [{'BinaryImage': base64.b64encode(jpeg).decode()}]
        event = parse_event('application/json', json.dumps(body).encode())
        with patch('platelog.store.time.time_ns', return_value=(at if received is None else received) * 1_000_000):
            return self.store.save('entry', event), event

    def counts(self):
        with closing(self.store.connect()) as db:
            return tuple(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                         for table in ('passages', 'packets', 'images', 'archive_passages', 'archive_packets', 'archive_images'))

    def archive(self):
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'written', result)
        return result

    def file(self, quarter='2026-Q1'):
        with closing(self.store.connect()) as db:
            return Path(db.execute('SELECT path FROM archive_files WHERE quarter=?', (quarter,)).fetchone()[0])

    def test_defaults_and_exact_raw_evidence_original_rowids_and_photo_references(self):
        self.assertEqual(archives.archive_schedule(self.store), archives.DEFAULT_SCHEDULE)
        saved, _ = self.event(image=True)
        self.event(OLD + 250, 'SYN002', track='1', state='update', received=OLD - 500)
        with closing(self.store.connect()) as db:
            original = {table: [tuple(row) for row in db.execute(f'SELECT rowid,* FROM {table} ORDER BY rowid')]
                        for table in ('passages', 'packets')}
            image_id = db.execute('SELECT id FROM images').fetchone()[0]
        result = self.archive()
        self.assertEqual((result['passages'], result['packets'], result['photos']), (1, 2, 1))
        self.assertEqual(self.counts(), (0, 0, 0, 1, 2, 1))
        with closing(sqlite3.connect(self.file())) as raw:
            for table, expected in original.items():
                columns = [row[1] for row in raw.execute(f'PRAGMA table_info({table})') if row[1] != '_source_rowid']
                actual = list(raw.execute(f'SELECT rowid,{archives._quoted(columns)} FROM {table} ORDER BY rowid'))
                self.assertEqual(actual, expected)
        with archives.read_connection(self.store) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM packets').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT received_ms FROM packets ORDER BY rowid LIMIT 1').fetchone()[0], OLD)
            self.assertIn(image_id, archives.referenced_images(db))
            self.assertEqual(len(archives.validate_catalog(db, self.root)), 1)
        detail = self.store.detail(saved['passage_id'])
        self.assertEqual((detail['plate'], detail['make'], detail['images']), ('SYN002', 'Synthetic', 1))
        self.assertIsNotNone(self.store.image_path(image_id))

    def test_exact_replay_is_deduplicated_and_arrival_ids_never_reused(self):
        saved, event = self.event()
        with closing(self.store.connect()) as db:
            passage_rowid = db.execute('SELECT max(rowid) FROM passages').fetchone()[0]
            packet_rowid = db.execute('SELECT max(rowid) FROM packets').fetchone()[0]
        self.archive()
        self.assertEqual(self.store.save('entry', event), {**saved, 'duplicate': True})
        self.event(NOW, 'CURRENT')
        with closing(self.store.connect()) as db:
            self.assertGreater(db.execute('SELECT rowid FROM passages').fetchone()[0], passage_rowid)
            self.assertGreater(db.execute('SELECT rowid FROM packets').fetchone()[0], packet_rowid)
        self.assertEqual(self.counts()[:2], (1, 1))

    def test_first_copy_crash_and_existing_quarter_append_crash_resume_without_duplicates(self):
        self.event()
        with patch.object(archives, '_after_raw_commit', side_effect=RuntimeError('Simulated process termination')):
            with self.assertRaises(RuntimeError):
                archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(self.counts()[:2], (1, 1))
        self.assertEqual(self.archive()['passages'], 1)
        self.event(OLD + archives.DAY_MS, 'SECOND')
        with patch.object(archives, '_after_raw_commit', side_effect=RuntimeError('Simulated process termination')):
            with self.assertRaises(RuntimeError):
                archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(self.counts(), (1, 1, 0, 1, 1, 0))
        self.assertEqual(self.archive()['passages'], 1)
        self.assertEqual(self.archive()['passages'], 0)
        self.assertEqual(self.counts(), (0, 0, 0, 2, 2, 0))
        with closing(sqlite3.connect(self.file())) as raw:
            self.assertEqual(raw.execute('SELECT count(*) FROM passages').fetchone()[0], 2)

    def test_hot_publication_failure_rolls_back_indexes_and_deletion(self):
        self.event(image=True)
        original = archives._index_batch
        def fail_after_index(db, snapshot, quarter):
            original(db, snapshot, quarter)
            raise RuntimeError('Simulated termination during catalogue transaction')
        with patch.object(archives, '_index_batch', side_effect=fail_after_index):
            with self.assertRaises(RuntimeError):
                archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(self.counts(), (1, 1, 1, 0, 0, 0))
        self.assertEqual(self.archive()['passages'], 1)

    def test_older_main_backup_cannot_replace_an_uncatalogued_newer_archive(self):
        self.event()
        backup = self.root / 'before-archive.sqlite3'
        with closing(self.store.connect()) as db, closing(sqlite3.connect(backup)) as saved:
            db.backup(saved)
        self.archive()
        evidence = self.file()
        before = evidence.read_bytes()
        with closing(sqlite3.connect(backup)) as saved, closing(self.store.connect()) as db:
            saved.backup(db)
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertIn('without matching recovery intent', result['message'])
        self.assertEqual(evidence.read_bytes(), before)
        self.assertEqual(self.counts(), (1, 1, 0, 0, 0, 0))

    def test_pending_older_main_backup_cannot_silently_lose_newer_ocr_packets(self):
        self.event(track='same')
        with patch.object(archives, '_after_raw_commit', side_effect=RuntimeError('Simulated process termination')):
            with self.assertRaises(RuntimeError):
                archives.archive_now(self.store, now_ms=NOW)
        backup = self.root / 'pending-older-main.sqlite3'
        with closing(self.store.connect()) as db, closing(sqlite3.connect(backup)) as saved:
            db.backup(saved)
        # A legitimate concurrent correction adds a packet while all originals
        # remain hot, then successfully resumes and publishes the complete track.
        self.event(OLD + 250, 'CORRECTED', track='same', state='update')
        self.archive()
        evidence = self.file()
        before = evidence.read_bytes()
        with closing(sqlite3.connect(backup)) as saved, closing(self.store.connect()) as db:
            saved.backup(db)
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertIn('different event identities', result['message'])
        self.assertEqual(evidence.read_bytes(), before)
        self.assertEqual(self.counts(), (1, 1, 0, 0, 0, 0))

    def test_verification_failure_keeps_all_hot_data_and_can_retry(self):
        self.event(image=True)
        with patch.object(archives, '_verify_snapshot', side_effect=archives.ArchiveUnavailable('Synthetic verification failure')):
            result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(self.counts(), (1, 1, 1, 0, 0, 0))
        self.assertEqual(self.archive()['passages'], 1)

    def test_initial_copy_failure_before_identity_commit_can_retry_without_deleting_evidence(self):
        self.event(image=True)
        with patch.object(archives, '_raw_schema', side_effect=OSError('Synthetic disk interruption')):
            result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(self.counts(), (1, 1, 1, 0, 0, 0))
        self.assertEqual(self.archive()['passages'], 1)
        self.assertEqual(self.counts(), (0, 0, 0, 1, 1, 1))

    def test_corrupt_committed_archive_and_pending_tamper_fail_closed(self):
        self.event()
        self.archive()
        self.event(OLD + archives.DAY_MS, 'SECOND')
        with patch.object(archives, '_after_raw_commit', side_effect=RuntimeError('Simulated termination')):
            with self.assertRaises(RuntimeError):
                archives.archive_now(self.store, now_ms=NOW)
        with closing(sqlite3.connect(self.file())) as raw, raw:
            raw.execute("UPDATE packets SET plate='CHANGED' WHERE plate='SYN001'")
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertIn('committed evidence', result['message'])
        self.assertEqual(self.counts()[:2], (1, 1))
        with self.assertRaises(archives.ArchiveUnavailable):
            with archives.read_connection(self.store):
                pass

    def test_original_folder_unavailable_is_not_replaced_or_silently_skipped(self):
        old_folder = self.root / 'original'
        old_folder.mkdir()
        archives.save_archive_schedule(self.store, enabled=True, live_days=90, run_time='02:00', folder=str(old_folder))
        self.event()
        self.archive()
        old_path = self.file()
        new_folder = self.root / 'new'
        new_folder.mkdir()
        archives.save_archive_schedule(self.store, enabled=True, live_days=90, run_time='02:00', folder=str(new_folder))
        self.event(OLD + archives.DAY_MS, 'SAMEQUARTER')
        self.archive()
        self.assertEqual(self.file(), old_path)
        self.assertFalse((new_folder / old_path.name).exists())
        moved = old_folder.with_name('temporarily-unavailable')
        old_folder.rename(moved)
        self.addCleanup(lambda: moved.rename(old_folder) if moved.exists() else None)
        self.event(milliseconds('2026-05-01T00:00:00+00:00'), 'NEWQUARTER')
        result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(self.counts()[:2], (1, 1))
        with self.assertRaises(archives.ArchiveUnavailable):
            with archives.read_connection(self.store):
                pass

    def test_utc_quarter_year_boundaries_and_more_than_ten_quarters(self):
        dates = ['2025-12-31T23:59:59.999+00:00', '2026-01-01T00:00:00+00:00',
                 '2026-03-31T23:59:59.999+00:00', '2026-04-01T00:00:00+00:00']
        for year in (2022, 2023, 2024):
            dates.extend(f'{year}-{month:02d}-01T00:00:00+00:00' for month in (1, 4, 7, 10))
        for number, date in enumerate(dates):
            self.event(milliseconds(date), f'SYN{number}')
        result = self.archive()
        self.assertEqual(result['passages'], len(dates))
        self.assertGreater(result['quarter_count'], 10)
        with archives.read_connection(self.store) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], len(dates))
            self.assertEqual(db.execute('PRAGMA database_list').fetchall()[0]['name'], 'main')
            self.assertEqual(len(db.execute('PRAGMA database_list').fetchall()), 2)  # main and temp; no raw attachments
        self.assertEqual(archives.quarter_for(milliseconds(dates[0])), '2025-Q4')
        self.assertEqual(archives.quarter_for(milliseconds(dates[1])), '2026-Q1')

    def test_cutoff_is_strict_and_inflight_alarm_is_held(self):
        boundary = NOW - 90 * archives.DAY_MS
        self.event(boundary, 'BOUNDARY')
        self.event(boundary - 1, 'OLDENOUGH')
        hold, _ = self.event(OLD, 'INFLIGHT')
        with closing(self.store.connect()) as db, db:
            db.execute("""INSERT INTO alarm_rules(camera,mode,plate_status,module,virtual_input,pulse_seconds,username,secret_name,revision)
                          VALUES ('entry','log','unregistered','https://axis.example.invalid',1,2,'synthetic','TEST_SECRET','r')""")
            db.execute("INSERT INTO alarm_runs(passage_id,camera,revision,due_ms,plate,result) VALUES (?,'entry','r',?,'INFLIGHT','dispatching')",
                       (hold['passage_id'], OLD))
        self.assertEqual(self.archive()['passages'], 1)
        with closing(self.store.connect()) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT history_plate_key FROM passages')}, {'boundary', 'inflight'})

    def test_photo_expiry_does_not_delete_evidence_or_resurrect_raw_image_refs(self):
        saved, _ = self.event(image=True)
        self.archive()
        self.store.set_setting('retention', json.dumps({'enabled': True, 'passage_days': 360, 'photo_days': 30}), 'Synthetic retention')
        passages, photos = self.store.apply_retention(NOW)
        self.assertEqual((passages, photos), (0, 1))
        self.assertEqual(self.counts(), (0, 0, 0, 1, 1, 0))
        with closing(sqlite3.connect(self.file())) as raw:
            self.assertEqual(raw.execute('SELECT count(*) FROM images').fetchone()[0], 1)
        detail = self.store.detail(saved['passage_id'])
        self.assertEqual((detail['images'], detail['photo_id'], detail['photo_expired']), (0, None, True))
        self.archive()
        self.assertEqual(self.store.detail(saved['passage_id'])['images'], 0)

    def test_schedule_site_time_once_per_day_error_retry_revision_and_clock_rollback(self):
        self.event()
        zone = ZoneInfo('Australia/Sydney')
        early = datetime(2026, 12, 10, 1, 59, tzinfo=zone)
        due = datetime(2026, 12, 10, 2, 0, tzinfo=zone)
        self.assertIsNone(archives.archive_due(self.store, zone, early))
        with patch.object(archives, '_probe', side_effect=archives.ArchiveUnavailable('Synthetic unavailable folder')):
            self.assertEqual(archives.archive_due(self.store, zone, due)['result'], 'error')
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(minute=4)))
        self.assertEqual(archives.archive_due(self.store, zone, due.replace(minute=5))['result'], 'written')
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(hour=23)))
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(day=9, hour=23)))
        archives.save_archive_schedule(self.store, enabled=True, live_days=90, run_time='03:00', folder='')
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(hour=2, minute=30)))
        self.assertEqual(archives.archive_due(self.store, zone, due.replace(hour=3))['result'], 'written')

    def test_local_folder_validation_unavailable_folder_and_hot_reads_do_not_take_archive_lock(self):
        for value in ('relative', r'\\server\share', r'\\?\C:\data', '../outside'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                archives.archive_folder(value, self.root / 'archives')
        with self.assertRaises(ValueError):
            archives.save_archive_schedule(self.store, enabled=True, live_days=0, run_time='02:00', folder='')
        with self.assertRaises(ValueError):
            archives.save_archive_schedule(self.store, enabled=True, live_days=90, run_time='25:00', folder='')
        self.event(NOW, 'CURRENT')
        completed = threading.Event()
        errors = []
        def hot_read():
            try:
                with archives.read_connection(self.store, include_archives=False) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 1)
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()
        with archives._lock:
            worker = threading.Thread(target=hot_read)
            worker.start()
            self.assertTrue(completed.wait(2), 'A hot-only read waited for the archive lock')
        worker.join(2)
        self.assertEqual(errors, [])

    def test_reparse_points_conflicting_source_and_orphan_catalogue_are_rejected(self):
        with patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=0o040700, st_file_attributes=0x400)):
            with self.assertRaises(archives.ArchiveUnavailable):
                archives._plain(self.root, directory=True)
        self.event()
        self.archive()
        with closing(self.store.connect()) as db, db:
            db.execute('DELETE FROM archive_files')
        with self.assertRaisesRegex(archives.ArchiveUnavailable, 'catalogue'):
            with archives.read_connection(self.store):
                pass
        # Rebuilding against another site's existing raw archive cannot adopt it.
        other = Store(self.root / 'other-site')
        destination = self.root / 'archives'
        archives.save_archive_schedule(other, enabled=True, live_days=90, run_time='02:00', folder=str(destination))
        body = payload(OLD, 1, 'OTHER', 'new')
        other.save('entry', parse_event('application/json', json.dumps(body).encode()))
        result = archives.archive_now(other, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertIn('without matching recovery intent', result['message'])
        with closing(other.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 1)

    def test_archive_read_contention_is_bounded_and_reentrant_reads_release_the_lock(self):
        completed = threading.Event()
        errors = []
        def archive_read():
            try:
                with archives.read_connection(self.store):
                    errors.append(AssertionError('The archive lock should be held by another thread'))
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()
        with patch.object(archives, 'READ_LOCK_TIMEOUT', 0.05), archives._lock:
            worker = threading.Thread(target=archive_read)
            worker.start()
            self.assertTrue(completed.wait(1), 'A contended archive read waited indefinitely')
        worker.join(1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], archives.ArchiveUnavailable)
        self.assertIn('try again shortly', str(errors[0]))
        # Same-thread nesting succeeds; both context exits release their holds.
        with archives.read_connection(self.store):
            with archives.read_connection(self.store) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 0)
        completed.clear()
        errors.clear()
        def unlocked_read():
            try:
                with archives.read_connection(self.store):
                    pass
            except Exception as error:
                errors.append(error)
            finally:
                completed.set()
        worker = threading.Thread(target=unlocked_read)
        worker.start()
        self.assertTrue(completed.wait(1), 'An exited nested read retained the archive lock')
        worker.join(1)
        self.assertEqual(errors, [])

    def test_quarter_selector_uses_same_snapshot_and_does_not_require_unrelated_files(self):
        self.event()
        second, _ = self.event(milliseconds('2026-05-01T00:00:00+00:00'), 'QUARTERTWO')
        current, _ = self.event(NOW, 'HOT')
        self.archive()
        missing = self.file()
        moved = missing.with_suffix('.unavailable')
        missing.rename(moved)
        self.addCleanup(lambda: moved.rename(missing) if moved.exists() else None)
        observed = []
        def selected_quarter(db):
            observed.append(db.in_transaction)
            return {row[0] for row in db.execute('SELECT quarter FROM main.archive_passages WHERE id=?',
                                                 (second['passage_id'],))}
        with archives.read_connection(self.store, quarter_selector=selected_quarter) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT id FROM passages')},
                             {second['passage_id'], current['passage_id']})
        self.assertEqual(observed, [True])
        with archives.read_connection(self.store, quarter_selector=lambda db: set()) as db:
            self.assertEqual([row[0] for row in db.execute('SELECT id FROM passages')], [current['passage_id']])
        with self.assertRaisesRegex(archives.ArchiveUnavailable, 'scope'):
            with archives.read_connection(self.store, quarter_selector=lambda db: ['2026-Q2']):
                pass
        with self.assertRaises(archives.ArchiveUnavailable):
            with archives.read_connection(self.store):
                pass

    def test_empty_or_date_pruned_catalogue_keeps_hot_tables_and_indexed_search_plan(self):
        current, _ = self.event(NOW, 'CURRENT')
        self.event(NOW - 1000, 'EARLIER')
        def assert_hot_plan():
            with archives.read_connection(self.store, start_ms=NOW - 500, end_ms=NOW + 1) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM sqlite_temp_schema WHERE type='view'").fetchone()[0], 0)
                query = 'SELECT id FROM passages WHERE first_ms>=? AND first_ms<? ORDER BY first_ms DESC,id DESC LIMIT 50'
                parameters = (NOW - 500, NOW + 1)
                self.assertEqual([row[0] for row in db.execute(query, parameters)], [current['passage_id']])
                plan = [row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + query, parameters)]
                self.assertTrue(any('passage_order' in step for step in plan), plan)
                self.assertFalse(any('MATERIALIZE' in step for step in plan), plan)
        assert_hot_plan()  # No archive files exist at all.
        self.event(OLD, 'COLD')
        self.archive()
        missing = self.file()
        moved = missing.with_suffix('.unavailable')
        missing.rename(moved)
        self.addCleanup(lambda: moved.rename(missing) if moved.exists() else None)
        assert_hot_plan()  # An unrelated unavailable quarter is safely pruned.
        with archives.read_connection(self.store, quarter_selector=lambda db: set()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_temp_schema WHERE type='view'").fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 2)

    def test_read_overlap_is_deduplicated_and_only_validated_quarters_are_exposed(self):
        first, _ = self.event()
        self.event(milliseconds('2026-05-01T00:00:00+00:00'), 'QUARTERTWO')
        self.archive()
        with closing(sqlite3.connect(self.file())) as raw, closing(self.store.connect()) as db, db:
            for table in ('passages', 'packets'):
                columns = [row[1] for row in raw.execute(f'PRAGMA table_info({table})') if row[1] != '_source_rowid']
                rows = raw.execute(f'SELECT rowid,{archives._quoted(columns)} FROM {table}').fetchall()
                names = ['rowid', *columns]
                db.executemany(f'INSERT INTO {table}({archives._quoted(names)}) VALUES({",".join("?" for _ in names)})', rows)
        with archives.read_connection(self.store) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM packets').fetchone()[0], 2)
        with archives.read_connection(self.store, start_ms=OLD, end_ms=OLD + 1) as db:
            # The hot overlap remains visible; only the verified Q1 cold index is used.
            self.assertEqual(db.execute('SELECT id FROM passages').fetchone()[0], first['passage_id'])
            self.assertEqual(db.execute('SELECT count(*) FROM passages').fetchone()[0], 1)

    def test_scheduled_process_crash_does_not_reuse_previous_success_status(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 10, 2, 0, tzinfo=zone)
        self.event()
        self.assertEqual(archives.archive_due(self.store, zone, due)['result'], 'written')
        self.event(OLD + archives.DAY_MS, 'SECOND')
        next_day = due.replace(day=11)
        with patch.object(archives, '_after_raw_commit', side_effect=RuntimeError('Simulated process termination')):
            with self.assertRaises(RuntimeError):
                archives.archive_due(self.store, zone, next_day)
        self.assertEqual(archives.archive_status(self.store)['result'], 'running')
        self.assertIsNone(archives.archive_due(self.store, zone, next_day.replace(minute=4)))
        self.assertEqual(archives.archive_due(self.store, zone, next_day.replace(minute=5))['result'], 'written')

    def test_scheduled_completion_survives_a_later_manual_failure_and_tracks_revision(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 10, 2, 0, tzinfo=zone)
        self.assertFalse(archives.scheduled_archive_complete(self.store, due))
        result = archives.archive_due(self.store, zone, due)
        self.assertEqual((result['result'], result['passages']), ('written', 0))
        self.assertIs(json.loads(self.store.setting('archive_last_attempt'))['completed'], True)

        with patch.object(archives, '_probe', side_effect=archives.ArchiveUnavailable('Synthetic folder failure')):
            self.assertEqual(archives.archive_now(self.store, now_ms=int(due.timestamp() * 1000))['result'], 'error')
        self.assertTrue(archives.scheduled_archive_complete(Store(self.root), due.replace(hour=3)))
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(hour=3)))

        archives.save_archive_schedule(self.store, enabled=True, live_days=90, run_time='02:00', folder='')
        self.assertFalse(archives.scheduled_archive_complete(self.store, due.replace(hour=3)))
        self.assertEqual(archives.archive_due(self.store, zone, due.replace(hour=3))['result'], 'written')
        self.assertTrue(archives.scheduled_archive_complete(self.store, due.replace(hour=3)))

    def test_legacy_claim_requires_a_matching_successful_archive_status(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 10, 2, 0, tzinfo=zone)
        at_ms = int(due.timestamp() * 1000)
        archives.archive_now(self.store, now_ms=at_ms)
        claim = {'date': due.date().isoformat(), 'revision': '', 'at_ms': at_ms}
        self.store.set_setting('archive_last_attempt', json.dumps(claim), 'Synthetic legacy archive claim')
        self.assertTrue(archives.scheduled_archive_complete(self.store, due))
        self.assertIsNone(archives.archive_due(self.store, zone, due.replace(hour=3)))

        next_day = due.replace(day=11)
        claim.update(date=next_day.date().isoformat(), at_ms=int(next_day.timestamp() * 1000))
        self.store.set_setting('archive_last_attempt', json.dumps(claim), 'Synthetic interrupted claim')
        self.assertFalse(archives.scheduled_archive_complete(self.store, next_day.replace(hour=3)))
        self.assertEqual(archives.archive_due(self.store, zone, next_day.replace(hour=3))['result'], 'written')

    def test_a_manual_success_cannot_complete_an_interrupted_scheduled_claim(self):
        zone = ZoneInfo('Australia/Sydney')
        due = datetime(2026, 12, 10, 2, 0, tzinfo=zone)
        self.assertEqual(archives.archive_due(self.store, zone, due)['result'], 'written')
        next_day = due.replace(day=11)
        with patch.object(archives, 'archive_now', side_effect=RuntimeError('Interrupted before archive started')):
            with self.assertRaises(RuntimeError):
                archives.archive_due(self.store, zone, next_day)
        self.assertEqual(archives.archive_status(self.store)['result'], 'written')
        self.assertFalse(archives.scheduled_archive_complete(self.store, next_day))
        self.assertEqual(archives.archive_now(self.store, now_ms=int(next_day.timestamp() * 1000))['result'], 'written')
        self.assertFalse(archives.scheduled_archive_complete(self.store, next_day))
        self.assertEqual(archives.archive_due(self.store, zone, next_day.replace(minute=5))['result'], 'written')
        self.assertTrue(archives.scheduled_archive_complete(self.store, next_day))


if __name__ == '__main__':
    unittest.main()
