import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC)

from phone_harness import helpers


class WaitForTextGone(unittest.TestCase):
    def test_returns_true_as_soon_as_text_disappears(self):
        with mock.patch.object(helpers, "find_text", side_effect=[[{"text": "Loading"}], []]), \
             mock.patch.object(helpers.time, "time", side_effect=[0.0, 0.0, 0.0]), \
             mock.patch.object(helpers.time, "sleep") as sleep:
            self.assertTrue(helpers.wait_for_text_gone("Loading", timeout=5, interval=0.25))
            sleep.assert_called_once_with(0.25)

    def test_returns_false_when_text_is_still_visible_at_timeout(self):
        box = [{"text": "Loading"}]
        with mock.patch.object(helpers, "find_text", return_value=box), \
             mock.patch.object(helpers.time, "time", side_effect=[0.0, 0.0, 6.0]):
            self.assertFalse(helpers.wait_for_text_gone("Loading", timeout=5, interval=0.25))

    def test_passes_exact_matching_to_find_text(self):
        with mock.patch.object(helpers, "find_text", return_value=[]) as find_text:
            self.assertTrue(helpers.wait_for_text_gone("Done", exact=True))
            find_text.assert_called_once_with("Done", exact=True)


if __name__ == "__main__":
    unittest.main()
