import math
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

from airplay import Screen
from gestures import Pointer, _background, _locate, position
from reports import POINTER
from .test_reports import FakeDevice


def scene(*points):
    img = Image.new("L", (498, 1080), 85)
    for x, y in points:
        ImageDraw.Draw(img).ellipse((x-12, y-12, x+11, y+11), fill=155)
    return img


class Alignment(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.device = FakeDevice()
        self.screen = Screen()
        self.screen.updated = time.monotonic()
        self.at = [100, 450]
        self.frame = SimpleNamespace(width=498, height=1080,
                                     to_image=lambda: scene(self.at))
        self.screen.frame = self.frame
        self.pointer = Pointer(self.device, self.screen)
        self.clicks = []

    async def report(self, kind, packet):
        self.assertEqual(kind, POINTER)
        if packet[0]:
            self.clicks.append(tuple(self.at))
        for i, delta in enumerate(packet[1:3]):
            delta = delta - 256 if delta >= 128 else delta
            self.at[i] += round(delta * (2.35 if abs(delta) > 15 else 1.35))
        self.screen.count += 1

    def test_ambiguity_and_clock_change(self):
        a, b = scene((40, 320)), scene((110, 320))
        self.assertIsNone(position(a, b, scene((201, 321), (307, 210))))
        c = scene((201, 321))
        c.paste(255, (95, 22, 98, 34))
        self.assertEqual(position(a, b, c), (201, 321))

    async def test_click_tracks_accelerated_pointer(self):
        self.device.send = self.report
        with patch("gestures.asyncio.sleep", new=AsyncMock()):
            await self.pointer.click(241.4, 890.7)
            self.assertEqual(len(self.clicks), 1)
            self.assertLessEqual(math.dist(self.clicks[0], (241.4, 890.7)), 2)

    def test_return_over_probe_does_not_shift_center(self):
        background = _background(scene((70, 420)), scene((240, 500)), scene((155, 300)))
        for offset in (0, 3, 9, 12, 16, 18, 20, 23, 26):
            target = (240 + offset, 500)
            with self.subTest(offset=offset):
                self.assertEqual(_locate(background, scene(target)), target)

    def test_hollow_pointer_on_matching_background(self):
        background = scene()
        frame = background.copy()
        ImageDraw.Draw(frame).ellipse((163, 281, 186, 304), outline=195, width=1)
        self.assertEqual(_locate(background, frame), (175, 293))

    async def test_return_to_wake_location(self):
        self.device.send = self.report
        with patch("gestures.asyncio.sleep", new=AsyncMock()):
            await self.pointer.click(107, 455)
        self.assertEqual(len(self.clicks), 1)
        self.assertLessEqual(math.dist(self.clicks[0], (107, 455)), 2)

    async def test_move_only_cannot_click(self):
        self.device.send = self.report
        with patch("gestures.asyncio.sleep", new=AsyncMock()):
            await self.pointer.aim(241.4, 890.7)
            self.assertFalse(self.clicks)

    async def test_no_blind_click(self):
        for point in [(-2, 100), (250, 1080), (float("nan"), 240)]:
            with self.assertRaises(ValueError):
                await self.pointer.click(*point)
        self.assertFalse(self.device.events)
        with patch("gestures.asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "No pointer motion"):
                await self.pointer.click(241.4, 890.7)
        self.assertFalse(any(packet[0] for _, packet in self.device.events))

    async def test_long_fast_drag_stays_within_hid_delta_bounds(self):
        self.frame.width, self.frame.height = 1179, 2556
        self.pointer.gray = lambda: Image.new("L", (1179, 2556), 85)
        self.pointer.aim = AsyncMock(return_value=1.0)
        sent = []
        self.pointer.send = AsyncMock(side_effect=lambda dx=0, dy=0, buttons=0, wheel=0: sent.append((dx, dy, buttons)))
        self.device.send = AsyncMock()
        with patch("gestures.asyncio.sleep", new=AsyncMock()):
            await self.pointer.drag(1120, 500, 59, 500, duration=0.12, steps=6)
        moves = [step for step in sent if step[2] == 1 and (step[0] or step[1])]
        self.assertGreater(len(moves), 6)
        self.assertTrue(all(-127 <= dx <= 127 and -127 <= dy <= 127 for dx, dy, _ in moves))

    async def test_horizontal_scroll_honors_target_and_steps(self):
        self.pointer.gray = lambda: Image.new("L", (498, 1080), 85)
        self.pointer.drag = AsyncMock()
        await self.pointer.scroll(x=100, y=800, dx=-200, steps=10)
        self.pointer.drag.assert_awaited_once()
        x1, y1, x2, y2 = self.pointer.drag.call_args.args
        self.assertEqual((y1, y2), (800, 800))
        self.assertTrue(0 <= x2 < x1 < 498)
        self.assertEqual(self.pointer.drag.call_args.kwargs["steps"], 10)
