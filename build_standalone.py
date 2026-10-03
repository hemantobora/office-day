"""Build a standalone Attendance.app and DMG on macOS; does not install them."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile

VERSION = '0.4.0'
BUNDLE_ID = 'com.local.attendance'

ENTRY = '''import os, sys, traceback
from pathlib import Path
os.umask(0o077)
logs = Path.home() / 'Library' / 'Application Support' / 'Attendance'
logs.mkdir(parents=True, exist_ok=True)
if sys.stdout is None:
    sys.stdout = (logs / 'app.log').open('a', buffering=1)
if sys.stderr is None:
    sys.stderr = (logs / 'error.log').open('a', buffering=1)
sys.argv = [arg for arg in sys.argv if not arg.startswith('-psn_')]
try:
    from attendance_app.cli import main
    result = main()
except Exception:
    traceback.print_exc()
    result = 1
if result and len(sys.argv) == 1:
    import AppKit as A
    A.NSApplication.sharedApplication()
    alert = A.NSAlert.alloc().init()
    alert.setMessageText_('Attendance could not start')
    alert.setInformativeText_(f"See {logs / 'error.log'} for details.")
    alert.addButtonWithTitle_('OK')
    alert.runModal()
raise SystemExit(result)
'''


def command(arguments, **kwargs):
    subprocess.run([str(part) for part in arguments], check=True, **kwargs)


def make_icon(folder):
    """Draw the same system office symbol used by the dashboard into .icns."""
    import AppKit as A
    A.NSApplication.sharedApplication()
    symbol = A.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
        'building.2.fill', 'Attendance')
    if symbol is None:
        raise RuntimeError('macOS could not load the building.2.fill symbol.')
    iconset = folder / 'Attendance.iconset'
    iconset.mkdir()
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            pixels = size * scale
            image = A.NSImage.alloc().initWithSize_((pixels, pixels))
            image.lockFocus()
            try:
                margin = pixels * 0.11
                symbol.drawInRect_fromRect_operation_fraction_(
                    ((margin, margin), (pixels - margin * 2, pixels - margin * 2)),
                    ((0, 0), (0, 0)), A.NSCompositingOperationSourceOver, 1.0)
                A.NSColor.systemBlueColor().setFill()
                A.NSRectFillUsingOperation(((0, 0), (pixels, pixels)),
                                          A.NSCompositingOperationSourceIn)
            finally:
                image.unlockFocus()
            bitmap = A.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
            # Focus drawing may use Retina backing; normalize PNG dimensions.
            png = bitmap.representationUsingType_properties_(A.NSBitmapImageFileTypePNG, {})
            suffix = '@2x' if scale == 2 else ''
            path = iconset / f'icon_{size}x{size}{suffix}.png'
            if not png.writeToFile_atomically_(str(path), True):
                raise RuntimeError(f'Cannot write icon: {path}')
            command(['/usr/bin/sips', '-z', pixels, pixels, path], stdout=subprocess.DEVNULL)
    icon = folder / 'Attendance.icns'
    command(['/usr/bin/iconutil', '-c', 'icns', iconset, '-o', icon])
    return icon


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--identity', help='Developer ID Application signing identity; otherwise ad-hoc test build')
    parser.add_argument('--notary-profile', help='Existing notarytool keychain profile; requires --identity')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        parser.error('Build this app on macOS.')
    if args.notary_profile and not args.identity:
        parser.error('--notary-profile requires a Developer ID --identity.')
    if importlib.util.find_spec('PyInstaller') is None:
        parser.error('Install the build tool: uv add --dev "pyinstaller>=6.17,<7"')
    project = Path(__file__).resolve().parent
    package = project / 'attendance_app'
    required = ('__init__.py', '__main__.py', 'cli.py', 'core.py', 'ui.py', 'scheduling.py')
    if any(not (package / name).is_file() for name in required):
        parser.error('Put this script in the attendance project root.')
    # Fail early if the source scheduler has not been replaced.
    from attendance_app import scheduling
    if not hasattr(scheduling, 'reminder_command'):
        parser.error('Replace attendance_app/scheduling.py with scheduling_standalone.py first.')
    output = project / 'dist-standalone'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='attendance-build-') as temporary:
        staging = Path(temporary)
        # Only canonical source files are staged: no database, venv, or backup modules.
        clean_package = staging / 'source' / 'attendance_app'
        clean_package.mkdir(parents=True)
        for name in required:
            shutil.copy2(package / name, clean_package / name)
        entry = staging / 'source' / 'Attendance.py'
        entry.write_text(ENTRY)
        icon = make_icon(staging)
        environment = dict(os.environ)
        environment['PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR'] = '1'
        build = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
                 '--onedir', '--windowed', '--name', 'Attendance',
                 '--osx-bundle-identifier', BUNDLE_ID, '--icon', icon,
                 '--distpath', output, '--workpath', staging / 'work',
                 '--specpath', staging, '--paths', staging / 'source',
                 '--collect-submodules', 'holidays']
        for module in ('attendance_app.ui', 'attendance_app.scheduling',
                       'AppKit', 'Foundation', 'Quartz', 'PyObjCTools.AppHelper'):
            build.extend(['--hidden-import', module])
        if args.identity:
            build.extend(['--codesign-identity', args.identity])
        build.append(entry)
        command(build, cwd=staging / 'source', env=environment)
        app = output / 'Attendance.app'
        plist_path = app / 'Contents' / 'Info.plist'
        with plist_path.open('rb') as stream:
            info = plistlib.load(stream)
        info.update(CFBundleName='Attendance', CFBundleDisplayName='Attendance',
                    CFBundleShortVersionString=VERSION, CFBundleVersion=VERSION,
                    LSUIElement=True, NSHighResolutionCapable=True)
        plist_path.write_bytes(plistlib.dumps(info))
        signing = ['/usr/bin/codesign', '--force', '--sign', args.identity or '-']
        if args.identity:
            signing.extend(['--options', 'runtime', '--timestamp'])
        command(signing + [app])
        command(['/usr/bin/codesign', '--verify', '--deep', '--strict', app])
        command([app / 'Contents' / 'MacOS' / 'Attendance', 'report'], stdout=subprocess.DEVNULL,
                env={**environment, 'HOME': str(staging / 'test-home')})
        # The report smoke test initializes only an isolated test user's database.
        native_arch = platform.machine()
        image = output / f'Attendance-{VERSION}-{native_arch}.dmg'
        dmg_folder = staging / 'dmg'
        dmg_folder.mkdir()
        command(['/usr/bin/ditto', app, dmg_folder / 'Attendance.app'])
        (dmg_folder / 'Applications').symlink_to('/Applications', target_is_directory=True)
        (dmg_folder / 'Install.txt').write_text(
            'Drag Attendance.app to Applications, then launch it from there.\n'
            'Settings > Reminders > Save & enable installs your reminder schedule.\n'
            'Your attendance data is stored in your own Application Support folder.\n')
        command(['/usr/bin/hdiutil', 'create', '-ov', '-volname', 'Attendance',
                 '-srcfolder', dmg_folder, '-format', 'UDZO', image])
        if args.notary_profile:
            command(['/usr/bin/xcrun', 'notarytool', 'submit', image,
                     '--keychain-profile', args.notary_profile, '--wait'])
            command(['/usr/bin/xcrun', 'stapler', 'staple', image])
            command(['/usr/bin/xcrun', 'stapler', 'validate', image])
    print(f'App: {app}\nDMG: {image}')
    print('Test on a Mac without the source project before sharing.')
    if not args.identity:
        print('Ad-hoc signed test build: Developer ID signing and notarization are still needed for smooth peer installation.')


if __name__ == '__main__':
    main()
