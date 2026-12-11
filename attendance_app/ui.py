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
from .core import (DATA, Store, editable_start, editable_end, holiday_name, load_settings,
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
    pass

def hex_color(value):
    value = value.lstrip('#')
    return A.NSColor.colorWithSRGBRed_green_blue_alpha_(
        int(value[0:2], 16) / 255,
        int(value[2:4], 16) / 255,
        int(value[4:6], 16) / 255,
        1.0,
    )


def office_day_icon(size=256):
    """Original OD tile; no SF Symbol artwork is used as app identity."""
    icon = A.NSImage.alloc().initWithSize_((size, size))
    icon.lockFocus()
    try:
        A.NSColor.colorWithSRGBRed_green_blue_alpha_(0.12, 0.30, 0.58, 1.0).setFill()
        A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            ((size * 0.06, size * 0.06), (size * 0.88, size * 0.88)),
            size * 0.20, size * 0.20).fill()
        text = NSAttributedString.alloc().initWithString_attributes_('OD', {
            A.NSFontAttributeName: A.NSFont.boldSystemFontOfSize_(size * 0.32),
            A.NSForegroundColorAttributeName: A.NSColor.whiteColor(),
        })
        measured = text.size()
        text.drawAtPoint_(((size - measured.width) / 2,
                           (size - measured.height) / 2))
        A.NSColor.colorWithSRGBRed_green_blue_alpha_(0.98, 0.64, 0.20, 1.0).setFill()
        A.NSBezierPath.bezierPathWithOvalInRect_(
            ((size * 0.73, size * 0.73), (size * 0.12, size * 0.12))).fill()
    finally:
        icon.unlockFocus()
    return icon


STATUS_COLORS = {
    'on_day_office': '#DCFCE7',
    'later_office': '#DBEAFE',
    'leave': '#CCFBF1',
    'projected_office': '#FFEDD5',
    'projected_leave': '#EDE9FE',
}


def attendance_fill(day, status, updated_on, today=None):
    today = today or date.today()
    if status == 'leave':
        key = 'projected_leave' if day > today else 'leave'
        return hex_color(STATUS_COLORS[key])
    if status == 'office':
        if day > today:
            key = 'projected_office'
        else:
            # An advance plan matures into an on-day record automatically.
            key = 'on_day_office' if updated_on and updated_on <= day else 'later_office'
        return hex_color(STATUS_COLORS[key])
    return A.NSColor.controlBackgroundColor()


def report_value(report):
    if report['average'] is None:
        return 'N/A'
    return f"{report['average']:.2f} days/week ({report['percentage']:.1f}%)"


def guidance_text(title, guidance):
    if not guidance['working_days']:
        return f'{title} · No working days'

    parts = []
    planned = guidance['planned_office_days']

    for average, goal in guidance['goals'].items():
        needed = goal['needed_from_actual']

        if needed == 0:
            text = 'reached'
        else:
            text = f'{needed} more needed'
            if planned:
                text += f' ({planned} already planned)'
            if not goal['achievable']:
                text += ' — not enough remaining working days'

        parts.append(f'{average}/wk: {text}')

    return f'{title} · ' + '  |  '.join(parts)


def legend_item(view, title, x, y, fill=None, custom=False):
    swatch = A.NSView.alloc().initWithFrame_(((x, y + 5), (12, 12)))
    swatch.setWantsLayer_(True)
    layer = swatch.layer()
    layer.setCornerRadius_(3)

    background = (
        hex_color(fill)
        if fill
        else A.NSColor.controlBackgroundColor()
    )
    border = (
        A.NSColor.labelColor()
        if custom
        else A.NSColor.separatorColor()
    )
    layer.setBackgroundColor_(background.CGColor())
    layer.setBorderColor_(border.CGColor())
    layer.setBorderWidth_(2.0 if custom else 1.0)

    view.addSubview_(swatch)
    caption = label(title, x + 22, y, 150, height=20, size=10)
    caption.cell().setUsesSingleLineMode_(True)
    view.addSubview_(caption)

def install_menu():
    main = A.NSMenu.alloc().init()

    app_item = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        'Office Day', None, '',
    )
    app_menu = A.NSMenu.alloc().initWithTitle_('Office Day')
    app_menu.addItemWithTitle_action_keyEquivalent_(
        'Quit Office Day', 'terminate:', 'q',
    )
    app_item.setSubmenu_(app_menu)
    main.addItem_(app_item)

    edit_item = A.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
        'Edit', None, '',
    )
    edit_menu = A.NSMenu.alloc().initWithTitle_('Edit')

    for title, action, key in [
        ('Undo', 'undo:', 'z'),
        ('Cut', 'cut:', 'x'),
        ('Copy', 'copy:', 'c'),
        ('Paste', 'paste:', 'v'),
        ('Select All', 'selectAll:', 'a'),
    ]:
        item = edit_menu.addItemWithTitle_action_keyEquivalent_(
            title, action, key,
        )
        item.setTarget_(None)
        item.setKeyEquivalentModifierMask_(A.NSEventModifierFlagCommand)

    edit_item.setSubmenu_(edit_menu)
    main.addItem_(edit_item)
    A.NSApp().setMainMenu_(main)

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
            self.dashboard_timer = None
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
        for text, x, action, hint in [('↗', 313, 'open:', 'Open Office day planner'),
                                     ('×', 348, 'dismiss:', 'Dismiss until the next reminder')]:
            control = button(text, x, 75, 26, self, action, height=26)
            control.setBordered_(False)
            control.setFont_(A.NSFont.systemFontOfSize_(17))
            control.setToolTip_(hint)
            view.addSubview_(control)
        month_start = self.today.replace(day=1)
        month_end = shift_month(month_start, 1) - timedelta(days=1)

        report = self.store.report(
            month_start,
            month_end,
            self.settings,
            self.today,
        )
        avg = report_value(report)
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
                raise ValueError('Date changed. Reopen office-day before answering.')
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
        install_menu()
        app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
        self.refresh_date()
        if self.panel:
            self.panel.orderOut_(None)
        if self.timer:
            self.timer.invalidate()
        if self.window is None:
            style = A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskClosable | A.NSWindowStyleMaskMiniaturizable
            self.window = DashboardWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (760, 642)), style, A.NSBackingStoreBuffered, False)
            self.window.setTitle_('Office day planner')
            self.window.setReleasedWhenClosed_(False)
            self.window.setDelegate_(self)
            self.window.center()
        self.render_dashboard()
        self.window.setHidesOnDeactivate_(False)

        if self.window.isMiniaturized():
            self.window.deminiaturize_(None)

        A.NSApp().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        if self.dashboard_timer is None:
            self.dashboard_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                30, self, 'refreshDashboard:', None, True)

    def refreshDashboard_(self, timer):
        if self.window is not None and date.today() != self.today:
            self.render_dashboard()

    @objc.python_method
    def render_dashboard(self):
        self.refresh_date()
        view = self.window.contentView()
        for child in list(view.subviews()):
            child.removeFromSuperview()
        view.addSubview_(label('Office day planner', 24, 651, 420, 30, 24))
        columns = [
            ('Period', 24, 165),
            ('Average / week · %', 195, 190),
            ('Credited days', 415, 130),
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
                else f"{report['average']:.2f} ({report['percentage']:.1f}%)"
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

        separator = A.NSBox.alloc().initWithFrame_(((24, 555), (712, 1)))
        separator.setBoxType_(A.NSBoxSeparator)
        view.addSubview_(separator)
        view.addSubview_(label('Quarter report', 24, 525, 140))
        self.quarters = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((157, 518), (180, 32)), False)
        self.quarter_dates = [shift_quarter(quarter_start(self.today), -n) for n in range(5)]
        self.quarters.addItemsWithTitles_([f"Q{(d.month - 1)//3 + 1} {d.year}" for d in self.quarter_dates])
        view.addSubview_(self.quarters)
        view.addSubview_(button('Show', 345, 518, 75, self, 'quarter:'))
        view.addSubview_(button('Settings', 633, 644, 100, self, 'settings:'))
        item = button('🧑‍💼', 530, 644, 44, self, 'assistant:')
        item.setToolTip_('Personal assistant')
        view.addSubview_(item)
        view.addSubview_(button('Readme', 565, 644, 75, self, 'guide:'))
        previous = button('‹', 24, 485, 48, self, 'previous:')
        previous.setEnabled_(shift_month(self.month, -1) >= retention_start(self.today))
        view.addSubview_(previous)
        view.addSubview_(label(self.month.strftime('%B %Y'), 85, 488, 440, size=18))
        following = button('›', 677, 485, 48, self, 'next:')
        following.setEnabled_(shift_month(self.month, 1) <= editable_end(self.today).replace(day=1))
        view.addSubview_(following)
        records = self.store.records(self.month, shift_month(self.month, 1) - timedelta(days=1))
        details = self.store.record_details(self.month, shift_month(self.month, 1) - timedelta(days=1))
        for col, name in enumerate(['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']):
            view.addSubview_(label(name, 29 + col * 101, 457, 92))
        weeks = calendar.Calendar(firstweekday=6).monthdatescalendar(
            self.month.year, self.month.month
        )
        row_pitch = min(40, 155 // max(1, len(weeks) - 1))
        for row, week in enumerate(weeks):
            for col, day in enumerate(week):
                if day.month != self.month.month:
                    continue

                holiday = holiday_name(day, self.settings)
                marker = {
                    'office': '✅',
                    'leave': '🧳',
                }.get(records.get(day), '')

                override = self.settings.get('custom_dates', {}).get(day.isoformat())
                if override and not override['working']:
                    text = f"{day.day}\n{override.get('note') or 'Nonworking'}"
                elif holiday and not override:
                    text = f'{day.day}\n{holiday}'
                elif not working_day(day, self.settings):
                    text = str(day.day)
                else:
                    text = f'{day.day} · {marker}' if marker else str(day.day)

                enabled = (
                    editable_start(self.today) <= day <= editable_end(self.today)
                    and working_day(day, self.settings)
                )

                item = button(
                    text,
                    24 + col * 101,
                    414 - row * row_pitch,
                    96,
                    self,
                    'select:',
                    day.toordinal(),
                    row_pitch - 3,
                )
                item.setTitle_('')
                item.setEnabled_(enabled)
                item.setBordered_(False)
                item.setWantsLayer_(True)

                layer = item.layer()
                layer.setCornerRadius_(8.0)

                status = records.get(day)
                has_status_fill = status in ('office', 'leave')

                background = attendance_fill(day, status, details.get(day, {}).get('updated_on'), self.today)

                if enabled:
                    border = A.NSColor.separatorColor()
                    border_width = 1.0
                else:
                    border = A.NSColor.clearColor()
                    border_width = 0.0

                if override:
                    border = A.NSColor.labelColor()
                    border_width = 2.0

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

                frame = item.frame()
                cell_height = frame.size.height

                # Date number at the top left.
                number = label(
                    str(day.day),
                    7, cell_height - 21, 28,
                    height=17, size=12,
                )
                number.setTextColor_(foreground)
                item.addSubview_(number)

                # Attendance icon at the bottom right.
                if marker:
                    status_icon = label(
                        marker,
                        frame.size.width - 29, 4, 24,
                        height=22, size=16,
                    )
                    item.addSubview_(status_icon)

                if '\n' in text:
                    description = label(
                        text.split('\n', 1)[1],
                        7, 3, frame.size.width - 14,
                        height=max(16, cell_height - 25), size=9,
                    )
                    description.setTextColor_(foreground)
                    description.cell().setWraps_(True)
                    item.addSubview_(description)
                    
                if override and override.get('note'):
                    item.setToolTip_(override['note'])

                # Always add the date, whether editable or disabled.
                view.addSubview_(item)
        month_end = shift_month(self.month, 1) - timedelta(days=1)
        report = self.store.report(self.month, month_end, self.settings, today=self.today)
        summaries = [(f'{self.month:%B %Y} actual', report)]
        projected_month = self.store.report(
            self.month, month_end, self.settings, today=self.today, projected=True)
        if projected_month['has_future_working_days']:
            summaries.append((f'{self.month:%B %Y} projected', projected_month))
        quarter = quarter_start(self.month)
        projected_quarter = self.store.report(
            quarter, shift_quarter(quarter, 1) - timedelta(days=1),
            self.settings, today=self.today, projected=True)
        if projected_quarter['has_future_working_days']:
            summaries.append((f'Q{(quarter.month - 1)//3 + 1} {quarter.year} projected', projected_quarter))
        summary_y = 414 - (len(weeks) - 1) * row_pitch - 25
        for title, result in summaries:
            summary = label(
                f"{title}: {report_value(result)}   ·   "
                f"{result['office_days']} credited / {result['working_days']} working days",
                24, summary_y, 710, height=17, size=12)
            summary.setAlignment_(A.NSTextAlignmentCenter)
            view.addSubview_(summary)
            summary_y -= 21
        guidance_periods = []
        if month_end >= self.today:
            guidance_periods.append((self.month.strftime('%B'), self.month, month_end))
        current_quarter = quarter_start(self.today)
        guidance_periods.append((
            f'Q{(current_quarter.month - 1)//3 + 1} {current_quarter.year}',
            current_quarter, shift_quarter(current_quarter, 1) - timedelta(days=1)))
        for title, start, end in guidance_periods:
            guidance = self.store.attendance_guidance(
                start, end, self.settings, today=self.today)
            caption = label(guidance_text(title, guidance),
                            24, summary_y, 710, height=17, size=11)
            caption.setAlignment_(A.NSTextAlignmentCenter)
            caption.setToolTip_(
                'More needed = additional attendance credit required after recorded attendance through today. '
                'Already planned = credit from future Office dates and, when enabled, future Leave dates. '
                'Planned credit is included in the more-needed number, not added on top. '
                'Leave always stays in the working-day denominator. '
                'Custom working/nonworking dates affect projected working days. '
                'Availability includes today and keeps existing Leave plans unchanged.')
            view.addSubview_(caption)
            summary_y -= 21
        legend_y = summary_y - 10
        legend_item(view, 'Office',            24, legend_y, STATUS_COLORS['on_day_office'])
        legend_item(view, 'Later office',     204, legend_y, STATUS_COLORS['later_office'])
        legend_item(view, 'Leave',            384, legend_y, STATUS_COLORS['leave'])
        legend_item(view, 'Unmarked',         564, legend_y)
        legend_item(view, 'Planned office',   24, legend_y - 22, STATUS_COLORS['projected_office'])
        legend_item(view, 'Planned leave',    204, legend_y - 22, STATUS_COLORS['projected_leave'])
        legend_item(view, 'Custom label',      384, legend_y - 22, custom=True,)
        # Keep room for the two guidance lines.
        for child in view.subviews():
            frame = child.frame()
            child.setFrameOrigin_((frame.origin.x, frame.origin.y - 58))
        credit = label(
            'Developed by: hemanto_bora@comcast.com',
            420, 4, 313, height=16, size=10,
        )
        credit.setAlignment_(A.NSTextAlignmentRight)
        credit.setTextColor_(A.NSColor.secondaryLabelColor())
        view.addSubview_(credit)


    def select_(self, sender):
        try:
            self.refresh_date()
            day = date.fromordinal(sender.tag())
            current = self.store.status(day)
            next_status = {'office': 'leave', 'leave': 'unrecorded'}.get(current, 'office')
            self.store.set(day, next_status, self.settings, today=self.today)
            self.selected = day  # Default date in the Custom dates editor.
            self.render_dashboard()
        except Exception as error:
            self.error(error)

    def previous_(self, sender):
        candidate = shift_month(self.month, -1)
        if candidate >= retention_start(date.today()):
            self.month = candidate
            self.render_dashboard()

    def next_(self, sender):
        candidate = shift_month(self.month, 1)
        if candidate <= editable_end(date.today()).replace(day=1):
            self.month = candidate
            self.render_dashboard()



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
                text = f"{report_value(report)}\n{report['office_days']} credited / {report['working_days']} working days\n{report['start']} through {report['end']}"
            self.alert('Quarter average', text)
        except Exception as error:
            self.error(error)

    def assistant_(self, sender):
        from .assistant import configuration
        from .assistant_ui import AssistantController, configure
        if not configuration(self.store.directory).get('enabled'):
            configure(self)
            if not configuration(self.store.directory).get('enabled'):
                return
        if not hasattr(self, 'assistant_window'):
            self.assistant_window = AssistantController.alloc().init().setup(self)
        self.assistant_window.show()

    def settings_(self, sender):
        existing = getattr(self, 'settings_window', None)
        if existing is not None:
            existing.makeKeyAndOrderFront_(None)
            A.NSApp().activateIgnoringOtherApps_(True)
            return

        style = (
            A.NSWindowStyleMaskTitled
            | A.NSWindowStyleMaskClosable
        )
        self.settings_window = (
            A.NSWindow.alloc()
            .initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (340, 390)),
                style,
                A.NSBackingStoreBuffered,
                False,
            )
        )
        window = self.settings_window
        window.setTitle_('Office Day settings')
        window.setReleasedWhenClosed_(False)
        window.center()

        view = window.contentView()
        view.addSubview_(
            label('Settings', 24, 344, 292, 28, 20)
        )

        actions = [
            ('Reminders…', 0),
            ('Holidays & Leaves…', 1),
            ('Custom dates…', 2),
            ('Assistant settings…', 3),
            ('Export attendance CSV…', 4),
            ('Import attendance CSV…', 5),
        ]

        y = 301
        for title, tag in actions:
            item = button(
                title, 24, y, 292,
                self, 'settingsAction:', tag, 40,
            )
            item.setBezelStyle_(A.NSBezelStyleRegularSquare)
            item.setBezelColor_(A.NSColor.systemBlueColor())
            view.addSubview_(item)
            y -= 42

        separator = A.NSBox.alloc().initWithFrame_(
            ((24, 76), (292, 1))
        )
        separator.setBoxType_(A.NSBoxSeparator)
        view.addSubview_(separator)

        item = button(
            'Clear attendance data…',
            24, 25, 292,
            self, 'settingsAction:', 6, 40,
        )
        item.setBezelStyle_(A.NSBezelStyleRegularSquare)
        item.setBezelColor_(A.NSColor.systemRedColor())
        view.addSubview_(item)

        window.makeKeyAndOrderFront_(None)
        A.NSApp().activateIgnoringOtherApps_(True)

    def settingsAction_(self, sender):
        index = sender.tag()

        # Hide this window before showing the selected dialog.
        self.settings_window.orderOut_(None)

        if index == 3:
            from .assistant_ui import configure
            configure(self)
            return

        handlers = {
            0: self.reminders_,
            1: self.holidays_,
            2: self.customDates_,
            4: self.exportData_,
            5: self.importData_,
            6: self.clearData_,
        }
        handlers[index](sender)

    def importData_(self, sender):
        panel = A.NSOpenPanel.openPanel()
        panel.setTitle_('Import attendance CSV')
        panel.setAllowedFileTypes_(['csv'])
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        if panel.runModal() != A.NSModalResponseOK:
            return
        confirm = A.NSAlert.alloc().init()
        confirm.setIcon_(A.NSApp().applicationIconImage())
        confirm.setMessageText_('Import attendance data?')
        confirm.setInformativeText_(
            'Matching dates will be replaced; other attendance and all settings '
            'will be kept. Imported entries are recorded as edits made today, '
            'so past Office entries will use the later-office color. '
            'The whole file is validated before saving.'
        )
        confirm.addButtonWithTitle_('Cancel')
        confirm.addButtonWithTitle_('Import')
        if confirm.runModal() != A.NSAlertSecondButtonReturn:
            return
        try:
            self.refresh_date()
            count = self.store.import_csv(panel.URL().path(), today=self.today)
            self.render_dashboard()
            self.alert('Import complete', f'Imported {count} dates.')
        except Exception as error:
            self.error(error)

    def exportData_(self, sender):
        panel = A.NSSavePanel.savePanel()
        panel.setTitle_('Export attendance CSV')
        panel.setNameFieldStringValue_(f'office-day-{date.today().isoformat()}.csv')
        panel.setAllowedFileTypes_(['csv'])
        panel.setCanCreateDirectories_(True)
        if panel.runModal() != A.NSModalResponseOK:
            return
        try:
            count = self.store.export_csv(panel.URL().path())
            self.alert('Export complete', f'Exported {count} dates to the CSV file.')
        except Exception as error:
            self.error(error)

    def clearData_(self, sender):
        confirm = A.NSAlert.alloc().init()
        confirm.setIcon_(A.NSApp().applicationIconImage())
        confirm.setMessageText_('Clear all attendance data?')
        confirm.setInformativeText_(
            'This permanently deletes recorded and planned Office, Leave, and '
            'No answers, including attendance on custom dates. Settings, '
            'reminder schedules, holiday preferences, and custom date notes '
            'and working-day rules will be kept.'
        )
        confirm.addButtonWithTitle_('Cancel')
        confirm.addButtonWithTitle_('Clear attendance data')
        if confirm.runModal() != A.NSAlertSecondButtonReturn:
            return
        try:
            self.store.clear_attendance()
            self.render_dashboard()
        except Exception as error:
            self.error(error)

    def guide_(self, sender):
        from .assistant_ui import styled_message
        guide = """
## Record and plan

- Click a date to cycle through **Office → Leave → Unmarked**.
- Each click saves immediately.
- Plan future dates through the end of the current quarter.
- Unmarked working days count as no office attendance.

## Calendar colors

- **Green:** Office recorded on or before that date.
- **Light blue:** Office recorded or changed after that date.
- **Turquoise:** Leave.
- **Peach:** Planned Office.
- **Lavender:** Planned Leave.

Future plans become actual attendance when their date arrives.
Dates with a custom rule have a darker border; hover to read the note.

## Averages and progress

Your average shows credited attendance days per five working days.
The percentage shows credited attendance as a share of working days.

Actual results include attendance through today and use the full
month, quarter, or year’s working days. Projections include future
plans. Unmarked future dates receive no attendance credit.

The guidance shows how many additional credited days you need
to reach an average of **3 or 4 days per week**. Existing plans
appear in parentheses when available.

## Holidays and leave

Choose which holidays your workplace observes in **Holidays & Leaves**.

Leave remains a working day for attendance calculations.
The leave checkbox controls whether Leave counts toward office attendance:
**unchecked gives no credit; checked gives office attendance credit**.

Use **Custom dates** for exceptions such as snow days.
Changing a date’s attendance mark preserves its custom working-day rule.

## Reminders

- **Yes:** Records Office.
- **No:** Records your answer and stops reminders for that day.
  The calendar still looks unmarked.
- **Not yet** or **Dismiss:** Leaves the day unanswered,
  allowing a later reminder.

Dates already marked Office or Leave do not need another answer.

## Personal assistant

The assistant is optional. The planner works without it.

Enable it in **Assistant settings** by providing your model,
provider URL, and API key. You can also connect search or other
services through the MCP connections field.

Ask about reports, office-day plans, or leave.
Suggested attendance changes are saved only after you review
the preview and click **Apply**. External service calls ask
for approval.

Chat history lasts only for the current session.
Relevant planner information is sent to your chosen provider
when you use the assistant.

## Your data

Attendance and preferences are saved on this Mac.
History covers the current quarter and four previous quarters.

Use Settings to **export or import a CSV**.
**Clear attendance data** removes attendance marks while keeping
your preferences and custom calendar rules.
"""

        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Using Office Day')
        alert.addButtonWithTitle_('Done')

        scroll = A.NSScrollView.alloc().initWithFrame_(
            ((0, 0), (540, 480))
        )
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)

        text = A.NSTextView.alloc().initWithFrame_(
            ((0, 0), (520, 480))
        )
        text.setEditable_(False)
        text.setSelectable_(True)
        text.setVerticallyResizable_(True)
        text.setHorizontallyResizable_(False)
        text.setTextContainerInset_((10, 10))
        text.textContainer().setContainerSize_(
            (520, float('inf'))
        )
        text.textContainer().setWidthTracksTextView_(True)
        text.textStorage().setAttributedString_(
            styled_message('Guide', guide)
        )

        scroll.setDocumentView_(text)
        alert.setAccessoryView_(scroll)
        alert.runModal()

    def holidays_(self, sender):
        self.refresh_date()
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Holidays & Leaves')
        alert.setInformativeText_('Checked = nonworking holiday, including its observed date. Unchecked = use normal weekdays. Custom dates take precedence. Saved attendance is preserved; reports recalculate.')
        alert.addButtonWithTitle_('Save')
        alert.addButtonWithTitle_('Cancel')
        options = holiday_options(self.today.year)
        height = len(options) * 27 + 94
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
        separator = A.NSBox.alloc().initWithFrame_(((0, 72), (440, 1)))
        separator.setBoxType_(A.NSBoxSeparator)
        view.addSubview_(separator)
        leaves = A.NSButton.alloc().initWithFrame_(((0, 40), (440, 25)))
        leaves.setButtonType_(A.NSButtonTypeSwitch)
        leaves.setTitle_('Count leave as office attendance')
        leaves.setState_(A.NSControlStateValueOn if self.settings['leave_counts_as_office']
                         else A.NSControlStateValueOff)
        view.addSubview_(leaves)
        view.addSubview_(label('Unchecked: no office credit. Leave always counts as a working day.',
                              0, 10, 440, size=10))
        alert.setAccessoryView_(view)
        if alert.runModal() == A.NSAlertFirstButtonReturn:
            try:
                visible_keys = {key for key, _ in options}
                excluded = set(self.settings['ignored_holidays']) - visible_keys
                excluded.update(key for key, control in controls if control.state() == A.NSControlStateValueOff)
                self.store.set_holiday_leave_policy(excluded, leaves.state() == A.NSControlStateValueOn)
                self.render_dashboard()
            except Exception as error:
                self.error(error)

    def customDates_(self, sender):
        self.refresh_date()
        alert = A.NSAlert.alloc().init()
        alert.setIcon_(A.NSApp().applicationIconImage())
        alert.setMessageText_('Custom date')
        alert.setInformativeText_('Override a holiday or weekday with a note. Working choices save attendance. Nonworking removes that date’s attendance. Dates must be retained or within the current quarter.')
        for title in ['Save', 'Cancel', 'Remove override']:
            alert.addButtonWithTitle_(title)
        view = A.NSView.alloc().initWithFrame_(((0, 0), (440, 240)))
        view.addSubview_(label('Existing', 0, 204, 90))
        saved = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((100, 198), (330, 32)), False)
        self.custom_keys = sorted(self.settings['custom_dates'])
        saved.addItemsWithTitles_(['New / last clicked date'] + self.custom_keys)
        saved.setTarget_(self)
        saved.setAction_('customPick:')
        view.addSubview_(saved)
        view.addSubview_(label('Date', 0, 160, 90))
        date_field = A.NSTextField.alloc().initWithFrame_(((100, 157), (330, 26)))
        chosen = min(editable_end(self.today), max(retention_start(self.today), self.selected))
        date_field.setStringValue_(chosen.isoformat())
        view.addSubview_(date_field)
        view.addSubview_(label('Note', 0, 117, 90))
        note = A.NSTextField.alloc().initWithFrame_(((100, 114), (330, 26)))
        view.addSubview_(note)
        view.addSubview_(label('Treat as', 0, 75, 90))
        kind = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((100, 69), (330, 32)), False)
        kind.addItemsWithTitles_(['Working · Office', 'Working · Leave', 'Working · Unmarked', 'Nonworking'])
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
                status = ['office', 'leave', 'unrecorded', None][index]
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
            status = self.store.status(day)
            kind.selectItemAtIndex_({'office': 0, 'leave': 1}.get(status, 2))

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
        self.alert('Office day planner', str(error))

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
            raise RuntimeError('office-day is already starting. Try again in a moment.')
        socket_path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX)
        try:
            server.bind(str(socket_path))
            socket_path.chmod(0o600)
            server.listen(4)
            app = A.NSApplication.sharedApplication()
            app.setApplicationIconImage_(office_day_icon())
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
