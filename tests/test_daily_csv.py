"""Scheduled CSV compatibility, explicit timestamps and ignored-row opt-in."""
import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from platelog.daily_csv import (DEFAULT_SCHEDULE, HEADERS, export_due_report, report_schedule,
                                report_warning, save_report_schedule, write_report)

ZONE = ZoneInfo('Australia/Sydney')


class ReportStore:
    def __init__(self, folder, rows=()):
        self.database = folder / 'synthetic.sqlite3'
        self.settings = {}
        self.rows = list(rows)
        self.calls = []

    def setting(self, name):
        return self.settings.get(name)

    def set_setting(self, name, value, activity):
        self.settings[name] = value

    def report_passages(self, start_ms, end_ms, *, include_ignored=False):
        self.calls.append((start_ms, end_ms, include_ignored))
        yield from self.rows


def report_row():
    return {'plate': 'DEMO01', 'capture_ms': int(datetime(2026, 10, 4, 1, 59, 59, 987000, tzinfo=ZONE).timestamp() * 1000),
            'server_received_ms': int(datetime(2026, 10, 4, 3, 0, 1, 654000, tzinfo=ZONE).timestamp() * 1000),
            'camera': 'entry', 'direction': 'in', 'make': 'Example', 'model': 'Demo', 'colour': 'Blue',
            'packets': 2, 'images': 1, 'id': 'synthetic-passage', 'site_status': 'registered',
            'site_status_at_read': 'unregistered', 'cardholder_name': '=Synthetic Name', 'psf_number': '00123',
            'ignored': False, 'ignored_reason': ''}


class DailyCSVTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.store = ReportStore(self.folder, [report_row()])
        self.start = datetime(2026, 10, 4, tzinfo=ZONE)
        self.end = datetime(2026, 10, 5, tzinfo=ZONE)

    def read(self, target):
        with target.open(encoding='utf-8', newline='') as stream:
            return list(csv.DictReader(stream))

    def test_old_schedule_defaults_to_excluding_ignored_and_keeps_saved_values(self):
        self.assertFalse(report_schedule(self.store)['include_ignored'])
        self.store.settings['daily_csv_schedule'] = json.dumps({'enabled': True, 'run_time': '01:10', 'folder': str(self.folder)})
        saved = report_schedule(self.store)
        self.assertEqual((saved['run_time'], saved['include_ignored']), ('01:10', False))
        self.assertFalse(DEFAULT_SCHEDULE['enabled'])
        self.store.settings['daily_csv_schedule'] = json.dumps({**saved, 'include_ignored': True})
        self.assertTrue(report_schedule(self.store)['include_ignored'])

    def test_explicit_capture_and_receipt_seconds_keep_each_dst_offset_and_other_columns(self):
        target = self.folder / 'report.csv'
        self.assertEqual(write_report(self.store, target, self.start, self.end), 1)
        rows = self.read(target)
        self.assertEqual(tuple(rows[0]), HEADERS)
        row = rows[0]
        self.assertEqual(row['Device capture time'], '2026-10-04T01:59:59+10:00')
        self.assertEqual(row['Server received time'], '2026-10-04T03:00:01+11:00')
        self.assertEqual((row['Plate'], row['Camera'], row['Event count'], row['Photo count']), ('DEMO01', 'entry', '2', '1'))
        self.assertEqual((row['Site status'], row['Status at read']), ('Site Registered', 'Site Unregistered'))
        self.assertEqual((row['Name'], row['PSF #']), ("'=Synthetic Name", '00123'))
        self.assertEqual((row['Ignored'], row['Ignore reason']), ('No', ''))
        self.assertEqual(row['View'], 'Unknown')
        self.assertEqual(self.store.calls, [(int(self.start.timestamp() * 1000), int(self.end.timestamp() * 1000), False)])

    def test_manual_writer_passes_explicit_ignored_opt_in_to_store(self):
        self.store.rows[0].update(ignored=True, ignored_reason='=Synthetic ignore reason')
        target = self.folder / 'including.csv'
        write_report(self.store, target, self.start, self.end, include_ignored=True)
        self.assertTrue(self.store.calls[-1][2])
        row = self.read(target)[0]
        self.assertEqual((row['Ignored'], row['Ignore reason']), ('Yes', "'=Synthetic ignore reason"))

    def test_view_is_appended_and_title_cased_without_changing_existing_column_positions(self):
        self.store.rows = [{**report_row(), 'plate': f'DEMO{index}', 'vehicle_view': value}
                           for index, value in enumerate(('front', 'rear', 'unknown'))]
        target = self.folder / 'views.csv'
        self.assertEqual(write_report(self.store, target, self.start, self.end), 3)
        with target.open(encoding='utf-8', newline='') as stream:
            values = list(csv.reader(stream))
        self.assertEqual(values[0][-1], 'View')
        self.assertEqual(values[0].index('Direction'), 4)
        self.assertEqual(values[0][-2], 'Ignore reason')
        self.assertTrue(all(len(row) == len(HEADERS) for row in values))
        self.assertEqual([row['View'] for row in self.read(target)], ['Front', 'Rear', 'Unknown'])

    def test_added_view_text_uses_existing_csv_formula_protection(self):
        self.store.rows[0]['vehicle_view'] = '=SYNTHETIC_VIEW()'
        target = self.folder / 'formula.csv'
        write_report(self.store, target, self.start, self.end)
        self.assertEqual(self.read(target)[0]['View'], "'=Synthetic_View()")

    def test_scheduled_opt_in_and_previous_calendar_day_work_across_dst(self):
        for include in (False, True):
            with self.subTest(include_ignored=include):
                self.store.settings = {'daily_csv_schedule': json.dumps({
                    'enabled': True, 'run_time': '00:05', 'folder': str(self.folder), 'include_ignored': include})}
                with patch('platelog.daily_csv.write_report', return_value=2) as write, patch('platelog.daily_csv.record_event'):
                    export_due_report(self.store, ZONE, datetime(2026, 10, 5, 0, 6, tzinfo=ZONE))
                write.assert_called_once_with(self.store, self.folder / 'platelog-2026-10-04.csv', self.start, self.end, include_ignored=include)
                self.assertEqual(int(self.end.timestamp() - self.start.timestamp()), 23 * 3600)
                self.assertEqual(json.loads(self.store.settings['daily_csv_status'])['result'], 'written')

    def test_existing_report_is_retained_and_temporary_file_is_removed(self):
        target = self.folder / 'existing.csv'
        target.write_text('Existing approved report', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            write_report(self.store, target, self.start, self.end)
        self.assertEqual(target.read_text(), 'Existing approved report')
        self.assertEqual(list(self.folder.glob('.platelog-*.tmp')), [])

    def test_empty_report_still_has_all_headers(self):
        self.store.rows = []
        target = self.folder / 'empty.csv'
        self.assertEqual(write_report(self.store, target, self.start, self.end), 0)
        with target.open(encoding='utf-8', newline='') as stream:
            self.assertEqual(next(csv.reader(stream)), list(HEADERS))

    def test_warnings_track_overdue_reports_and_clear_after_catchup(self):
        first = datetime(2026, 10, 5, 0, 5, tzinfo=ZONE)
        save_report_schedule(self.store, enabled=True, run_time="00:05", folder=str(self.folder),
                             include_ignored=False, now=first - timedelta(minutes=2))
        schedule = report_schedule(self.store)
        self.assertIsNone(report_warning(schedule, {}, ZONE, first - timedelta(seconds=1)))
        self.assertIsNone(report_warning(schedule, {}, ZONE, first + timedelta(minutes=2)))
        export_due_report(self.store, ZONE, first)
        resumed = first + timedelta(days=3, minutes=20)

        def warning():
            status = json.loads(self.store.settings["daily_csv_status"])
            return report_warning(schedule, status, ZONE, resumed)

        self.assertIn("overdue from 2026-10-05", warning())
        for expected in ("2026-10-05", "2026-10-06", "2026-10-07"):
            export_due_report(self.store, ZONE, resumed)
            self.assertTrue((self.folder / f"platelog-{expected}.csv").is_file())
        self.assertIsNone(warning())
        self.assertEqual(len(self.store.calls), 4)
        for (_, previous_end, _), (next_start, _, _) in zip(self.store.calls, self.store.calls[1:]):
            self.assertEqual(previous_end, next_start)

    def test_long_outage_limits_backfill_and_keeps_warning_for_missed_dates(self):
        first = datetime(2026, 10, 5, 1, 10, tzinfo=ZONE)
        save_report_schedule(self.store, enabled=True, run_time="01:10", folder=str(self.folder),
                             include_ignored=False, now=first - timedelta(minutes=2))
        resumed = first + timedelta(days=40)
        for _ in range(9):
            export_due_report(self.store, ZONE, resumed)
        self.assertEqual(len(list(self.folder.glob("platelog-*.csv"))), 7)
        status = json.loads(self.store.settings["daily_csv_status"])
        warning = report_warning(report_schedule(self.store), status, ZONE, resumed)
        self.assertIn("may be missing from 2026-10-04", warning)

    def test_malformed_existing_report_is_kept_and_flags_failure(self):
        current = datetime(2026, 10, 5, 1, 20, tzinfo=ZONE)
        save_report_schedule(self.store, enabled=True, run_time="01:10", folder=str(self.folder),
                             include_ignored=False, now=current - timedelta(minutes=20))
        path = self.folder / "platelog-2026-10-04.csv"
        path.write_bytes(b"External file,leave it alone\n")
        export_due_report(self.store, ZONE, current)
        status = json.loads(self.store.settings["daily_csv_status"])
        self.assertEqual(status["result"], "error")
        self.assertIn("expected headers", status["message"])
        self.assertIn("failed", report_warning(report_schedule(self.store), status, ZONE, current))
        self.assertEqual(path.read_bytes(), b"External file,leave it alone\n")
        self.assertEqual(self.store.calls, [])

    def test_real_store_report_excludes_ignored_by_default_and_exports_both_times(self):
        from platelog.axis import parse_event
        from platelog.simulator import payload
        from platelog.store import Store
        store = Store(self.folder / 'actual-store')
        store.save_ignored_entry('IGNORE1', 'Synthetic signwriting', True)
        capture_ms = int(self.start.timestamp() * 1000) + 30_789
        received_ms = capture_ms + 60_654
        for counter, plate in enumerate(('VISIBLE1', 'IGNORE1'), 1):
            event = parse_event('application/json', json.dumps(payload(capture_ms, counter, plate, 'new')).encode())
            with patch('platelog.store.time.time_ns', return_value=received_ms * 1_000_000):
                store.save('entry', event)
        for include, expected in ((False, 1), (True, 2)):
            target = self.folder / f'real-{include}.csv'
            self.assertEqual(write_report(store, target, self.start, self.end, include_ignored=include), expected)
            records = self.read(target)
            for row in records:
                self.assertEqual(row['Device capture time'], '2026-10-04T00:00:30+10:00')
                self.assertEqual(row['Server received time'], '2026-10-04T00:01:31+10:00')
            if include:
                ignored = next(row for row in records if row['Plate'] == 'IGNORE1')
                self.assertEqual((ignored['Ignored'], ignored['Ignore reason']), ('Yes', 'Synthetic signwriting'))


if __name__ == '__main__':
    unittest.main()
