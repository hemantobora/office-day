# Attendance — local macOS app

This replaces the earlier Wi-Fi/Playwright project. Native AppKit widget and
calendar dashboard; SQLite storage; no browser, network detection, model, or API key.
Python 3.11+ and macOS are required for the UI. Xcode is not required.

## Install in your existing attendance project

Extract this archive and copy its contents into:

`/Users/hbora921/Desktop/Workspace/personal/attendance`

The archive root is `attendance/`; copy the contents rather than nesting another
attendance folder. Replace pyproject.toml and README.md. The old browser files can
remain, but are no longer used. Back up any changes you made to those files first.
Do not copy a .venv from another machine.

If you previously enabled the old browser job, disable it first:

```bash
launchctl bootout "gui/$(id -u)/com.hemanto.attendance"
launchctl bootout "gui/$(id -u)/com.hemanto.mac-attendance"
```

A “service not found” message simply means that particular old job was not loaded.
Remove its matching plist from ~/Library/LaunchAgents if it exists so it will not
start on a future login.

Then:

```bash
cd /Users/hbora921/Desktop/Workspace/personal/attendance
uv sync
uv run attendance
```

The last command opens the native calendar/dashboard. Closing it exits Python.
No background agent runs between reminders.

## Try the widget without recording attendance

```bash
uv run attendance preview
```

Preview displays the top-right widget even on a holiday or answered day. Yes/No
in preview close it without saving. Open enters the real dashboard; calendar
edits there do save. The reminder panel is designed not to steal keyboard focus;
Open deliberately activates the dashboard.

Real reminder:

```bash
uv run attendance remind
```

It skips holidays, nonworking days, and days already recorded as Office, No, or
Leave. Yes/No save today then exit. Not yet and × exit without saving; it reappears
at the next configured time. An unanswered widget stays visible until dismissed,
answered, or the date changes. There are no sounds or modal reminder dialogs.

## Enable the terminal command and scheduled reminders

```bash
uv run attendance install-command
```

This writes a launcher at ~/.local/bin/attendance. If that directory is not on
your PATH, add this line to ~/.zshrc, then open a new Terminal:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Now `attendance` opens the dashboard or brings forward an existing instance.
If a widget is open, the command replaces it with the dashboard. A local socket
and lock prevent duplicate GUI processes. No server is left running after exit.

Enable reminders after testing:

```bash
attendance install-reminders
```

Defaults: Monday–Friday, 09:30, 13:00, 16:30 using the Mac's local clock.
The dashboard Settings button changes times and weekdays, preserving the hidden
leave policy, then installs/reloads the user LaunchAgent. No sudo is needed.

Disable without deleting records:

```bash
attendance uninstall-reminders
```

Keep this project and its .venv at the same path after installing the command and
LaunchAgent. After moving it, rerun uv sync, install-command, and install-reminders.
The app runs only in your logged-in desktop session. macOS can coalesce missed
calendar reminders into one launch when waking from sleep; it does not wake the
Mac. A launch during an open dashboard is ignored because you can answer there.

## Calendar and reports

Select a date, choose Office / Not in office / Leave / Unrecorded, then Save day.
Unrecorded removes the row. Entries are unique by date. Future dates and dates
before Monday four complete weeks before this week's Monday are not editable.
Today and earlier days of the current week are editable. Holidays and nonworking
days cannot be entered, even through the command line.

Reports use:

`average = 5 × office days / eligible working days`

Current month and YTD stop at today (today counts even before answering).
Last quarter is the full preceding calendar quarter. Missing working-day entries
count as zero. Calculations use period totals, not averages of monthly averages.
A quarter or YTD with no attendance rows on working days is omitted; explicit No
or Leave is data and can produce a zero average. A zero denominator shows N/A.
The current month's running average remains visible even with no entries.

The quarter picker covers the current quarter plus three preceding quarters.
On first use of each new quarter, older attendance is deleted automatically.
Cleanup also runs while refreshing an open dashboard. No records beyond those
four quarters are available for reporting. Purging happens when the app next runs,
not while it is closed; SQLite may retain freed disk pages until vacuumed.

CLI helpers:

```bash
attendance report
attendance report --quarter 1                 # Q1 of the current year
attendance report --quarter 4 --year 2025      # only if still retained
attendance set 2026-10-02 office               # subject to today's edit window
attendance paths
```

## Data and settings

Stored per Mac user at:

```text
~/Library/Application Support/Attendance/
  attendance.sqlite3
  settings.json
```

SQLite has ONE table, `attendance(date TEXT PRIMARY KEY, status TEXT NOT NULL)`.
Possible statuses: office, not_in_office, leave. Everything stays local.
The directory also contains temporary process-lock/socket files and small log files.

Settings has just these properties:

```json
{
  "working_weekdays": [0, 1, 2, 3, 4],
  "reminder_times": ["09:30", "13:00", "16:30"],
  "_leave_counts_as_working_day": true
}
```

Weekdays use 0=Monday to 6=Sunday; weeks always begin Monday. No timezone setting:
the app follows the Mac. Existing stored dates never shift when timezone changes.

Leave contributes zero office days. The hidden property defaults to true, keeping
leave in the denominator. Setting it false excludes leave from the denominator
and recalculates ALL retained history; the saved facts remain unchanged. This
property is intentionally absent from the graphical settings interface.

Holidays are supplied locally by the `holidays` library's U.S. PUBLIC calendar,
with observed dates enabled and no state subdivision. Adjacent years are loaded
for Dec 31 / Jan 1 observed-date boundaries. There is no holiday table or list in
settings. Special government closures/state holidays aren't added as a separate
category. Dependency updates can change holiday definitions; validate before
upgrading. Changing working weekdays can also change how past records count.

## Tests and Mac verification

```bash
uv run python -m unittest discover -s tests -v
```

Tests cover the math, observed holidays/year boundaries, retention, edits,
zero/no-data distinction, leave policy, schema, and generated launch schedules.

The native UI/launchctl require testing on macOS and were not executable in the
Linux build environment. On your Mac verify:

1. preview appears at top right while another app retains typing focus.
2. Open activates the dashboard; closing it leaves no Python process behind.
3. Yes/No in a real reminder records exactly one row; later reminders skip it.
4. Not yet/× allow the next reminder; holidays have no real reminders.
5. `attendance` while the widget is open brings up one dashboard.
6. Calendar edits update averages; locked dates and holidays reject entry.

Logs are in the data directory: reminder.log and error.log. Clear them occasionally.
Measure active memory using Activity Monitor (search Python) or `ps -o pid,rss,command
-p PID`; RSS is in KiB. No measured macOS memory claim is made. Scheduled reminders
that immediately skip do not import AppKit, reducing startup work.

References:
- https://holidays.readthedocs.io/en/latest/api/
- https://www.opm.gov/policy-data-oversight/pay-leave/federal-holidays/
- https://developer.apple.com/documentation/appkit/nspanel
