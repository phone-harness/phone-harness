"""One revocable local CLI grant for an explicitly confirmed AirPlay/HID pair."""
import asyncio
import base64
from concurrent.futures import Future
from contextlib import suppress
import io
import json
import math
import os
import secrets
import socket
import time

from digitizer import EMPTY, TOUCH, Touch, finger
from reports import IDLE, KEYBOARD, keys, strokes
from phone_harness.mac_mirror import OPS, socket_path


def on_main(callback):
    from Foundation import NSOperationQueue
    NSOperationQueue.mainQueue().addOperationWithBlock_(callback)


def encode(frame):
    buf = io.BytesIO()
    frame.to_image().save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class AgentTouch(Touch):
    def bounds(self):
        # The app rechecks the original frame dimensions on every report.
        return self.device.controls.size


class AgentAccess:
    """AppKit owns all authorization, subscription checks and Bluetooth sends.
    The tab's existing asyncio loop handles local I/O and gesture timing.
    """
    def __init__(self, pane):
        self.pane = pane
        self.session = pane.session
        self.controls = pane.controls
        self.receiver = self.session.receiver
        self.key = pane.phone.subscriber
        self.code = secrets.token_hex(6).upper()
        self.until = time.monotonic() + 600
        self.closed = self.busy = False
        self.contact = self.key_down = None
        self.lifted = self.submitted = False
        self.path = self.task = self.requester = None

    def valid(self):
        p, c = self.pane, self.controls
        return (not self.closed and time.monotonic() < self.until
                and p.session is self.session and not self.session.stopping
                and self.session.receiver is self.receiver
                and self.session.worker.is_alive() and self.session.screen is c.screen
                and p.video_screen is c.screen and p.controls is c and p.device is c.device
                and c.valid() and self.key and str(c.device.peer.identifier()) == self.key
                and p.phone.subscriber == self.key and p.allowed_peer(self.key)
                and not p.name_conflict() and (not p.dashboard or p.dashboard.showing(p)))

    def start(self):
        if not self.valid() or not self.session.loop or not self.session.loop.is_running():
            raise RuntimeError("Verify this iPhone and enable control first.")
        path = socket_path(self.code, create=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(path)
            self.path = path
            os.chmod(path, 0o600)
            listener.listen(4)
            listener.setblocking(False)
            self.task = asyncio.run_coroutine_threadsafe(self.serve(listener), self.session.loop)
        except BaseException:
            listener.close()
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.path:
            with suppress(OSError):
                os.unlink(self.path)
        if self.task:
            self.task.cancel()
        self.release()

    def release(self):
        if self.pane.agent is not self:
            return
        c = self.controls
        # A release can only go to the original subscriber. Never replay the
        # action that preceded it or lift a manual contact on a different tab.
        if (c.agent_busy and self.pane.controls is c and c.device.ready()
                and str(c.device.peer.identifier()) == self.key):
            if self.contact:
                if not self.lifted:
                    c.device.send(TOUCH, finger(self.contact, down=False))
                c.device.send(TOUCH, EMPTY)
            if self.key_down:
                c.device.send(KEYBOARD, IDLE)
        self.contact = self.key_down = None
        self.lifted = False
        c.agent_busy = False

    async def serve(self, listener):
        with listener:
            async with await asyncio.start_unix_server(self.handle, sock=listener, limit=16384) as server:
                await server.serve_forever()

    async def main(self, fn):
        result = Future()

        def run():
            if not result.set_running_or_notify_cancel():
                return
            try:
                result.set_result(fn())
            except Exception as exc:
                result.set_exception(exc)

        on_main(run)
        return await asyncio.wait_for(asyncio.wrap_future(result), 2)

    def checked(self):
        if not self.valid() or self.pane.agent is not self or self.pane.window.attachedSheet():
            raise RuntimeError("Agent access paused or ended. Check this BetterMirroring tab.")
        if self.controls.point is not None or self.controls.device.pending:
            raise RuntimeError("Manual input or Bluetooth is busy.")
        return self.controls.screen.frame

    async def send(self, kind, data):
        # A touch ends with two quick reports. If CoreBluetooth refuses one,
        # wait for its capacity callback and retry only the rejected report.
        # Do not re-send a tap or keep input queued after access is revoked.
        blocked = None
        deadline = time.monotonic() + .25

        def submit():
            self.checked()
            device = self.controls.device
            if time.monotonic() >= deadline:
                raise RuntimeError("Bluetooth input timed out.")
            if blocked is not None and device.capacity_epoch == blocked:
                return blocked
            if not device.send_now(kind, data):
                return device.capacity_epoch
            self.submitted = True
            if kind == KEYBOARD:
                self.key_down = data != IDLE
            elif data == EMPTY:
                self.contact = None
                self.lifted = False
            else:
                self.contact, self.lifted = self.touch.point, not data[0]

        while True:
            if self.requester.at_eof():
                raise RuntimeError("Agent disconnected.")
            blocked = await self.main(submit)
            if blocked is None:
                return
            await asyncio.sleep(.008)

    async def operate(self, op, kw):
        def begin():
            frame = self.checked()
            self.controls.agent_busy = True
            return frame

        frame = await self.main(begin)
        if op == "session.state":
            return "ready"
        bounds = dict(x=0, y=0, w=frame.width, h=frame.height, id=self.session.name)
        if op in ("session.require", "screen.require", "screen.bounds"):
            return bounds
        if op == "screen.capture":
            try:
                png = await asyncio.to_thread(encode, frame)
            except (ImportError, OSError, ValueError, RuntimeError) as exc:
                raise RuntimeError("BetterMirroring could not encode the mirrored frame.") from exc
            await self.main(self.checked)
            return dict(bounds=bounds, png_b64=png)
        if op in ("input.keys", "input.text", "nav.home"):
            if op == "input.text":
                text = kw["s"]
                delay = float(kw.get("delay", .03))
                if not isinstance(text, str) or len(text) > 128 or not math.isfinite(delay):
                    raise ValueError("Use up to 128 US keyboard characters.")
                sequence = strokes(text)
                delay = max(.018, min(.1, delay))
            else:
                sequence = keys("cmd+h" if op == "nav.home" else kw["combo"])
                delay = .04
            for report in sequence:
                await self.send(KEYBOARD, report)
                await asyncio.sleep(delay)
        else:
            self.touch = AgentTouch(self, None)
            if op in ("input.tap", "input.press"):
                await self.touch.click(kw["x"], kw["y"], kw.get("duration", .8 if op == "input.press" else .08))
            elif op == "input.drag":
                await self.touch.drag(**kw)
            elif op == "input.scroll":
                await self.touch.scroll(**kw)
            else:
                raise ValueError("Unsupported BetterMirroring operation.")

    async def handle(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 2)
            request = json.loads(line)
            op, kw = request["op"], request["kw"]
            if op not in OPS or not isinstance(kw, dict):
                raise ValueError
            if self.busy or self.closed:
                raise RuntimeError("BetterMirroring is busy or the session ended.")
            self.busy = True
            self.submitted = False
            self.requester = reader
            try:
                reply = {"result": await self.operate(op, kw)}
            except (RuntimeError, asyncio.TimeoutError, OSError) as exc:
                if self.submitted:
                    raise RuntimeError("Input may already have taken effect. Check the iPhone before retrying.") from exc
                raise
            finally:
                try:
                    await self.main(self.release)
                finally:
                    self.requester = None
                    self.busy = False
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            reply = {"error": "Invalid operation, coordinates, key or text."}
        except (OSError, asyncio.TimeoutError):
            reply = {"error": "BetterMirroring did not respond."}
        except RuntimeError as exc:
            reply = {"error": str(exc)}
        try:
            writer.write(json.dumps(reply).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 5)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()
