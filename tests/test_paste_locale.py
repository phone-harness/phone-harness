"""type_text pastes through pbcopy/pbpaste, which encode text in the locale's
charset. With no UTF-8 locale (an agent app, a launchd job) that is MacRoman,
and "café" reaches the phone as "caf√©" while the round-trip check passes.

    python -m unittest tests.test_paste_locale
"""
import os
import subprocess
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

TEXT = "café — 日本 👍"
NO_LOCALE = {k: v for k, v in os.environ.items()
             if not k.startswith(("LANG", "LC_"))}


def _ctype(env):
    """The LC_CTYPE a child process resolves: LC_ALL, then LC_CTYPE, then LANG."""
    env = os.environ if env is None else env
    return env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or "C"


class PasteEncoding(unittest.TestCase):
    def test_pbcopy_and_pbpaste_run_in_a_utf8_locale(self):
        calls = []

        def run(args, **kw):
            calls.append((args[0], kw.get("env")))
            out = TEXT.encode() if args[0] == "pbpaste" else b""
            return subprocess.CompletedProcess(args, 0, stdout=out)

        with mock.patch.dict(os.environ, NO_LOCALE, clear=True), \
                mock.patch.object(mirror.subprocess, "run", side_effect=run), \
                mock.patch.object(mirror.time, "sleep"):
            mirror.paste_with(lambda combo: None, TEXT)

            self.assertTrue(calls)
            for tool, env in calls:
                self.assertIn("UTF-8", _ctype(env).upper().replace("UTF8", "UTF-8"),
                              f"{tool} ran without a UTF-8 locale")

    @unittest.skipUnless(sys.platform == "darwin", "needs the real macOS clipboard")
    def test_clipboard_holds_the_exact_text_with_no_locale(self):
        utf8 = {**os.environ, "LC_ALL": "en_US.UTF-8"}
        saved = subprocess.run(["pbpaste"], capture_output=True, env=utf8).stdout
        try:
            with mock.patch.dict(os.environ, NO_LOCALE, clear=True):
                mirror.paste_with(lambda combo: None, TEXT)
            got = subprocess.run(["pbpaste"], capture_output=True, env=utf8).stdout
            self.assertEqual(got.decode("utf-8", errors="replace"), TEXT)
        finally:
            subprocess.run(["pbcopy"], input=saved, env=utf8)


if __name__ == "__main__":
    unittest.main()
