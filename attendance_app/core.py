"""Local attendance and settings in SQLite; calendar dates follow the Mac."""
from contextlib import contextmanager
from datetime import date, timedelta
from functools import lru_cache
import csv
import json
import re
from pathlib import Path
import sqlite3

import holidays

DATA = Path.home() / 'Library' / 'Application Support' / 'Attendance'
HOLIDAY_OPTIONS = (
    ('new_year', "New Year's Day"),
    ('mlk', 'Martin Luther King Jr. Day'),
    ('washington_birthday', "Washington's Birthday / Presidents' Day"),
    ('memorial', 'Memorial Day'),
    ('juneteenth', 'Juneteenth'),
    ('independence', 'Independence Day'),
    ('labor', 'Labor Day'),
    ('columbus', 'Columbus Day'),
    ('veterans', 'Veterans Day'),
    ('thanksgiving', 'Thanksgiving Day'),
    ('christmas', 'Christmas Day'),
)
HOLIDAY_NAMES = {
    "New Year's Day": 'new_year',
    'Martin Luther King Jr. Day': 'mlk',
    "Washington's Birthday": 'washington_birthday',
    'Memorial Day': 'memorial',
    'Juneteenth National Independence Day': 'juneteenth',
    'Independence Day': 'independence',
    'Labor Day': 'labor',
    'Columbus Day': 'columbus',
    'Veterans Day': 'veterans',
    'Thanksgiving Day': 'thanksgiving',
    'Christmas Day': 'christmas',
}
DEFAULTS = {
    'working_weekdays': [0, 1, 2, 3, 4],
    'reminder_times': ['10:00', '15:00'],
    'leave_counts_as_office': False,
    'ignored_holidays': ['washington_birthday', 'columbus', 'veterans'],
    'custom_dates': {},
}
STATUSES = ('office', 'not_in_office', 'leave')


def validate_settings(settings):
    days = settings['working_weekdays']
    if not isinstance(days, list) or not days or any(type(d) is not int or d not in range(7) for d in days):
        raise ValueError('Working weekdays must be numbers 0 (Monday) through 6 (Sunday).')
    times = settings['reminder_times']
    if not isinstance(times, list) or not times:
        raise ValueError('Choose at least one reminder time.')
    normalized_times = []
    for time in times:
        if not isinstance(time, str):
            raise ValueError('Reminder times must use H:MM or HH:MM.')

        parts = time.strip().split(':')
        if (
            len(parts) != 2
            or len(parts[0]) not in (1, 2)
            or len(parts[1]) != 2
            or any(not p.isascii() or not p.isdigit() for p in parts)
        ):
            raise ValueError('Reminder times must use H:MM or HH:MM.')

        hour, minute = map(int, parts)
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError('Reminder time is outside the clock range.')

        normalized_times.append(f'{hour:02d}:{minute:02d}')
    settings['reminder_times'] = sorted(set(normalized_times))
    if type(settings['leave_counts_as_office']) is not bool:
        raise ValueError('Leave attendance credit must be true or false.')
    ignored = settings['ignored_holidays']
    known = {key for key, _ in HOLIDAY_OPTIONS}
    if not isinstance(ignored, list) or any(not isinstance(key, str) or (key not in known and not key.startswith('library:')) for key in ignored):
        raise ValueError('Ignored holidays must use the supported holiday identifiers.')
    custom = settings['custom_dates']
    if not isinstance(custom, dict):
        raise ValueError('Custom dates must be a date-to-override mapping.')
    for key, override in custom.items():
        if date.fromisoformat(key).isoformat() != key:
            raise ValueError('Custom dates must use YYYY-MM-DD.')
        if not isinstance(override, dict) or type(override.get('working')) is not bool:
            raise ValueError('Each custom date must declare whether it is a working day.')
        if not isinstance(override.get('note', ''), str):
            raise ValueError('Custom-date notes must be text.')
    return settings


def _defaults():
    return json.loads(json.dumps(DEFAULTS))


def _read_settings(connection):
    settings = _defaults()
    settings.update({key: json.loads(value) for key, value in connection.execute('SELECT key,value FROM settings')})
    # The old setting controlled a different rule; do not reinterpret it.
    settings.pop('_leave_counts_as_working_day', None)
    return validate_settings(settings)


def _write_settings(connection, settings):
    validate_settings(settings)
    connection.executemany(
        'INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        [(key, json.dumps(value)) for key, value in settings.items()],
    )


@contextmanager
def database(directory=DATA):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / 'attendance.sqlite3'
    connection = sqlite3.connect(path, timeout=10)
    try:
        with connection:
            connection.execute('''CREATE TABLE IF NOT EXISTS attendance (
                date TEXT PRIMARY KEY NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('office','not_in_office','leave')),
                updated_on TEXT
            )''')
            connection.execute('''CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY NOT NULL,
                value TEXT NOT NULL
            )''')
            if not connection.execute(
                'SELECT 1 FROM settings LIMIT 1'
            ).fetchone():
                _write_settings(connection, _defaults())

        path.chmod(0o600)
        with connection:
            yield connection
    finally:
        connection.close()


def load_settings(directory=DATA):
    with database(directory) as connection:
        return _read_settings(connection)


def save_settings(settings, directory=DATA):
    with database(directory) as connection:
        current = _read_settings(connection)
        current.update(settings)
        _write_settings(connection, current)


def quarter_start(day):
    return date(day.year, ((day.month - 1) // 3) * 3 + 1, 1)


def shift_quarter(start, count):
    index = start.year * 12 + start.month - 1 + count * 3
    return date(index // 12, index % 12 + 1, 1)


def retention_start(today):
    return shift_quarter(quarter_start(today), -4)


def editable_start(today):
    return retention_start(today)


def editable_end(today):
    return shift_quarter(quarter_start(today), 1) - timedelta(days=1)


@lru_cache(maxsize=8)
def federal_holidays(year):
    return holidays.US(years=[year - 1, year, year + 1], observed=True, categories=holidays.PUBLIC)


def holiday_id(name):
    return HOLIDAY_NAMES.get(name, 'library:' + re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_'))


def holiday_options(year=None):
    """Expose newly supported library holidays without hard-coding new choices."""
    year = year or date.today().year
    options = dict(HOLIDAY_OPTIONS)
    for target in range(year - 2, year + 2):
        for raw in federal_holidays(target).values():
            for name in raw.split('; '):
                base = name.removesuffix(' (observed)')
                options.setdefault(holiday_id(base), base)
    return list(options.items())


def holiday_name(day, settings=None):
    settings = settings if settings is not None else DEFAULTS
    ignored = set(settings.get('ignored_holidays', DEFAULTS['ignored_holidays']))
    raw = federal_holidays(day.year).get(day)
    if not raw:
        return None
    names = []
    for name in raw.split('; '):
        base = name.removesuffix(' (observed)')
        if holiday_id(base) not in ignored:
            names.append(name)
    return '; '.join(names) if names else None


def working_day(day, settings):
    override = settings.get('custom_dates', {}).get(day.isoformat())
    if override is not None:
        return override['working']
    return day.weekday() in settings['working_weekdays'] and not holiday_name(day, settings)


def days_between(start, end):
    for offset in range(max(0, (end - start).days + 1)):
        yield start + timedelta(days=offset)


def _save_attendance(connection, days, status, today):
    if status == 'unrecorded':
        connection.executemany('DELETE FROM attendance WHERE date=?', [(day.isoformat(),) for day in days])
    else:
        connection.executemany('''
            INSERT INTO attendance(date,status,updated_on) VALUES (?,?,?)
            ON CONFLICT(date) DO UPDATE SET status=excluded.status, updated_on=excluded.updated_on
            WHERE attendance.status != excluded.status OR attendance.updated_on IS NULL
        ''', [(day.isoformat(), status, today.isoformat()) for day in days])


class Store:
    def __init__(self, directory=DATA, today=None):
        self.directory = Path(directory)
        self.path = self.directory / 'attendance.sqlite3'
        self.prune(today or date.today())

    def connection(self):
        return database(self.directory)

    def clear_attendance(self):
        """Clear actual and planned records without changing any settings."""
        with self.connection() as connection:
            connection.execute('DELETE FROM attendance')

    def export_csv(self, path):
        """Export saved attendance dates and statuses without changing data."""
        with self.connection() as connection:
            rows = connection.execute(
                'SELECT date,status FROM attendance ORDER BY date'
            ).fetchall()
        with Path(path).open('w', newline='', encoding='utf-8-sig') as output:
            writer = csv.writer(output)
            writer.writerow(['date', 'status'])
            writer.writerows(rows)
        return len(rows)

    def import_csv(self, path, today=None):
        """Validate the complete CSV, then merge records in one transaction."""
        today = today or date.today()
        records = []
        seen = set()
        with Path(path).open('r', newline='', encoding='utf-8-sig') as source:
            reader = csv.reader(source)
            if next(reader, None) != ['date', 'status']:
                raise ValueError('CSV must have exactly the header: date,status')
            for line, row in enumerate(reader, 2):
                if not row:
                    continue
                if len(row) != 2:
                    raise ValueError(f'Row {line}: expected date and status.')
                raw_day, status = (value.strip() for value in row)
                try:
                    day = date.fromisoformat(raw_day)
                    if day.isoformat() != raw_day:
                        raise ValueError()
                except ValueError:
                    raise ValueError(f'Row {line}: use a date in YYYY-MM-DD format.') from None
                if day in seen:
                    raise ValueError(f'Row {line}: duplicate date {day}.')
                if status not in (*STATUSES, 'unrecorded'):
                    raise ValueError(f'Row {line}: unknown status {status!r}.')
                seen.add(day)
                records.append((line, day, status))
        with self.connection() as connection:
            settings = _read_settings(connection)
            for line, day, status in records:
                if not editable_start(today) <= day <= editable_end(today):
                    raise ValueError(f'Row {line}: {day} is outside retained history and the current quarter.')
                if status == 'not_in_office' and day > today:
                    raise ValueError(f'Row {line}: future dates cannot have a No reminder response.')
                if status != 'unrecorded' and not working_day(day, settings):
                    raise ValueError(f'Row {line}: {day} is a holiday or nonworking day. Configure Custom dates first if needed.')
            for _, day, status in records:
                _save_attendance(connection, [day], status, today)
        return len(records)

    def prune(self, today):
        cutoff = retention_start(today).isoformat()
        with self.connection() as connection:
            connection.execute('DELETE FROM attendance WHERE date < ?', (cutoff,))
            settings = _read_settings(connection)
            custom = settings['custom_dates']
            retained = {key: value for key, value in custom.items() if key >= cutoff}
            if custom != retained:
                settings['custom_dates'] = retained
                _write_settings(connection, settings)

    def records(self, start, end):
        with self.connection() as connection:
            rows = connection.execute('SELECT date,status FROM attendance WHERE date BETWEEN ? AND ? ORDER BY date',
                                      (start.isoformat(), end.isoformat())).fetchall()
        return {date.fromisoformat(day): status for day, status in rows}

    def status(self, day):
        return self.records(day, day).get(day)

    def record_details(self, start, end):
        with self.connection() as connection:
            rows = connection.execute('SELECT date,status,updated_on FROM attendance WHERE date BETWEEN ? AND ? ORDER BY date',
                                      (start.isoformat(), end.isoformat())).fetchall()
        return {date.fromisoformat(day): {'status': status,
                'updated_on': date.fromisoformat(updated) if updated else None}
                for day, status, updated in rows}

    def set(self, day, status, settings, today=None):
        self.set_many([day], status, settings, today)

    def set_many(self, days, status, settings, today=None):
        today = today or date.today()
        days = sorted(set(days))
        if not days:
            raise ValueError('Select at least one day.')
        if status not in (*STATUSES, 'unrecorded'):
            raise ValueError('Unknown attendance status.')
        # Validate using current database preferences, not a stale window snapshot.
        with self.connection() as connection:
            current = _read_settings(connection)
            for day in days:
                if not editable_start(today) <= day <= editable_end(today):
                    raise ValueError(f'{day} is outside the retained history and current quarter.')
                if status == 'not_in_office' and day > today:
                    raise ValueError('No is a reminder response for an elapsed date, not a future plan.')
                if not working_day(day, current):
                    raise ValueError(f'{day} is a holiday or nonworking day. Use Custom dates to explicitly override it.')
            _save_attendance(connection, days, status, today)

    def set_ignored_holidays(self, ignored):
        with self.connection() as connection:
            settings = _read_settings(connection)
            settings['ignored_holidays'] = sorted(set(ignored))
            _write_settings(connection, settings)
        # Historical facts remain; newly excluded dates stop contributing to reports.

    def set_holiday_leave_policy(self, ignored, leave_counts_as_office):
        with self.connection() as connection:
            settings = _read_settings(connection)
            settings['ignored_holidays'] = sorted(set(ignored))
            settings['leave_counts_as_office'] = leave_counts_as_office
            _write_settings(connection, settings)

    def set_custom_date(self, day, working, note, status=None, today=None):
        today = today or date.today()
        if not retention_start(today) <= day <= editable_end(today):
            raise ValueError('Custom date must be within retained history or the current quarter.')
        if type(working) is not bool or not isinstance(note, str):
            raise ValueError('Choose working/nonworking and provide a text note.')
        if working and status not in ('office', 'leave', 'unrecorded'):
            raise ValueError('A custom working day requires Office, Leave, or Unmarked.')
        with self.connection() as connection:
            settings = _read_settings(connection)
            settings['custom_dates'][day.isoformat()] = {'working': working, 'note': note.strip()}
            _write_settings(connection, settings)
            _save_attendance(connection, [day], status if working else 'unrecorded', today)

    def remove_custom_date(self, day):
        with self.connection() as connection:
            settings = _read_settings(connection)
            if settings['custom_dates'].pop(day.isoformat(), None) is None:
                return
            _write_settings(connection, settings)
            if not working_day(day, settings):
                _save_attendance(connection, [day], 'unrecorded', date.today())

    def report(self, start, end, settings, today=None, projected=False):
        today = today or date.today()
        attendance_end = min(end, editable_end(today)) if projected else min(end, today)
        if start < retention_start(today):
            raise ValueError('This period is outside the retained five quarters.')
        records = self.records(start, attendance_end)
        calendar_settings = settings
        if not projected:
            # Future overrides are plans too: they do not change the actual
            # full-period denominator until their dates arrive.
            calendar_settings = {**settings, 'custom_dates': {
                key: value for key, value in settings.get('custom_dates', {}).items()
                if date.fromisoformat(key) <= today}}
        eligible = [day for day in days_between(start, end) if working_day(day, calendar_settings)]
        credit_statuses = ('office', 'leave') if settings['leave_counts_as_office'] else ('office',)
        office = sum(records.get(day) in credit_statuses for day in eligible)
        denominator = len(eligible)
        return {'start': start.isoformat(), 'end': end.isoformat(),
                'has_data': any(working_day(day, calendar_settings) for day in records),
                'office_days': office, 'working_days': denominator,
                'average': 5 * office / denominator if denominator else None,
                'percentage': 100 * office / denominator if denominator else None,
                'projected': projected,
                'has_future_working_days': any(day > today for day in eligible)}

    def attendance_guidance(self, start, end, settings, today=None):
        """Planning guidance for fixed 3/4 averages; honor existing leave plans.

        Leave always stays in the denominator; office credit is configurable.
        Uses the projected denominator for both goals. Today is available if
        not already recorded as Office. Existing Leave is not rescheduled.
        """
        today = today or date.today()
        projected = self.report(start, end, settings, today=today, projected=True)
        records = self.records(start, end)
        eligible = [day for day in days_between(start, end)
                    if working_day(day, settings)]
        credit_statuses = ('office', 'leave') if settings['leave_counts_as_office'] else ('office',)
        actual_office = sum(day <= today and records.get(day) in credit_statuses
                            for day in eligible)
        available = sum(day >= today and records.get(day) not in ('office', 'leave')
                        for day in eligible)
        denominator = projected['working_days']
        goals = {}
        for average in (3, 4):
            # Exact integer ceiling avoids floating-point rounding at boundaries.
            required = (average * denominator + 4) // 5
            needed = max(0, required - actual_office)
            beyond_plans = max(0, required - projected['office_days'])
            goals[average] = {
                'required_office_days': required,
                'needed_from_actual': needed,
                'beyond_plans': beyond_plans,
                'achievable': beyond_plans <= available,
            }
        return {'working_days': denominator, 'actual_office_days': actual_office,
                'planned_office_days': projected['office_days'] - actual_office,
                'available_days': available, 'goals': goals}

    def summaries(self, settings, today=None):
        today = today or date.today()
        month_start = today.replace(day=1)
        #next_month = date(today.year + 1, 1, 1) if today.month == 12 else date(today.year, today.month + 1, 1)
        current = quarter_start(today)
        periods = {
            # 'Current month': (month_start, next_month - timedelta(days=1)),
            'Current quarter': (current, shift_quarter(current, 1) - timedelta(days=1)),
            'Year progress': (date(today.year, 1, 1), date(today.year, 12, 31)),
        }
        if today.month == current.month:
            periods['Last quarter'] = (shift_quarter(current, -1), current - timedelta(days=1))
        else:
            last_end = month_start - timedelta(days=1)
            periods['Last month'] = (last_end.replace(day=1), last_end)
        return {name: self.report(start, end, settings, today) for name, (start, end) in periods.items()}
