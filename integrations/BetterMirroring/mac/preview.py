"""Native AirPlay preview. Input requires confirmation in this window."""
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from math import ceil

import AppKit as A
import CoreBluetooth as CB
import Foundation as F
import Quartz as Q
import objc

from peripheral import Peripheral, RECONNECT_SECONDS
from existing import ExistingLink
from dashboard import Dashboard
from agent_access import AgentAccess
from devices import Phone
from reload_state import RELOAD_NOTIFICATION, requested, save_if_requested
from session import APP_NAME, Controls, Session, SPECIAL_KEYS
from control_picker import CONTROL_HINT, CONTROL_MENU
from preview_ui import (BRAND, INK, MUTED, PAIRING_PATH, PAIRING_TIP, PAPER, ZOOM_REQUIRED, PairingGuide, SettingsSheet, Welcome,
                        appearance_index, apply_appearance, artwork, button, label, session_button)


def image_for_frame(frame):
    """Keep the latest frame in memory. PyAV buffers can have padded rows."""
    plane = frame.reformat(format="bgra").planes[0]
    payload = F.NSData.dataWithBytes_length_(plane, plane.buffer_size)
    image = Q.CGImageCreate(frame.width, frame.height, 8, 32, plane.line_size,
                            Q.CGColorSpaceCreateDeviceRGB(),
                            Q.kCGBitmapByteOrder32Little | Q.kCGImageAlphaNoneSkipFirst,
                            Q.CGDataProviderCreateWithCFData(payload), None, False,
                            Q.kCGRenderingIntentDefault)
    return A.NSImage.alloc().initWithCGImage_size_(image, (frame.width, frame.height))


def editing_shortcut(event):
    """Allow text editing in the phone without forwarding general Mac shortcuts."""
    flags = event.modifierFlags()
    cmd = bool(flags & A.NSEventModifierFlagCommand)
    opt = bool(flags & A.NSEventModifierFlagOption)
    shift = bool(flags & A.NSEventModifierFlagShift)
    if flags & A.NSEventModifierFlagControl or (cmd and opt):
        return None
    key = SPECIAL_KEYS.get(event.keyCode())
    prefix = "cmd+" if cmd else "option+" if opt else ""
    if key in ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown") and (prefix or shift):
        return prefix + ("shift+" if shift else "") + key.removeprefix("Arrow").lower()
    if not shift and ((opt and key in ("Backspace", "Delete")) or (cmd and key == "Backspace")):
        return prefix + key
    if cmd:
        letter = (event.charactersIgnoringModifiers() or "").lower()
        if letter in ("a", "c", "v", "x", "z") and not shift:
            return "cmd+" + letter
        if letter == "z" and shift:
            return "cmd+shift+z"
    return None


@dataclass
class ControlRetry:
    """One user-initiated recovery. Only the owning tab's timer can advance it."""
    context: tuple | None = None
    sender: str | None = None
    attempt: int = 1
    next_at: float | None = None

    def matches(self, context, sender, live):
        if not context or self.context != context:
            return False
        # Bluetooth setup can precede the first AirPlay frame. Pin the
        # first sender on this same receiver and screen exactly once.
        if self.sender is None and (sender or live):
            self.sender = sender
        return self.sender is None or self.sender == sender

    def schedule(self, now):
        if self.next_at is None:
            self.next_at = now + min(10 * self.attempt, 30)

    def advance(self):
        self.attempt += 1
        self.next_at = None

    def progress(self, now):
        if self.next_at is None:
            return f"Reconnecting · Try {self.attempt}"
        return f"Try {self.attempt} · Next in {max(0, ceil(self.next_at - now))}s"


@dataclass(frozen=True)
class VerifiedTarget:
    """Remember the user's choice only for this uninterrupted video stream."""
    session: Session
    receiver: object
    screen: object
    sender: str
    phone: Phone
    key: str
    name: str

    def matches(self, pane):
        return (pane.session is self.session and not self.session.stopping
                and self.session.receiver is self.receiver
                and self.screen is pane.video_screen and self.session.screen is self.screen
                and self.screen.usable() and pane.sender_name() == self.sender
                and pane.phone is self.phone and self.phone.subscriber == self.key
                and (not self.phone.slot or (pane.dashboard and
                     pane.dashboard.book.saved.get(self.phone.slot) is self.phone))
                and pane.allowed_peer(self.key))

    def description(self):
        return f"{self.name} (…{self.key[-6:]})"


@dataclass(frozen=True)
class ControlChoice:
    """The specific receiver and Bluetooth destination shown for one confirmation."""
    session: Session
    device: Peripheral
    receiver: str
    target: object
    key: str
    name: str
    saved: str
    screen: object
    sender_name: str

    @property
    def label(self):
        return self.name or self.saved or "Paired iPhone"

    def help(self):
        saved = f"{self.saved} · " if self.saved and self.saved != self.label else ""
        detail = (f"Bluetooth · {saved}{self.label} (…{self.key[-6:]})\n"
                  f"Enable only if this iPhone is mirroring to {self.receiver}.")
        if not self.device.link:
            detail += "\nOnly continue if you paired this iPhone with matching codes."
        return detail


class Canvas(A.NSImageView):
    def acceptsFirstResponder(self):
        return True

    @objc.python_method
    def highlight(self, focused):
        if self.owner.dashboard and self is self.owner.tile.canvas:
            if focused:
                self.owner.dashboard.engage(self.owner)
            self.owner.tile.card.focused = focused
            self.owner.tile.card.setNeedsDisplay_(True)

    def becomeFirstResponder(self):
        accepted = objc.super(Canvas, self).becomeFirstResponder()
        self.highlight(accepted)
        return accepted

    def resignFirstResponder(self):
        self.highlight(False)
        if self.owner.controls:
            self.owner.controls.release()
        return objc.super(Canvas, self).resignFirstResponder()

    @objc.python_method
    def touch(self, event, phase):
        if phase == "down" and not self.owner.controls:
            self.owner.input_blocked("Tap")
            return
        if self.owner.controls and self.window().isKeyWindow() and not self.isHiddenOrHasHiddenAncestor():
            if phase == "down" and self.owner.dashboard:
                self.owner.dashboard.engage(self.owner)
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            self.owner.controls.contact(phase, point, self.bounds().size)

    def mouseDown_(self, event):
        if self.owner.dashboard and self.owner.dashboard.in_grid and not self.owner.controls:
            self.owner.dashboard.show(self.owner)
            return
        self.window().makeFirstResponder_(self)
        self.touch(event, "down")

    def mouseDragged_(self, event):
        self.touch(event, "move")

    def mouseUp_(self, event):
        self.touch(event, "up")

    @objc.python_method
    def handle_edit(self, event):
        window = self.window()
        if (not self.owner.controls or not window or not window.isKeyWindow() or self.isHiddenOrHasHiddenAncestor()
                or A.NSIsEmptyRect(self.visibleRect())
                or window.firstResponder() != self):
            return False
        combo = editing_shortcut(event)
        if not combo:
            return False
        self.owner.controls.shortcut(combo)
        return True

    def performKeyEquivalent_(self, event):
        # AppKit routes Command combinations here before keyDown:.
        return self.handle_edit(event) or objc.super(Canvas, self).performKeyEquivalent_(event)

    def keyDown_(self, event):
        if self.handle_edit(event):
            return
        if event.modifierFlags() & (A.NSEventModifierFlagCommand | A.NSEventModifierFlagControl
                                    | A.NSEventModifierFlagOption):
            return
        if not self.owner.controls:
            self.owner.input_blocked("Key")
            return
        if (self.window().isKeyWindow() and self.window().firstResponder() == self
                and not self.isHiddenOrHasHiddenAncestor() and not A.NSIsEmptyRect(self.visibleRect())):
            try:
                self.owner.controls.key(event.keyCode(), event.characters() or "")
            except ValueError:
                self.owner.message("Use US English keyboard characters.")


def menu(owner):
    bar = A.NSMenu.new()
    app_menu = A.NSMenu.new()
    bar.addItemWithTitle_action_keyEquivalent_("", None, "").setSubmenu_(app_menu)
    app_menu.addItemWithTitle_action_keyEquivalent_("Settings…", "settings:", ",").setTarget_(owner)
    app_menu.addItem_(A.NSMenuItem.separatorItem())
    app_menu.addItemWithTitle_action_keyEquivalent_("Hide " + APP_NAME, "hide:", "h")
    app_menu.addItem_(A.NSMenuItem.separatorItem())
    app_menu.addItemWithTitle_action_keyEquivalent_("Quit " + APP_NAME, "terminate:", "q")
    file_menu = A.NSMenu.alloc().initWithTitle_("File")
    bar.addItemWithTitle_action_keyEquivalent_("File", None, "").setSubmenu_(file_menu)
    file_menu.addItemWithTitle_action_keyEquivalent_("Add a Phone…", "add:", "t").setTarget_(owner)
    file_menu.addItem_(A.NSMenuItem.separatorItem())
    file_menu.addItemWithTitle_action_keyEquivalent_("Close Tab", "closeActiveTab:", "w").setTarget_(owner)
    file_menu.addItemWithTitle_action_keyEquivalent_("Close Window", "performClose:", "W")
    window = A.NSMenu.alloc().initWithTitle_("Window")
    bar.addItemWithTitle_action_keyEquivalent_("Window", None, "").setSubmenu_(window)
    window.addItemWithTitle_action_keyEquivalent_("Minimize", "performMiniaturize:", "m")
    window.addItem_(A.NSMenuItem.separatorItem())
    for title, key, step in (("Previous Tab", "{", -1), ("Next Tab", "}", 1)):
        item = window.addItemWithTitle_action_keyEquivalent_(title, "stepTab:", key)
        item.setTarget_(owner)
        item.setTag_(step)
        # AppKit represents Shift-Tab with a distinct character.
        tab = A.NSBackTabCharacter if step < 0 else A.NSTabCharacter
        alternate = window.addItemWithTitle_action_keyEquivalent_(title, "stepTab:", tab)
        alternate.setKeyEquivalentModifierMask_(A.NSEventModifierFlagControl)
        alternate.setTarget_(owner)
        alternate.setTag_(step)
        alternate.setHidden_(True)
        alternate.setAllowsKeyEquivalentWhenHidden_(True)
    for number in range(1, 10):
        title = "Last Tab" if number == 9 else f"Tab {number}"
        item = window.addItemWithTitle_action_keyEquivalent_(title, "numberedTab:", str(number))
        item.setTarget_(owner)
        item.setTag_(number)
        item.setHidden_(True)
        item.setAllowsKeyEquivalentWhenHidden_(True)
    A.NSApp.setMainMenu_(bar)


class Preview(F.NSObject):
    agent = None
    dashboard = None
    close_when_stopped = False
    reloaded_from = None

    def applicationDidFinishLaunching_(self, note):
        apply_appearance(appearance_index())
        self.make_window()
        Dashboard.new().build(self)
        menu(self.dashboard)
        F.NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self, "reloadApp:", RELOAD_NOTIFICATION, str(F.NSProcessInfo.processInfo().processIdentifier()))
        if len(sys.argv) == 3 and sys.argv[1] == "--restore-tabs":
            self.dashboard.restore(sys.argv[2])
        self.window.makeKeyAndOrderFront_(None)
        A.NSApp.activateIgnoringOtherApps_(True)

    def reloadApp_(self, notification):
        if requested():
            A.NSApp.terminate_(None)

    @objc.python_method
    def make_window(self, window=None):
        if window is None:
            self.create_window()
            self.view = self.window.contentView()
        else:
            self.window = window
            self.view = A.NSView.alloc().initWithFrame_(window.contentView().bounds())
        self.build_view(self.view)

    @objc.python_method
    def create_window(self):
        height = min(842, A.NSScreen.mainScreen().visibleFrame().size.height - 90)
        style = (A.NSWindowStyleMaskTitled | A.NSWindowStyleMaskResizable |
                 A.NSWindowStyleMaskMiniaturizable | A.NSWindowStyleMaskClosable)
        self.window = A.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (414, height)), style, A.NSBackingStoreBuffered, False)
        self.window.setTitle_(APP_NAME)
        self.window.setBackgroundColor_(PAPER)
        self.window.setReleasedWhenClosed_(False)
        self.window.setContentMinSize_((382, 480))
        self.window.center()
        self.window.setDelegate_(self)

    @objc.python_method
    def build_view(self, view):
        self.phone = Phone()
        self.pending_phone = None
        self.lookup = None
        self.awaiting_permission = False
        self.session_sheet = None
        self.pair_help = self.guide = None
        self.last_input = None
        self.checked_direct = None
        self.enable_button = None
        self.verified = self.reconnect_button = None
        self.retry = None
        self.recovery_note = ""
        # Keep the branded grid behind the entire aspect-fit video. The canvas
        # retains its original bounds for the touch coordinate transform.
        self.welcome = Welcome.alloc().initWithFrame_(view.bounds())
        self.welcome.build(self)
        view.addSubview_(self.welcome)
        self.canvas = Canvas.alloc().initWithFrame_(view.bounds())
        self.canvas.owner = self
        self.canvas.setImageScaling_(A.NSImageScaleProportionallyUpOrDown)
        self.canvas.setWantsLayer_(True)
        view.addSubview_(self.canvas)
        self.divider = A.NSBox.new()
        self.divider.setBoxType_(A.NSBoxSeparator)
        view.addSubview_(self.divider)
        self.status = label(view, 12, A.NSFontWeightMedium, MUTED)
        self.status.setAlignment_(A.NSTextAlignmentLeft)
        self.verify = label(view, 12, color=MUTED)
        self.verify.setAlignment_(A.NSTextAlignmentLeft)
        self.actions = A.NSView.new()
        self.hint = label(self.actions, 12, color=MUTED)
        self.action = session_button(self.actions, "Pair for Control", self, "act:")
        self.home = session_button(self.actions, "Home", self, "home:")
        self.mac_name = F.NSHost.currentHost().localizedName() or "this Mac"
        self.missing = session_button(self.actions, "Pairing Help…", self, "missing:")
        self.pair_tip = label(view, 12, color=MUTED)
        self.pair_tip.setHidden_(True)
        self.existing = session_button(self.actions, CONTROL_MENU, self, "existing:")
        self.existing.setImage_(A.NSImage.imageWithSystemSymbolName_accessibilityDescription_("link", None))
        for item in (self.existing, self.action):
            item.setImagePosition_(A.NSImageLeft)
            item.setImageHugsTitle_(True)
        self.stop_button = button(view, "", self, "stopSession:")
        self.details_button = button(view, "", self, "details:")
        self.save_button = session_button(view, "Save Phone", self, "savePhone:", primary=True)
        self.save_button.setToolTip_("Save this phone’s setup on this Mac.")
        self.devices_button = session_button(view, "Devices", self, "devices:")
        self.devices_button.setImage_(A.NSImage.imageWithSystemSymbolName_accessibilityDescription_("list.bullet", None))
        self.devices_button.setImagePosition_(A.NSImageLeft)
        self.devices_button.setImageHugsTitle_(True)
        for item, symbol, text in ((self.stop_button, "power", "Stop Session"),
                                   (self.details_button, "info.circle", "Connection details")):
            item.setBordered_(False)
            item.setImage_(A.NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None))
            item.setImagePosition_(A.NSImageOnly)
            item.setContentTintColor_(INK)
            item.setAccessibilityLabel_(text)
            item.setToolTip_(text)
        self.stop_button.setContentTintColor_(BRAND)
        self.stop_button.setSymbolConfiguration_(
            A.NSImageSymbolConfiguration.configurationWithPointSize_weight_(16, A.NSFontWeightMedium))
        self.session = self.timer = self.setup = None
        self.device = self.controls = None
        self.stalled = False
        self.pairing_since = 0
        self.idle()

    def windowDidResize_(self, note):
        if self.dashboard:
            self.dashboard.release_contacts()
            self.dashboard.layout()
            return
        self.layout()
        if self.controls:
            self.controls.release()

    @objc.python_method
    def layout(self):
        w, h = self.view.bounds().size
        live = not self.canvas.isHidden()
        if self.guide:
            stacked = w < 382 + self.guide.width
            if stacked:
                # Very small screens or a manually narrowed window. Keep the
                # receiver code and controls accessible below the guide.
                height = round(h * .53) if live else min(h - 318, 356)
                self.guide.setFrame_(((0, h - height), (w, height)))
                h -= height
            else:
                w -= self.guide.width
                self.guide.setFrame_(((w, 0), (self.guide.width, h)))
            self.guide.arrange(self.device, live, stacked, self.enable_button is not None, self.stalled)
        footer = (88 if live else 50) + (34 if live and not self.pair_tip.isHidden() else 0)
        body = ((0, footer), (w, h - footer))
        self.canvas.setFrame_(body)
        self.welcome.setFrame_(body)
        self.welcome.layout_card()
        self.divider.setFrame_(((0, footer - 1), (w, 2)))
        y = footer - 40
        stop_x = w - 44
        self.stop_button.setFrame_(((stop_x, y), (32, 32)))
        self.devices_button.setHidden_(bool(self.session) or not self.dashboard)
        self.devices_button.setFrame_(((w - 106, y), (94, 32)))
        save = bool(live and self.dashboard and self.session and not self.session.stopping
                    and not self.phone.slot and not self.pending_phone)
        self.save_button.setHidden_(not save)
        self.save_button.setFrame_(((stop_x - 105, y), (96, 32)))
        status_end = stop_x - (136 if save else 36) if self.session else w - 142
        # Use the existing status row for the destination check. Keep both
        # the start of a long name and the Bluetooth ID suffix visible.
        checking = self.enable_button is not None
        self.verify.setHidden_(not checking)
        self.status.setLineBreakMode_(A.NSLineBreakByTruncatingMiddle if checking else A.NSLineBreakByTruncatingTail)
        self.status.setFrame_(((16, y + (16 if checking else 7)), (status_end - 16, 18)))
        self.verify.setFrame_(((16, y - 1), (status_end - 16, 18)))
        text_width = max(self.status.intrinsicContentSize().width,
                         self.verify.intrinsicContentSize().width if checking else 0)
        info_x = min(18 + text_width, status_end + 2)
        self.details_button.setFrame_(((info_x, y + 1), (26, 30)))
        # Move the same controls below the video when it replaces the receiver card.
        parent = self.view if live else self.welcome.fields
        if self.actions.superview() != parent:
            parent.addSubview_(self.actions)
        width = (w if live else parent.bounds().size.width) - 32
        self.actions.setFrame_(((16, 10 if live else 16), (width, 32 if live else 84)))
        self.pair_tip.setFrame_(((16, 46), (w - 32, 32)))
        if live:
            first = ((0, 0), (width - 146, 32))
            second = ((width - 137, 0), (137, 32))
        else:
            first = ((0, 46), (width, 38))
            second = ((0, 0), (width, 38))
        self.hint.setAlignment_(A.NSTextAlignmentLeft if live else A.NSTextAlignmentCenter)
        self.home.setFrame_(((0, 0), (82, 32)))
        for item in (self.existing, self.hint, self.missing):
            item.setFrame_(first)
        for item in (self.enable_button, self.reconnect_button):
            if item:
                item.setFrame_(first)
        self.action.setFrame_(second)
        if self.action.isHidden() and not self.existing.isHidden():
            self.existing.setFrame_(((0, 0 if live else 23), (width, 32 if live else 38)))
        font = A.NSFont.systemFontOfSize_weight_(13 if live else 14, A.NSFontWeightMedium)
        self.action.setFont_(font)
        self.existing.setFont_(font)
        self.missing.setFont_(font)

    @objc.python_method
    def idle(self, error=None):
        self.dismiss_prompt()
        if self.timer:
            self.timer.invalidate()
            self.timer = None
        ended = self.session is not None
        if ended:
            # The book owns history. An idle tab never owns a Bluetooth ID.
            self.disconnect()
            self.phone = Phone()
        reason = getattr(self.session.receiver, "end_reason", None) if ended and not self.session.stopping else None
        self.end_report = None
        if ended and isinstance(reason, str) and reason:
            self.end_report = reason + ".\n" + self.session.playback_status()
        if ended and not self.session.stopping and self.last_input:
            self.end_report = (self.end_report or self.session.playback_status()) + "\n\n" + self.last_input
        if self.end_report:
            # Time of the first receiver callback, not completion of UI cleanup.
            at = getattr(self.session.receiver, "ended_at", None)
            when = at.strftime(" · %Y-%m-%d %H:%M:%S UTC") if isinstance(at, datetime) else ""
            self.end_report = f"{self.session.name}{when}\n{self.end_report}"
        self.last_input = None
        self.reloaded_from = None
        self.welcome.picker.reset()
        self.session = self.last = self.last_state = self.displayed = self.video_screen = None
        self.notice, self.until = "", 0
        self.canvas.setImage_(None)
        self.canvas.setHidden_(True)
        self.welcome.card.setHidden_(False)
        help_text = "Click Connect, then choose the new receiver\nin iPhone Screen Mirroring."
        self.welcome.show(ended=ended, error=error or (help_text if self.end_report else None))
        status = "Preview ended" if ended else "No active session"
        self.status.setStringValue_("Session unavailable" if error else status)
        self.status.setToolTip_(None)
        for item in (self.action, self.home, self.hint, self.missing, self.existing, self.pair_tip,
                     self.details_button, self.stop_button):
            item.setHidden_(True)
        self.details_button.setHidden_(not self.end_report)
        if self.setup:
            self.setup.page.mirror.setImage_(artwork("mirror"))
        self.layout()
        if self.dashboard:
            if self.close_when_stopped:
                self.close_when_stopped = False
                self.dashboard.remove(self)
            self.dashboard.layout()

    @objc.python_method
    def reconnect(self, phone):
        """Only an explicit Reconnect may look up a saved control target."""
        if self.session or self.dashboard.book.saved.get(phone.slot) is not phone:
            return
        self.welcome.picker.reset()
        if not phone.subscriber:
            self.phone = phone
        elif phone.subscriber in self.saved_choices():
            self.pending_phone = phone
            self.start_lookup()
        else:
            return
        self.startSession_(None)

    @objc.python_method
    def start_lookup(self):
        self.notice = ""
        self.recovery_note = ""
        self.lookup = ExistingLink.new()
        self.lookup.start(saved_only=True)
        self.lookup_until = time.monotonic() + 10
        self.last_state = None

    @objc.python_method
    def resolve_target(self, now):
        link, profile = self.lookup, self.pending_phone or self.phone
        # A system permission sheet can outlive the Bluetooth startup timeout.
        # Only pause while that choice is outstanding, never for a missing peer.
        self.awaiting_permission = link.waiting_for_permission(now)
        if self.awaiting_permission:
            self.lookup_until = now + 10
            return
        if not link.failure and link.manager.state() == CB.CBManagerStateUnknown and now < self.lookup_until:
            return
        if self.retry and self.retry.next_at is not None and not link.failure:
            if now < self.retry.next_at or self.window.attachedSheet():
                return
            self.retry.advance()
        key = profile.subscriber
        peer = link.saved_peer(key) if not link.failure and self.allowed_peer(key) else None
        if peer and link.reserve_saved(peer, key):
            self.lookup = None
            self.use_target(link)
            if self.retry:
                context = self.reconnect_identity(link)
                if not context or not self.device or self.device.link is not link:
                    self.retry = None
                    if not self.name_conflict() and not (self.device and self.device.error):
                        self.disconnect()
                    return
                self.retry.context = context
                self.device.retrying = True
        elif self.retry and not link.failure and link.peer_missing and self.allowed_peer(key):
            # A temporarily absent saved ID can return. A different ID,
            # even with the same name, must never enter the retry loop.
            self.retry.schedule(now)
        else:
            self.lookup = self.retry = None
            reason = link.failure or "Phone unavailable. Unlock it and check Bluetooth."
            link.stop()
            self.pending_phone = None
            if self.verified:
                self.last_input = reason
                self.recovery_note = "Unlock the phone and check Bluetooth, then retry."
                self.last_state = None
            else:
                self.message("Saved phone unavailable. View only.")

    def startSession_(self, sender):
        if self.session:
            return
        picker = self.welcome.picker
        selected = bool(picker.selection)
        reserved = picker.take()
        self.session = Session()
        if self.dashboard:
            while any(p is not self and p.session and p.session.name == self.session.name
                      for p in self.dashboard.panes):
                self.session = Session()
            self.dashboard.layout()
        self.session.worker.start()
        if reserved:
            self.use_target(reserved)
        elif selected:
            self.message("Phone unavailable. View only.")
        self.timer = F.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            1 / 60, self, "tick:", None, True)
        F.NSRunLoop.mainRunLoop().addTimer_forMode_(self.timer, F.NSRunLoopCommonModes)
        self.tick_(None)

    def stopSession_(self, sender):
        if self.session and not self.session.stopping:
            self.disconnect()
            self.session.request_stop()
            self.tick_(None)

    def savePhone_(self, sender):
        if (self.dashboard and self.session and not self.session.stopping and self.last and not self.phone.slot
                and not self.pending_phone
                and self.session.screen.usable() and not self.window.attachedSheet()):
            self.dashboard.release_contacts()
            self.dashboard.listing.edit_phone(self.phone, self)

    def devices_(self, sender):
        if self.dashboard:
            self.dashboard.devices_(sender)

    @objc.python_method
    def dismiss_prompt(self):
        sheet, self.session_sheet = self.session_sheet, None
        self.pair_help = None
        if sheet and self.window.attachedSheet() == sheet:
            self.window.endSheet_returnCode_(sheet, A.NSAlertSecondButtonReturn)

    @objc.python_method
    def prompt(self, alert, callback=None):
        # All tabs share one window. A closing receiver may only dismiss its
        # own sheet, and a delayed completion must never apply to a new tab.
        session = self.session
        if self.window.attachedSheet():
            return
        sheet = self.session_sheet = alert.window()

        def finished(result):
            if self.session_sheet is not sheet or self.session is not session:
                return
            self.session_sheet = self.pair_help = None
            if callback and (not session or not session.stopping):
                callback(result)

        alert.beginSheetModalForWindow_completionHandler_(self.window, finished)

    def settings_(self, sender):
        if self.window.attachedSheet():
            return
        if self.dashboard:
            self.dashboard.release_contacts()
        elif self.controls:
            self.controls.release()
        height = min(468, self.window.contentView().bounds().size.height - 24)
        self.setup = SettingsSheet.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (380, height)), A.NSWindowStyleMaskTitled, A.NSBackingStoreBuffered, False)
        selected = not self.dashboard or self.dashboard.showing(self)
        self.setup.build(self.session.name if selected and self.session and self.session.pin else None,
                         self.dashboard)

        def closed(result):
            self.setup.account.cancel_pending()
            self.setup = None
            if self.dashboard:
                self.dashboard.chooser.sync_login()
            if self.controls and (not self.dashboard or self.dashboard.showing(self)):
                self.window.makeFirstResponder_(self.canvas)

        self.window.beginSheet_completionHandler_(self.setup, closed)

    @objc.python_method
    def message(self, text):
        self.notice = text
        self.until = time.monotonic() + 4

    @objc.python_method
    def existing_link(self):
        if self.device and isinstance(self.device.link, ExistingLink):
            return self.device.link
        return None

    @objc.python_method
    def input_blocked(self, kind):
        # A live AirPlay picture and even iOS's Connected label can precede
        # the HID subscriptions. Never queue a gesture for a later session.
        if not self.last:
            return
        if self.lookup:
            reason = "Waiting for the saved iPhone."
        elif self.reconnect_button and not self.device:
            reason = "Click Reconnect Control."
        elif not self.device:
            reason = "Choose Paired Devices or Pair for Control."
        elif not self.device.ready():
            reason = ("Waiting for Bluetooth input." if self.existing_link() else
                      "Open Retry or Reconnect." if self.stalled else "Check both codes or open Pairing Help.")
        elif self.last[0] >= self.last[1]:
            reason = "Rotate the iPhone to portrait."
        else:
            self.message(f"{kind} not sent · Enable Control")
            return
        self.message(f"{kind} not sent. {reason}")

    @objc.python_method
    def revoke_agent(self):
        if self.agent:
            self.agent.close()
            self.agent = None
            self.last_state = None

    @objc.python_method
    def disconnect(self):
        self.revoke_agent()
        self.verified = None
        self.retry = None
        self.recovery_note = ""
        self.show_reconnect(None)
        self.dismiss_prompt()
        self.show_control_choice(None)
        self.close_guide()
        self.last_state = None
        self.awaiting_permission = False
        if self.lookup:
            self.lookup.stop()
            self.lookup = None
        self.pending_phone = None
        self.checked_direct = None
        if self.dashboard and self.window.firstResponder() == self.tile.canvas:
            self.window.makeFirstResponder_(None)
        if self.controls:
            self.controls.release()
            self.controls = None
        if self.device:
            path = "New pairing" if self.device.pairing else "Existing Bluetooth link"
            self.last_input = f"{path} · {self.device.error or self.device.progress()}"
            self.device.stop()
            self.device = None
        if self.phone.subscriber:
            # Stopping input releases this association without erasing the
            # saved profile or stopping the AirPlay stream.
            self.phone = Phone(viewed=bool(self.last))

    @objc.python_method
    def enable_control(self):
        controls = Controls(self.device, self.video_screen, self.last)
        if controls.valid():
            if isinstance(self.device, Peripheral):
                key = str(self.device.peer.identifier())
                if not self.allowed_peer(key):
                    self.device.stop("This Bluetooth phone belongs to a different device entry.")
                    return
                self.device.finish_pairing()
                if self.pending_phone:
                    self.phone, self.pending_phone = self.pending_phone, None
                if self.phone.subscriber != key:
                    self.phone.subscriber = key
                    if self.phone.slot:
                        self.dashboard.book.write()
                link = self.existing_link()
                name = self.phone.label or (link.target.name() if link and link.target else None)
                self.verified = VerifiedTarget(self.session, self.session.receiver, self.video_screen,
                                               self.sender_name(), self.phone, key, name or "iPhone")
            self.notice = ""
            self.controls = controls
            self.close_guide()
            if not self.dashboard or self.dashboard.showing(self):
                self.window.makeFirstResponder_(self.canvas)

    @objc.python_method
    def assigned_to(self, key):
        """Return the other receiver with a pending or confirmed claim, if any."""
        if self.dashboard:
            for tab in self.dashboard.panes:
                if tab is self or not tab.session:
                    continue
                link = tab.existing_link()
                if (tab.phone.subscriber == key
                        or (tab.pending_phone and tab.pending_phone.subscriber == key)
                        or (link and link.target and str(link.target.identifier()) == key)
                        or (tab.device and tab.device.peer and str(tab.device.peer.identifier()) == key)):
                    return tab.session.name.split()[-1]
        return None

    @objc.python_method
    def saved_choices(self):
        if self.phone.subscriber:
            return {self.phone.subscriber: self.phone.label}
        if not self.dashboard or self.phone.slot:
            return {}
        return {p.subscriber: p.label for p in self.dashboard.book.saved.values()
                if p.subscriber and not self.assigned_to(p.subscriber)}

    @objc.python_method
    def allowed_peer(self, key):
        if not key or self.assigned_to(key) or (self.phone.subscriber and self.phone.subscriber != key):
            return False
        if self.pending_phone:
            profile = self.pending_phone
            return (not self.phone.slot and not self.phone.subscriber and profile.subscriber == key
                    and self.dashboard.book.saved.get(profile.slot) is profile and key in self.saved_choices())
        return not self.dashboard or not any(
            p is not self.phone and p.subscriber == key for p in self.dashboard.book.saved.values())

    @objc.python_method
    def other_control(self):
        if not self.dashboard:
            return None
        others = [p.device for p in self.dashboard.panes if p is not self and p.device]
        return next((d for d in others if d.ready()), others[0] if others else None)

    @objc.python_method
    def use_target(self, reserved):
        key = str(reserved.target.identifier())
        # A fresh receiver can explicitly choose a saved target. Keep that
        # choice provisional until the user verifies both links in this tab.
        if (self.dashboard and reserved.saved_key == key and not self.phone.slot
                and not self.phone.subscriber and key in self.saved_choices()):
            self.pending_phone = next(p for p in self.dashboard.book.saved.values() if p.subscriber == key)
        if not self.allowed_peer(key):
            self.pending_phone = None
            reserved.stop()
            owner = self.assigned_to(key)
            self.message(f"In use on {owner}. Stop control there first." if owner else
                         "Choose the saved phone in Paired Devices.")
            return
        self.device = Peripheral.new()
        self.pairing_since = time.monotonic()
        self.device.start(reserved=reserved, sharing=self.other_control())

    def act_(self, sender):
        if not self.session or self.session.stopping or not self.session.worker.is_alive():
            return
        self.notice = ""
        if self.device or self.lookup or self.verified:
            self.disconnect()
        elif self.guide:
            self.close_guide()
        else:
            self.welcome.picker.reset()
            self.pairing_guide()
        self.tick_(None)

    def home_(self, sender):
        if self.controls and self.controls.valid():
            self.controls.shortcut("cmd+h")
            self.window.makeFirstResponder_(self.tile.canvas if self.dashboard and self.dashboard.in_grid
                                             else self.canvas)

    @objc.python_method
    def pairing_guide(self):
        if self.guide or self.window.attachedSheet() or (self.dashboard and not self.dashboard.showing(self)):
            return
        self.guide = guide = PairingGuide.new()
        guide.build(self)
        self.view.addSubview_(guide)
        self.last_state = None
        # Leave a full-width receiver beside the instructions. Don't move
        # fullscreen windows or grow a window that already has enough room.
        if (self.view.bounds().size.width < 382 + guide.width
                and not self.window.styleMask() & A.NSWindowStyleMaskFullScreen):
            visible = (self.window.screen() or A.NSScreen.mainScreen()).visibleFrame()
            frame = self.window.frame()
            width = min(frame.size.width + guide.width, visible.size.width)
            if width >= 382 + guide.width:
                x = min(frame.origin.x, A.NSMaxX(visible) - width)
                self.window.setFrame_display_(((x, frame.origin.y), (width, frame.size.height)), True)
                guide.restore = (frame, self.window.frame())
        self.layout()

    def closeGuide_(self, sender):
        if self.guide and sender == self.guide.close:
            self.close_guide()
            self.tick_(None)

    @objc.python_method
    def close_guide(self):
        guide, self.guide = self.guide, None
        if not guide:
            return
        self.last_state = None
        guide.removeFromSuperview()
        restore = guide.restore
        if (restore and self.window.frame() == restore[1]
                and (not self.dashboard or self.dashboard.showing(self))):
            self.window.setFrame_display_(restore[0], True)

    def startPairing_(self, sender):
        if (not self.guide or sender != self.guide.start or self.session is not self.guide.session
                or self.session.stopping or not self.session.worker.is_alive()
                or self.device or self.lookup or self.window.attachedSheet()
                or (self.dashboard and not self.dashboard.showing(self))):
            return
        self.start_pairing()
        self.tick_(None)

    @objc.python_method
    def start_pairing(self):
        self.notice = ""
        self.pairing_since = time.monotonic()
        sharing = self.other_control()
        self.device = Peripheral.new()
        self.device.pairing_filter = self.allowed_peer
        if sharing:
            self.device.start(sharing=sharing)
        else:
            self.device.start()

    @objc.python_method
    def sender_name(self):
        return (getattr(self.session.receiver, "video_name", None) or "").strip()

    @objc.python_method
    def name_conflict(self):
        link = self.existing_link()
        if not link or not link.target:
            return False
        sender = self.sender_name().casefold()
        name = (link.target.name() or "").strip().casefold()
        if not name or sender in ("", "iphone", name):
            return False
        # CoreBluetooth can alternate between a personal name and "iPhone"
        # for the very same identifier. Only an explicitly chosen saved ID
        # can proceed to manual verification in this case.
        key = str(link.target.identifier())
        return not (name == "iphone" and key == link.saved_key
                    and key == (self.pending_phone or self.phone).subscriber)

    @objc.python_method
    def control_choice(self):
        session, device = self.session, self.device
        if (not session or session.stopping or not session.worker.is_alive() or self.controls
                or not device or device.error or not device.peer or not self.last
                or self.video_screen is not session.screen
                or not Controls(device, self.video_screen, self.last).valid()):
            return None
        key = str(device.peer.identifier())
        if not self.allowed_peer(key):
            return None
        target = device.link.target if device.link else None
        if target and target.identifier() != device.peer.identifier():
            return None
        name = target.name() if target else self.direct_name(device)
        if device.link and not name and self.phone.subscriber != key:
            return None
        saved = (self.pending_phone or self.phone).label
        return ControlChoice(session, device, session.name, target, key, name or "", saved,
                             session.screen, self.sender_name())

    @objc.python_method
    def show_control_choice(self, choice):
        # Replace the button when either end changes. A delayed mouse-up
        # on a previous receiver must never confirm a new destination.
        if self.enable_button:
            previous = self.enable_button.choice
            if previous == choice and previous.target is choice.target:
                return
            self.enable_button.removeFromSuperview()
            self.enable_button = None
        if not choice:
            return
        button = self.enable_button = session_button(self.actions, "Enable Control", self, "enableControl:", True)
        button.choice = choice
        button.setFont_(A.NSFont.systemFontOfSize_weight_(13, A.NSFontWeightSemibold))
        button.setAccessibilityHelp_(choice.help())
        button.setToolTip_(choice.help())

    def enableControl_(self, sender):
        if (not sender or sender is not self.enable_button or sender.isHiddenOrHasHiddenAncestor()
                or self.window.attachedSheet() or (self.dashboard and not self.dashboard.showing(self))):
            return
        choice = sender.choice
        # Reconcile the latest frame, subscriptions, and conflicts first.
        self.tick_(None)
        if sender is not self.enable_button:
            return
        current = self.control_choice()
        link = choice.device.link
        if current != choice or current.target is not choice.target:
            self.last_state = None
        elif (link and not choice.target and
              not link.unambiguous(choice.device.peer, getattr(self.session.receiver, "video_name", None))):
            self.disconnect()
            self.message("Select your phone in Paired Devices.")
        elif (choice.target and choice.name.strip().casefold() == "iphone"
              and choice.sender_name.casefold() not in ("", "iphone")):
            alert = A.NSAlert.new()
            alert.setMessageText_("Verify the same iPhone")
            alert.setInformativeText_(
                f"AirPlay · {choice.sender_name[:64]}\n{choice.help()}\n\n"
                "Bluetooth reports a generic name. On the saved iPhone, check that Screen Mirroring "
                f"shows {choice.receiver} with a checkmark. Cancel if unsure.")
            alert.addButtonWithTitle_("Cancel")
            alert.addButtonWithTitle_("Same iPhone")

            def verify(result):
                if result != A.NSAlertSecondButtonReturn:
                    return
                current = self.control_choice()
                if (self.enable_button is sender and current == choice and current.target is choice.target
                        and not self.name_conflict() and (not self.dashboard or self.dashboard.showing(self))):
                    self.enable_control()
                self.tick_(None)

            self.prompt(alert, verify)
        else:
            self.enable_control()
        self.tick_(None)

    @objc.python_method
    def direct_name(self, device):
        if not device.link or not device.link.manager:
            return None
        key = device.peer.identifier()
        # CoreBluetooth can sometimes name an exact subscribing central even
        # when it doesn't offer any of the services used for discovery.
        known = device.link.manager.retrievePeripheralsWithIdentifiers_([key])
        return next((p.name() for p in list(known or ()) + list(device.link.connected())
                     if p.identifier() == key and p.name()), None)

    def existing_(self, sender):
        if (self.controls or self.lookup or self.retry or self.reconnect_button or not self.session or self.session.stopping
                or not self.session.worker.is_alive()):
            return
        device = self.device
        if not device:
            if self.guide:
                self.close_guide()
                self.update_panel(bool(self.last))
            self.notice = ""
            session = self.session

            def picked(reserved, selected):
                self.last_state = None
                if self.session is not session or session.stopping or self.device:
                    if reserved:
                        reserved.stop()
                    return
                if reserved:
                    self.use_target(reserved)
                elif selected:
                    self.message("Phone unavailable. View only.")
                self.tick_(None)

            def listen():
                if (self.session is session and not session.stopping and not self.device
                        and not (self.dashboard and self.dashboard.multiple())):
                    self.pairing_since = time.monotonic()
                    self.device = Peripheral.new()
                    self.device.start(existing=True)
                    self.tick_(None)

            multiple = self.dashboard and self.dashboard.multiple()
            self.welcome.picker.present(self.existing, picked, self.phone.subscriber,
                                        None if multiple else listen)
            self.last_state = None
            return
        link = device.link
        if not link or device.ready() or device.listening_saved:
            return
        if link.target and self.stalled:
            self.retry_prompt(device, link)
            return
        sheet = A.NSAlert.new()
        sheet.setMessageText_("Bluetooth control")
        choices = list(link.candidates) if not device.peer and not link.target else []
        nearby = link.nearby
        can_search = bool(link.manager and not link.scanning and not link.target and not device.peer)
        if choices:
            picker = A.NSPopUpButton.alloc().initWithFrame_pullsDown_(((0, 0), (292, 26)), False)
            picker.addItemWithTitle_("Select your iPhone…")
            names = [name.casefold() for name, _ in choices]
            for index, (name, _) in enumerate(choices, 1):
                unique = names.count(name.casefold()) == 1
                picker.addItemWithTitle_(name if unique else f"{name} ({index})")
                if not unique:
                    picker.itemAtIndex_(index).setEnabled_(False)
            picker.setAutoenablesItems_(False)
            sheet.setAccessoryView_(picker)
            sheet.setInformativeText_(
                "These nearby devices match saved names. Names alone cannot confirm identity. "
                "Choose only your own iPhone. Cancel if macOS asks to pair again." if nearby else
                "Choose only your iPhone. Other devices can appear here. BetterMirroring uses an active "
                "Bluetooth link and waits for iOS to subscribe to both input services.")
            sheet.addButtonWithTitle_("Connect" if nearby else "Use Connection")
            sheet.addButtonWithTitle_("Cancel")
        else:
            text = device.progress()
            if not link.manager:
                text += ("\n\nIf your Mac asks, allow Bluetooth access for BetterMirroring. "
                         "You can check System Settings → Privacy & Security → Bluetooth.")
            if can_search:
                text += ("\n\nUnlock your iPhone and keep Bluetooth on. Find Saved Device checks for "
                         "saved names nearby. If your phone isn’t listed, open Paired Devices "
                         "and use Find by iPhone name. For a new pairing, stop waiting and click Pair for Control.")
            sheet.setInformativeText_(text)
            sheet.addButtonWithTitle_("OK")
        if can_search:
            sheet.addButtonWithTitle_("Find Saved Device")
            sheet.addButtonWithTitle_(CONTROL_MENU)

        def choose(result):
            if (self.device is not device or device.link is not link
                    or not self.session.worker.is_alive()):
                return
            selected = None
            if choices and result == A.NSAlertFirstButtonReturn:
                index = picker.indexOfSelectedItem() - 1
                if 0 <= index < len(choices) and names.count(names[index]) == 1:
                    selected = choices[index][1]
            # A direct subscription can arrive while the picker is open.
            # Never let it override a different selection or a cancellation.
            if device.peer:
                if choices and (selected is None or selected.identifier() != device.peer.identifier()):
                    self.disconnect()
                    if selected is not None:
                        self.message("Different device connected. Try again.")
                return
            search_result = A.NSAlertThirdButtonReturn if choices else A.NSAlertSecondButtonReturn
            if can_search and result == search_result:
                link.find_saved()
            elif can_search and result == search_result + 1:
                self.disconnect()
                self.existing_(None)
            elif selected is not None:
                if not self.allowed_peer(str(selected.identifier())) or not link.reserve(selected, nearby):
                    self.disconnect()
                    self.message("Phone unavailable. Choose the saved phone.")
                else:
                    self.pairing_since = time.monotonic()
                    link.connect()

        self.prompt(sheet, choose)

    @objc.python_method
    def control_dropped(self):
        # Stop the old service, discard queued input and revoke the agent.
        # Keep the reservation so a different tab can't take the phone.
        target = self.verified
        failed = not self.controls
        self.disconnect()
        self.phone, self.verified = target.phone, target
        if failed:
            self.recovery_note = "Reconnect failed. Check Bluetooth or open ⓘ."
        self.notice = ""

    @objc.python_method
    def show_reconnect(self, target):
        # Replace the button when its stream or target changes. A delayed
        # click must never start a lookup for a different phone.
        button = self.reconnect_button
        if button:
            if button.target_ref is target and button.screen is self.video_screen:
                return
            button.removeFromSuperview()
            self.reconnect_button = None
        if not target:
            return
        button = self.reconnect_button = session_button(
            self.actions, "Reconnect Control", self, "reconnectControl:", primary=True)
        button.setFont_(A.NSFont.systemFontOfSize_weight_(13, A.NSFontWeightSemibold))
        button.target_ref, button.screen = target, self.video_screen
        if isinstance(target, VerifiedTarget):
            description = target.description()
        else:
            description = f"{target.target.name()} (…{str(target.target.identifier())[-6:]})"
        help_text = f"Keep retrying Bluetooth for {description} on {self.session.name}. Video stays on."
        button.setToolTip_(help_text)
        button.setAccessibilityHelp_(help_text)

    def reconnectControl_(self, sender):
        if (not sender or sender is not self.reconnect_button or self.lookup or self.retry or self.controls or not self.session
                or self.session.stopping or not self.session.worker.is_alive() or self.window.attachedSheet()
                or sender.screen is not self.video_screen or self.session.screen is not sender.screen
                or not sender.screen.usable() or (self.dashboard and not self.dashboard.showing(self))):
            return
        target = sender.target_ref
        if target is self.verified and not self.device and target.matches(self):
            self.retry = ControlRetry(sender=target.sender)
            self.start_lookup()
        elif target is self.existing_link() and self.stalled:
            self.reconnect_input(self.device, target)
        self.tick_(None)

    @objc.python_method
    def reconnect_identity(self, link):
        if (not self.session or self.session.stopping or self.session.screen.ended.is_set()
                or not link or not link.target
                or self.controls or self.name_conflict() or (self.dashboard and not self.dashboard.showing(self))):
            return None
        key = str(link.target.identifier())
        if not self.allowed_peer(key) or (link.saved_key and link.saved_key != key):
            return None
        profile = self.pending_phone or self.phone
        return (self.session, self.session.receiver, self.session.screen,
                link, key, profile.slot, profile.subscriber)

    @objc.python_method
    def reconnect_input(self, device, link, *, refresh=False):
        if self.retry or self.device is not device or device.link is not link:
            return
        if refresh:
            # An explicit repair of an apparently connected phone. Revoke
            # control before releasing Bluetooth, just as on a real drop.
            if (not self.controls or not self.controls.valid() or not self.verified
                    or not self.verified.matches(self) or not link.target
                    or self.verified.key != str(link.target.identifier()) or self.name_conflict()
                    or (self.dashboard and not self.dashboard.showing(self))):
                return
            self.revoke_agent()
            self.controls.release()
            self.controls = None
        elif not self.stalled:
            return
        context = self.reconnect_identity(link)
        if not context or not device.reconnect(refresh=refresh):
            if refresh:
                self.control_dropped()
            return
        sender = self.sender_name()
        self.retry = ControlRetry(context, sender if self.video_screen or sender else None)
        device.retrying = True
        self.pairing_since = time.monotonic()
        self.notice = ""
        self.last_state = None

    @objc.python_method
    def retry_prompt(self, device, link):
        target = link.target
        key = str(target.identifier())
        screen = self.video_screen

        def can_listen():
            return (screen and screen is self.video_screen and screen is self.session.screen and screen.usable()
                    and device.can_listen() and key == (self.pending_phone or self.phone).subscriber
                    and self.allowed_peer(key) and not self.name_conflict()
                    and (not self.dashboard or self.dashboard.showing(self)))

        offer_reconnect = bool(can_listen())
        sheet = A.NSAlert.new()
        sheet.setMessageText_(f"Bluetooth control · {target.name()}")
        help_text = ("Unlock the iPhone and click Reconnect Control once. Keep this tab open. "
                     "BetterMirroring retries this phone until keyboard and touch are ready. "
                     "Stop Waiting cancels retries and keeps AirPlay running.")
        if offer_reconnect:
            help_text += (
                f"\n\nIf it still says Connected without input, Reconnect from iPhone makes this Mac "
                f"discoverable for {RECONNECT_SECONDS} seconds. Only the saved iPhone (…{key[-6:]}) can "
                f"provide input. After discovery, the tab keeps listening until you stop waiting.\n\n"
                f"Open {PAIRING_PATH}. Tap {self.mac_name} if disconnected. "
                "If two entries say Connected, leave both alone. Cancel new pairing requests.")
        elif not link.saved_key:
            help_text += " For a new phone, click Pair for Control and follow the AssistiveTouch steps."
        sheet.setInformativeText_(f"{self.session.name} · Bluetooth …{key[-6:]}\n"
                                  + device.progress() + "\n\n" + help_text)
        sheet.addButtonWithTitle_("Reconnect Control")
        sheet.addButtonWithTitle_("Cancel")
        if offer_reconnect:
            sheet.addButtonWithTitle_("Reconnect from iPhone")
        elif not link.saved_key:
            sheet.addButtonWithTitle_("Pair for Control")

        def choose(result):
            if (self.device is not device or device.ready() or device.link is not link
                    or link.target is not target or link.failure):
                return
            if result == A.NSAlertFirstButtonReturn:
                if (key == str(target.identifier()) and screen is self.video_screen
                        and (not screen or (screen is self.session.screen and screen.usable()))):
                    self.reconnect_input(device, link)
            elif result == A.NSAlertThirdButtonReturn:
                if offer_reconnect:
                    if can_listen():
                        device.listen_for_saved()
                elif not link.saved_key:
                    self.disconnect()
                    self.pairing_guide()
            self.tick_(None)

        self.prompt(sheet, choose)

    def missing_(self, sender):
        # The OS handles pairing. A failed attempt may produce no peripheral
        # callbacks at all. Only subscriptions establish readiness.
        device = self.device
        if not device or self.existing_link() or device.ready() or not self.session or self.session.stopping:
            return
        self.pairing_guide()
        sheet = A.NSAlert.new()
        sheet.setMessageText_(f"Pairing help · {self.session.name.split()[-1]}")
        sheet.setInformativeText_(
            f"{device.progress()}\n\n"
            f"On this iPhone, open {PAIRING_PATH}. Tap {self.mac_name}.\n\n"
            "Check behind this window for the Mac prompt. Confirm only matching Bluetooth codes.\n\n"
            "Already connected or seeing two Macs? Don’t guess. Choose Paired Devices and select "
            "the saved iPhone. Wait for both keyboard and touch before enabling control.\n\n"
            f"{ZOOM_REQUIRED}")
        sheet.addButtonWithTitle_("Keep Waiting")
        sheet.addButtonWithTitle_("View Only")
        sheet.addButtonWithTitle_(CONTROL_MENU)
        sheet.addButtonWithTitle_("Restart Pairing")

        def choose(result):
            if (self.device is not device or device.ready() or not self.session.worker.is_alive()
                    or (self.dashboard and not self.dashboard.showing(self))):
                return
            if result == A.NSAlertSecondButtonReturn:
                self.disconnect()
            elif result == A.NSAlertThirdButtonReturn:
                self.disconnect()
                self.tick_(None)
                self.existing_(None)
            elif result == A.NSAlertFirstButtonReturn + 3:
                self.disconnect()
                self.pairing_guide()
                self.start_pairing()
            self.tick_(None)

        self.prompt(sheet, choose)
        self.pair_help = self.session_sheet

    @objc.python_method
    def open_mirroring(self):
        path = "/System/Applications/iPhone Mirroring.app"
        if not F.NSFileManager.defaultManager().fileExistsAtPath_(path):
            self.message("iPhone Mirroring isn’t installed on this Mac.")
            return
        self.disconnect()
        self.session.stop()
        if not A.NSWorkspace.sharedWorkspace().openURL_(F.NSURL.fileURLWithPath_(path)):
            self.message("Couldn’t open iPhone Mirroring.")

    def details_(self, sender):
        if not self.session and not self.end_report:
            return
        link = self.existing_link()
        if link and link.target and self.stalled and not self.device.ready() and not self.device.listening_saved:
            self.retry_prompt(self.device, link)
            return
        alert = A.NSAlert.new()
        alert.setMessageText_("Connection details" if self.session else "Last connection")
        detail = self.session.playback_status() if self.session else self.end_report
        if self.retry:
            detail += ("\n\nRetrying this iPhone until keyboard and touch are ready. Keep it unlocked "
                       "and stay on this tab. Stop Waiting cancels retries and keeps video on.")
        if self.session and self.session.previous_end:
            detail += "\n\nPrevious stream\n" + self.session.previous_end
        if self.device:
            detail += "\n\n" + self.device.progress()
            if self.enable_button:
                detail += "\n\n" + self.enable_button.toolTip() + f"\n{ZOOM_REQUIRED}"
        elif self.session and self.last_input:
            detail += "\n\nPrevious input connection\n" + self.last_input
        if self.verified and not self.controls:
            detail += f"\n\n{self.session.name} · {self.verified.description()}\nAgent access is off."
            if not self.device and not self.lookup:
                detail += ("\n\nUnlock this iPhone and check Bluetooth on both devices. Reconnect Control "
                           "retries only this phone. When keyboard and touch are ready, check the receiver "
                           "on the iPhone before clicking Enable Control.\n\n"
                           f"If the Mac is disconnected, open {PAIRING_PATH} and tap {self.mac_name}. "
                           "If two entries say Connected, leave both alone. Cancel new pairing prompts.\n\n"
                           "Choose View Only to release this phone. Use Paired Devices to choose another "
                           "phone or Pair for Control to start a new pairing.")
        device = self.device
        if self.controls and self.controls.valid() and self.phone.subscriber:
            controls, key, grant = self.controls, self.phone.subscriber, self.agent
            detail += f"\n\n{self.session.name} · Bluetooth …{key[-6:]}"
            if grant:
                detail += "\nAgent access is paused while this dialog is open. Close it to resume."
                code = A.NSTextField.textFieldWithString_(grant.code)
                code.setEditable_(False)
                code.setSelectable_(True)
                code.setAccessibilityLabel_("Agent code")
                code.setFrameSize_((252, 24))
                alert.setAccessoryView_(code)
            else:
                detail += ("\nManual control is on. Agent access is off.\n\n"
                           "Allow Agent lets programs running under your Mac account read this screen "
                           "and send input for 10 minutes while this tab is selected. "
                           "Share the code only with a trusted local agent. Reconnecting turns access off.")
            alert.addButtonWithTitle_("OK")
            alert.addButtonWithTitle_("Stop Agent" if grant else "Allow Agent")
            repair = bool(self.verified and link and link.target and link.requested)
            if repair:
                detail += ("\n\nTaps not working? Unlock the iPhone and check Zoom is on at 1×. "
                           "Reconnect Control pauses input, ends agent access and requests fresh "
                           "keyboard and touch subscriptions. Video stays on.")
                alert.addButtonWithTitle_("Reconnect Control")

            def authorize(result):
                if result == A.NSAlertThirdButtonReturn and repair:
                    if self.controls is controls and self.agent is grant and self.phone.subscriber == key:
                        self.reconnect_input(device, link, refresh=True)
                        self.tick_(None)
                    return
                if result != A.NSAlertSecondButtonReturn or self.agent is not grant:
                    return
                if grant:
                    self.revoke_agent()
                elif self.controls is controls and self.phone.subscriber == key:
                    access = AgentAccess(self)
                    try:
                        access.start()
                    except (OSError, RuntimeError):
                        self.message("Agent unavailable. Check this tab and its Bluetooth connection.")
                        return
                    self.agent = access
                self.last_state = None
                self.tick_(None)

            alert.setInformativeText_(detail)
            self.prompt(alert, authorize)
            return
        if device and not self.existing_link() and not device.ready():
            detail += ("\n\nOpening Apple’s iPhone Mirroring ends this AirPlay session. "
                       "It requires a locked, nearby iPhone on the same Apple Account.")
            alert.addButtonWithTitle_("OK")
            alert.addButtonWithTitle_("Open iPhone Mirroring")

            def choose(result):
                if result == A.NSAlertSecondButtonReturn and self.device is device and not device.ready():
                    self.open_mirroring()

            alert.setInformativeText_(detail)
            self.prompt(alert, choose)
            return
        alert.setInformativeText_(detail)
        self.prompt(alert)

    @objc.python_method
    def update_panel(self, live):
        session = self.session
        active = bool(self.controls)
        choice = self.control_choice() if live else None
        self.show_control_choice(choice)
        link = self.existing_link()
        lost = bool(self.verified and not self.device and not self.lookup)
        stalled_link = bool(link and link.target and self.stalled and not self.device.listening_saved)
        retry = (self.verified if lost else link if stalled_link else None) if live else None
        self.show_reconnect(retry)
        pairing = bool(self.device and not link and not self.device.ready() and not session.stopping)
        waiting_for_target = bool(link and link.target and not self.device.ready()
                                  and self.device.ignored_subscriber and not session.stopping)
        self.canvas.setHidden_(not live)
        self.welcome.card.setHidden_(live)
        self.welcome.show(session)
        if live:
            self.reloaded_from = None
        if self.reloaded_from and session.pin:
            self.welcome.guide.setStringValue_(f"Was {self.reloaded_from} · Choose this receiver on iPhone")
        elif session.previous_end and not live:
            self.welcome.guide.setStringValue_("On your iPhone, select this receiver in Screen Mirroring")
        self.stop_button.setHidden_(False)
        self.stop_button.setEnabled_(not session.stopping)
        self.details_button.setHidden_(False)
        details = ("Connection details and agent access" if active else
                   "Bluetooth help and connection details" if stalled_link else "Connection details")
        self.details_button.setToolTip_(details)
        self.details_button.setAccessibilityLabel_(details)
        self.home.setHidden_(not active or bool(self.notice))
        self.action.setHidden_(session.stopping)
        self.action.setEnabled_(True)
        status = "Live · View only" if live else ("Waiting for iPhone" if session.pin else "Starting…")
        hint = ""
        title = "Close Guide" if self.guide else "Pair for Control"
        if self.device:
            if active:
                status, title = "Control on", "Stop Control"
            elif self.device.ready():
                title = "Disconnect Input"
                hint = "Input ready. Start mirroring."
                if live:
                    status = "Live · Input ready"
                    hint = "Rotate to portrait." if self.last[0] >= self.last[1] else "Input ready."
            elif link:
                title = "Stop Waiting"
                status = self.device.status
                if waiting_for_target:
                    hint = ("Ignored a different Bluetooth connection.\n"
                            "Unlock the selected iPhone and keep it nearby.")
                if link.failure:
                    status = "Bluetooth unavailable"
                elif link.reconnecting:
                    status = link.note
                    hint = "Keep this iPhone unlocked."
                elif not self.device.kinds:
                    if link.attached:
                        status = "Linked · No input"
                    elif link.target:
                        status = "Connecting…"
                    elif link.scanning:
                        status = "Checking nearby…"
                    elif link.candidates:
                        status = "Select iPhone"
                    elif link.nearby:
                        status = "No match found"
                    elif link.manager:
                        status = "Waiting for link…"
            else:
                title = "Cancel Pairing"
                hint = PAIRING_TIP + "\nTap your Mac. Confirm only matching codes."
                if self.stalled:
                    hint = PAIRING_TIP + "\nCheck behind this window for the Mac prompt."
                status = self.device.status if self.device.kinds else (
                    "No input yet" if self.stalled else "Pairing…")
                if self.device.ignored_subscriber is True and not self.device.kinds:
                    hint = "Another phone tried to reconnect. Still waiting.\n" + PAIRING_TIP
                if live:
                    status = "Live · " + status
        if session.previous_end and not live and not session.stopping:
            status = "Ready to reconnect" if session.pin else "Restarting AirPlay…"
        if session.stopping:
            status = "Stopping…"
        elif link and link.target:
            status = f"Control → {link.target.name()}" if active else f"{status} · {link.target.name()}"
        if self.phone.label and not (link and link.target):
            status = f"{status} · {self.phone.label[:16]}"
        if self.agent:
            status = f"Agent · {self.agent.code}"
        self.status.setToolTip_(status)
        self.action.setTitle_(title)
        self.action.setToolTip_("Disconnect Bluetooth input and keep AirPlay running."
                                if title == "Disconnect Input" else None)
        self.action.setImage_(A.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "plus.circle", None) if not self.device and not self.guide else None)
        self.status.setStringValue_(status)
        self.hint.setStringValue_(self.notice or hint)
        offer = (not session.stopping and not self.notice and
                 (not self.device or (link and not link.reconnecting and not self.device.ready())))
        self.existing.setTitle_(CONTROL_MENU if not link else
                                "Choose your iPhone" if link.candidates and not self.device.peer
                                else "Connection options")
        self.existing.setHidden_(not offer)
        self.existing.setToolTip_(CONTROL_HINT if not link else "Bluetooth connection options")
        self.missing.setHidden_(not pairing)
        self.missing.setTitle_("Retry or Reconnect…" if self.stalled else "Pairing Help…")
        show_tip = waiting_for_target or (pairing and (
            not self.guide or self.notice or self.device.ignored_subscriber is True))
        self.pair_tip.setHidden_(not (live and show_tip))
        self.pair_tip.setStringValue_(self.notice or hint)
        self.pair_tip.setToolTip_(hint)
        self.hint.setHidden_(bool(pairing or offer or (live and waiting_for_target) or (active and not self.notice)))
        if pairing and not live and not self.guide:
            self.welcome.guide.setStringValue_(PAIRING_TIP)
        if retry:
            self.existing.setHidden_(True)
            self.missing.setHidden_(True)
            self.hint.setHidden_(True)
            self.action.setImage_(None)
            self.pair_tip.setHidden_(False)
            if lost:
                status = "Control disconnected"
                title = "View Only"
                self.action.setToolTip_("Release this Bluetooth target and keep mirroring.")
                name = " ".join(self.verified.name.split())
                if len(name) > 14:
                    name = name[:13] + "…"
                tip = (f"{name} (…{self.verified.key[-6:]}) · Agent access off\n"
                       + (self.recovery_note or "Reconnect this phone or choose View Only to switch."))
            else:
                status = f"Waiting for input · {link.target.name()}"
                title = "Stop Waiting"
                step = ("Unlock the selected iPhone. Another phone was ignored." if waiting_for_target
                        else "Mac still had a connection. Open ⓘ for help." if link.shared_link
                        else "Open ⓘ for iPhone steps.")
                tip = self.device.input_summary() + "\n" + step
            if self.notice:
                tip = tip.split("\n")[0] + "\n" + self.notice
            self.status.setStringValue_(status)
            self.status.setToolTip_(self.last_input if lost else self.device.progress())
            self.action.setTitle_(title)
            self.pair_tip.setStringValue_(tip)
            self.pair_tip.setToolTip_(tip)
        elif self.lookup:
            message = ("Allow Bluetooth on Mac" if self.awaiting_permission else
                       f"Reconnecting to {self.verified.name}…" if self.verified else
                       f"Connecting to {self.pending_phone.label}…")
            self.status.setStringValue_(message)
            self.status.setToolTip_(message)
            self.existing.setHidden_(True)
            self.hint.setHidden_(True)
            self.action.setTitle_("Stop Waiting")
            self.action.setImage_(None)
        elif not session.stopping and not self.device:
            self.action.setHidden_(False)
            self.existing.setHidden_(False)
            self.hint.setHidden_(True)
            if self.notice:
                self.status.setStringValue_(self.notice.split(". ", 1)[0] if "not sent" in self.notice else self.notice)
            self.existing.setTitle_("Cancel search" if self.welcome.picker.timer else CONTROL_MENU)
            self.existing.setToolTip_("Stop looking for devices." if self.welcome.picker.timer else CONTROL_HINT)
        elif choice:
            self.hint.setHidden_(True)
            name = " ".join(choice.label.split())
            self.status.setStringValue_(f"{name} · {choice.key[-6:]}")
            self.status.setToolTip_(choice.help())
            self.verify.setStringValue_(f"Mirroring to {choice.receiver.split()[-1]}?")
        elif live and not active and self.device and self.device.ready() and self.last[0] < self.last[1]:
            self.status.setStringValue_("Verify Bluetooth device")
            self.hint.setStringValue_("Disconnect input and choose your iPhone in Paired Devices.")
        if link and self.device.listening_saved and not session.stopping:
            discovering = bool(self.device.reconnect_until)
            self.existing.setHidden_(True)
            self.hint.setHidden_(True)
            self.status.setStringValue_("Reconnect on iPhone" if discovering else "Waiting for input")
            self.status.setToolTip_(link.note)
            self.pair_tip.setHidden_(not live)
            self.pair_tip.setStringValue_(PAIRING_TIP + "\nTap your Mac. Cancel new pairing requests."
                                         if discovering else "Discovery ended. Still waiting for input.\n"
                                         "To try again, stop waiting and open Paired Devices.")
            self.pair_tip.setToolTip_(link.note)
        elif stalled_link and not live and not session.stopping:
            self.existing.setHidden_(False)
            self.hint.setHidden_(True)
            self.missing.setHidden_(True)
            self.existing.setTitle_("Bluetooth Help…")
            self.status.setStringValue_(f"Input missing · {link.target.name()}")
        if link and not link.target:
            self.missing.setHidden_(True)
        if self.retry:
            self.existing.setHidden_(True)
            self.missing.setHidden_(True)
            self.hint.setHidden_(False)
            self.hint.setStringValue_(self.retry.progress(time.monotonic()))
            self.action.setTitle_("Stop Waiting")
            self.action.setImage_(None)
            self.action.setToolTip_("Stop retrying Bluetooth and keep mirroring.")
            self.pair_tip.setHidden_(not live)
            progress = ("Looking for the saved iPhone" if self.lookup else
                        "Bluetooth connection failed" if link and link.failure else self.device.input_summary())
            tip = progress + "\n" + (self.notice or ("Another phone was ignored." if waiting_for_target
                                                   else "Keep the iPhone unlocked and stay on this tab."))
            self.pair_tip.setStringValue_(tip)
            self.pair_tip.setToolTip_(tip)
        self.layout()
        if self.dashboard:
            self.tile.update(self, self.dashboard.current is self)
            self.dashboard.listing.refresh()
            self.dashboard.chooser.sessions_changed()

    @objc.python_method
    def clear_video(self):
        self.verified = None
        self.show_reconnect(None)
        self.revoke_agent()
        # The next sender may be a different phone. Never carry an enabled
        # route, an outstanding confirmation, or a gesture across streams.
        screen, self.video_screen = self.video_screen, None
        self.canvas.setImage_(None)
        if self.dashboard:
            self.tile.canvas.setImage_(None)
        self.last = self.displayed = self.last_state = None
        self.show_control_choice(None)
        self.dismiss_prompt()
        self.welcome.picker.reset()
        if (screen.ended.is_set() and not self.session.stopping and self.controls
                and self.device.ready() and self.phone.subscriber
                and self.phone.subscriber == str(self.device.peer.identifier()) and not self.device.pending):
            # Keep only an already verified, still subscribed peer. Input
            # stays off until Enable Control is clicked for the new video.
            self.controls.release()
            self.controls = None
            self.checked_direct = None
            if self.phone.slot:
                self.pending_phone, self.phone = self.phone, Phone()
            if self.dashboard and self.window.firstResponder() == self.tile.canvas:
                self.window.makeFirstResponder_(None)
        else:
            self.disconnect()
            if screen.ended.is_set():
                self.phone = Phone()

    def tick_(self, timer):
        s = self.session
        if not s:
            return
        if not s.worker.is_alive():
            self.idle(None if s.stopping else s.error)
            return
        now = time.monotonic()
        screen = s.screen
        frame = screen.frame
        live = not s.stopping and frame is not None and screen.usable()
        if self.video_screen and (not live or self.video_screen is not screen):
            self.clear_video()
        if self.verified and not self.verified.matches(self):
            self.disconnect()
        if self.retry and (s.stopping or (self.dashboard and not self.dashboard.showing(self))):
            self.disconnect()
        if self.lookup:
            if s.stopping:
                self.disconnect()
            else:
                self.resolve_target(now)
        if live and self.displayed is not frame:
            self.video_screen = screen
            self.canvas.setImage_(image_for_frame(frame))
            if self.dashboard and self.dashboard.in_grid:
                self.tile.canvas.setImage_(self.canvas.image())
            self.displayed = frame
            self.last = (frame.width, frame.height)
            if not self.phone.viewed:
                self.phone.viewed = True
                if self.phone.slot:
                    self.dashboard.book.write()
        link = self.existing_link()
        multiple = bool(self.dashboard and self.dashboard.multiple())
        if multiple and link and not link.target and not self.controls and not self.device.error:
            self.disconnect()
            link = None
            self.message("Select your phone in Paired Devices.")
        if live and self.name_conflict():
            self.verified = None
            self.device.stop("The AirPlay and Bluetooth names differ. Check both phones before retrying."
                             f"\nAirPlay · {self.sender_name()[:64]}\nBluetooth · {link.target.name()[:64]}")
            link = None
        if link and self.device.listening_saved and (
                not live or (self.dashboard and not self.dashboard.showing(self))
                or link.saved_key != (self.pending_phone or self.phone).subscriber
                or not self.allowed_peer(link.saved_key)):
            self.disconnect()
            link = None
        if self.retry and link:
            # Keep checking the original receiver and phone through every
            # backoff and cancellation, even after Bluetooth connects.
            if not self.retry.matches(self.reconnect_identity(link), self.sender_name(), live):
                self.disconnect()
                link = None
            elif link.reconnecting:
                link.resume_reconnect(now)
        if link and link.target and not self.device.ready():
            self.device.reconcile(now)
        if link and (link.scanning or not self.device.ready()):
            link.check(now)
            if link.failure and not (self.retry and link.retryable):
                self.device.stop(link.failure)
        if self.retry and link and not self.device.error:
            # Check subscriptions first so a late success wins over a timer.
            if self.device.ready():
                self.retry = None
                self.device.retrying = False
            elif link.attached or link.retryable:
                self.retry.schedule(now)
                if now >= self.retry.next_at and not self.window.attachedSheet():
                    if self.device.reconnect():
                        self.retry.advance()
                        self.pairing_since = now
                        self.notice = ""
                    else:
                        self.device.stop("Bluetooth cannot retry this phone. Check Bluetooth access.")
        if (self.verified and self.device and (self.device.error or (self.controls and not self.device.ready()))):
            # A dropped input link is not consent to retry. Leave AirPlay
            # running and wait for this phone's Reconnect Control button.
            self.control_dropped()
        if self.device and self.device.error:
            alert = A.NSAlert.new()
            alert.setMessageText_(f"Control unavailable for {s.name}")
            alert.setInformativeText_(self.device.error)
            self.disconnect()
            if not live and (s.previous_end or screen.ended.is_set()):
                self.message("Input disconnected. Use Paired Devices.")
            elif not self.dashboard or self.dashboard.showing(self):
                self.prompt(alert)
            else:
                self.message("Control unavailable. Check Bluetooth.")
        if self.agent and (not self.agent.valid() or self.agent.task.done()):
            self.revoke_agent()
        if self.controls and not self.controls.valid():
            self.disconnect()
        if self.controls and getattr(self.device, "typing_warning", False) is True:
            self.device.typing_warning = False
            self.message("Bluetooth busy. Check for missing text.")
        # Subscriptions establish readiness. Only the receiver-specific
        # confirmation can enable input, even for a saved subscriber.
        link = self.existing_link()
        if self.device and self.device.ready() and not self.controls:
            if self.pair_help:
                self.dismiss_prompt()
            if (link and not link.target and not self.window.attachedSheet()
                    and self.checked_direct != (self.device.peer.identifier(), live)):
                self.checked_direct = (self.device.peer.identifier(), live)
                if not link.unambiguous(self.device.peer, getattr(s.receiver, "video_name", None)):
                    self.disconnect()
                    self.message("Select your phone in Paired Devices.")
                    link = None
        if now > self.until:
            self.notice = ""
        # This only changes the help offered. No system pairing result is
        # available here, and a slow phone can still subscribe afterwards.
        self.stalled = bool(not self.retry and self.device and not self.device.ready()
                            and (not link or (link.target and not link.reconnecting and not self.device.listening_saved))
                            and now - self.pairing_since >= (10 if link else 35))
        state = (live, s.stopping, self.last, s.pin, self.notice, bool(self.controls), self.stalled, multiple,
                 self.awaiting_permission, self.retry and self.retry.progress(now),
                 self.device and (self.device.status, self.device.ready(), self.device.ignored_subscriber),
                 link and (link.note, link.failure), link and link.target and link.target.name(), self.sender_name())
        if self.last_state != state:
            self.update_panel(live)
            self.last_state = state

    def windowDidBecomeKey_(self, note):
        if self.dashboard:
            self.dashboard.chooser.sync_login()

    def windowDidResignKey_(self, note):
        if self.dashboard:
            self.dashboard.release_contacts()
        elif self.controls:
            self.controls.release()

    def windowWillClose_(self, note):
        A.NSApp.terminate_(None)

    def applicationWillTerminate_(self, note):
        if self.dashboard:
            save_if_requested(self.dashboard)
        for pane in self.dashboard.panes if self.dashboard else [self]:
            pane.shutdown()

    @objc.python_method
    def shutdown(self):
        self.dismiss_prompt()
        if self.timer:
            self.timer.invalidate()
        self.welcome.picker.reset()
        self.disconnect()
        if self.session:
            self.session.stop()


if __name__ == "__main__":
    app = A.NSApplication.sharedApplication()
    if "--self-test" in sys.argv:
        import av
        from agent_access import encode
        from peripheral import device_info, hid_service
        from zeroconf.asyncio import AsyncZeroconf
        device_info()
        hid_service()
        av.CodecContext.create("h264", "r")
        frame = av.VideoFrame(390, 844, "yuv420p")
        image_for_frame(frame)
        if not encode(frame).startswith("iVBORw0KGgo"):
            raise RuntimeError("Agent PNG capture unavailable")
        preview = Preview.new()
        preview.make_window()
        Dashboard.new().build(preview)
        if preview.window.title() != APP_NAME or preview.session is not None:
            raise RuntimeError("Invalid startup state")
        for asset in ("mirror", "zoom", "bluetooth"):
            artwork(asset)
        sys.exit(0)
    app.setActivationPolicy_(A.NSApplicationActivationPolicyRegular)
    delegate = Preview.new()
    app.setDelegate_(delegate)
    app.run()
