"""An iPhone scroll is split into `steps` wheel events. Each slice used to be
int(dy / steps), so the remainder was dropped every gesture and a scroll
smaller than `steps` pixels posted nothing but zeros.

    python -m unittest tests.test_scroll_delta
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

try:
    from phone_harness import mirror
except ImportError:                      # no pyobjc: stub the frameworks
    import importlib.machinery
    import types

    class _LazyModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    for _name in ("Quartz", "AppKit", "ApplicationServices"):
        if _name not in sys.modules:
            _mod = _LazyModule(_name)
            _mod.__spec__ = importlib.machinery.ModuleSpec(_name, loader=None)
            sys.modules[_name] = _mod
    from phone_harness import mirror

try:
    from phone_harness import background
except Exception:                        # SkyLight exists only on macOS
    background = None

CASES = [(-468, 0, 10), (5, 0, 6), (0, -106, 10), (-5, 3, 6), (781, -354, 7)]


def _wheel_quartz():
    """A Quartz whose scroll-wheel constructor records (dy, dx) per event."""
    q = mock.MagicMock()
    q.events = []

    def wheel(_src, _units, _count, dy, dx):
        q.events.append((dy, dx))
        return object()

    q.CGEventCreateScrollWheelEvent.side_effect = wheel
    return q


class MirrorScroll(unittest.TestCase):
    def test_slices_add_up_to_the_requested_distance(self):
        for dy, dx, steps in CASES:
            q = _wheel_quartz()
            with mock.patch.object(mirror, "Quartz", q), \
                    mock.patch.object(mirror, "_focus"), \
                    mock.patch.object(mirror, "require_window_at"), \
                    mock.patch.object(mirror.time, "sleep"):
                mirror.scroll_wheel(dy, 100, 200, steps=steps, dx=dx)
            self.assertEqual(len(q.events), steps)
            self.assertEqual(sum(e[0] for e in q.events), dy, (dy, dx, steps))
            self.assertEqual(sum(e[1] for e in q.events), dx, (dy, dx, steps))
            for e_dy, e_dx in q.events:
                self.assertIsInstance(e_dy, int)
                self.assertIsInstance(e_dx, int)


@unittest.skipIf(background is None, "background backend needs macOS SkyLight")
class BackgroundScroll(unittest.TestCase):
    def test_slices_add_up_to_the_requested_distance(self):
        for dy, dx, steps in CASES:
            q = _wheel_quartz()
            with mock.patch.object(background, "Quartz", q), \
                    mock.patch.object(background, "_ctx"), \
                    mock.patch.object(background.mirror, "activate"), \
                    mock.patch.object(background.mirror, "require_window_at"), \
                    mock.patch.object(background.mirror, "running_app", return_value=None), \
                    mock.patch.dict(sys.modules, {"AppKit": mock.MagicMock()}), \
                    mock.patch.object(background.time, "sleep"):
                background.scroll_wheel(dy, 100, 200, steps=steps, dx=dx)
            self.assertEqual(len(q.events), steps)
            self.assertEqual(sum(e[0] for e in q.events), dy, (dy, dx, steps))
            self.assertEqual(sum(e[1] for e in q.events), dx, (dy, dx, steps))


if __name__ == "__main__":
    unittest.main()
