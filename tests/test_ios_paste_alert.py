"""type_text answers the iOS paste-permission alert (#231).

The alert is drawn on the phone, so the test fakes the mirror capture and
checks that the OCR box for Allow Paste is tapped. No Mac, no phone.

    python -m unittest tests.test_ios_paste_alert
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

try:
    from phone_harness import ios
except ImportError:                      # no pyobjc: stub the frameworks so the
    ios = None                           # paste path can still be tested

if ios is None:
    import types

    class _LazyModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    import importlib.machinery
    for _name in ("Quartz", "Vision", "Foundation", "AppKit",
                  "ApplicationServices", "objc", "CoreFoundation"):
        if _name in sys.modules:
            continue
        _mod = _LazyModule(_name)
        _mod.__spec__ = importlib.machinery.ModuleSpec(_name, loader=None)
        sys.modules[_name] = _mod
    try:
        from phone_harness import ios
    except ImportError:
        ios = None


def _obj(text, x=0.0, y=0.0):
    return {"text": text, "confidence": 0.9, "x": x, "y": y,
            "w": 40.0, "h": 20.0, "source": "pixels"}


ZH_ALERT = [
    _obj('"年糕厨房"想从"season M1"粘贴'),
    _obj("你允许这样做吗？"),
    _obj("允许粘贴", 132.0, 464.0),
    _obj("不允许粘贴", 264.0, 464.0),
]
EN_ALERT = [
    _obj('"Notes" would like to paste from "Mac".'),
    _obj("Do you want to allow this?"),
    _obj("Allow Paste", 132.0, 464.0),
    _obj("Don't Allow", 264.0, 464.0),
]


class FakeMirror:
    def __init__(self):
        self.actions = []

    def type_text(self, text, delay=0.03, keystrokes=False):
        self.actions.append(("type", text, keystrokes))

    def tap(self, x, y):
        self.actions.append(("tap", x, y))


class PasteAlertTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(ios, "_sleep", lambda s: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ,
                              {"PHONE_HARNESS_IOS_ALLOW_PASTE": "1"})
        env.start()
        self.addCleanup(env.stop)

    def phone(self, objects):
        p = ios.IPhone.__new__(ios.IPhone)
        p.mirror = FakeMirror()
        p._screen_text = lambda: list(objects)
        return p

    def test_chinese_alert_is_answered(self):
        p = self.phone(ZH_ALERT)
        p._input_text("鸡")
        self.assertEqual(p.mirror.actions,
                         [("type", "鸡", False), ("tap", 132.0, 464.0)])

    def test_english_alert_is_answered(self):
        p = self.phone(EN_ALERT)
        p._input_text("hello")
        self.assertEqual(p.mirror.actions,
                         [("type", "hello", False), ("tap", 132.0, 464.0)])

    def test_an_ordinary_screen_is_not_tapped(self):
        p = self.phone([_obj("Search", 100.0, 200.0),
                        _obj("鸡", 200.0, 300.0)])
        p._input_text("鸡")
        self.assertEqual(p.mirror.actions, [("type", "鸡", False)])

    def test_allow_without_the_deny_button_is_left_alone(self):
        # An app's own "Allow Paste" control is not the system alert. The
        # alert always shows both answers; anything less is not ours to tap.
        p = self.phone([_obj("Allow Paste", 132.0, 464.0)])
        p._input_text("鸡")
        self.assertEqual(p.mirror.actions, [("type", "鸡", False)])

    def test_keystrokes_do_not_capture_or_tap(self):
        p = self.phone([])
        calls = []
        p._screen_text = lambda: calls.append(1) or []
        p._input_text("a", keystrokes=True)
        self.assertEqual(calls, [])
        self.assertEqual(p.mirror.actions, [("type", "a", True)])

    def test_turning_the_setting_off_skips_the_capture(self):
        p = self.phone(ZH_ALERT)
        calls = []
        p._screen_text = lambda: calls.append(1) or []
        with mock.patch.dict(os.environ,
                             {"PHONE_HARNESS_IOS_ALLOW_PASTE": "0"}):
            p._input_text("鸡")
        self.assertEqual(calls, [])
        self.assertEqual(p.mirror.actions, [("type", "鸡", False)])


if __name__ == "__main__":
    unittest.main()
