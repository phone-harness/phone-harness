"""`phone-harness doctor` on iOS must report a broken Vision OCR step as a
FAIL line, not die with a traceback (#247). No Mac frameworks are needed:
they, the mirroring window and the capture are all faked.

    python -m unittest tests.test_doctor_ocr
"""
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import phone_harness  # noqa: E402
from phone_harness import admin  # noqa: E402

WIN = {"x": 0, "y": 0, "w": 354, "h": 781, "id": 42}


def _fake_capture(args, **kw):
    """screencapture -l ID PATH: write a capture big enough to count as real."""
    Path(args[-1]).write_bytes(b"\x89PNG" + b"\x00" * 30_000)
    return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


class DoctorOCR(unittest.TestCase):
    def _doctor(self, recognize):
        mirror = types.SimpleNamespace(
            APP_NAME="iPhone Mirroring", APP_PATH=str(SRC),
            running_app=lambda: object(), find_window=lambda: WIN)
        ocr = types.SimpleNamespace(recognize=recognize)
        ios = types.SimpleNamespace(
            IPhone=lambda: types.SimpleNamespace(send=lambda op: "ready"))
        frameworks = {
            "Quartz": mock.MagicMock(), "Vision": mock.MagicMock(),
            "AppKit": mock.MagicMock(),
            "ApplicationServices": mock.MagicMock(AXIsProcessTrusted=lambda: True),
            "phone_harness.mirror": mirror, "phone_harness.ocr": ocr,
            "phone_harness.ios": ios,
        }
        out = io.StringIO()
        admin._failures.clear()
        with mock.patch.dict(sys.modules, frameworks), \
                mock.patch.object(phone_harness, "mirror", mirror, create=True), \
                mock.patch.object(phone_harness, "ocr", ocr, create=True), \
                mock.patch.object(phone_harness, "ios", ios, create=True), \
                mock.patch.object(admin, "_host_app", return_value='"Terminal"'), \
                mock.patch.object(admin.subprocess, "run", side_effect=_fake_capture), \
                mock.patch("sys.stdout", out):
            admin._doctor_ios()
        return out.getvalue()

    def test_an_ocr_error_is_a_fail_line_not_a_traceback(self):
        boom = mock.Mock(side_effect=ValueError(
            "NSInvalidArgumentException - key does not exist"))
        out = self._doctor(boom)
        self.assertIn("[FAIL] Vision OCR", out)
        self.assertIn("key does not exist", out)
        self.assertTrue(any("Vision OCR" in f for f in admin._failures))
        # The ladder keeps going: the session state is still reported.
        self.assertIn("session state: ready", out)

    def test_working_ocr_still_passes(self):
        out = self._doctor(lambda path, win: [{"text": "Settings"}])
        self.assertIn("[PASS] Vision OCR works (1 text boxes)", out)
        self.assertEqual(admin._failures, [])


if __name__ == "__main__":
    unittest.main()
