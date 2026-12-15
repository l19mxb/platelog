"""Real archive work, observable progress and interrupted publication safety."""
import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from platelog import archives
from platelog.store import Store
import test_archives as fixtures

NOW, OLD, milliseconds = fixtures.NOW, fixtures.OLD, fixtures.milliseconds


class ArchiveProgressTests(unittest.TestCase):
    event = fixtures.ArchiveTests.event
    counts = fixtures.ArchiveTests.counts
    archive = fixtures.ArchiveTests.archive
    file = fixtures.ArchiveTests.file

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.store = Store(self.root)
        self.store.save_camera('entry', 'none', '', '')
        self.counter = 0

    def observed(self):
        snapshots = []
        original = archives._ArchiveProgress.report
        def report(progress, *args, **kwargs):
            original(progress, *args, **kwargs)
            snapshots.append(json.loads(json.dumps(progress.status)))
        return snapshots, patch.object(archives._ArchiveProgress, 'report', report)

    def test_hash_bytes_are_actual_read_chunks_and_preserve_digest(self):
        content = b'synthetic archive bytes\n' * 150000
        path = self.root / 'hash-input.bin'
        path.write_bytes(content)
        updates = []
        digest = archives._digest(path, progress=lambda done, total: updates.append((done, total)))
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        self.assertGreater(len(updates), 2)
        self.assertEqual(updates[-1], (len(content), len(content)))
        self.assertTrue(all(total == len(content) for _, total in updates))
        self.assertTrue(all(a[0] < b[0] for a, b in zip(updates, updates[1:])))

    def test_catalogue_progress_covers_each_verified_file_and_cached_coverage(self):
        self.event()
        self.event(milliseconds('2026-05-01T00:00:00+00:00'), 'SYNSECOND')
        self.archive()
        updates = []
        with closing(self.store.connect()) as db:
            expected = sum(Path(row[0]).stat().st_size for row in db.execute('SELECT path FROM archive_files'))
            archives.validate_catalog(db, self.root, progress=lambda *values: updates.append(values))
        self.assertEqual(updates[0], (0, expected, 0, 2))
        self.assertEqual(updates[-1], (expected, expected, 2, 2))
        self.assertTrue(any(row[2] == 1 and 0 < row[0] < expected for row in updates))
        self.assertTrue(all(0 <= row[0] <= row[1] for row in updates))

    def test_running_hash_progress_is_saved_without_audit_per_chunk(self):
        self.event()
        self.archive()
        archives._verified.pop(str(self.file()), None)
        with closing(self.store.connect()) as db:
            before = db.execute('SELECT count(*) FROM admin_audit').fetchone()[0]
        seen = []
        original = archives._digest
        ticks = iter(range(10000))
        def digest(path, *, progress=None):
            def update(done, total):
                progress(done, total)
                seen.append(archives.archive_status(self.store))
            return original(path, progress=update)
        with patch.object(archives, '_digest', side_effect=digest), patch.object(archives.time, 'monotonic', side_effect=lambda: next(ticks) * 2):
            result = self.archive()
        self.assertTrue(seen)
        self.assertTrue(all(row['result'] == 'running' for row in seen))
        self.assertTrue(any(row['progress']['unit'] == 'bytes' and row['progress']['completed'] == self.file().stat().st_size for row in seen))
        self.assertEqual(result['progress'], dict(phase='complete', label=result['message'], completed=1, total=1, unit='steps'))
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM admin_audit').fetchone()[0] - before, 2)

    def test_same_phase_writes_are_throttled_but_phase_changes_are_immediate(self):
        status = {'result': 'running', 'progress': {'phase': 'preparing'}}
        self.store.set_setting('archive_status', json.dumps(status), 'Synthetic initial status')
        with closing(self.store.connect()) as db:
            before = db.execute('SELECT count(*) FROM admin_audit').fetchone()[0]
        clock = [0]
        with patch.object(archives.time, 'monotonic', side_effect=lambda: clock[0]):
            progress = archives._ArchiveProgress(self.store, status)
            progress.report('verifying', 'Verifying archived files.', 0, 10, 'bytes')
            clock[0] = .2
            progress.report('verifying', 'Verifying archived files.', 3, 10, 'bytes')
            self.assertEqual(archives.archive_status(self.store)['progress']['completed'], 0)
            clock[0] = 1.1
            progress.report('verifying', 'Verifying archived files.', 5, 10, 'bytes')
            self.assertEqual(archives.archive_status(self.store)['progress']['completed'], 5)
            progress.report('archiving', 'Archiving older passages.', 0, 2, 'passages')
            self.assertEqual(archives.archive_status(self.store)['progress']['phase'], 'archiving')
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM admin_audit').fetchone()[0], before)

    def test_partial_failure_reports_only_committed_passages_and_can_resume(self):
        self.event()
        self.event(OLD + 1000, 'SYNSECOND')
        calls = [0]
        def fail_second(path):
            calls[0] += 1
            if calls[0] == 2:
                raise OSError('Synthetic interruption after raw copy')
        with patch.object(archives, 'BATCH_SIZE', 1), patch.object(archives, '_after_raw_commit', side_effect=fail_second):
            result = archives.archive_now(self.store, now_ms=NOW)
        self.assertEqual(result['result'], 'error')
        self.assertEqual(result['passages'], 1)
        self.assertEqual((result['progress']['phase'], result['progress']['failed_phase'], result['progress']['completed'], result['progress']['total']),
                         ('error', 'archiving', 1, 2))
        self.assertEqual(self.counts(), (1, 1, 0, 1, 1, 0))
        seen, capture = self.observed()
        with capture:
            recovered = self.archive()
        self.assertEqual(recovered['passages'], 1)
        self.assertEqual(self.counts(), (0, 0, 0, 2, 2, 0))
        self.assertTrue(any(row['progress']['phase'] == 'recovering' for row in seen))
        self.assertTrue(any(row['progress']['phase'] == 'verifying' and row['progress']['unit'] == 'bytes' for row in seen))

    def test_late_eligible_arrival_updates_total_without_repeating_a_passage(self):
        self.event()
        added = [False]
        def add_late(path):
            if not added[0]:
                added[0] = True
                self.event(OLD + 1000, 'SYNSECOND')
        seen, capture = self.observed()
        with capture, patch.object(archives, '_after_raw_commit', side_effect=add_late):
            result = self.archive()
        self.assertEqual(result['passages'], 2)
        self.assertEqual(self.counts(), (0, 0, 0, 2, 2, 0))
        self.assertTrue(any(row['progress']['phase'] == 'archiving' and row['progress']['completed'] == 1 and row['progress']['total'] == 2 for row in seen))

    def test_empty_run_completes_one_job_without_inventing_passage_work(self):
        result = self.archive()
        self.assertEqual((result['passages'], result['files']), (0, 0))
        self.assertEqual((result['progress']['phase'], result['progress']['completed'], result['progress']['total'], result['progress']['unit']),
                         ('complete', 1, 1, 'steps'))


if __name__ == '__main__':
    unittest.main()
