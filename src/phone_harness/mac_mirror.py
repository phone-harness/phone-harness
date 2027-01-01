"""Client for one locally authorized BetterMirroring tab on macOS."""
import base64
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile

from .transport import Backend

SESSION = "PHONE_HARNESS_BETTERMIRRORING_SESSION"
GUIDE = ("Manual control may still work. In the intended BetterMirroring tab, check control "
         "and open Connection details. If needed, ask the user to choose Allow Agent. "
         "Use PHONE_HARNESS_PLATFORM=ios and set " + SESSION + " to the current agent code.")
OPS = ("session.state", "session.require", "screen.bounds", "screen.require", "screen.capture",
       "input.tap", "input.press", "input.drag", "input.scroll", "input.keys", "input.text", "nav.home")
MAX_RESPONSE = 32 * 1024 * 1024


def socket_path(code, *, create=False):
    # This is a selector, not a credential. Any process under this Mac user
    # can access an enabled session. Never put the listener on the network.
    if not re.fullmatch("[0-9A-F]{12}", code):
        raise RuntimeError("Missing or invalid BetterMirroring agent code. " + GUIDE)
    directory = Path.home() / "Library/Caches/BetterMirroring/agents"
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise RuntimeError("BetterMirroring needs a private agent socket directory.")
    return str(directory / code)


class MacMirror(Backend):
    name = "bettermirroring"

    def __init__(self):
        # Never follow a new grant, the frontmost tab or another connected phone.
        self.code = os.environ.get(SESSION, "").upper()

    def _request(self, op, **kw):
        request = json.dumps({"op": op, "kw": kw}, allow_nan=False).encode() + b"\n"
        if len(request) > 16384:
            raise ValueError("BetterMirroring request too large.")
        connected = False
        try:
            path = socket_path(self.code)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(40)
                client.connect(path)
                connected = True
                client.sendall(request)
                with client.makefile("rb") as stream:
                    data = stream.readline(MAX_RESPONSE)
                if not data.endswith(b"\n"):
                    raise ValueError
                response = json.loads(data)
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response["result"]
        except (OSError, ValueError, KeyError, TypeError):
            if connected and (op.startswith("input.") or op == "nav.home"):
                raise RuntimeError("Lost the BetterMirroring reply. Input may already have taken effect. "
                                   "Check the iPhone before retrying.") from None
            raise RuntimeError("BetterMirroring agent access unavailable. " + GUIDE) from None

    def supports(self, op):
        return op in OPS or super().supports(op)

    def send(self, op, **kw):
        if op in OPS and op != "screen.capture":
            return self._request(op, **kw)
        return super().send(op, **kw)

    def _screen_capture(self, path=None):
        result = self._request("screen.capture")
        data = base64.b64decode(result["png_b64"], validate=True)
        if path is None:
            with tempfile.NamedTemporaryFile(prefix="phone-mirror-", suffix=".png", delete=False) as f:
                f.write(data)
                path = f.name
        else:
            Path(path).write_bytes(data)
        return str(path), result["bounds"]

    def _screen_text(self, min_confidence=0.3):
        from .ocr import recognize
        with tempfile.TemporaryDirectory() as folder:
            path, bounds = self._screen_capture(Path(folder) / "screen.png")
            return [dict(row, source="pixels") for row in recognize(path, bounds)
                    if row["confidence"] >= min_confidence]

    _screen_text_pixels = _screen_text

    def _session_detail(self):
        return "BetterMirroring on Mac. " + GUIDE

    def _session_refocus(self):
        pass

    def _focus_probe(self):
        return (True,)

    def _focus_diff(self, before, after):
        return {"raised": False, "stole_focus": False}
