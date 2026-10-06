"""office-day opens the dashboard; subcommands support local testing."""
import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import shlex
import sys

import truststore

truststore.inject_into_ssl()

from .core import DATA, Store, load_settings, shift_quarter, working_day


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command')
    for name in ('remind', 'preview', 'install-reminders', 'uninstall-reminders', 'install-command'):
        sub.add_parser(name)
    report = sub.add_parser('report')
    report.add_argument('--quarter', type=int, choices=range(1, 5))
    report.add_argument('--year', type=int)
    record = sub.add_parser('set')
    record.add_argument('date', type=date.fromisoformat)
    record.add_argument('status', choices=['office', 'not_in_office', 'leave', 'unrecorded'])
    sub.add_parser('paths')
    args = parser.parse_args()
    try:
        if args.command == 'install-command':
            folder = Path.home() / '.local' / 'bin'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / 'office-day'
            python = str(Path(sys.executable).absolute())
            invocation = shlex.quote(python)
            if not getattr(sys, 'frozen', False):
                invocation += ' -m attendance_app'
            path.write_text('#!/bin/sh\nexec ' + invocation + ' "$@"\n')
            path.chmod(0o700)
            print(f'Installed {path}\nAdd ~/.local/bin to PATH if it is not already present.')
        elif args.command == 'install-reminders':
            from .scheduling import install
            print(f'Reminders enabled: {install()}')
        elif args.command == 'uninstall-reminders':
            from .scheduling import uninstall
            uninstall()
            print('Reminders disabled; attendance data retained.')
        elif args.command == 'paths':
            print(f'Database and settings: {DATA / "attendance.sqlite3"}')
        elif args.command == 'report':
            today = date.today()
            store, settings = Store(), load_settings()
            if args.year and not args.quarter:
                parser.error('--year requires --quarter')
            if args.quarter:
                start = date(args.year or today.year, (args.quarter - 1) * 3 + 1, 1)
                result = store.report(start, shift_quarter(start, 1) - timedelta(days=1), settings)
                print(json.dumps(result if result['has_data'] else {'message': 'No attendance data available.'}, indent=2))
            else:
                results = store.summaries(settings)
                print(json.dumps({name: value for name, value in results.items()
                                  if name == 'Current month' or value['has_data']}, indent=2))
        elif args.command == 'set':
            Store().set(args.date, args.status, load_settings())
            print(f'{args.date}: {args.status}')
        else:
            if sys.platform != 'darwin':
                raise RuntimeError('The native widget/dashboard requires macOS. Core report commands work on other platforms.')
            if args.command == 'remind':
                store, settings = Store(), load_settings()
                if not working_day(date.today(), settings) or store.status(date.today()):
                    return 0
            from .ui import run
            run(args.command or 'dashboard')
    except Exception as error:
        print(f'office-day: {error}', file=sys.stderr)
        return 1
    return 0
