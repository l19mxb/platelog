import csv
import json
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from platelog.archives import archive_now
from platelog.axis import parse_event
from platelog.daily_csv import HEADERS, export_due_report
from platelog.simulator import payload
from platelog.store import Store


class ArchiveCSVTests(unittest.TestCase):
    def test_unavailable_archive_records_error_without_partial_report_then_retry_recovers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / 'data')
            captured = datetime(2029, 1, 15, 12, tzinfo=timezone.utc)
            now = datetime(2030, 1, 15, 12, tzinfo=timezone.utc)
            event = parse_event('application/json', json.dumps(payload(int(captured.timestamp()*1000), 1, 'CSVARCH1', 'new')).encode())
            store.save('entry', event)
            self.assertEqual(archive_now(store, now_ms=int(now.timestamp()*1000))['result'], 'written')
            with closing(store.connect()) as db:
                archive = Path(db.execute('SELECT path FROM archive_files').fetchone()[0])
            unavailable = archive.with_suffix('.unavailable')
            archive.rename(unavailable)
            reports = root / 'reports'
            reports.mkdir()
            store.set_setting('daily_csv_schedule', json.dumps({'enabled': True, 'run_time': '00:05',
                'folder': str(reports), 'include_ignored': False}), 'Synthetic report schedule')
            due = captured + timedelta(days=1)
            target = reports / 'platelog-2029-01-15.csv'
            export_due_report(store, timezone.utc, now=due)
            self.assertFalse(target.exists())
            self.assertEqual(list(reports.iterdir()), [])
            self.assertEqual(json.loads(store.setting('daily_csv_status'))['result'], 'error')
            unavailable.rename(archive)
            export_due_report(store, timezone.utc, now=due)
            self.assertEqual(json.loads(store.setting('daily_csv_status'))['result'], 'written')
            with target.open(encoding='utf-8', newline='') as stream:
                reader = csv.reader(stream)
                self.assertEqual(next(reader), list(HEADERS))
                self.assertEqual(len(list(reader)), 1)
