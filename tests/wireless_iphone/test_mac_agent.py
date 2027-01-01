"""Real CLI and local sockets, simulated AirPlay frames and Bluetooth reports."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

from . import ROOT

sys.path[:0] = [str(ROOT / "mac"), str(ROOT.parents[1] / "src")]


@unittest.skipUnless(sys.platform == "darwin", "Mac agent socket")
class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import av
        from PIL import Image
        from agent_access import AgentAccess
        from phone_harness.mac_mirror import MacMirror, SESSION
        from session import Controls

        home = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.enterContext(patch.dict(os.environ, HOME=home, PHONE_HARNESS_HOME=home))
        self.enterContext(patch("agent_access.on_main", side_effect=lambda f: f()))
        self.sent = []
        self.peer = Obj(identifier=lambda: "A")
        self.device = Obj(ready=lambda: True, pending=[], peer=self.peer, send=Mock(), capacity_epoch=0,
                          send_now=lambda *args: self.sent.append(args) is None)
        self.screen = Obj(usable=lambda: True, frame=av.VideoFrame.from_image(Image.new("RGB", (240, 360))))
        self.session = Obj(name="BetterMirroring TEST", loop=asyncio.get_running_loop(), stopping=False,
                           worker=Obj(is_alive=lambda: True), screen=self.screen, receiver=object())
        self.controls = Controls(self.device, self.screen, (240, 360))
        self.pane = Obj(session=self.session, video_screen=self.screen, controls=self.controls,
                        device=self.device, phone=Obj(subscriber="A"), allowed_peer=lambda key: key == "A",
                        dashboard=Obj(showing=lambda tab: True), window=Obj(attachedSheet=lambda: None),
                        name_conflict=lambda: False)
        self.grant = self.pane.agent = AgentAccess(self.pane)
        self.grant.start()
        self.addCleanup(self.grant.close)
        os.environ[SESSION] = self.grant.code
        self.client = MacMirror()

    async def request(self, op, **kw):
        return await asyncio.to_thread(self.client.send, op, **kw)

    async def test_tap_waits_for_capacity_without_replaying_accepted_reports(self):
        from digitizer import EMPTY, TOUCH, coordinates, finger
        point = coordinates(70, 212, 240, 360)
        expected = [(TOUCH, finger(point)), (TOUCH, finger(point, down=False)), (TOUCH, EMPTY)]
        for index in range(3):
            with self.subTest(blocked_at=index):
                self.sent.clear()
                attempts = []
                def accept(*args):
                    attempts.append(args)
                    if len(attempts) == index + 1:
                        asyncio.get_running_loop().call_later(.025, setattr, self.device,
                                                              "capacity_epoch", self.device.capacity_epoch + 1)
                        return False
                    self.sent.append(args)
                    return True
                self.device.send_now = accept
                await self.request("input.tap", x=70, y=212)
                self.assertEqual(self.sent, expected)
                self.assertEqual(attempts, expected[:index+1] + expected[index:])
                self.device.send.assert_not_called()

    async def test_partial_tap_timeout_releases_only_the_remaining_empty_report(self):
        from digitizer import EMPTY, TOUCH
        self.device.send_now = Mock(side_effect=[True, True, False])
        with self.assertRaisesRegex(RuntimeError, "may already have taken effect"):
            await self.request("input.tap", x=70, y=212)
        self.assertEqual(self.device.send_now.call_count, 3)
        self.device.send.assert_called_once_with(TOUCH, EMPTY)
        self.assertFalse(self.controls.agent_busy)

    async def test_blocked_report_cannot_follow_a_changed_peer(self):
        def blocked(*args):
            self.peer.identifier = lambda: "B"
            self.device.capacity_epoch += 1
            return False
        self.device.send_now = Mock(side_effect=blocked)
        with self.assertRaises(RuntimeError):
            await self.request("input.tap", x=70, y=212)
        self.assertEqual(self.device.send_now.call_count, 1)
        self.device.send.assert_not_called()

    async def test_encode_failure_keeps_grant_and_reports_capture_error(self):
        with patch("agent_access.encode", side_effect=ImportError):
            with self.assertRaisesRegex(RuntimeError, "could not encode"):
                await self.request("screen.capture")
        self.assertEqual(await self.request("session.state"), "ready")
        self.assertEqual(self.sent, [])

    async def cli(self, *args, script=""):
        env = dict(os.environ, PYTHONPATH=str(ROOT.parents[1] / "src"), PHONE_HARNESS_PLATFORM="ios",
                   PHONE_HARNESS_IOS_BACKEND="bettermirroring", PHONE_HARNESS_TELEMETRY="0",
                   PHONE_HARNESS_NO_UPDATE_CHECK="1")
        env.pop("PHONE_HARNESS_SESSION", None)
        env["TMPDIR"] = env["HOME"]
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "phone_harness.run", *args, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(script.encode()), 20)
        self.assertEqual(proc.returncode, 0, err.decode() + out.decode())
        return out.decode()

    async def test_cli_doctor_capture_and_hid(self):
        from digitizer import TOUCH, EMPTY
        from reports import KEYBOARD, IDLE
        self.assertIn("240 x 360", await self.cli("doctor", "ios"))
        self.assertEqual(self.sent, [])
        out = await self.cli(script="""
print(connection_state(), ensure_device()['id'])
screenshot()
tap(100, 90)
drag(30, 60, 40, 72, duration=.04, steps=2)
long_press(25, 50, duration=.05)
scroll("down")
press("return")
type_text("Hi")
home()
""")
        self.assertIn("ready BetterMirroring TEST", out)
        self.assertEqual(self.sent[0][0], TOUCH)
        self.assertEqual(self.sent[2], (TOUCH, EMPTY))
        self.assertEqual(self.sent[-1], (KEYBOARD, IDLE))
        self.assertFalse(self.controls.agent_busy)

    async def test_cli_screen_and_vision_on_synthetic_image(self):
        from importlib.util import find_spec
        if not find_spec("Vision"):
            self.skipTest("Vision is a CLI dependency")
        import av
        from PIL import Image, ImageDraw, ImageFont
        frame = Image.new("RGB", (240, 360), "white")
        ImageDraw.Draw(frame).text((28, 90), "WEATHER", fill="black", font=ImageFont.load_default(size=32))
        self.screen.frame = av.VideoFrame.from_image(frame)
        out = await self.cli(script="""
print(screen_info()['img_px'])
print([row['text'] for row in screen()])
""")
        self.assertIn("[240, 360]", out)
        self.assertIn("WEATHER", out.upper())
        self.assertEqual(self.sent, [])

    async def test_disconnected_client_cannot_keep_typing(self):
        reader, writer = await asyncio.open_unix_connection(self.grant.path)
        writer.write(b'{"op":"input.text","kw":{"s":"abcdefghij","delay":0.06}}\n')
        await writer.drain()
        for _ in range(100):
            if self.sent:
                break
            await asyncio.sleep(.005)
        self.assertTrue(self.sent)
        writer.close()
        await writer.wait_closed()
        for _ in range(100):
            if not self.grant.busy:
                break
            await asyncio.sleep(.005)
        self.assertFalse(self.grant.busy)
        self.assertLess(len(self.sent), 20)
        self.assertFalse(self.controls.agent_busy)

    async def test_stale_binding_or_another_phone_rejected(self):
        changes = [(self.session, "screen", object()), (self.session, "receiver", object()),
                   (self.session, "stopping", True), (self.pane, "name_conflict", lambda: True),
                   (self.pane, "allowed_peer", lambda key: False), (self.pane, "controls", None),
                   (self.pane.phone, "subscriber", "B"), (self.peer, "identifier", lambda: "B"),
                   (self.pane.dashboard, "showing", lambda tab: False),
                   (self.pane.window, "attachedSheet", lambda: True),
                   (self.screen, "frame", Obj(width=360, height=240)), (self.screen, "usable", lambda: False),
                   (self.device, "pending", [b"queued"]), (self.device, "ready", lambda: False),
                   (self.controls, "point", (20, 30)), (self.grant, "until", 0)]
        for obj, field, value in changes:
            with self.subTest(field=field), patch.object(obj, field, value), self.assertRaises(RuntimeError):
                await self.request("input.tap", x=1, y=1)
        self.assertEqual(self.sent, [])
        self.device.send.assert_not_called()

    async def test_mid_gesture_peer_change_never_lifts_on_another_phone(self):
        def replace_peer(*args):
            self.sent.append(args)
            self.peer.identifier = lambda: "B"
            return True
        self.device.send_now = replace_peer
        with self.assertRaises(RuntimeError):
            await self.request("input.drag", x1=10, y1=10, x2=60, y2=60, duration=.01, steps=2)
        self.assertEqual(len(self.sent), 1)
        self.device.send.assert_not_called()

    async def test_revoke_or_wrong_grant_never_retargets(self):
        from phone_harness.mac_mirror import MacMirror, SESSION
        self.assertEqual(Path(self.grant.path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(self.grant.path).parent.stat().st_mode & 0o777, 0o700)
        os.environ[SESSION] = "../not-a-grant"
        with self.assertRaisesRegex(RuntimeError, "invalid BetterMirroring agent code"):
            MacMirror().send("screen.bounds")
        self.assertEqual(await self.request("session.state"), "ready")
        self.grant.close()
        self.assertFalse(Path(self.grant.path).exists())
        with self.assertRaisesRegex(RuntimeError, "agent access unavailable.*Manual control.*Allow Agent"):
            await self.request("nav.home")
        self.assertEqual(self.sent, [])

    async def test_lost_reply_warns_about_possible_input_without_retrying(self):
        with patch("phone_harness.mac_mirror.socket.socket") as factory:
            client = factory.return_value.__enter__.return_value
            client.makefile.return_value.__enter__.return_value.readline.return_value = b""
            with self.assertRaisesRegex(RuntimeError, "may already have taken effect"):
                self.client.send("input.tap", x=1, y=1)
            client.sendall.assert_called_once()

    async def test_invalid_operations_do_not_send_any_report(self):
        for op, args in (("input.tap", {"x": 240, "y": 50}), ("input.text", {"s": "abc\n"}),
                         ("input.keys", {"combo": "fake+a"}), ("apps.launch", {"app": "Maps"})):
            with self.assertRaises(RuntimeError):
                await self.request(op, **args)
        self.assertEqual(self.sent, [])
