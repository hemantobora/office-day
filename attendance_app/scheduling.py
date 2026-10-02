"""Generate/install a per-user LaunchAgent using this virtual environment."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from .core import DATA, load_settings

LABEL = 'com.local.attendance.reminder'


def make_plist(settings, python=None):
    return {
        'Label': LABEL,
        'ProgramArguments': [str(python or Path(sys.executable).absolute()),
                             '-m', 'attendance_app', 'remind'],
        'StartCalendarInterval': [
            {'Weekday': (day + 1) % 7, 'Hour': int(time[:2]), 'Minute': int(time[3:])}
            for day in sorted(set(settings['working_weekdays']))
            for time in sorted(set(settings['reminder_times']))
        ],
        'ProcessType': 'Background',
        'StandardOutPath': str(DATA / 'reminder.log'),
        'StandardErrorPath': str(DATA / 'error.log'),
    }


def install():
    if sys.platform != 'darwin':
        raise RuntimeError('Reminder installation requires macOS.')
    settings = load_settings()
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
