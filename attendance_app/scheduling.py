"""Schedule either the standalone app or the source Python command."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from .core import DATA, load_settings

LABEL = 'com.local.attendance.reminder'


def reminder_command(python=None):
    executable = str(python or Path(sys.executable).absolute())
    if getattr(sys, 'frozen', False):
        return [executable, 'remind']
    return [executable, '-m', 'attendance_app', 'remind']


def make_plist(settings, python=None):
    result = {
        'Label': LABEL,
        'ProgramArguments': reminder_command(python),
        'StartCalendarInterval': [
            {'Weekday': (day + 1) % 7, 'Hour': int(time[:2]), 'Minute': int(time[3:])}
            for day in sorted(set(settings['working_weekdays']))
            for time in sorted(set(settings['reminder_times']))
        ],
        'ProcessType': 'Background',
        'StandardOutPath': str(DATA / 'reminder.log'),
        'StandardErrorPath': str(DATA / 'error.log'),
    }
    if getattr(sys, 'frozen', False):
        result['AssociatedBundleIdentifiers'] = ['com.local.attendance']
    return result


def install():
    if sys.platform != 'darwin':
        raise RuntimeError('Reminder installation requires macOS.')
    settings = load_settings()
    if getattr(sys, 'frozen', False) and '/Volumes/' in str(Path(sys.executable).absolute()):
        raise RuntimeError('Copy Attendance.app to Applications and launch it there before enabling reminders.')
    folder = Path.home() / 'Library' / 'LaunchAgents'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (LABEL + '.plist')
    # bootstrap is not idempotent: unload an existing service first.
    subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'],
                   capture_output=True)
    path.write_bytes(plistlib.dumps(make_plist(settings)))
    subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(path)], check=True)
    return path


def uninstall():
    if sys.platform != 'darwin':
        raise RuntimeError('Reminder removal requires macOS.')
    subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'], capture_output=True)
    (Path.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')).unlink(missing_ok=True)
