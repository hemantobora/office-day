from datetime import date, timedelta
import plistlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from attendance_app.core import (DEFAULTS, Store, editable_start, holiday_name,
                                 load_settings, retention_start, save_settings,
                                 validate_settings, working_day)
from attendance_app.scheduling import make_plist


class AttendanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.today = date(2026, 10, 2)
        self.store = Store(Path(self.directory.name), self.today)
        self.settings = DEFAULTS.copy()

    def test_edit_window_includes_current_week_and_four_previous(self):
        self.assertEqual(editable_start(self.today), date(2026, 8, 31))
        self.store.set(date(2026, 8, 31), 'office', self.settings, self.today)
        self.store.set(date(2026, 9, 28), 'office', self.settings, self.today)
        for day in [date(2026, 8, 28), date(2026, 10, 5)]:
            with self.assertRaises(ValueError):
                self.store.set(day, 'office', self.settings, self.today)

    def test_observed_holiday_and_year_boundary(self):
        self.assertIn('Independence', holiday_name(date(2026, 7, 3)))
        self.assertIn('New Year', holiday_name(date(2021, 12, 31)))
        self.assertFalse(working_day(date(2026, 7, 3), self.settings))

    def test_holiday_and_weekend_rejected_for_all_statuses(self):
        for day in [date(2026, 9, 7), date(2026, 9, 26)]:
            for status in ('office', 'not_in_office', 'leave'):
                with self.assertRaises(ValueError):
                    self.store.set(day, status, self.settings, self.today)

    def test_unique_day_update_and_delete(self):
        self.store.set(self.today, 'office', self.settings, self.today)
        self.store.set(self.today, 'not_in_office', self.settings, self.today)
        self.assertEqual(self.store.status(self.today), 'not_in_office')
        self.assertEqual(len(self.store.records(self.today, self.today)), 1)
        self.store.set(self.today, 'unrecorded', self.settings, self.today)
        self.assertIsNone(self.store.status(self.today))

    def test_full_week_and_missing_days_count_zero(self):
        start, end = date(2026, 9, 21), date(2026, 9, 25)
        self.store.set(start, 'office', self.settings, self.today)
        report = self.store.report(start, end, self.settings, self.today)
        self.assertEqual(report['working_days'], 5)
        self.assertEqual(report['average'], 1)
        for n in range(1, 5):
            self.store.set(start + timedelta(days=n), 'office', self.settings, self.today)
        self.assertEqual(self.store.report(start, end, self.settings, self.today)['average'], 5)

    def test_holiday_week_denominator(self):
        self.store.set(date(2026, 9, 8), 'office', self.settings, self.today)
        report = self.store.report(date(2026, 9, 7), date(2026, 9, 11), self.settings, self.today)
        self.assertEqual(report['working_days'], 4)
        self.assertEqual(report['average'], 1.25)

    def test_leave_policy_recalculates_without_changing_records(self):
        start, end = date(2026, 9, 21), date(2026, 9, 25)
        for n in range(3):
            self.store.set(start + timedelta(days=n), 'office', self.settings, self.today)
        self.store.set(end, 'leave', self.settings, self.today)
        self.assertEqual(self.store.report(start, end, self.settings, self.today)['average'], 3)
        alternate = {**self.settings, '_leave_counts_as_working_day': False}
        self.assertEqual(self.store.report(start, end, alternate, self.today)['average'], 3.75)
        self.assertEqual(self.store.status(end), 'leave')

    def test_no_data_vs_explicit_zero(self):
        initial = self.store.report(self.today, self.today, self.settings, self.today)
        self.assertFalse(initial['has_data'])
        self.store.set(self.today, 'not_in_office', self.settings, self.today)
        result = self.store.report(self.today, self.today, self.settings, self.today)
        self.assertTrue(result['has_data'])
        self.assertEqual(result['average'], 0)

    def test_zero_denominator(self):
        alternate = {**self.settings, '_leave_counts_as_working_day': False}
        self.store.set(self.today, 'leave', self.settings, self.today)
        report = self.store.report(self.today, self.today, alternate, self.today)
        self.assertTrue(report['has_data'])
        self.assertIsNone(report['average'])

    def test_retention_rollover(self):
        self.assertEqual(retention_start(self.today), date(2026, 1, 1))
        with self.store.connection() as db:
            db.executemany('INSERT INTO attendance VALUES (?,?)',
                           [('2026-01-02', 'office'), ('2026-04-01', 'office')])
        self.store.prune(date(2027, 1, 1))
        self.assertIsNone(self.store.status(date(2026, 1, 2)))
        self.assertEqual(self.store.status(date(2026, 4, 1)), 'office')
        with self.assertRaises(ValueError):
            self.store.report(date(2025, 1, 1), date(2025, 3, 31), self.settings, self.today)

    def test_current_periods_stop_today_and_last_quarter_full(self):
        self.store.set(date(2026, 10, 1), 'office', self.settings, self.today)
        results = self.store.summaries(self.settings, self.today)
        self.assertEqual(results['Current month']['working_days'], 2)
        self.assertEqual(results['Current month']['average'], 2.5)
        self.assertEqual(results['YTD']['start'], '2026-01-01')
        self.assertEqual(results['YTD']['end'], '2026-10-02')
        self.assertEqual(results['Last quarter']['start'], '2026-07-01')
        self.assertEqual(results['Last quarter']['end'], '2026-09-30')

    def test_quarter_uses_totals_not_monthly_average(self):
        self.store.set(date(2026, 9, 1), 'office', self.settings, self.today)
        result = self.store.report(date(2026, 7, 1), date(2026, 9, 30), self.settings, self.today)
        self.assertEqual(result['working_days'], 64)
        self.assertAlmostEqual(result['average'], 5 / 64)

    def test_settings_roundtrip_and_validation(self):
        directory = Path(self.directory.name)
        save_settings(self.settings, directory)
        self.assertEqual(load_settings(directory), self.settings)
        for change in [{'reminder_times': ['25:00']}, {'working_weekdays': [7]},
                       {'_leave_counts_as_working_day': 'true'}, {'reminder_times': []}]:
            with self.assertRaises(ValueError):
                validate_settings({**self.settings, **change})

    def test_launchagent_has_calendar_times_without_resident_process(self):
        config = make_plist(self.settings, '/a path/.venv/bin/python')
        config = plistlib.loads(plistlib.dumps(config))
        self.assertEqual(len(config['StartCalendarInterval']), 15)
        self.assertEqual(config['StartCalendarInterval'][0]['Weekday'], 1)
        self.assertEqual(config['ProgramArguments'][0], '/a path/.venv/bin/python')
        self.assertNotIn('KeepAlive', config)
        self.assertNotIn('RunAtLoad', config)

    def test_sqlite_has_only_one_two_column_table(self):
        with self.store.connection() as db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            columns = db.execute('PRAGMA table_info(attendance)').fetchall()
        self.assertEqual(tables, [('attendance',)])
        self.assertEqual([row[1] for row in columns], ['date', 'status'])


if __name__ == '__main__':
    unittest.main()
