"""One SQLite table; all dates follow the Mac's local calendar."""
from contextlib import contextmanager
from datetime import date, timedelta
from functools import lru_cache
import json
from pathlib import Path
import sqlite3

import holidays

DATA = Path.home() / 'Library' / 'Application Support' / 'Attendance'
DEFAULTS = {
    'working_weekdays': [0, 1, 2, 3, 4],
    'reminder_times': ['09:30', '13:00', '16:30'],
    '_leave_counts_as_working_day': True,
}
STATUSES = ('office', 'not_in_office', 'leave')


def validate_settings(settings):
    days = settings['working_weekdays']
    if not isinstance(days, list) or not days or any(type(d) is not int or d not in range(7) for d in days):
        raise ValueError('Working weekdays must be numbers 0 (Monday) through 6 (Sunday).')
    times = settings['reminder_times']
    if not isinstance(times, list) or not times:
        raise ValueError('Choose at least one reminder time.')
    for time in times:
        parts = time.split(':') if isinstance(time, str) else []
        if len(parts) != 2 or any(len(p) != 2 or not p.isdigit() for p in parts):
            raise ValueError('Reminder times must use HH:MM.')
        hour, minute = map(int, parts)
        if hour not in range(24) or minute not in range(60):
            raise ValueError('Reminder time is outside the clock range.')
    if type(settings['_leave_counts_as_working_day']) is not bool:
        raise ValueError('Hidden leave policy must be true or false.')
    return settings


def load_settings(directory=DATA):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / 'settings.json'
    if not path.exists():
        save_settings(DEFAULTS.copy(), directory)
    return validate_settings({**DEFAULTS, **json.loads(path.read_text())})


def save_settings(settings, directory=DATA):
    validate_settings(settings)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / 'settings.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(settings, indent=2) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def quarter_start(day):
    return date(day.year, ((day.month - 1) // 3) * 3 + 1, 1)


def shift_quarter(start, count):
    index = start.year * 12 + start.month - 1 + count * 3
    return date(index // 12, index % 12 + 1, 1)


def retention_start(today):
    return shift_quarter(quarter_start(today), -4)


def editable_start(today):
    return retention_start(today)


@lru_cache(maxsize=8)
def federal_holidays(year):
    # Adjacent years include Dec 31 observed for next year's Jan 1.
    return holidays.US(years=[year - 1, year, year + 1], observed=True,
                       categories=holidays.PUBLIC)


def holiday_name(day):
    return federal_holidays(day.year).get(day)


def working_day(day, settings):
    return day.weekday() in settings['working_weekdays'] and not holiday_name(day)


def days_between(start, end):
    for offset in range(max(0, (end - start).days + 1)):
        yield start + timedelta(days=offset)


class Store:
    def __init__(self, directory=DATA, today=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'attendance.sqlite3'
        with self.connection() as connection:
            connection.execute('''CREATE TABLE IF NOT EXISTS attendance (
                date TEXT PRIMARY KEY NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('office','not_in_office','leave')),
                updated_on TEXT
            )''')
            columns = {row[1] for row in connection.execute('PRAGMA table_info(attendance)')}
            if 'updated_on' not in columns:
                # Old rows retain NULL: their original entry date is unknown.
                connection.execute('ALTER TABLE attendance ADD COLUMN updated_on TEXT')
        self.path.chmod(0o600)
        self.prune(today or date.today())

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def prune(self, today):
        with self.connection() as connection:
            connection.execute('DELETE FROM attendance WHERE date < ?',
                               (retention_start(today).isoformat(),))

    def records(self, start, end):
        with self.connection() as connection:
            rows = connection.execute('SELECT date, status FROM attendance WHERE date BETWEEN ? AND ? ORDER BY date',
                                      (start.isoformat(), end.isoformat())).fetchall()
        return {date.fromisoformat(day): status for day, status in rows}

    def status(self, day):
        return self.records(day, day).get(day)

    def record_details(self, start, end):
        """UI metadata; records() continues returning plain statuses for reports."""
        with self.connection() as connection:
            rows = connection.execute(
                'SELECT date, status, updated_on FROM attendance WHERE date BETWEEN ? AND ? ORDER BY date',
                (start.isoformat(), end.isoformat()),
            ).fetchall()
        return {
            date.fromisoformat(day): {
                'status': status,
                'updated_on': date.fromisoformat(updated) if updated else None,
            }
            for day, status, updated in rows
        }

    def set(self, day, status, settings, today=None):
        self.set_many([day], status, settings, today)

    def set_many(self, days, status, settings, today=None):
        today = today or date.today()
        days = sorted(set(days))

        if not days:
            raise ValueError('Select at least one day.')

        if status not in (*STATUSES, 'unrecorded'):
            raise ValueError('Unknown attendance status.')

        # Validate the whole batch before writing anything.
        for day in days:
            if not editable_start(today) <= day <= today:
                raise ValueError(
                    f'{day} is outside the allowed editing window.'
                )
            if not working_day(day, settings):
                raise ValueError(
                    f'{day} is a holiday or nonworking day.'
                )

        # One transaction: all dates succeed or none do.
        with self.connection() as connection:
            if status == 'unrecorded':
                connection.executemany(
                    'DELETE FROM attendance WHERE date = ?',
                    [(day.isoformat(),) for day in days],
                )
            else:
                connection.executemany(
                    '''
                    INSERT INTO attendance(date, status, updated_on) VALUES (?, ?, ?)
                    ON CONFLICT(date)
                    DO UPDATE SET status = excluded.status,
                                  updated_on = excluded.updated_on
                    WHERE attendance.status != excluded.status
                       OR attendance.updated_on IS NULL
                    ''',
                    [(day.isoformat(), status, today.isoformat()) for day in days],
                )                

    def report(self, start, end, settings, today=None):
        today = today or date.today()
        attendance_end = min(end, today)
        if start < retention_start(today):
            raise ValueError('This period is outside the retained five quarters.')
        records = self.records(start, attendance_end)
        eligible = [day for day in days_between(start, end) if working_day(day, settings)]
        if not settings['_leave_counts_as_working_day']:
            eligible = [day for day in eligible if records.get(day) != 'leave']
        office = sum(records.get(day) == 'office' for day in eligible)
        denominator = len(eligible)
        return {
            'start': start.isoformat(), 'end': end.isoformat(),
            'has_data': any(working_day(day, settings) for day in records),
            'office_days': office, 'working_days': denominator,
            'average': 5 * office / denominator if denominator else None,
        }

    def summaries(self, settings, today=None):
        today = today or date.today()

        month_start = today.replace(day=1)
        next_month = (
            date(today.year + 1, 1, 1)
            if today.month == 12
            else date(today.year, today.month + 1, 1)
        )

        current_quarter = quarter_start(today)
        previous_quarter = shift_quarter(current_quarter, -1)

        periods = {
            'Current month': (
                month_start,
                next_month - timedelta(days=1),
            ),
            'Current quarter': (
                current_quarter,
                shift_quarter(current_quarter, 1) - timedelta(days=1),
            ),
            'Year progress': (
                date(today.year, 1, 1),
                date(today.year, 12, 31),
            ),
            'Last quarter': (
                previous_quarter,
                current_quarter - timedelta(days=1),
            ),
        }

        return {
            name: self.report(start, end, settings, today)
            for name, (start, end) in periods.items()
        }
