"""Native windows with a single-process local socket for reopening."""
import calendar
from datetime import date, timedelta
import fcntl
import socket
import threading
import time
import objc
import AppKit as A
import Quartz  # Register CoreGraphics and CALayer bindings.
from Foundation import NSObject, NSTimer, NSAttributedString
from PyObjCTools import AppHelper
from .core import (DATA, Store, editable_start, holiday_name, load_settings,
                   quarter_start, retention_start, save_settings, shift_quarter, working_day, holiday_options)


def label(text, x, y, width, height=24, size=13):
    field = A.NSTextField.labelWithString_(text)
    field.setFrame_(((x, y), (width, height)))
    field.setFont_(A.NSFont.systemFontOfSize_(size))
    return field


def button(text, x, y, width, target, action, tag=0, height=30):
    item = A.NSButton.alloc().initWithFrame_(((x, y), (width, height)))
    item.setTitle_(text)
    item.setBezelStyle_(A.NSBezelStyleRounded)
    item.setTarget_(target)
    item.setAction_(action)
    item.setTag_(tag)
    return item


def shift_month(day, count):
    index = day.year * 12 + day.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


class ReminderPanel(A.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False

class DashboardWindow(A.NSWindow):
    def sendEvent_(self, event):
        if event.type() == A.NSEventTypeKeyDown and event.keyCode() == 53:
            self.delegate().clearSelection_(None)
            return

        objc.super(DashboardWindow, self).sendEvent_(event)

def hex_color(value):
    value = value.lstrip('#')
    return A.NSColor.colorWithSRGBRed_green_blue_alpha_(
        int(value[0:2], 16) / 255,
        int(value[2:4], 16) / 255,
        int(value[4:6], 16) / 255,
        1.0,
    )


STATUS_COLORS = {
    'on_day_office': '#DCFCE7',
    'on_day_no': '#FEE2E2',
    'later_office': '#DBEAFE',
    'later_no': '#FEF3C7',
    'leave': '#CCFBF1',
}
SELECTION_COLOR = '#6D28D9'


def attendance_fill(day, status, updated_on):
    if status == 'leave':
        return hex_color(STATUS_COLORS['leave'])
    if status == 'office':
        key = 'on_day_office' if updated_on == day else 'later_office'
        return hex_color(STATUS_COLORS[key])
    if status == 'not_in_office':
        key = 'on_day_no' if updated_on == day else 'later_no'
        return hex_color(STATUS_COLORS[key])
    return A.NSColor.controlBackgroundColor()


def legend_item(view, title, x, y, fill=None, selected=False):
    swatch = A.NSView.alloc().initWithFrame_(((x, y + 5), (12, 12)))
    swatch.setWantsLayer_(True)
    layer = swatch.layer()
    layer.setCornerRadius_(3)

    background = (
        hex_color(fill)
        if fill
        else A.NSColor.controlBackgroundColor()
    )
    layer.setBackgroundColor_(background.CGColor())
    layer.setBorderColor_(
        (
            hex_color(SELECTION_COLOR)
            if selected
            else A.NSColor.separatorColor()
        ).CGColor()
    )
    layer.setBorderWidth_(2 if selected else 1)

    view.addSubview_(swatch)
    caption = label(title, x + 22, y, 150, height=20, size=10)
    caption.cell().setUsesSingleLineMode_(True)
    view.addSubview_(caption)

class Controller(NSObject):
    def init(self):
        self = objc.super(Controller, self).init()
        if self is not None:
            self.store = Store()
            self.settings = load_settings()
            self.today = date.today()
            self.month = self.today.replace(day=1)
            self.selected = self.today
            self.window = None
            self.panel = None
            self.timer = None
            self.demo = False
        return self

    @objc.python_method
    def refresh_date(self):
        self.today = date.today()
        self.store.prune(self.today)
        self.settings = load_settings()

    @objc.python_method
    def show_widget(self, demo=False):
        self.refresh_date()
        self.demo = demo
        if not demo and (not working_day(self.today, self.settings) or self.store.status(self.today)):
            return
        if self.window is not None and self.window.isVisible():
            return
        if self.panel and self.panel.isVisible():
            return
        frame = A.NSScreen.mainScreen().visibleFrame()
        width, height = 390, 112
        rect = ((frame.origin.x + frame.size.width - width - 18,
                 frame.origin.y + frame.size.height - height - 18), (width, height))
        style = A.NSWindowStyleMaskBorderless | A.NSWindowStyleMaskNonactivatingPanel
        self.panel = ReminderPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, A.NSBackingStoreBuffered, False)
        self.panel.setReleasedWhenClosed_(False)
        self.panel.setLevel_(A.NSFloatingWindowLevel)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(A.NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setMovableByWindowBackground_(True)
        self.panel.setCollectionBehavior_(A.NSWindowCollectionBehaviorCanJoinAllSpaces |
                                          A.NSWindowCollectionBehaviorFullScreenAuxiliary)
        view = A.NSVisualEffectView.alloc().initWithFrame_(((0, 0), (width, height)))
        view.setMaterial_(A.NSVisualEffectMaterialPopover)
        view.setBlendingMode_(A.NSVisualEffectBlendingModeBehindWindow)
        view.setState_(A.NSVisualEffectStateActive)
        view.setWantsLayer_(True)
        view.layer().setCornerRadius_(16.0)
        view.layer().setMasksToBounds_(True)
        self.panel.setContentView_(view)
        title = label('In office today?', 18, 78, 225, size=14)
        title.setFont_(A.NSFont.boldSystemFontOfSize_(14))
        view.addSubview_(title)
        subtitle = label('Preview · answers are not saved' if demo else self.today.strftime('%A, %B %-d'),
                         18, 60, 280, size=10)
        subtitle.setTextColor_(A.NSColor.secondaryLabelColor())
        view.addSubview_(subtitle)
        for text, x, button_width, action in [('Yes', 16, 70, 'yes:'),
                                             ('No', 90, 70, 'no:'),
                                             ('Not yet', 164, 96, 'dismiss:')]:
            view.addSubview_(button(text, x, 30, button_width, self, action))
        for text, x, action, hint in [('↗', 313, 'open:', 'Open attendance'),
                                     ('×', 348, 'dismiss:', 'Dismiss until the next reminder')]:
            control = button(text, x, 75, 26, self, action, height=26)
            control.setBordered_(False)
            control.setFont_(A.NSFont.systemFontOfSize_(17))
            control.setToolTip_(hint)
            view.addSubview_(control)
        report = self.store.summaries(self.settings, self.today)['Current month']
        avg = 'N/A' if report['average'] is None else f"{report['average']:.2f} days/week"
        caption = label('This month', 18, 5, 105, height=20, size=11)
        caption.setTextColor_(A.NSColor.secondaryLabelColor())
        view.addSubview_(caption)
        average = label(avg, 130, 5, 241, height=20, size=12)
        average.setAlignment_(A.NSTextAlignmentRight)
        average.setFont_(A.NSFont.boldSystemFontOfSize_(13))
        view.addSubview_(average)
        self.panel.orderFrontRegardless()
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            30, self, 'checkDay:', None, True)

    def checkDay_(self, timer):
        if date.today() != self.today and self.panel and self.panel.isVisible():
            self.dismiss_(None)

    def yes_(self, sender):
        self.answer('office')

    def no_(self, sender):
        self.answer('not_in_office')

    @objc.python_method
    def answer(self, status):
        if self.demo:
            self.dismiss_(None)
            return
        try:
            if date.today() != self.today:
                raise ValueError('Date changed. Reopen Attendance before answering.')
            self.store.set(self.today, status, self.settings)
            self.dismiss_(None)
        except Exception as error:
            self.error(error)

    def dismiss_(self, sender):
        if self.timer:
            self.timer.invalidate()
        if self.panel:
            self.panel.orderOut_(None)
        if self.window is None or not self.window.isVisible():
            A.NSApp().terminate_(None)

    def open_(self, sender):
        self.show_dashboard()

    @objc.python_method
    def show_dashboard(self):
        app = A.NSApplication.sharedApplication()
        app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
        self.refresh_date()
        if self.panel:
            self.panel.orderOut_(None)
        if self.timer:
            self.timer.invalidate()
        if self.window is None:
            style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable
            self.window = DashboardWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (760, 700)), style, A.NSBackingStoreBuffered, False)
            self.window.setTitle_('Attendance')
            self.window.setReleasedWhenClosed_(False)
            self.window.setDelegate_(self)
            self.window.center()
        self.render_dashboard()
        self.window.setHidesOnDeactivate_(False)

        if self.window.isMiniaturized():
            self.window.deminiaturize_(None)

        A.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    @objc.python_method
    def render_dashboard(self):
        self.refresh_date()
        if not hasattr(self, 'selected_dates'):
            self.selected_dates = set()
            self.batch_status = 'office'

        self.selected_dates = {
            day for day in self.selected_dates
            if editable_start(self.today) <= day <= self.today
            and working_day(day, self.settings)
        }
        view = self.window.contentView()
        for child in list(view.subviews()):
            child.removeFromSuperview()
        view.addSubview_(label('My attendance', 24, 651, 420, 30, 24))
        columns = [
            ('Period', 24, 165),
            ('Average / week', 195, 190),
            ('Office days', 415, 130),
            ('Working days', 570, 160),
        ]

        for title, x, width in columns:
            heading = label(title, x, 627, width, height=20, size=11)
            heading.setTextColor_(A.NSColor.secondaryLabelColor())
            view.addSubview_(heading)

        y = 600
        for name, report in self.store.summaries(
            self.settings, self.today
        ).items():
            if name != 'Current month' and not report['has_data']:
                continue

            avg = (
                'N/A'
                if report['average'] is None
                else f"{report['average']:.2f}"
            )

            values = [
                (name, 24, 165),
                (avg, 195, 190),
                (str(report['office_days']), 415, 130),
                (str(report['working_days']), 570, 160),
            ]

            for text, x, width in values:
                view.addSubview_(label(text, x, y, width, height=20))

            y -= 21

        separator = A.NSBox.alloc().initWithFrame_(((24, 531), (712, 1)))
        separator.setBoxType_(A.NSBoxSeparator)
        view.addSubview_(separator)
        view.addSubview_(label('Quarter report', 24, 500, 140))
        self.quarters = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((157, 493), (180, 32)), False)
        self.quarter_dates = [shift_quarter(quarter_start(self.today), -n) for n in range(5)]
        self.quarters.addItemsWithTitles_([f"Q{(d.month - 1)//3 + 1} {d.year}" for d in self.quarter_dates])
        view.addSubview_(self.quarters)
        view.addSubview_(button('Show', 345, 493, 75, self, 'quarter:'))
        view.addSubview_(button('Settings', 633, 644, 100, self, 'settings:'))
        view.addSubview_(button('Guide', 565, 644, 75, self, 'guide:'))
        view.addSubview_(button('‹', 24, 465, 48, self, 'previous:'))
        view.addSubview_(label(self.month.strftime('%B %Y'), 85, 470, 440, size=18))
        view.addSubview_(button('›', 677, 465, 48, self, 'next:'))
        records = self.store.records(self.month, shift_month(self.month, 1) - timedelta(days=1))
        details = self.store.record_details(self.month, shift_month(self.month, 1) - timedelta(days=1))
        for col, name in enumerate(['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']):
            view.addSubview_(label(name, 29 + col * 101, 437, 92))
        weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(
            self.month.year, self.month.month
        )
        for row, week in enumerate(weeks):
            for col, day in enumerate(week):
                if day.month != self.month.month:
                    continue

                holiday = holiday_name(day, self.settings)
                marker = {
                    'office': 'Office',
                    'not_in_office': 'No',
                    'leave': 'Leave',
                }.get(records.get(day), '—')

                override = self.settings.get('custom_dates', {}).get(day.isoformat())
                if override and not override['working']:
                    text = f"{day.day}\n{override.get('note') or 'Nonworking'}"
                elif holiday and not override:
                    text = f'{day.day}\n{holiday}'
                elif not working_day(day, self.settings):
                    text = str(day.day)
                else:
                    text = f'{day.day} · {marker}'

                enabled = (
                    editable_start(self.today) <= day <= self.today
                    and working_day(day, self.settings)
                )
                selected = enabled and day in self.selected_dates

                item = button(
                    text,
                    24 + col * 101,
                    386 - row * 40,
                    96,
                    self,
                    'select:',
                    day.toordinal(),
                    37,
                )
                item.setEnabled_(enabled)
                item.setBordered_(False)
                item.setWantsLayer_(True)

                layer = item.layer()
                layer.setCornerRadius_(8.0)

                status = records.get(day)
                has_status_fill = status in ('office', 'not_in_office', 'leave')

                background = attendance_fill(day, status, details.get(day, {}).get('updated_on'))

                if selected:
                    border = hex_color(SELECTION_COLOR)
                    border_width = 2.0
                elif enabled:
                    border = A.NSColor.separatorColor()
                    border_width = 1.0
                else:
                    border = A.NSColor.clearColor()
                    border_width = 0.0

                layer.setBackgroundColor_(background.CGColor())
                layer.setBorderColor_(border.CGColor())
                layer.setBorderWidth_(border_width)

                # The pastel fills need dark text even in macOS dark mode.
                foreground = (
                    hex_color('#1F2937')
                    if has_status_fill
                    else (
                        A.NSColor.labelColor()
                        if enabled
                        else A.NSColor.secondaryLabelColor()
                    )
                )

                multiline = '\n' in text
                item.cell().setWraps_(multiline)
                if multiline:
                    item.cell().setLineBreakMode_(
                        A.NSLineBreakByWordWrapping
                    )

                item.setAttributedTitle_(
                    NSAttributedString.alloc().initWithString_attributes_(
                        text,
                        {
                            A.NSForegroundColorAttributeName: foreground,
                            A.NSFontAttributeName: A.NSFont.systemFontOfSize_(
                                10 if multiline else 12
                            ),
                        },
                    )
                )

                if override and override.get('note'):
                    item.setToolTip_(override['note'])

                # Always add the date, whether editable or disabled.
                view.addSubview_(item)
        month_end = shift_month(self.month, 1) - timedelta(days=1)
        report = self.store.report(
            self.month, month_end, self.settings, today=self.today
        )
        average = (
            'N/A' if report['average'] is None
            else f"{report['average']:.2f} days/week"
        )
        average_y = 386 - (len(weeks) - 1) * 40 - 25

        month_summary = label(
            f"{self.month:%B %Y}: {average}   ·   "
            f"{report['office_days']} office / "
            f"{report['working_days']} working days",
            24, average_y, 710, height=17, size=12,
        )
        month_summary.setAlignment_(A.NSTextAlignmentCenter)
        view.addSubview_(month_summary)        
        count = len(self.selected_dates)
        legend_item(view, 'On-day · Office',    24, 143, STATUS_COLORS['on_day_office'])
        legend_item(view, 'On-day · No office', 204, 143, STATUS_COLORS['on_day_no'])
        legend_item(view, 'Leave',             384, 143, STATUS_COLORS['leave'])
        legend_item(view, 'Unrecorded',        564, 143)

        legend_item(view, 'Later · Office',     24, 121, STATUS_COLORS['later_office'])
        legend_item(view, 'Later · No office',  204, 121, STATUS_COLORS['later_no'])
        legend_item(view, 'Selected',          384, 121, selected=True)
        view.addSubview_(
            label(f'{count} day(s) selected · purple border indicates selection',
                24, 94, 710)
        )

        self.status_picker = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            ((24, 59), (205, 32)), False
        )
        self.status_picker.addItemsWithTitles_(
            ['Office', 'Not in office', 'Leave', 'Unrecorded']
        )
        self.status_values = ['office', 'not_in_office', 'leave', 'unrecorded']
        self.status_picker.selectItemAtIndex_(
            self.status_values.index(self.batch_status)
        )
        self.status_picker.setEnabled_(count > 0)
        view.addSubview_(self.status_picker)

        item = button('Save selected days', 242, 59, 170, self, 'save:')
        item.setEnabled_(count > 0)
        view.addSubview_(item)
        view.addSubview_(label(f'Editable: {editable_start(self.today)} through {self.today}. Missing working days count as zero.', 24, 20, 710, size=11))
        credit = label(
            'Developed by: hemanto_bora@comcast.com',
            420, 4, 313, height=16, size=10,
        )
        credit.setAlignment_(A.NSTextAlignmentRight)
        credit.setTextColor_(A.NSColor.secondaryLabelColor())
        view.addSubview_(credit)

    def select_(self, sender):
        day = date.fromordinal(sender.tag())

        # Keep the chosen status when rebuilding the calendar.
        self.batch_status = self.status_values[
            self.status_picker.indexOfSelectedItem()
        ]

        if day in self.selected_dates:
            self.selected_dates.remove(day)
        else:
            self.selected_dates.add(day)

        self.render_dashboard()

    def previous_(self, sender):
        candidate = shift_month(self.month, -1)
        if candidate >= retention_start(date.today()):
            self.month = candidate
            self.render_dashboard()

    def next_(self, sender):
        candidate = shift_month(self.month, 1)
        if candidate <= date.today().replace(day=1):
            self.month = candidate
            self.render_dashboard()

    def save_(self, sender):
        try:
            self.refresh_date()
            self.batch_status = self.status_values[
                self.status_picker.indexOfSelectedItem()
            ]

            self.store.set_many(
                self.selected_dates,
                self.batch_status,
                self.settings,
                today=self.today,
            )

            self.selected_dates.clear()
            self.render_dashboard()
        except Exception as error:
            self.error(error)

    def quarter_(self, sender):
        try:
            self.refresh_date()
            start = self.quarter_dates[self.quarters.indexOfSelectedItem()]
            report = self.store.report(start, shift_quarter(start, 1) - timedelta(days=1), self.settings)
            if not report['has_data']:
                text = 'No attendance data is available for this quarter.'
            elif report['average'] is None:
                text = 'No eligible working days; average is not applicable.'
            else:
                text = f"{report['average']:.2f} days/week\n{report['office_days']} office / {report['working_days']} working days\n{report['start']} through {report['end']}"
            self.alert('Quarter average', text)
        except Exception as error:
            self.error(error)

    def settings_(self, sender):
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Attendance settings')
        alert.setInformativeText_('Preferences are saved locally in SQLite.')
        for title in ['Reminders', 'Holidays', 'Custom dates', 'Cancel']:
            alert.addButtonWithTitle_(title)
        result = alert.runModal()
        if result == A.NSAlertFirstButtonReturn:
            self.reminders_(None)
        elif result == A.NSAlertSecondButtonReturn:
            self.holidays_(None)
        elif result == A.NSAlertThirdButtonReturn:
            self.customDates_(None)

    def guide_(self, sender):
        self.alert(
            'Using Attendance',
            'RECORD ATTENDANCE\n'
            'Click dates to select them. Click again to deselect, '
            'or press Escape to clear all selections. Choose a status '
            'and click Save selected days.\n\n'

            'COLORS\n'
            'Green / red: Office / Not in office recorded on that date.\n'
            'Light blue / yellow: Office / Not in office entered or '
            'changed on a later date.\n'
            'Turquoise: Leave. Purple border: selected date.\n\n'

            'REPORTS\n'
            'Average = office days ÷ (working days ÷ 5).\n'
            'Current month, quarter and year use the full period’s '
            'working days, with attendance recorded through today. '
            'Missing working days count as zero.\n\n'

            'EDITING AND HOLIDAYS\n'
            'You can edit through today within the current quarter '
            'and four previous quarters. Older records are removed '
            'when the app next checks retention.\n'
            'Settings → Holidays controls observed holidays. '
            'Custom dates lets you override a date with a note '
            'and working or nonworking status.\n\n'

            'REMINDERS\n'
            'Settings → Reminders → Save & enable schedules popups. '
            'They appear on working days with no attendance recorded.\n'
            'Yes / No records today. Not yet or dismiss leaves today '
            'unrecorded for the next scheduled reminder.\n\n'

            'YOUR DATA\n'
            'Attendance and settings are stored locally in SQLite '
            'and survive app and Mac restarts.'
        )            

    def holidays_(self, sender):
        self.refresh_date()
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Observed holidays')
        alert.setInformativeText_('Checked = nonworking holiday, including its observed date. Unchecked = use normal weekdays. Custom dates take precedence. Saved attendance is preserved; reports recalculate.')
        alert.addButtonWithTitle_('Save')
        alert.addButtonWithTitle_('Cancel')
        options = holiday_options(self.today.year)
        height = len(options) * 27 + 10
        view = A.NSView.alloc().initWithFrame_(((0, 0), (440, height)))
        controls = []
        ignored = set(self.settings['ignored_holidays'])
        for index, (key, name) in enumerate(options):
            control = A.NSButton.alloc().initWithFrame_(((0, height - 30 - index * 27), (440, 25)))
            control.setButtonType_(A.NSButtonTypeSwitch)
            control.setTitle_(name)
            control.setState_(A.NSControlStateValueOff if key in ignored else A.NSControlStateValueOn)
            view.addSubview_(control)
            controls.append((key, control))
        alert.setAccessoryView_(view)
        if alert.runModal() == A.NSAlertFirstButtonReturn:
            try:
                visible_keys = {key for key, _ in options}
                excluded = set(self.settings['ignored_holidays']) - visible_keys
                excluded.update(key for key, control in controls if control.state() == A.NSControlStateValueOff)
                self.store.set_ignored_holidays(excluded)
                self.render_dashboard()
            except Exception as error:
                self.error(error)

    def customDates_(self, sender):
        self.refresh_date()
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Custom date')
        alert.setInformativeText_('Override a holiday or weekday with a note. Working choices save attendance. Nonworking removes that date’s attendance. Dates must be retained and no later than today.')
        for title in ['Save', 'Cancel', 'Remove override']:
            alert.addButtonWithTitle_(title)
        view = A.NSView.alloc().initWithFrame_(((0, 0), (440, 240)))
        view.addSubview_(label('Existing', 0, 204, 90))
        saved = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((100, 198), (330, 32)), False)
        self.custom_keys = sorted(self.settings['custom_dates'])
        saved.addItemsWithTitles_(['New / selected date'] + self.custom_keys)
        saved.setTarget_(self)
        saved.setAction_('customPick:')
        view.addSubview_(saved)
        view.addSubview_(label('Date', 0, 160, 90))
        date_field = A.NSTextField.alloc().initWithFrame_(((100, 157), (330, 26)))
        chosen = min(self.today, max(retention_start(self.today), self.selected))
        if self.selected_dates:
            chosen = sorted(self.selected_dates)[0]
        date_field.setStringValue_(chosen.isoformat())
        view.addSubview_(date_field)
        view.addSubview_(label('Note', 0, 117, 90))
        note = A.NSTextField.alloc().initWithFrame_(((100, 114), (330, 26)))
        view.addSubview_(note)
        view.addSubview_(label('Treat as', 0, 75, 90))
        kind = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((100, 69), (330, 32)), False)
        kind.addItemsWithTitles_(['Working · Office', 'Working · Leave', 'Working · Not in office', 'Nonworking'])
        view.addSubview_(kind)
        view.addSubview_(label('Removing an override restores normal calendar rules.', 0, 20, 440, size=11))
        self.custom_fields = (date_field, note, kind)
        self.fill_custom(chosen)
        alert.setAccessoryView_(view)
        result = alert.runModal()
        if result == A.NSAlertSecondButtonReturn:
            return
        try:
            day = date.fromisoformat(date_field.stringValue().strip())
            if result == A.NSAlertFirstButtonReturn:
                index = kind.indexOfSelectedItem()
                status = ['office', 'leave', 'not_in_office', None][index]
                self.store.set_custom_date(day, index != 3, note.stringValue(), status)
            elif result == A.NSAlertThirdButtonReturn:
                if day.isoformat() not in self.settings['custom_dates']:
                    raise ValueError('There is no override for this date.')
                restored = {**self.settings, 'custom_dates': dict(self.settings['custom_dates'])}
                restored['custom_dates'].pop(day.isoformat())
                is_working = working_day(day, restored)
                confirm = A.NSAlert.alloc().init()
                confirm.setIcon_(A.NSApp().applicationIconImage())
                confirm.setMessageText_('Remove custom override?')
                confirm.setInformativeText_(f"{day} will become {'a working day; existing attendance stays' if is_working else 'nonworking; its attendance will be removed'}. Note will be removed.")
                confirm.addButtonWithTitle_('Remove')
                confirm.addButtonWithTitle_('Cancel')
                if confirm.runModal() != A.NSAlertFirstButtonReturn:
                    return
                self.store.remove_custom_date(day)
            self.render_dashboard()
        except Exception as error:
            self.error(error)

    def customPick_(self, sender):
        index = sender.indexOfSelectedItem()
        if index:
            self.fill_custom(date.fromisoformat(self.custom_keys[index - 1]))
        else:
            self.fill_custom(self.today)

    @objc.python_method
    def fill_custom(self, day):
        date_field, note, kind = self.custom_fields
        date_field.setStringValue_(day.isoformat())
        override = self.settings['custom_dates'].get(day.isoformat())
        note.setStringValue_(override.get('note', '') if override else '')
        if override and not override['working']:
            kind.selectItemAtIndex_(3)
        else:
            status = self.store.status(day) or 'office'
            kind.selectItemAtIndex_(['office', 'leave', 'not_in_office'].index(status))

    def reminders_(self, sender):
        self.refresh_date()
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Reminder settings')
        alert.setInformativeText_('Times follow Mac’s clock. Weekdays: 0=Mon … 6=Sun. Save installs or updates reminders.')
        for title in ['Save & enable', 'Cancel', 'Disable reminders']:
            alert.addButtonWithTitle_(title)
        view = A.NSView.alloc().initWithFrame_(((0, 0), (420, 100)))
        view.addSubview_(label('Times', 0, 69, 90))
        times = A.NSTextField.alloc().initWithFrame_(((90, 65), (320, 26)))
        times.setStringValue_(', '.join(self.settings['reminder_times']))
        view.addSubview_(times)
        view.addSubview_(label('Weekdays', 0, 27, 90))
        weekdays = A.NSTextField.alloc().initWithFrame_(((90, 23), (320, 26)))
        weekdays.setStringValue_(', '.join(map(str, self.settings['working_weekdays'])))
        view.addSubview_(weekdays)
        alert.setAccessoryView_(view)
        result = alert.runModal()
        try:
            from .scheduling import install, uninstall
            if result == A.NSAlertFirstButtonReturn:
                updated = {**self.settings,
                           'reminder_times': [t.strip() for t in times.stringValue().split(',')],
                           'working_weekdays': [int(d.strip()) for d in weekdays.stringValue().split(',')]}
                save_settings(updated)
                self.settings = updated
                install()
                self.render_dashboard()
            elif result == A.NSAlertThirdButtonReturn:
                uninstall()
        except Exception as error:
            self.error(error)

    @objc.python_method
    def alert(self, title, message):
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_(title)
        alert.setInformativeText_(str(message))
        alert.addButtonWithTitle_('OK')
        alert.runModal()

    @objc.python_method
    def error(self, error):
        self.alert('Attendance', str(error))

    def applicationShouldHandleReopen_hasVisibleWindows_(self, application, visible):
        self.show_dashboard()
        return True

    def windowWillClose_(self, notification):
        A.NSApp().terminate_(None)

    @objc.python_method
    def listen(self, server):
        while True:
            try:
                connection, _ = server.accept()
                with connection:
                    request = connection.recv(100).decode().strip()
                if request == 'dashboard':
                    AppHelper.callAfter(self.show_dashboard)
                elif request == 'remind':
                    AppHelper.callAfter(self.show_widget)
            except OSError:
                return

    def clearSelection_(self, sender):
        if not getattr(self, 'selected_dates', None):
            return

        self.batch_status = self.status_values[
            self.status_picker.indexOfSelectedItem()
        ]
        self.selected_dates.clear()
        self.render_dashboard()


def run(mode='dashboard'):
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    socket_path = DATA / 'ui.sock'
    with (DATA / 'ui.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for attempt in range(20):
                try:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(socket_path))
                        client.sendall(('dashboard' if mode == 'dashboard' else 'remind').encode())
                    return
                except OSError:
                    time.sleep(0.1)
            raise RuntimeError('Attendance is already starting. Try again in a moment.')
        socket_path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX)
        try:
            server.bind(str(socket_path))
            socket_path.chmod(0o600)
            server.listen(4)
            app = A.NSApplication.sharedApplication()
            symbol = A.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                'building.2.fill', 'Attendance'
            )

            if symbol is not None:
                icon = A.NSImage.alloc().initWithSize_((256, 256))
                icon.lockFocus()
                try:
                    symbol.drawInRect_fromRect_operation_fraction_(
                        ((28, 28), (200, 200)),
                        ((0, 0), (0, 0)),
                        A.NSCompositingOperationSourceOver,
                        1.0,
                    )
                    A.NSColor.systemBlueColor().setFill()
                    A.NSRectFillUsingOperation(
                        ((0, 0), (256, 256)),
                        A.NSCompositingOperationSourceIn,
                    )
                finally:
                    icon.unlockFocus()

                app.setApplicationIconImage_(icon)
                app.dockTile().display()
            app.setActivationPolicy_(
                A.NSApplicationActivationPolicyRegular
                if mode == 'dashboard'
                else A.NSApplicationActivationPolicyAccessory
            )
            controller = Controller.alloc().init()
            app.setDelegate_(controller)
            if mode != 'dashboard' and mode != 'preview' and (not working_day(date.today(), controller.settings) or controller.store.status(date.today())):
                return
            threading.Thread(target=controller.listen, args=(server,), daemon=True).start()
            if mode == 'dashboard':
                controller.show_dashboard()
            else:
                controller.show_widget(demo=mode == 'preview')
            AppHelper.runEventLoop()
        finally:
            server.close()
            socket_path.unlink(missing_ok=True)
