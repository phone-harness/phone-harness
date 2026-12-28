"""scroll_collect() says 'reached-end' only when the list ended. No phone needed."""
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from phone_harness import helpers  # noqa: E402


class FakeList:
    """A list of rows seen through a window that each scroll moves down."""

    def __init__(self, rows, window=8, step=5):
        self.rows, self.window, self.step, self.top = rows, window, step, 0

    def content(self):
        return [{"text": t} for t in self.rows[self.top:self.top + self.window]]

    def scroll(self, *args, **kw):
        self.top = min(self.top + self.step, max(0, len(self.rows) - self.window))
        return {"boxes": self.content()}


def walk(phone, *args, **kw):
    patch = unittest.mock.patch.object
    with (patch(helpers, "_content_texts", phone.content),
          patch(helpers, "scroll_screen", phone.scroll),
          patch(helpers, "activate"), patch(helpers.time, "sleep")):
        return helpers.scroll_collect(*args, **kw)


def only(*wanted):
    return lambda boxes: [b["text"] for b in boxes if b["text"] in wanted]


class ScrollCollect(unittest.TestCase):
    ROWS = [f"row {i}" for i in range(100)]

    def test_matches_far_apart_are_all_found(self):
        got = walk(FakeList(self.ROWS), only("row 0", "row 60", "row 99"))
        self.assertEqual(got["items"], ["row 0", "row 60", "row 99"])
        self.assertEqual(got["stop"], "reached-end")

    def test_no_match_still_walks_to_the_end(self):
        phone = FakeList(self.ROWS)
        got = walk(phone, only("absent"))
        self.assertEqual((got["items"], got["stop"]), ([], "reached-end"))
        self.assertEqual(phone.content()[-1]["text"], "row 99")

    def test_the_end_takes_end_after_still_scrolls(self):
        # 8 rows show at first and 5 more per scroll: 19 scrolls reach row 99.
        for end_after in (1, 3):
            with self.subTest(end_after=end_after):
                got = walk(FakeList(self.ROWS), end_after=end_after)
                self.assertEqual(got["items"], self.ROWS)
                self.assertEqual(got["scrolls"], 19 + end_after)

    def test_text_that_only_alternates_does_not_hold_the_walk_open(self):
        phone = FakeList(self.ROWS[:8])
        rows, ads = phone.content, iter(["ad A", "ad B"] * 50)
        phone.content = lambda: rows() + [{"text": next(ads)}]
        got = walk(phone, only("row 0"), max_scrolls=40)
        self.assertEqual(got["stop"], "reached-end")
        self.assertLess(got["scrolls"], 6)

    def test_an_endless_feed_without_matches_stops_at_max_scrolls(self):
        got = walk(FakeList([f"post {i}" for i in range(1000)]), only("absent"),
                   max_scrolls=20)
        self.assertEqual((got["stop"], got["scrolls"]), ("max-scrolls", 20))


if __name__ == "__main__":
    unittest.main()
