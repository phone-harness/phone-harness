"""Cross-platform tests for screen_info(), image_point(), and tap_image_point().

Verifies that reading screenshot pixel dimensions works without macOS Apple
frameworks (Quartz, Vision, Foundation), using pure Python stdlib parsing.

    python -m unittest tests.test_screen_info
"""
import contextlib
import importlib
import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_APPLE_FRAMEWORKS = frozenset({
    "Quartz",
    "Vision",
    "Foundation",
    "AppKit",
    "ApplicationServices",
    "CoreFoundation",
})


class _HideAppleFrameworks:
    """Wrap sys.meta_path so Apple frameworks appear uninstalled.

    Returning None from find_spec matches a real Windows/Linux host:
    importlib.util.find_spec('Vision') returns None, while `import Quartz`
    raises ModuleNotFoundError("No module named 'Quartz'").
    """

    def __init__(self, wrapped):
        self._wrapped = wrapped

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in _APPLE_FRAMEWORKS:
            return None
        for finder in self._wrapped:
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is not None:
                return spec
        return None


@contextlib.contextmanager
def _without_apple_frameworks():
    """Remove cached OCR/Apple modules and hide Apple frameworks from imports."""
    to_hide = [
        name for name in list(sys.modules)
        if name == "phone_harness.ocr"
        or name.split(".", 1)[0] in _APPLE_FRAMEWORKS
    ]
    saved = {name: sys.modules.pop(name) for name in to_hide}
    pkg = sys.modules.get("phone_harness")
    had_ocr_attr = pkg is not None and hasattr(pkg, "ocr")
    saved_ocr_attr = getattr(pkg, "ocr", None) if had_ocr_attr else None
    if had_ocr_attr:
        delattr(pkg, "ocr")
    saved_meta_path = list(sys.meta_path)
    sys.meta_path[:] = [_HideAppleFrameworks(saved_meta_path)]
    try:
        yield
    finally:
        sys.meta_path[:] = saved_meta_path
        for name in list(sys.modules):
            if name == "phone_harness.ocr" or name.split(".", 1)[0] in _APPLE_FRAMEWORKS:
                sys.modules.pop(name, None)
        sys.modules.update(saved)
        if pkg is not None:
            if had_ocr_attr:
                setattr(pkg, "ocr", saved_ocr_attr)
            elif hasattr(pkg, "ocr"):
                delattr(pkg, "ocr")


def _make_png(width, height):
    """Build a minimal spec-valid 1-bit grayscale PNG of the given dimensions."""
    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    row_bytes = (width + 7) // 8
    raw = (b"\x00" + b"\x00" * row_bytes) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _make_jpeg(width, height, *, sof_marker=0xC0, extra_segments=b"", fill_ff=False):
    """Build a minimal JPEG byte stream with APP0 and an SOF marker."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    prefix = b"\xff\xff\xff" if fill_ff else b"\xff"
    sof_payload = struct.pack(">BHHBBBB", 8, height, width, 1, 1, 0x11, 0)
    sof = prefix + bytes([sof_marker]) + struct.pack(">H", len(sof_payload) + 2) + sof_payload
    sos = b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    return b"\xff\xd8" + app0 + extra_segments + sof + sos + b"\xff\xd9"


class _FakePhone:
    """Minimal fake backend recording taps and serving a fixed capture."""

    def __init__(self, capture_path, bounds, frontmost=True):
        self.capture_path = capture_path
        self.bounds = bounds
        self.frontmost = frontmost
        self.taps = []

    def send(self, op, **kw):
        if op == "screen.capture":
            return self.capture_path, dict(self.bounds)
        if op == "focus.probe":
            return (self.frontmost,)
        if op == "input.tap":
            self.taps.append((kw["x"], kw["y"]))
            return None
        raise AssertionError(f"unexpected op {op!r}")


def _import_helpers_android():
    """Import phone_harness.helpers configured for Android (no Apple imports)."""
    with patch.dict(os.environ, {"PHONE_HARNESS_PLATFORM": "android"}):
        return importlib.import_module("phone_harness.helpers")


class TestScreenInfoCrossPlatform(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.helpers = _import_helpers_android()

    def _write(self, name, data):
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def test_blocker_rejects_ocr_import(self):
        """Sanity check: our test harness truly fails if ocr/Quartz is imported."""
        with _without_apple_frameworks():
            with self.assertRaises(ModuleNotFoundError) as cm:
                importlib.import_module("phone_harness.ocr")
            self.assertEqual(cm.exception.name, "Quartz")

    def test_screen_info_and_tap_android_1x_png_without_quartz(self):
        path = self._write("android.png", _make_png(1080, 2400))
        bounds = {"x": 0, "y": 0, "w": 1080, "h": 2400, "id": "emulator-5554"}
        fake = _FakePhone(path, bounds, frontmost=True)

        with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
            info = self.helpers.screen_info()
            self.assertEqual(info, {
                "window": bounds,
                "frontmost": True,
                "img_px": [1080, 2400],
            })
            self.assertEqual(self.helpers.image_point(540, 1200), (540.0, 1200.0))
            res = self.helpers.tap_image_point(270, 600)
            self.assertEqual(res, {
                "image": {"x": 270, "y": 600},
                "screen": {"x": 270.0, "y": 600.0},
            })
            self.assertEqual(fake.taps, [(270.0, 600.0)])
            self.assertNotIn("phone_harness.ocr", sys.modules)
            self.assertNotIn("Quartz", sys.modules)

    def test_scaled_hidpi_2x_and_3x_coordinates_without_quartz(self):
        cases = (
            ("retina_2x.png", (780, 1688), {"x": 100, "y": 50, "w": 390, "h": 844, "id": 42},
             False, (390, 844), (295.0, 472.0)),
            ("hidpi_3x.png", (1200, 2400), {"x": 20, "y": 40, "w": 400, "h": 800, "id": 7},
             True, (600, 1500), (220.0, 540.0)),
        )
        for name, (pw, ph), bounds, frontmost, (px, py), expected in cases:
            with self.subTest(name=name):
                path = self._write(name, _make_png(pw, ph))
                fake = _FakePhone(path, bounds, frontmost=frontmost)
                with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
                    info = self.helpers.screen_info()
                    self.assertEqual(info["img_px"], [pw, ph])
                    self.assertEqual(info["window"], bounds)
                    self.assertIs(info["frontmost"], frontmost)
                    self.assertEqual(self.helpers.image_point(px, py), expected)
                    res = self.helpers.tap_image_point(px, py)
                    self.assertEqual(res["screen"], {"x": expected[0], "y": expected[1]})
                    self.assertEqual(fake.taps, [expected])
                    self.assertNotIn("phone_harness.ocr", sys.modules)

    def test_explicit_image_size_override_without_quartz(self):
        path = self._write("capture.png", _make_png(1080, 2400))
        bounds = {"x": 10, "y": 20, "w": 540, "h": 1200, "id": "dev"}
        fake = _FakePhone(path, bounds)

        with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
            pt = self.helpers.image_point(100, 200, image_size=(200, 400))
            self.assertEqual(pt, (280.0, 620.0))
            self.assertNotIn("phone_harness.ocr", sys.modules)

    def test_pathlib_path_returned_by_capture(self):
        path = self.tmp / "pathobj.png"
        path.write_bytes(_make_png(320, 640))
        bounds = {"x": 0, "y": 0, "w": 320, "h": 640, "id": "dev"}
        fake = _FakePhone(path, bounds)

        with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
            info = self.helpers.screen_info()
            self.assertEqual(info["img_px"], [320, 640])

    def test_jpeg_baseline_progressive_and_skipped_markers_without_quartz(self):
        # Include DHT (0xC4), DAC (0xCC), COM (0xFE), and standalone RST0 (0xD0)
        # before SOF so the scanner proves it skips non-SOF 0xCx markers.
        dht = b"\xff\xc4" + struct.pack(">H", 6) + b"\x00\x01\x02\x03"
        dac = b"\xff\xcc" + struct.pack(">H", 4) + b"\x00\x00"
        com = b"\xff\xfe" + struct.pack(">H", 7) + b"hello"
        rst = b"\xff\xd0"
        extras = dht + dac + com + rst

        for label, kw in (
            ("baseline_sof0", {"sof_marker": 0xC0}),
            ("progressive_sof2", {"sof_marker": 0xC2, "extra_segments": extras, "fill_ff": True}),
        ):
            with self.subTest(label=label):
                path = self._write(f"{label}.jpg", _make_jpeg(640, 480, **kw))
                bounds = {"x": 0, "y": 0, "w": 320, "h": 240, "id": "cam"}
                fake = _FakePhone(path, bounds)
                with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
                    info = self.helpers.screen_info()
                    self.assertEqual(info["img_px"], [640, 480])
                    self.assertEqual(self.helpers.image_point(320, 240), (160.0, 120.0))
                    self.assertNotIn("phone_harness.ocr", sys.modules)

    def test_error_handling_on_missing_truncated_and_invalid_images(self):
        missing = str(self.tmp / "does-not-exist.png")
        bad_files = {
            "missing": missing,
            "empty": self._write("empty.png", b""),
            "plain_text": self._write("text.bin", b"not an image at all"),
            "png_sig_only": self._write("sig_only.png", b"\x89PNG\r\n\x1a\n"),
            "png_truncated_ihdr": self._write("trunc.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x04"),
            "png_wrong_chunk": self._write("wrong.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rNOPE" + struct.pack(">II", 10, 20)),
            "png_bad_ihdr_len": self._write("badlen.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\x05IHDR" + struct.pack(">II", 10, 20)),
            "png_zero_width": self._write("zero_w.png", _make_png(0, 100)),
            "png_zero_height": self._write("zero_h.png", _make_png(100, 0)),
            "jpeg_soi_only": self._write("soi.jpg", b"\xff\xd8"),
            "jpeg_no_sof": self._write("nosof.jpg", b"\xff\xd8\xff\xda\x00\x02\xff\xd9"),
            "jpeg_truncated_sof": self._write("trunc_sof.jpg", b"\xff\xd8\xff\xc0\x00\x07\x08\x01"),
            "jpeg_bad_seg_len": self._write("bad_seg.jpg", b"\xff\xd8\xff\xe0\x00\x01"),
            "jpeg_eof_skip": self._write("eof_skip.jpg", b"\xff\xd8\xff\xe0\x10\x00abc"),
            "jpeg_zero_dim": self._write("zero.jpg", _make_jpeg(0, 100)),
            "jpeg_excessive_fill": self._write("fill.jpg", b"\xff\xd8" + b"\xff" * 400 + b"\xc0\x00\x0b\x08\x00\x10\x00\x10\x01\x01\x11\x00"),
        }
        bounds = {"x": 0, "y": 0, "w": 100, "h": 100, "id": "dev"}

        for label, path in bad_files.items():
            with self.subTest(label=label):
                fake = _FakePhone(path, bounds)
                with _without_apple_frameworks(), patch.object(self.helpers, "phone", fake):
                    with self.assertRaisesRegex(RuntimeError, "cannot read image"):
                        self.helpers.screen_info()
                    self.assertNotIn("phone_harness.ocr", sys.modules)

    def test_fresh_android_subprocess_without_quartz(self):
        """Fresh Python process with Android backend and all Apple frameworks hidden."""
        png_path = self._write("win_android.png", _make_png(1080, 2340))
        script = f"""
import sys

_BLOCKED = ("Quartz", "Vision", "Foundation", "AppKit", "ApplicationServices", "CoreFoundation")

class HideApple:
    def __init__(self, wrapped):
        self._wrapped = wrapped

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in _BLOCKED:
            return None
        for finder in self._wrapped:
            fn = getattr(finder, "find_spec", None)
            if fn is not None:
                spec = fn(fullname, path, target)
                if spec is not None:
                    return spec
        return None

sys.meta_path[:] = [HideApple(list(sys.meta_path))]

import phone_harness.android as android
assert android._VISION is False
import phone_harness.helpers as helpers

taps = []
class FakeAndroid:
    def send(self, op, **kw):
        if op == "screen.capture":
            return {png_path!r}, {{"x": 0, "y": 0, "w": 1080, "h": 2340, "id": "win-adb"}}
        if op == "focus.probe":
            return (True,)
        if op == "input.tap":
            taps.append((kw["x"], kw["y"]))
            return None
        raise AssertionError(op)

helpers.phone = FakeAndroid()
info = helpers.screen_info()
assert info["img_px"] == [1080, 2340], info
assert helpers.image_point(540, 1170) == (540.0, 1170.0)
res = helpers.tap_image_point(100, 200)
assert res == {{"image": {{"x": 100, "y": 200}}, "screen": {{"x": 100.0, "y": 200.0}}}}, res
assert taps == [(100.0, 200.0)], taps
assert "phone_harness.ocr" not in sys.modules
assert "Quartz" not in sys.modules
"""
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PHONE_HARNESS_PLATFORM"] = "android"
        env["PHONE_HARNESS_TELEMETRY"] = "0"
        env["PHONE_HARNESS_HOME"] = str(self.tmp / "home")
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin" and importlib.util.find_spec("Quartz") is not None,
        "Cross-check against Quartz requires macOS with pyobjc",
    )
    def test_matches_quartz_ocr_image_size_on_macos(self):
        from phone_harness import ocr

        path = self._write("real.png", _make_png(750, 1334))
        bounds = {"x": 0, "y": 0, "w": 375, "h": 667, "id": 1}
        fake = _FakePhone(path, bounds)
        with patch.object(self.helpers, "phone", fake):
            info = self.helpers.screen_info()
        self.assertEqual(tuple(info["img_px"]), ocr.image_size(path))

        bad = self._write("bad_on_mac.bin", b"not an image")
        with self.assertRaisesRegex(RuntimeError, "cannot read image"):
            ocr.image_size(bad)


if __name__ == "__main__":
    unittest.main()
