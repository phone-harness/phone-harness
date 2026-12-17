"""wait_stable treats noisy captures of a still screen as the same screen.

    python -m unittest tests.test_wait_stable
"""
import itertools
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from phone_harness import helpers  # noqa: E402


class TestWaitStable(unittest.TestCase):
    def run_with(self, frames, **kw):
        """frames: (png bytes, thumbnail) per capture."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = []
        for i, (png, _) in enumerate(frames):
            p = Path(tmp.name) / f"{i}.png"
            p.write_bytes(png)
            paths.append(str(p))
        thumbs = dict(zip(paths, (t for _, t in frames)))
        captures = itertools.cycle(paths)
        clock = itertools.count()
        with mock.patch.object(helpers, "send", lambda *a, **k: (next(captures), None)), \
                mock.patch.object(helpers, "_thumbnail", thumbs.get), \
                mock.patch.object(helpers.time, "sleep"), \
                mock.patch.object(helpers.time, "time", lambda: next(clock)):
            return helpers.wait_stable(**kw)

    def test_noise_between_captures_is_still(self):
        still = bytes(100)
        noisy = bytes([1]) + bytes(99)
        self.assertTrue(self.run_with([(b"a", still), (b"b", noisy)]))

    def test_a_real_change_is_not_still(self):
        a, b = bytes(100), bytes([200]) + bytes(99)
        # the screen keeps flipping between two frames, so it never settles
        self.assertFalse(self.run_with([(b"a", a), (b"b", b)], timeout=10))


if __name__ == "__main__":
    unittest.main()
