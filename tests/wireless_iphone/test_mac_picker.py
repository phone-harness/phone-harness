"""Offscreen AppKit controls, simulated Bluetooth callbacks, no radio or discovery."""
from importlib.util import find_spec
import sys
import unittest
from unittest.mock import MagicMock, patch

from . import ROOT

sys.path.insert(0, str(ROOT / "mac"))


@unittest.skipUnless(sys.platform == "darwin" and find_spec("CoreBluetooth") and find_spec("AppKit"),
                     "macOS Bluetooth control menu")
class PickerTests(unittest.TestCase):
    def setUp(self):
        import preview
        from existing import CB
        self.cb = CB
        preview.A.NSApplication.sharedApplication()
        self.central = self.enterContext(patch.object(CB, "CBCentralManager"))
        self.peripheral = self.enterContext(patch.object(CB, "CBPeripheralManager"))
        self.saved = self.enterContext(patch("existing.paired_devices", return_value=[]))
        self.app = preview.Preview.new()
        self.app.make_window()
        self.picker = self.app.welcome.picker
        self.addCleanup(self.app.idle)
        self.addCleanup(self.app.disconnect)
        self.addCleanup(self.picker.reset)
        self.phone = self.peer("Studio iPhone", "A")

    @staticmethod
    def peer(name, key, major=2):
        peer = MagicMock()
        peer.name.return_value = name
        peer.identifier.return_value = key
        peer.deviceClassMajor.return_value = major
        return peer

    def open(self, *devices):
        self.picker.button.performClick_(None)
        link = self.picker.link
        self.manager = link.manager
        self.manager.state.return_value = self.cb.CBManagerStatePoweredOn
        self.connected = self.manager.retrieveConnectedPeripheralsWithServices_
        self.connected.return_value = list(devices)
        link.check(1)
        self.picker.timer.invalidate()
        self.picker.timer = None
        self.picker.refresh()
        return self.picker.menu()

    def start(self):
        from session import Session
        session = Session()
        session.worker = MagicMock()
        session.name, session.pin = "BetterMirroring TEST", "0000"
        with patch("preview.Session", return_value=session):
            self.app.welcome.start.performClick_(None)
        self.assertTrue(self.app.welcome.control_row.isHidden())
        self.assertIsNone(self.picker.selection)
        self.assertEqual(self.app.welcome.destination.stringValue(), session.name)
        return session

    def test_empty_default_and_disabled_bluetooth(self):
        self.central.alloc.assert_not_called()
        self.assertEqual(self.picker.button.accessibilityLabel(), "Bluetooth control")
        self.assertEqual(self.picker.button.accessibilityValue(), "Paired Devices…")
        menu = self.open()
        self.assertFalse(menu.itemWithTitle_("No connected devices found").isEnabled())
        self.assertTrue(menu.itemWithTitle_("Find by iPhone name…").isEnabled())
        self.assertTrue(menu.itemWithTitle_("Refresh connections").isEnabled())
        self.manager.state.return_value = self.cb.CBManagerStatePoweredOff
        self.assertFalse(self.picker.menu().itemWithTitle_("Bluetooth unavailable").isEnabled())
        self.start()
        self.assertIsNone(self.app.device)
        self.peripheral.alloc.assert_not_called()

    def test_lookup_cancel_and_late_callback_are_inert(self):
        self.picker.button.performClick_(None)
        timer = self.picker.timer
        self.assertIsNotNone(timer)
        self.picker.button.performClick_(None)
        self.picker.poll_(timer)
        self.assertFalse(timer.isValid())
        self.assertIsNone(self.picker.link)
        self.assertEqual(self.picker.button.title(), "Paired Devices…")
        self.assertIsNone(self.app.device)

    def test_custom_named_live_ble_link_does_not_need_a_saved_phone_class(self):
        from existing import paired_names
        phone = self.peer("Desk", "A", 0)
        menu = self.open(phone)
        self.assertTrue(menu.itemWithTitle_("Desk").isEnabled())
        self.assertIsNone(self.picker.selection)
        self.saved.return_value = [phone]
        self.assertIn("desk", paired_names(phones_only=True))
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Desk"))
        self.assertEqual(self.picker.take().target, phone)
        self.manager.connectPeripheral_options_.assert_not_called()

    def test_find_by_name_requires_selection_then_control_check(self):
        import AppKit as a
        menu = self.open()
        with patch("control_picker.A.NSAlert") as alerts:
            menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Find by iPhone name…"))
            sheet = alerts.new.return_value
            field, = sheet.setAccessoryView_.call_args.args
            field.setStringValue_(" Desk ")
            _, search = sheet.beginSheetModalForWindow_completionHandler_.call_args.args
            search(a.NSAlertFirstButtonReturn)
        link = self.picker.link
        self.assertTrue(link.scanning)
        for name in ("Other", "desk"):
            link.centralManager_didDiscoverPeripheral_advertisementData_RSSI_(
                self.manager, self.peer(name, name), {}, -42)
        link.check(link.deadline)
        self.manager.connectPeripheral_options_.assert_not_called()
        menu = self.picker.menu()
        self.assertIsNone(menu.itemWithTitle_("Other"))
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("desk"))
        self.start()
        self.assertIsNotNone(self.app.device.link.target)
        self.assertIsNone(self.app.controls)

    def test_minimum_layout_and_ended_state_in_both_themes(self):
        import preview_ui as ui
        from .test_mac_preview import MacTests
        root = self.app.window.contentView()
        self.app.window.setContentSize_(self.app.window.contentMinSize())
        welcome = self.app.welcome
        for theme in (1, 2):
            ui.apply_appearance(theme)
            for ended, error in ((False, None), (True, None), (True, "Unable to connect.")):
                welcome.show(ended=ended, error=error)
                self.app.layout()
                self.assertFalse(welcome.control_row.isHidden())
                self.assertTrue(ui.A.NSContainsRect(welcome.bounds(), welcome.card.frame()))
                self.assertFalse(ui.A.NSIntersectsRect(welcome.control_row.frame(), welcome.start.frame()))
                self.assertFalse(ui.A.NSIntersectsRect(welcome.control_row.frame(), welcome.detail.frame()) and error)
                for button in (self.picker.button, welcome.start):
                    MacTests().assert_button_clickable(root, button)
                self.assertLess(self.picker.hint.intrinsicContentSize().width, self.picker.hint.bounds().size.width)

    def test_multiple_choices_and_duplicates(self):
        second = self.peer("Work", "B")
        self.saved.return_value = [second, self.peer("Speakers", "C", 4)]
        menu = self.open(second, self.phone, self.peer("Speakers", "C", 4))
        self.assertIsNone(menu.itemWithTitle_("Speakers"))
        self.assertIsNone(self.picker.selection)
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Work"))
        self.assertEqual(self.picker.selection[1], second)
        self.assertFalse(menu.itemWithTitle_("Choose a paired iPhone for control only").isEnabled())
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Choose later"))
        self.assertIsNone(self.picker.selection)
        self.picker.reset()
        menu = self.open(self.phone, self.peer("studio IPHONE", "C"))
        self.assertFalse(menu.itemWithTitle_("Studio iPhone (duplicate name)").isEnabled())

    def test_saved_scan_is_explicit_and_expires(self):
        self.saved.return_value = [self.phone]
        menu = self.open()
        self.manager.scanForPeripheralsWithServices_options_.assert_not_called()
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Find saved phones…"))
        link = self.picker.link
        self.assertTrue(link.scanning)
        link.centralManager_didDiscoverPeripheral_advertisementData_RSSI_(self.manager, self.phone, {}, -45)
        link.check(link.deadline)
        menu = self.picker.menu()
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Studio iPhone"))
        self.assertTrue(self.picker.selection)
        link.deadline = 0
        self.start()
        self.assertIsNone(self.app.device)
        self.manager.connectPeripheral_options_.assert_not_called()
        self.assertIn("View only", self.app.notice)

    def test_same_name_replacement_and_late_duplicate_never_receive_input(self):
        for current in ([self.peer("Studio iPhone", "C")], [self.phone, self.peer("Studio iPhone", "B")]):
            menu = self.open(self.phone)
            menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_("Studio iPhone"))
            self.connected.return_value = current
            self.assertIsNone(self.picker.take())
            self.manager.connectPeripheral_options_.assert_not_called()

    def select_live(self, *, saved=False):
        if saved:
            from Foundation import NSUUID
            key = NSUUID.UUID()
            self.phone.identifier.return_value = key
            self.phone.name.return_value = "iPhone"
            self.app.phone.subscriber = str(key)
            self.app.phone.label = "Studio"
            self.picker.saved_choices = self.app.saved_choices
            self.open()
            self.manager.retrievePeripheralsWithIdentifiers_.return_value = [self.phone]
            menu = self.picker.menu()
            title = f"Studio · iPhone  (…{str(key)[-6:]})"
        else:
            menu = self.open(self.phone)
            title = "Studio iPhone"
        self.assertIsNone(self.picker.selection)
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_(title))
        self.manager.connectPeripheral_options_.assert_not_called()
        session = self.start()
        device = self.app.device
        self.assertEqual(device.link.target, self.phone)
        pm = device.manager
        pm.state.return_value = self.cb.CBManagerStatePoweredOn
        device.peripheralManagerDidUpdateState_(pm)
        device.peripheralManager_didAddService_error_(pm, device.service, None)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        pm.startAdvertising_.assert_not_called()
        device.link.centralManager_didConnectPeripheral_(self.manager, self.phone)
        return session, device, pm

    def test_wrong_subscriber_is_denied(self):
        from reports import KEYBOARD
        from digitizer import TOUCH
        _, device, pm = self.select_live()
        other = self.peer("Studio iPhone", "C")
        for kind in (KEYBOARD, TOUCH):
            device.peripheralManager_central_didSubscribeToCharacteristic_(pm, other, device.inputs[kind])
        self.app.tick_(None)
        self.assertFalse(device.ready())
        self.assertIsNone(device.error)
        self.assertIsNone(device.peer)
        self.assertTrue(device.ignored_subscriber)
        self.assertIs(device.link.target, self.phone)
        self.assertIsNone(self.app.controls)
        self.assertIs(self.app.device, device)
        self.manager.cancelPeripheralConnection_.assert_not_called()
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def subscribe_and_mirror(self, name, *, generic=False, saved=False):
        from reports import KEYBOARD
        from digitizer import TOUCH
        from .test_airplay import encode
        from PIL import Image
        session, device, pm = self.select_live(saved=saved)
        if generic:
            self.phone.name.return_value = "iPhone"
        for kind in (KEYBOARD, TOUCH):
            self.assertIsNone(self.app.controls)
            device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[kind])
            self.app.tick_(None)
        self.assertIsNone(self.app.controls)
        session.receiver = MagicMock(video_name=name, audio=None)
        session.screen.video(next(encode([Image.new("RGB", (240, 360), "red")])))
        with patch("preview.A.NSAlert"):
            self.app.tick_(None)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()
        return pm

    def test_saved_link_waits_for_confirmation_and_targets_only_that_subscriber(self):
        self.app.phone.subscriber = "A"
        pm = self.subscribe_and_mirror("Studio iPhone")
        self.assertIsNone(self.app.controls)
        self.app.canvas.touch(None, "down")
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()
        self.assertIn("Studio iPhone", self.app.enable_button.toolTip())
        self.app.enable_button.performClick_(None)
        self.assertTrue(self.app.controls.valid())
        self.assertIn("Studio iPhone", self.app.status.stringValue())
        self.app.controls.key(0, "a")
        sent = pm.updateValue_forCharacteristic_onSubscribedCentrals_.call_args_list
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(call.args[2] == [self.phone] for call in sent))

    def drop_control(self, *, unsubscribe=True):
        from digitizer import TOUCH
        pm = self.subscribe_and_mirror("Studio", saved=True)
        self.phone.name.return_value = "Studio"
        self.app.tick_(None)
        self.app.enable_button.performClick_(None)
        self.assertTrue(self.app.controls.valid())
        device, session = self.app.device, self.app.session
        grant = self.app.agent = MagicMock()
        grant.task.done.return_value = False
        self.central.alloc.reset_mock()
        self.peripheral.alloc.reset_mock()
        if unsubscribe:
            device.peripheralManager_central_didUnsubscribeFromCharacteristic_(pm, self.phone, device.inputs[TOUCH])
        else:
            device.link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        for _ in range(4):
            self.app.tick_(None)
        grant.close.assert_called_once()
        self.assertIsNone(self.app.agent)
        self.assertIsNone(self.app.device)
        self.assertIsNone(self.app.controls)
        self.assertIs(self.app.session, session)
        self.assertTrue(session.screen.usable())
        self.assertEqual(self.app.status.stringValue(), "Control disconnected")
        self.assertEqual(self.app.action.title(), "View Only")
        self.assertEqual(self.app.reconnect_button.title(), "Reconnect Control")
        self.assertIn(str(self.phone.identifier())[-6:], self.app.reconnect_button.toolTip())
        self.central.alloc.assert_not_called()
        self.peripheral.alloc.assert_not_called()
        pm.startAdvertising_.assert_not_called()
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()
        return self.app.reconnect_button

    def retry_manager(self, *peers):
        manager = MagicMock()
        self.central.alloc.return_value.initWithDelegate_queue_options_.return_value = manager
        manager.state.return_value = self.cb.CBManagerStatePoweredOn
        manager.retrievePeripheralsWithIdentifiers_.return_value = list(peers)
        self.peripheral.alloc.return_value.initWithDelegate_queue_.return_value = MagicMock()
        return manager

    def test_control_drop_requires_user_retry_both_channels_and_fresh_confirmation(self):
        from digitizer import TOUCH
        from reports import KEYBOARD
        retry = self.drop_control()
        self.app.canvas.touch(None, "down")
        self.assertIn("Reconnect Control", self.app.notice)
        self.central.alloc.assert_not_called()
        cm = self.retry_manager(self.phone)
        retry.performClick_(None)
        device = self.app.device
        device.link.centralManagerDidUpdateState_(cm)
        self.assertEqual(device.link.saved_key, str(self.phone.identifier()))
        cm.retrievePeripheralsWithIdentifiers_.assert_called_with([self.phone.identifier()])
        cm.retrieveConnectedPeripheralsWithServices_.assert_not_called()
        cm.scanForPeripheralsWithServices_options_.assert_not_called()
        pm = device.manager
        pm.state.return_value = self.cb.CBManagerStatePoweredOn
        device.peripheralManagerDidUpdateState_(pm)
        device.peripheralManager_didAddService_error_(pm, device.service, None)
        cm.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        device.link.centralManager_didConnectPeripheral_(cm, self.phone)
        device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[TOUCH])
        self.app.pairing_since = 0
        self.app.tick_(None)
        self.assertIn("Waiting for keyboard", self.app.pair_tip.stringValue())
        self.assertIsNone(self.app.enable_button)
        device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[KEYBOARD])
        self.app.tick_(None)
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.reconnect_button)
        self.app.enable_button.performClick_(None)
        self.assertTrue(self.app.controls.valid())
        self.assertIsNone(self.app.agent)
        pm.startAdvertising_.assert_not_called()
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_failed_retry_never_falls_back_to_another_id_or_retries_itself(self):
        from Foundation import NSUUID
        retry = self.drop_control(unsubscribe=False)
        cm = self.retry_manager(self.peer("Studio", NSUUID.UUID()))
        retry.performClick_(None)
        for _ in range(4):
            self.app.tick_(None)
        self.central.alloc.assert_called_once()
        cm.retrievePeripheralsWithIdentifiers_.assert_called_once_with([self.phone.identifier()])
        cm.retrieveConnectedPeripheralsWithServices_.assert_not_called()
        cm.scanForPeripheralsWithServices_options_.assert_not_called()
        cm.connectPeripheral_options_.assert_not_called()
        self.peripheral.alloc.assert_not_called()
        self.assertIn("check Bluetooth", self.app.pair_tip.stringValue())
        with patch.object(self.app, "prompt") as prompt:
            self.app.details_button.performClick_(None)
            alert, = prompt.call_args.args
            self.assertIn("Agent access is off", alert.informativeText())
            self.assertIn("AssistiveTouch", alert.informativeText())
            self.assertIn("View Only", alert.informativeText())
        self.app.action.performClick_(None)
        self.app.reconnectControl_(retry)
        self.assertIsNone(self.app.verified)
        self.assertIsNone(self.app.reconnect_button)
        self.assertFalse(self.app.phone.subscriber)
        self.central.alloc.assert_called_once()

    def test_pending_retry_cannot_follow_an_airplay_sender_change(self):
        retry = self.drop_control()
        cm = self.retry_manager(self.phone)
        cm.state.return_value = self.cb.CBManagerStateUnknown
        with patch.object(self.cb, "CBManager"):
            retry.performClick_(None)
        lookup = self.app.lookup
        self.app.session.receiver.video_name = "Another phone"
        cm.state.return_value = self.cb.CBManagerStatePoweredOn
        self.app.tick_(None)
        lookup.centralManagerDidUpdateState_(cm)
        self.app.reconnectControl_(retry)
        self.assertIsNone(self.app.verified)
        self.assertIsNone(self.app.lookup)
        self.assertIsNone(self.app.reconnect_button)
        cm.retrievePeripheralsWithIdentifiers_.assert_not_called()
        cm.connectPeripheral_options_.assert_not_called()

    def test_retry_cannot_follow_a_new_stream_even_with_the_same_name(self):
        from airplay import Screen
        from .test_airplay import encode
        from PIL import Image
        retry = self.drop_control()
        session = self.app.session
        session.screen.close()
        session.screen = Screen()
        session.screen.video(next(encode([Image.new("RGB", (240, 360), "blue")])))
        self.app.reconnectControl_(retry)
        self.app.tick_(None)
        self.app.reconnectControl_(retry)
        self.assertTrue(session.screen.usable())
        self.assertIsNone(self.app.verified)
        self.assertIsNone(self.app.reconnect_button)
        self.assertIsNone(self.app.controls)
        self.central.alloc.assert_not_called()

    def test_stop_waiting_blocks_late_publication_and_advertising(self):
        retry = self.drop_control()
        cm = self.retry_manager(self.phone)
        retry.performClick_(None)
        device = self.app.device
        pm = device.manager
        pm.state.return_value = self.cb.CBManagerStatePoweredOn
        device.peripheralManagerDidUpdateState_(pm)
        self.app.action.performClick_(None)
        pm.addService_.reset_mock()
        device.peripheralManagerDidUpdateState_(pm)
        device.peripheralManager_didAddService_error_(pm, device.service, None)
        pm.addService_.assert_not_called()
        pm.startAdvertising_.assert_not_called()
        cm.connectPeripheral_options_.assert_not_called()
        self.assertIsNone(self.app.verified)
        self.assertIsNone(self.app.controls)

    def test_reconnect_at_minimum_size_in_both_themes(self):
        import preview_ui as ui
        from .test_mac_preview import MacTests
        retry = self.drop_control()
        self.app.window.setContentSize_(self.app.window.contentMinSize())
        for theme in (1, 2):
            ui.apply_appearance(theme)
            self.app.layout()
            for button in (retry, self.app.action, self.app.details_button):
                MacTests().assert_button_clickable(self.app.window.contentView(), button)
            self.assertFalse(ui.A.NSIntersectsRect(self.app.action.frame(), retry.frame()))
            self.assertFalse(self.app.pair_tip.isHidden())
            self.assertFalse(ui.A.NSIntersectsRect(self.app.pair_tip.frame(), self.app.actions.frame()))

    def reconnect_sheet(self):
        from .test_airplay import encode
        from PIL import Image
        session, device, pm = self.select_live(saved=True)
        session.receiver = MagicMock(video_name="Studio", audio=None)
        session.screen.video(next(encode([Image.new("RGB", (240, 360), "red")])))
        self.app.pairing_since = 0
        self.app.tick_(None)
        with patch.object(self.app, "prompt") as prompt:
            self.app.details_button.performClick_(None)
            alert, choose = prompt.call_args.args
        self.assertEqual(alert.buttons()[2].title(), "Reconnect from iPhone")
        self.assertIn("discoverable for 45 seconds", alert.informativeText())
        pm.startAdvertising_.assert_not_called()
        return device, pm, choose

    def test_saved_inbound_reconnect_needs_both_channels_and_manual_confirmation(self):
        import AppKit as a
        from digitizer import TOUCH
        from reports import KEYBOARD
        device, pm, choose = self.reconnect_sheet()
        link = device.link
        choose(a.NSAlertThirdButtonReturn)
        pm.startAdvertising_.assert_called_once()
        self.assertFalse(device.pairing)
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        self.assertIs(link.target, self.phone)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        self.assertIsNone(link.failure)
        self.assertEqual(self.app.status.stringValue(), "Reconnect on iPhone")
        self.assertFalse(self.app.pair_tip.isHidden())
        other = self.peer("iPhone", "B")
        device.inputs = {KEYBOARD: MagicMock(), TOUCH: MagicMock()}
        for char in device.inputs.values():
            device.peripheralManager_central_didSubscribeToCharacteristic_(pm, other, char)
            char.subscribedCentrals.return_value = [other]
        self.assertIsNone(device.peer)
        device.inputs[TOUCH].subscribedCentrals.return_value = [self.phone]
        device.next_check = 0
        self.app.tick_(None)
        self.assertFalse(device.ready())
        pm.stopAdvertising.assert_not_called()
        device.inputs[KEYBOARD].subscribedCentrals.return_value = [other, self.phone]
        device.next_check = 0
        self.app.tick_(None)
        pm.stopAdvertising.assert_called_once()
        self.assertTrue(device.ready())
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.agent)
        with patch.object(self.app, "prompt") as prompt:
            self.app.enable_button.performClick_(None)
            prompt.call_args.args[1](a.NSAlertSecondButtonReturn)
        self.assertTrue(self.app.controls.valid())
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_saved_reconnect_accepts_late_subscriptions_after_discovery(self):
        import AppKit as a
        from digitizer import TOUCH
        from reports import KEYBOARD
        device, pm, choose = self.reconnect_sheet()
        choose(a.NSAlertThirdButtonReturn)
        device.reconnect_until = 1
        self.app.tick_(None)
        pm.stopAdvertising.assert_called_once()
        pm.removeAllServices.assert_not_called()
        self.assertTrue(self.app.session.screen.usable())
        self.assertIs(self.app.device, device)
        self.assertTrue(device.listening_saved)
        self.assertEqual(self.app.status.stringValue(), "Waiting for input")
        device.inputs = {KEYBOARD: MagicMock(), TOUCH: MagicMock()}
        other = self.peer("iPhone", "B")
        for char in device.inputs.values():
            char.subscribedCentrals.return_value = [other]
        device.next_check = 0
        self.app.tick_(None)
        self.assertFalse(device.ready())
        for char in device.inputs.values():
            char.subscribedCentrals.return_value = [self.phone]
        device.next_check = 0
        self.app.tick_(None)
        self.assertTrue(device.ready())
        self.assertFalse(device.listening_saved)
        self.assertIsNotNone(self.app.enable_button)
        pm.stopAdvertising.assert_called_once()
        pm.startAdvertising_.assert_called_once()
        self.assertIsNone(self.app.controls)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_saved_retry_cancels_then_reconnects_without_restarting_airplay_or_pairing(self):
        import AppKit as a
        from digitizer import TOUCH
        from reports import KEYBOARD
        device, pm, choose = self.reconnect_sheet()
        link = device.link
        session, screen = self.app.session, self.app.video_screen
        retry = self.app.reconnect_button
        pm.addService_.reset_mock()
        choose(a.NSAlertFirstButtonReturn)
        self.app.reconnectControl_(retry)
        self.assertIs(self.app.device, device)
        self.assertIs(device.link.target, self.phone)
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        self.assertFalse(link.attached or link.requested)
        self.assertIsNone(self.app.reconnect_button)
        self.assertEqual(self.app.action.title(), "Stop Waiting")
        link.centralManager_didConnectPeripheral_(self.manager, self.phone)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.peer("iPhone", "B"), None)
        self.assertIsNone(link.resume_at)
        for kind in (KEYBOARD, TOUCH):
            device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[kind])
        self.assertFalse(device.kinds)
        self.assertFalse(device.ready())
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        with patch("preview.time.monotonic", return_value=link.resume_at - .1):
            self.app.tick_(None)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        with patch("preview.time.monotonic", return_value=link.resume_at + .1):
            self.app.tick_(None)
            self.app.tick_(None)
        self.assertEqual(self.manager.connectPeripheral_options_.call_count, 2)
        self.manager.connectPeripheral_options_.assert_called_with(self.phone, None)
        link.centralManager_didConnectPeripheral_(self.manager, self.phone)
        self.app.tick_(None)
        self.assertTrue(link.attached)
        self.assertIsNone(self.app.enable_button)
        for kind in (KEYBOARD, TOUCH):
            device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[kind])
        self.app.tick_(None)
        self.assertTrue(device.ready())
        self.assertEqual(self.app.enable_button.title(), "Enable Control")
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.agent)
        self.assertIs(self.app.session, session)
        self.assertIs(self.app.video_screen, screen)
        self.assertTrue(screen.usable())
        pm.removeAllServices.assert_not_called()
        pm.addService_.assert_not_called()
        pm.startAdvertising_.assert_not_called()
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def finish_release(self, link):
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        with patch("preview.time.monotonic", return_value=link.resume_at + .1):
            self.app.tick_(None)
            link.centralManager_didConnectPeripheral_(self.manager, self.phone)
            self.app.tick_(None)

    def test_one_click_retries_partial_input_until_both_channels_arrive(self):
        from digitizer import TOUCH
        from reports import KEYBOARD
        device, pm, _ = self.reconnect_sheet()
        session, link = self.app.session, device.link
        self.app.reconnect_button.performClick_(None)
        self.finish_release(link)
        subscribe = device.peripheralManager_central_didSubscribeToCharacteristic_
        subscribe(pm, self.phone, device.inputs[KEYBOARD])
        deadline = self.app.retry.next_at
        with patch("preview.time.monotonic", return_value=deadline - .1):
            self.app.tick_(None)
            self.assertIn("Waiting for touch", self.app.pair_tip.stringValue())
            self.assertIn("Next in 1s", self.app.hint.stringValue())
            self.assertIsNone(self.app.reconnect_button)
            self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
            device.peripheralManager_central_didUnsubscribeFromCharacteristic_(
                pm, self.phone, device.inputs[KEYBOARD])
            self.assertFalse(device.kinds)
        with patch("preview.time.monotonic", return_value=deadline):
            self.app.tick_(None)
            self.app.tick_(None)
            self.assertEqual(self.manager.cancelPeripheralConnection_.call_count, 2)
            self.assertIn("Try 2", self.app.hint.stringValue())
            self.finish_release(link)
        self.assertEqual(self.manager.connectPeripheral_options_.call_count, 3)
        self.manager.connectPeripheral_options_.assert_called_with(self.phone, None)
        self.assertGreaterEqual(self.app.retry.next_at, deadline + 20)
        subscribe(pm, self.peer("iPhone", "other"), device.inputs[TOUCH])
        subscribe(pm, self.phone, device.inputs[KEYBOARD])
        self.assertFalse(device.ready())
        with patch("preview.time.monotonic", return_value=self.app.retry.next_at):
            subscribe(pm, self.phone, device.inputs[TOUCH])
            self.app.tick_(None)
            self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertEqual(self.manager.cancelPeripheralConnection_.call_count, 2)
        self.assertEqual(self.app.enable_button.title(), "Enable Control")
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.agent)
        self.assertIs(self.app.session, session)
        pm.startAdvertising_.assert_not_called()
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_late_connection_during_backoff_can_still_finish_recovery(self):
        from digitizer import TOUCH
        from reports import KEYBOARD
        device, pm, _ = self.reconnect_sheet()
        link = device.link
        self.app.reconnect_button.performClick_(None)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        with patch("preview.time.monotonic", return_value=link.resume_at + .1):
            self.app.tick_(None)
        with patch("preview.time.monotonic", return_value=link.deadline + .1):
            self.app.tick_(None)
            self.assertTrue(link.retryable)
            self.assertIsNotNone(self.app.retry.next_at)
            link.centralManager_didConnectPeripheral_(self.manager, self.phone)
            for kind in (KEYBOARD, TOUCH):
                device.peripheralManager_central_didSubscribeToCharacteristic_(pm, self.phone, device.inputs[kind])
            self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertIsNone(self.app.controls)
        self.assertEqual(self.app.enable_button.title(), "Enable Control")
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)

    def test_failed_request_retries_with_backoff_capped_at_30_seconds(self):
        device, pm, _ = self.reconnect_sheet()
        link = device.link
        self.app.reconnect_button.performClick_(None)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        now = link.resume_at + .1
        with patch.object(self.app.video_screen, "usable", return_value=True):
            for index, wait in enumerate((10, 20, 30, 30)):
                with patch("preview.time.monotonic", return_value=now):
                    self.app.tick_(None)
                    self.assertEqual(self.manager.connectPeripheral_options_.call_count, index + 2)
                    link.centralManager_didFailToConnectPeripheral_error_(self.manager, self.phone, None)
                    self.app.tick_(None)
                    self.assertEqual(self.app.retry.next_at, now + wait)
                now += wait
            self.app.action.performClick_(None)
            with patch("preview.time.monotonic", return_value=now + 1):
                self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertIsNone(self.app.device)
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        self.assertEqual(self.manager.connectPeripheral_options_.call_count, 5)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_unavailable_verified_phone_retries_only_its_identifier(self):
        button = self.drop_control()
        cm = self.retry_manager()
        button.performClick_(None)
        self.assertIsNone(self.app.device)
        self.assertEqual(self.app.action.title(), "Stop Waiting")
        cm.retrievePeripheralsWithIdentifiers_.return_value = [self.phone]
        self.app.tick_(None)
        cm.retrievePeripheralsWithIdentifiers_.assert_called_once_with([self.phone.identifier()])
        with patch("preview.time.monotonic", return_value=self.app.retry.next_at):
            self.app.tick_(None)
        self.assertIs(self.app.device.link.target, self.phone)
        self.assertEqual(self.app.retry.attempt, 2)
        self.assertIsNone(self.app.controls)
        cm.scanForPeripheralsWithServices_options_.assert_not_called()
        cm.retrieveConnectedPeripheralsWithServices_.assert_not_called()

    def test_retry_before_video_pins_first_sender_and_stops_on_change(self):
        from .test_airplay import encode
        from PIL import Image
        session, device, pm = self.select_live(saved=True)
        session.receiver = MagicMock(video_name=None, audio=None)
        self.app.pairing_since = 0
        self.app.tick_(None)
        self.app.reconnect_input(device, device.link)
        self.app.tick_(None)
        self.assertIsNone(self.app.retry.sender)
        session.receiver.video_name = "Studio"
        self.app.tick_(None)
        session.screen.video(next(encode([Image.new("RGB", (240, 360), "red")])))
        self.app.tick_(None)
        self.assertEqual(self.app.retry.sender, "Studio")
        self.assertIs(self.app.device, device)
        self.assertIsNone(self.app.controls)
        session.receiver.video_name = "Other"
        self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertIsNone(self.app.device)
        self.assertIsNone(self.app.controls)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_retry_stops_if_sender_changes_during_backoff(self):
        device, pm, _ = self.reconnect_sheet()
        self.app.reconnect_button.performClick_(None)
        self.finish_release(device.link)
        self.app.session.receiver.video_name = "Another phone"
        with patch("preview.time.monotonic", return_value=self.app.retry.next_at):
            self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertIsNone(self.app.device)
        self.assertEqual(self.manager.connectPeripheral_options_.call_count, 2)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_stop_waiting_during_release_cancels_only_once_and_ignores_late_callbacks(self):
        device, pm, _ = self.reconnect_sheet()
        link = device.link
        self.app.reconnect_button.performClick_(None)
        self.app.action.performClick_(None)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        self.app.tick_(None)
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        self.assertIsNone(self.app.device)
        self.assertTrue(self.app.session.screen.usable())

    def test_retry_after_cancellation_rechecks_the_airplay_sender_before_reconnecting(self):
        device, pm, _ = self.reconnect_sheet()
        link = device.link
        self.app.reconnect_button.performClick_(None)
        link.centralManager_didDisconnectPeripheral_error_(self.manager, self.phone, None)
        self.app.session.receiver.video_name = "Different phone"
        with patch("preview.time.monotonic", return_value=link.resume_at + .1):
            self.app.tick_(None)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        self.assertIsNone(self.app.device)
        self.assertTrue(self.app.session.screen.usable())
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_missing_disconnect_callback_never_starts_an_overlapping_connection(self):
        device, pm, _ = self.reconnect_sheet()
        link = device.link
        self.app.reconnect_button.performClick_(None)
        with patch("preview.time.monotonic", return_value=link.deadline + .1), patch.object(self.app, "prompt") as prompt:
            self.app.tick_(None)
        self.assertIn("did not finish disconnecting", prompt.call_args.args[0].informativeText())
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)
        self.assertIsNone(self.app.device)
        self.assertTrue(self.app.session.screen.usable())
        self.assertIsNone(self.app.controls)

    def test_stale_reconnect_choice_cannot_publish_or_change_target(self):
        import AppKit as a
        device, pm, choose = self.reconnect_sheet()
        self.app.phone.subscriber = "other"
        with patch.object(self.app, "prompt"):
            choose(a.NSAlertThirdButtonReturn)
        # A generic Bluetooth name no longer has a matching saved ID.
        # The existing name check must close the stale route.
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        pm.startAdvertising_.assert_not_called()
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.device)

    def test_reconnect_denied_on_shared_publisher_or_partial_subscription(self):
        import AppKit as a
        device, pm, choose = self.reconnect_sheet()
        device.routes = {"another": MagicMock()}
        self.assertFalse(device.can_listen())
        device.routes = None
        device.peer = self.phone
        choose(a.NSAlertThirdButtonReturn)
        self.manager.cancelPeripheralConnection_.assert_not_called()
        pm.startAdvertising_.assert_not_called()
        self.assertIsNone(self.app.controls)

    def test_reconnect_cancels_if_selected_profile_is_removed(self):
        import AppKit as a
        device, pm, choose = self.reconnect_sheet()
        choose(a.NSAlertThirdButtonReturn)
        self.phone.name.return_value = "Studio"
        self.app.phone.subscriber = ""
        self.app.tick_(None)
        self.assertIsNone(self.app.device)
        pm.stopAdvertising.assert_called_once()
        self.assertTrue(self.app.session.screen.usable())

    def test_stop_waiting_cancels_discovery_without_new_outbound_request(self):
        import AppKit as a
        device, pm, choose = self.reconnect_sheet()
        choose(a.NSAlertThirdButtonReturn)
        self.app.action.performClick_(None)
        self.app.tick_(None)
        self.assertIsNone(self.app.device)
        self.assertTrue(self.app.session.screen.usable())
        pm.stopAdvertising.assert_called_once()
        self.manager.connectPeripheral_options_.assert_called_once()
        self.manager.cancelPeripheralConnection_.assert_called_once()
        self.assertFalse(device.reconnect_until)

    def test_generic_bluetooth_name_needs_saved_id_and_explicit_check(self):
        import AppKit as a
        pm = self.subscribe_and_mirror("Studio", generic=True, saved=True)
        with patch.object(self.app, "prompt") as prompt:
            self.app.enable_button.performClick_(None)
            alert, verify = prompt.call_args.args
            self.assertIn("BetterMirroring TEST", alert.informativeText())
            self.assertEqual(alert.buttons()[0].title(), "Cancel")
            verify(a.NSAlertFirstButtonReturn)
            self.assertIsNone(self.app.controls)
            self.app.enable_button.performClick_(None)
            prompt.call_args.args[1](a.NSAlertSecondButtonReturn)
        self.assertTrue(self.app.controls.valid())
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()
        self.phone.name.return_value = "Other phone"
        with patch.object(self.app, "prompt"):
            self.app.tick_(None)
        self.assertIsNone(self.app.controls)

    def test_changed_sender_invalidates_same_phone_confirmation(self):
        import AppKit as a
        pm = self.subscribe_and_mirror("Studio", generic=True, saved=True)
        with patch.object(self.app, "prompt") as prompt:
            self.app.enable_button.performClick_(None)
            self.app.session.receiver.video_name = "Another iPhone"
            prompt.call_args.args[1](a.NSAlertSecondButtonReturn)
        self.assertIsNone(self.app.controls)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_renamed_while_waiting_replaces_old_button(self):
        self.subscribe_and_mirror("Studio", saved=True)
        previous = self.app.enable_button
        self.phone.name.return_value = "Studio"
        self.app.tick_(None)
        self.assertIsNot(self.app.enable_button, previous)
        self.app.enableControl_(previous)
        self.assertIsNone(self.app.controls)
        self.app.enable_button.performClick_(None)
        self.assertTrue(self.app.controls.valid())

    def test_unsaved_generic_does_not_override_a_conflict(self):
        self.subscribe_and_mirror("Studio", generic=True)
        self.assertIsNone(self.app.device)
        self.assertIsNone(self.app.controls)

    def test_connected_repair_requires_fresh_subscriptions_and_revokes_access(self):
        import AppKit as a
        from digitizer import TOUCH
        from reports import KEYBOARD
        pm = self.subscribe_and_mirror("Studio iPhone")
        self.app.enable_button.performClick_(None)
        device = self.app.device
        grant = self.app.agent = MagicMock()
        grant.task.done.return_value = False
        with patch.object(self.app, "prompt") as prompt:
            self.app.details_(None)
            sheet, choose = prompt.call_args.args
            self.assertEqual(sheet.buttons()[2].title(), "Reconnect Control")
            choose(a.NSAlertThirdButtonReturn)
        grant.close.assert_called_once()
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.agent)
        self.manager.cancelPeripheralConnection_.assert_called_once_with(self.phone)
        # Simulate macOS returning the old, unchanged list after cancellation.
        for kind in (TOUCH, KEYBOARD):
            device.inputs[kind] = MagicMock()
            device.inputs[kind].subscribedCentrals.return_value = [self.phone]
        self.finish_release(device.link)
        self.assertIsNone(self.app.enable_button)
        self.assertFalse(device.ready())
        self.assertEqual(device.stale_kinds, {KEYBOARD, TOUCH})
        subscribe = device.peripheralManager_central_didSubscribeToCharacteristic_
        subscribe(pm, self.peer("Studio iPhone", "wrong"), device.inputs[TOUCH])
        self.assertIn(TOUCH, device.stale_kinds)
        subscribe(pm, self.phone, device.inputs[KEYBOARD])
        self.app.tick_(None)
        self.assertIsNone(self.app.enable_button)
        subscribe(pm, self.phone, device.inputs[TOUCH])
        self.app.tick_(None)
        self.assertIsNone(self.app.retry)
        self.assertEqual(self.app.enable_button.title(), "Enable Control")
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.agent)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_old_connected_repair_sheet_cannot_restart_a_new_stream(self):
        import AppKit as a
        self.subscribe_and_mirror("Studio iPhone")
        self.app.enable_button.performClick_(None)
        with patch.object(self.app, "prompt") as prompt:
            self.app.details_(None)
            _, choose = prompt.call_args.args
            self.app.session.receiver.video_name = "Different phone"
            with patch("preview.A.NSAlert"):
                choose(a.NSAlertThirdButtonReturn)
        self.assertIsNone(self.app.retry)
        self.assertIsNone(self.app.controls)
        self.manager.connectPeripheral_options_.assert_called_once_with(self.phone, None)

    def test_explicit_agent_grant_only_after_control_and_revoked_on_disconnect(self):
        import AppKit as a
        pm = self.subscribe_and_mirror("Studio iPhone")
        with patch.object(self.app, "prompt") as prompt, patch("preview.AgentAccess") as access:
            self.app.details_(None)
            self.assertEqual(len(prompt.call_args.args), 1)
            self.app.enable_button.performClick_(None)
            self.app.details_(None)
            sheet, authorize = prompt.call_args.args
            self.assertEqual(sheet.buttons()[1].title(), "Allow Agent")
            self.assertIn("Manual control is on. Agent access is off.", sheet.informativeText())
            access.assert_not_called()
            access.return_value.task.done.return_value = False
            authorize(a.NSAlertSecondButtonReturn)
            self.assertIs(self.app.agent, access.return_value)
            access.return_value.start.assert_called_once()
            self.app.disconnect()
            access.return_value.close.assert_called_once()
            self.assertIsNone(self.app.agent)
        pm.updateValue_forCharacteristic_onSubscribedCentrals_.assert_not_called()

    def test_conflicting_names_leave_video_view_only(self):
        self.subscribe_and_mirror("Other iPhone")
        self.assertIsNone(self.app.controls)
        self.assertIsNone(self.app.device)
        self.assertIn("View only", self.app.status.stringValue())

    def test_saved_target_requires_selection_and_same_identifier_on_retrieval(self):
        from Foundation import NSUUID
        key = NSUUID.UUID()
        known = self.peer("My phone", key)
        impostor = self.peer("My phone", NSUUID.UUID())
        for current, valid in (([impostor], False), ([known], True)):
            self.open()
            self.picker.saved_key = str(key)
            retrieve = self.manager.retrievePeripheralsWithIdentifiers_
            retrieve.return_value = [known]
            menu = self.picker.menu()
            self.assertIsNone(self.picker.selection)
            title = f"My phone  (…{str(key)[-6:]})"
            menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_(title))
            self.manager.connectPeripheral_options_.assert_not_called()
            retrieve.return_value = current
            link = self.picker.take()
            self.assertEqual(bool(link), valid)
            if link:
                self.assertIs(link.target, known)
                link.stop()
            self.manager.connectPeripheral_options_.assert_not_called()

    def test_another_tab_claiming_saved_target_invalidates_an_open_choice(self):
        from Foundation import NSUUID
        key = NSUUID.UUID()
        peer = self.peer("Studio", key)
        choices = {str(key): "Saved"}
        self.picker.saved_choices = choices.copy
        self.open()
        self.manager.retrievePeripheralsWithIdentifiers_.return_value = [peer]
        menu = self.picker.menu()
        title = f"Saved · Studio  (…{str(key)[-6:]})"
        menu.performActionForItemAtIndex_(menu.indexOfItemWithTitle_(title))
        self.assertIsNotNone(self.picker.selection)
        choices.clear()
        self.assertIsNone(self.picker.take())
        self.manager.connectPeripheral_options_.assert_not_called()
        self.peripheral.alloc.assert_not_called()

    def test_granted_tab_bridges_real_appkit_queue_to_selected_subscriber_only(self):
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        import os
        import tempfile
        import threading
        import time
        import AppKit as a
        from Foundation import NSDate, NSOperationQueue, NSRunLoop
        from phone_harness.mac_mirror import MacMirror, SESSION

        def pump_until(done):
            until = time.monotonic() + 5
            while not done() and time.monotonic() < until:
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.01))
            self.assertTrue(done(), "AppKit did not drain the main queue in time")

        home = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.enterContext(patch.dict(os.environ, HOME=home))
        pm = self.subscribe_and_mirror("Studio", generic=True, saved=True)
        with patch.object(self.app, "prompt") as prompt:
            self.app.enable_button.performClick_(None)
            prompt.call_args.args[1](a.NSAlertSecondButtonReturn)
            loop = self.app.session.loop = asyncio.new_event_loop()
            started = threading.Event()
            loop.call_soon(started.set)
            worker = threading.Thread(target=loop.run_forever, daemon=True)
            worker.start()
            self.assertTrue(started.wait(2))
            try:
                # Offscreen tests don't run NSApplication.run(). Drain queued
                # window setup on the real AppKit queue before starting the
                # time-sensitive client request, including on busy CI runners.
                ready = threading.Event()
                loop.call_soon_threadsafe(NSOperationQueue.mainQueue().addOperationWithBlock_, ready.set)
                pump_until(ready.is_set)
                self.app.details_(None)
                prompt.call_args.args[1](a.NSAlertSecondButtonReturn)
                os.environ[SESSION] = self.app.agent.code
                self.assertIn(self.app.agent.code, self.app.status.stringValue())
                client = MacMirror()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    call = pool.submit(client.send, "input.tap", x=18, y=27)
                    pump_until(call.done)
                    call.result(timeout=1)
                sent = pm.updateValue_forCharacteristic_onSubscribedCentrals_.call_args_list
                self.assertEqual(len(sent), 3)
                self.assertTrue(all(call.args[2] == [self.phone] for call in sent))
                self.app.details_(None)
                alert, revoke = prompt.call_args.args
                self.assertEqual(alert.buttons()[1].title(), "Stop Agent")
                revoke(a.NSAlertSecondButtonReturn)
                self.assertIsNone(self.app.agent)
                self.assertTrue(self.app.controls.valid())
                with self.assertRaises(RuntimeError):
                    client.send("input.tap", x=1, y=1)
            finally:
                self.app.revoke_agent()
                asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop).result(timeout=2)
                loop.call_soon_threadsafe(loop.stop)
                worker.join(timeout=3)
                loop.close()
