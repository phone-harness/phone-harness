"""Showing and hiding a cloud iPhone's on-screen keyboard (PHO-525).

The dashboard's live view has a Keyboard button: one press of the Eject key,
which iOS takes as "show or hide the keyboard". `input.keyboard` is the same
press as an op, and `toggle_keyboard()` is its helper. It is a blind toggle:
the phone does not say whether its keyboard is up, so the client keeps no
state, sends one press per call, and returns what the host answers (True)
without claiming which way the keyboard went.

The control URL here is a stand-in that answers as the real one does: the
gateway passes on the host's sentence and drops its `code`. No cloud, no phone.
"""
import inspect
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from phone_harness import transport  # noqa: E402
from phone_harness.remote import LOCKED, Remote  # noqa: E402
from phone_harness.transport import Unsupported  # noqa: E402

# The host's answer to any argument, and the API's (PHO-525).
NO_ARGUMENTS = "input.keyboard does not accept arguments"
HOST_LOCKED = "The iPhone is locked. Unlock it on the phone, then retry; the host never enters a passcode."
NEW = ("input.tap", "input.keys", "input.text", "input.keyboard", "session.state", "device.wake")
OLD = tuple(op for op in NEW if op != "input.keyboard")      # a host from before the op


class Control(BaseHTTPRequestHandler):
    """A cloud iPhone's control URL: GET /ops and POST /op."""
    ops = ()            # what GET /ops lists
    locked = False      # the phone shows its lock screen, where input is refused
    shown = False       # whether the on-screen keyboard is up: the phone tells nobody
    calls = []          # every body POSTed to /op

    def log_message(self, *a):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        if self.headers.get("Authorization") != "Bearer ct_1":
            return self._send(404, {"error": "not found"})
        if self.path == "/ops":
            return self._send(200, {"ops": sorted(Control.ops)})
        if self.path != "/op":
            return self._send(404, {"error": "not found"})
        Control.calls.append(body)
        op, kw = body["op"], body.get("kw") or {}
        if op not in Control.ops:
            return self._send(400, {"error": f"this phone cannot {op!r}", "unsupported": True})
        if op == "session.state":
            return self._send(200, {"result": "locked" if Control.locked else "ready"})
        if op == "input.keyboard" and kw:
            return self._send(400, {"error": NO_ARGUMENTS})
        if Control.locked:
            return self._send(409, {"error": HOST_LOCKED})
        if op == "input.keyboard":
            Control.shown = not Control.shown           # one Eject press flips it, whichever way it was
        return self._send(200, {"result": True})

    do_GET = do_POST = _handle


def control_url(test, ops):
    """Serve a fresh stand-in for the length of `test`; its base URL."""
    Control.ops, Control.locked, Control.shown, Control.calls = ops, False, False, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Control)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_port}"


class TheVocabulary(unittest.TestCase):
    def test_input_keyboard_is_an_op(self):
        self.assertIn("input.keyboard", transport.OP_NAMES)

    def test_its_entry_says_it_is_a_blind_toggle_that_takes_no_arguments(self):
        doc = " ".join(transport.__doc__.split())
        self.assertIn("input.keyboard -> True", doc)
        for rule in ("input.keyboard takes no arguments", "It is a blind toggle",
                     "each call flips it, a second call puts it back, and a retried call flips it again",
                     "It does not focus a text field",
                     "True means the key was pressed, never which way the keyboard went"):
            self.assertIn(rule, doc)

    def test_no_phone_on_the_desk_claims_it(self):
        """Neither adb nor iPhone Mirroring has the press, so both answer Unsupported, the normal path."""
        from phone_harness.android import Android
        self.assertIsNone(getattr(Android, "_input_keyboard", None))
        self.assertFalse(Android().supports("input.keyboard"))
        with self.assertRaises(Unsupported):
            Android().send("input.keyboard")
        if sys.platform == "darwin":
            try:
                from phone_harness.ios import IPhone
            except ImportError:
                return                                      # no pyobjc here
            self.assertIsNone(getattr(IPhone, "_input_keyboard", None))


class ACloudIphone(unittest.TestCase):
    def setUp(self):
        self.remote = Remote(control_url(self, NEW), "ct_1")

    def test_a_host_that_lists_it_supports_it(self):
        self.assertTrue(self.remote.supports("input.keyboard"))
        self.assertIn("input.keyboard", self.remote.ops())

    def test_a_call_is_one_press_with_no_arguments_and_answers_true(self):
        self.assertIs(self.remote.send("input.keyboard"), True)
        self.assertEqual(Control.calls, [{"op": "input.keyboard", "kw": {}}])
        self.assertTrue(Control.shown)

    def test_each_call_flips_it_and_the_answer_never_says_which_way(self):
        answers = [self.remote.send("input.keyboard") for _ in range(3)]
        self.assertEqual(answers, [True, True, True])
        self.assertEqual(Control.calls, [{"op": "input.keyboard", "kw": {}}] * 3)
        self.assertTrue(Control.shown)                      # up, down, up: no press was skipped

    def test_an_argument_is_the_hosts_refusal_in_its_own_words(self):
        with self.assertRaises(RuntimeError) as raised:
            self.remote.send("input.keyboard", shown=True)
        self.assertNotIsInstance(raised.exception, Unsupported)
        self.assertEqual(str(raised.exception), NO_ARGUMENTS)
        self.assertEqual(Control.calls, [{"op": "input.keyboard", "kw": {"shown": True}}])
        self.assertFalse(Control.shown)

    def test_a_host_from_before_the_op_is_never_sent_it(self):
        self.remote = Remote(control_url(self, OLD), "ct_1")
        self.assertFalse(self.remote.supports("input.keyboard"))
        self.assertNotIn("input.keyboard", self.remote.ops())
        with self.assertRaises(Unsupported) as raised:
            self.remote.send("input.keyboard")
        self.assertEqual(str(raised.exception), "this cloud phone cannot 'input.keyboard'")
        self.assertEqual(Control.calls, [])

    def test_refused_on_the_lock_screen_it_says_to_call_wake(self):
        """As for a tap: the gateway drops the host's code, so the phone is asked its state once."""
        Control.locked = True
        with self.assertRaises(RuntimeError) as raised:
            self.remote.send("input.keyboard")
        self.assertEqual(str(raised.exception), LOCKED)
        self.assertEqual([c["op"] for c in Control.calls], ["input.keyboard", "session.state"])
        self.assertFalse(Control.shown)


class TheHelper(unittest.TestCase):
    class Phone:
        def __init__(self, ops):
            self.ops, self.sent = set(ops), []

        def supports(self, op):
            return op in self.ops

        def send(self, op, **kw):
            self.sent.append((op, kw))
            return True

    def with_phone(self, phone):
        from phone_harness import helpers
        saved = helpers.phone
        helpers.phone = phone
        self.addCleanup(setattr, helpers, "phone", saved)
        return helpers

    def test_it_sends_the_op_with_no_arguments_and_returns_true(self):
        phone = self.Phone({"input.keyboard"})
        self.assertIs(self.with_phone(phone).toggle_keyboard(), True)
        self.assertEqual(phone.sent, [("input.keyboard", {})])

    def test_every_call_is_sent_because_nothing_knows_where_the_keyboard_is(self):
        phone = self.Phone({"input.keyboard"})
        helpers = self.with_phone(phone)
        helpers.toggle_keyboard()
        helpers.toggle_keyboard()
        self.assertEqual(phone.sent, [("input.keyboard", {})] * 2)

    def test_it_takes_no_arguments(self):
        from phone_harness import helpers
        self.assertEqual(list(inspect.signature(helpers.toggle_keyboard).parameters), [])

    def test_a_phone_without_the_key_says_cloud_iphones_only_and_sends_nothing(self):
        phone = self.Phone({"input.tap", "input.keys", "input.text", "nav.home"})
        with self.assertRaises(Unsupported) as raised:
            self.with_phone(phone).toggle_keyboard()
        self.assertIn("cloud iPhones only", str(raised.exception))
        self.assertEqual(phone.sent, [])

    def test_an_android_says_cloud_iphones_only(self):
        from phone_harness.android import Android
        with self.assertRaises(Unsupported) as raised:
            self.with_phone(Android()).toggle_keyboard()
        self.assertIn("cloud iPhones only", str(raised.exception))

    def test_through_a_control_url_one_call_is_one_press(self):
        helpers = self.with_phone(Remote(control_url(self, NEW), "ct_1"))
        self.assertIs(helpers.toggle_keyboard(), True)
        self.assertEqual(Control.calls, [{"op": "input.keyboard", "kw": {}}])
        self.assertTrue(Control.shown)

    def test_through_a_control_url_whose_host_is_older_nothing_is_sent(self):
        helpers = self.with_phone(Remote(control_url(self, OLD), "ct_1"))
        with self.assertRaises(Unsupported) as raised:
            helpers.toggle_keyboard()
        self.assertIn("cloud iPhones only", str(raised.exception))
        self.assertEqual(Control.calls, [])

    def test_a_script_has_it(self):
        from phone_harness import run
        self.assertIn("toggle_keyboard", run._script_globals())


if __name__ == "__main__":
    unittest.main()
